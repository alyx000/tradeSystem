"""独立复核本期断板样板。直接读原包和 Parquet，不导入模拟器、研究引擎或行情适配器。"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import defaultdict
from datetime import datetime
from decimal import (
    ROUND_CEILING,
    ROUND_FLOOR,
    ROUND_HALF_UP,
    Context,
    Decimal,
    localcontext,
)
from pathlib import Path
from statistics import mean

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backtest.reports.archive import destination, load
from services.dated_market_archive import read_source


def check(condition, what):
    if not condition:
        raise ValueError("独立复算不符 · " + what)


def d(value):
    return Decimal(str(value))


def cents(value):
    return value.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)


def match_price_and_cost(raw, qty, side, day, p):
    buy = side == "buy"
    mult = 1 + d(p["slippage_bps"]) / 10000 * (1 if buy else -1)
    price = (raw * mult).quantize(
        Decimal(".01"), rounding=ROUND_CEILING if buy else ROUND_FLOOR
    )
    value = price * qty
    commission = cents(max(d(p["minimum_fee"]), value * d(p["commission_bps"]) / 10000))
    stamp = (
        Decimal(0)
        if buy
        else cents(value * (d(".001") if day < "2023-08-28" else d(".0005")))
    )
    return price, value, commission, stamp, cents(value / 100000)


class Original:
    def __init__(self, root, inputs):
        self.base = (Path(root) / "data/reports").resolve()
        self.inputs = inputs
        self.daily = {}
        self.snapshots = {}
        self.board = {}

    def file(self, key):
        path = (self.base / key).resolve()
        check(path.is_relative_to(self.base), "输入路径")
        raw = path.read_bytes()
        check(hashlib.sha256(raw).hexdigest() == self.inputs[key]["sha256"], key)
        return json.loads(raw)

    def price(self, day, code):
        if day not in self.daily:
            prefix = f"volume-buildup/runs/{day}/"
            manifest = self.file(prefix + "report.json")

            def read(file, capability, provider):
                rows, ref = read_source(
                    self.base / prefix, manifest, day, file, capability, provider
                )
                check(ref["sha256"] == self.inputs[prefix + file]["sha256"], "原始日线")
                return {
                    r["ts_code"]: r
                    for r in rows
                    if r["trade_date"] == day.replace("-", "")
                }

            factor = read("cache/factors.pkl", "get_adj_factor", "tushare:adj_factor")
            self.daily[day] = {
                c: (d(r["close"]), d(factor[c]["adj_factor"]))
                for c, r in read(
                    "cache/market.pkl", "get_market_daily_quotes", "tushare:daily"
                ).items()
                if c in factor
            }
        return self.daily[day][code]

    def reference(self, signal):
        location = signal["evidence"].split("#")[0]
        if location not in self.board:
            folder = Path(location).parent
            manifest = self.file(str(folder / "manifest.json"))
            raw = (self.base / folder / "report.json").read_bytes()
            check(
                hashlib.sha256(raw).hexdigest() == manifest["files"]["report.json"],
                "原排名档案",
            )
            doc = json.loads(raw)
            ranking = {
                x["code"]: x["rank"] for x in (doc.get("pk") or {}).get("rows", [])
            }
            self.board[location] = {
                x["code"]: (x["minute"]["rows"][-1]["close"], ranking.get(x["code"]))
                for x in doc["candidates"]
            }
        price, rank = self.board[location][signal["code"]]
        check(price == signal["price"] and rank == signal["rank"], "原截止价或名次")
        return d(price)

    def window(self, day, code):
        if day not in self.snapshots:
            samples = []
            for k in self.inputs:
                if k.startswith("intraday-events/" + day + "/") and k.endswith(
                    "/report.json"
                ):
                    snap = self.file(k)["snapshot"]
                    samples.append(
                        (snap["captured_at"], {r["code"]: r for r in snap["raw_rows"]})
                    )
            self.snapshots[day] = sorted(samples, key=lambda x: x[0])
        (a, first), (b, last) = self.snapshots[day]
        x, y = first[code], last[code]
        check(a[11:16] == "09:32" and b[11:16] == "09:42", "成交时段")
        check(x["quote_date"] == y["quote_date"] == day, "行情日期")
        qty = d(y["volume"]) - d(x["volume"])
        amount = d(y["amount"]) - d(x["amount"])
        return amount / qty, qty, day + "T" + x["quote_time"], b


def verify_signals(run, origin, days):
    signals = run.rows("signals")
    by_id = {s["signal_id"]: s for s in signals}
    check(len(signals) == len(by_id), "信号唯一")
    labels = run.rows("labels")
    check(len(labels) == len(signals), "标签数")
    returns = {}
    example = None
    for r in labels:
        s = by_id[r["signal_id"]]
        price = origin.reference(s)
        i = days.index(s["day"])
        if i == len(days) - 1:
            check(r["t1"] is None, "右端未到期")
            continue
        _, f = origin.price(days[i], s["code"])
        close, g = origin.price(days[i + 1], s["code"])
        raw = close * g / f / price - 1
        check(r["t1"] is not None and abs(raw - d(r["t1"])) < d("1e-10"), "T+1")
        returns[s["signal_id"]] = raw
        if not example:
            example = {
                "code": s["code"],
                "day": s["day"],
                "next": days[i + 1],
                "cutoff_price": float(price),
                "next_close": float(close),
                "factor_ratio": float(g / f),
                "t1": float(raw),
            }
    check(len(labels) == len({r["signal_id"] for r in labels}), "标签身份唯一")
    p = run.json("config")["params"]
    check(
        p["cohort"] in {"pk", "ranked", "all"}
        and not p["include_partial"]
        and not p["index_ma"]
        and p["min_sector_pct"] is None
        and p["min_amount_yi"] is None,
        "仅核对完整原榜或全集，无市场过滤",
    )
    selected = set()
    buckets = defaultdict(list)
    for s in signals:
        if s["status"] != "complete" or (p["stages"] and s["stage"] not in p["stages"]):
            continue
        if p["cohort"] != "all" and (
            s["rank"] is None or (p["cohort"] == "pk" and s["rank"] > p["top_k"])
        ):
            continue
        key = s["signal_id"]
        selected.add(key)
        if key in returns:
            buckets[s["day"]].append(returns[key])
    target = run.json("study")["selected"]
    check(
        len(selected) == target["count"]
        and ("signal_ids" not in target or selected == set(target["signal_ids"])),
        "入选身份",
    )
    estimate = mean(mean(vs) for vs in buckets.values()) if buckets else None
    t = target["metrics"]["t1"]
    check(
        (estimate is None and t["mean"] is None)
        or (estimate is not None and abs(estimate - d(t["mean"])) < d("1e-10")),
        "日等权",
    )
    return {
        "signals": len(signals),
        "t1": len(returns),
        "selected": len(selected),
        "selected_t1": sum(map(len, buckets.values())),
        "selected_days": len(buckets),
        "selected_mean": float(estimate) if estimate is not None else None,
        "example_signal": example,
    }, selected


def verify_cash(run, origin, days, selected):
    conf = run.json("config")
    p = conf["params"]
    check(
        p["entry"] == "next-window" and not conf["actions"],
        "仅独立复核无权益事件的次日成交",
    )
    cash = initial = cents(d(p["initial_cash"]))
    nav = run.rows("equity")
    trades = run.rows("trades")
    orders = run.rows("orders")
    check([r["day"] for r in nav] == days, "估值日期连续")
    by_id = {r["order_id"]: r for r in orders if r["filled"]}
    check(
        len(by_id) == len(trades) == len({r["order_id"] for r in trades}),
        "订单回报数量",
    )
    check(
        all(r["day"] in days and r["signal_id"] in selected for r in trades),
        "成交身份和日期",
    )
    qtys = {}
    total = Decimal(0)
    peak = initial
    drawdown = Decimal(0)
    first = None
    for day, row in zip(days, nav, strict=True):
        for r in (t for t in trades if t["day"] == day):
            side, code, qty = r["side"], r["code"], r["qty"]
            order = by_id[r["order_id"]]
            check(
                order["filled"] == qty <= order["qty"]
                and order["code"] == code
                and order["side"] == side,
                "委托股数",
            )
            raw, vol, start, end = origin.window(day, code)
            check(
                datetime.fromisoformat(r["available_at"])
                <= datetime.fromisoformat(r["window_start"])
                and r["window_start"][:19] == start
                and r["at"] == end,
                "可用时间与行情",
            )
            check(
                qty <= vol * d(p["participation"]) and r["window_volume"] == vol,
                "参与率",
            )
            price, amount, commission, tax, transfer = match_price_and_cost(
                raw, qty, side, day, p
            )
            fee = commission + tax + transfer
            check(
                (price, amount, commission, tax, transfer, fee)
                == tuple(
                    d(r[k])
                    for k in (
                        "price",
                        "amount",
                        "commission",
                        "tax",
                        "transfer",
                        "cost",
                    )
                ),
                f"{day}/{code} 含费成交价",
            )
            total += fee
            if side == "buy":
                check(
                    code not in qtys and amount + fee <= d(order["budget"]), "买入预算"
                )
                cash -= amount + fee
                qtys[code] = (day, qty)
            else:
                when, shares = qtys[code]
                check(when < day and 0 < qty <= shares, "T+1 和可卖量")
                cash += amount - fee
                if shares == qty:
                    del qtys[code]
                else:
                    qtys[code] = (when, shares - qty)
            check(cash == d(r["cash_after"]) and cash >= 0, "逐笔余额")
            if not first:
                first = {
                    "day": day,
                    "code": code,
                    "qty": qty,
                    "raw_vwap": float(raw),
                    "price": float(price),
                    "fee": float(fee),
                    "amount": float(amount),
                    "cash": float(cash),
                }
        mv = sum(origin.price(day, c)[0] * n for c, (_, n) in qtys.items())
        closing = cash + mv
        peak = max(peak, closing)
        drawdown = min(drawdown, closing / peak - 1)
        check(
            (cash, mv, closing)
            == tuple(d(row[k]) for k in ("cash", "market_value", "nav")),
            day + " 现金、市值或权益",
        )
    m = run.json("metrics")
    check(m["trades"] == len(trades) > 0 and d(m["fees"]) == total, "成交与费用总计")
    check(
        d(m["final_equity"]) == closing
        and abs(d(m["total_return"]) - (closing / initial - 1)) < d("1e-10"),
        "区间收益",
    )
    check(abs(d(m["max_drawdown"]) - drawdown) < d("1e-10"), "最大回撤")
    return {
        "days": len(nav),
        "checked_trades": len(trades),
        "fees": float(total),
        "cash": float(cash),
        "market_value": float(mv),
        "final_equity": float(closing),
        "max_drawdown": float(drawdown),
        "example_trade": first,
    }


def verify(source, root, rid):
    with localcontext(Context(prec=40)):
        return _verify(source, root, rid)


def _verify(source, root, rid):
    run = load(root, rid)
    check(run.json("config")["strategies"] == ["board-break"], "本复算只支持断板原榜")
    origin = Original(source, run.json("inputs")["inputs"])
    days = run.json("data_coverage")["days"]
    findings, selected = verify_signals(run, origin, days)
    check(findings["t1"] > 0, "没有可独立验证的次日数据")
    if run.json("metrics")["kind"] == "portfolio":
        findings.update(verify_cash(run, origin, days, selected))
    return {"run_id": rid, "status": "verified", **findings}


def verify_prefix(root, left, right):
    """对照相同配置的两次独立运行，长区间只能新增决策和使未到期标签成熟。"""
    before, after = (load(root, rid) for rid in (left, right))
    a, b = before.json("config"), after.json("config")
    end = a.pop("end")
    check(end < b.pop("end") and a == b, "前后区间或参数")
    check(
        before.manifest["code"]["source_sha256"]
        == after.manifest["code"]["source_sha256"],
        "版本不一致",
    )
    days = before.json("data_coverage")["days"]
    check(
        days == [d0 for d0 in after.json("data_coverage")["days"] if d0 <= end],
        "交易日轴",
    )
    counts = {"end": end}
    for key in ("signals", "orders", "trades", "equity"):
        prior = before.rows(key)
        check(
            prior == [x for x in after.rows(key) if x["day"] <= end],
            key + " 被后续日期改变",
        )
        counts[key] = len(prior)
    check(counts["signals"] and counts["trades"], "缺可比信号或成交")
    labels = {r["signal_id"]: r for r in after.rows("labels")}
    mature = 0
    for row in before.rows("labels"):
        current = labels[row["signal_id"]]
        i = days.index(row["day"])
        for k, v in row.items():
            horizon = (
                5
                if k in ("mfe5", "mae5")
                else 1
                if k.startswith("next_")
                else int(k.split("_")[0][1:])
                if k.startswith("t")
                else 0
            )
            if i + horizon >= len(days):
                check(v is None, k + " 越界标签")
            else:
                check(v == current[k], k + " 已知标签改变")
                mature += int(k == "t1" and v is not None)
    return {**counts, "mature_t1": mature}


def _short_trade(origin, s, p, budget, buy, sell):
    """本期单日对账专用。仅限普通主板、无权益和可整笔退出，遇到其它条件停止。"""
    c = s["code"]
    check(
        c.startswith(("00", "60"))
        and s["day"] < buy < sell
        and s["available_at"][:10] == s["day"],
        "当日主板名单",
    )
    basis = origin.reference(s)
    raw, volume, _, _ = origin.window(buy, c)
    qty = 100 * int(min(budget / basis, volume * d(p["participation"])) // 100)
    while qty > 0:
        bp, amount, *fees = match_price_and_cost(raw, qty, "buy", buy, p)
        if amount + sum(fees) <= budget:
            break
        qty -= 100
    check(qty > 0, "单日复算要求每一笔可买")
    quote, volume, _, _ = origin.window(sell, c)
    check(qty <= volume * d(p["participation"]), "单日复算要求下日可卖清")
    sp, proceeds, *charges = match_price_and_cost(quote, qty, "sell", sell, p)
    cost = sum(fees) + sum(charges)
    slippage = cents((bp - raw) * qty) + cents((quote - sp) * qty)
    return {
        "code": c,
        "rank": s["rank"],
        "qty": qty,
        "buy": float(bp),
        "sell": float(sp),
        "fees": float(cost),
        "slippage": float(slippage),
        "net": float(proceeds - amount - cost),
    }


def verify_short_oos(source, root, rid):
    """只复算单窗固定仓位留出实验的末三日，含同榜基准。独立于训练和模拟器。"""
    run = load(root, rid)
    job = run.json("config")
    grid = run.json("optimization")
    check(
        len(grid["folds"]) == 1
        and job["strategies"] == ["board-break"]
        and not job["actions"],
        "仅限断板单窗无权益",
    )
    f = grid["folds"][0]
    i = f["selected"]
    chosen = f["chosen_oos"]
    check(
        i is not None
        and chosen == f["validation"][i]
        and chosen["eligible_return"] is not None
        and chosen["baseline"] is not None,
        "未同时取得本组和同榜留出结果",
    )
    p = {**job["params"], **grid["trials"][i]["params"]}
    check(
        p["stages"] == ["tail"]
        and p["cohort"] == "pk"
        and p["hold"] == 1
        and p["allocation"] == "fixed"
        and p["entry"] == "next-window"
        and not p["include_partial"]
        and not p["index_ma"]
        and p["min_sector_pct"] is None
        and p["min_amount_yi"] is None,
        "需要尾盘固定仓位与一日持有",
    )
    start, buy, sell = [
        x
        for x in run.json("data_coverage")["days"]
        if f["test_start"] <= x <= f["test_end"]
    ]
    group = sorted(
        [s for s in run.rows("signals") if s["day"] == start and s["stage"] == "tail"],
        key=lambda s: s["rank"],
    )
    check(
        group and all(s["status"] == "complete" and s["rank"] for s in group),
        "当日排名不完整",
    )
    origin = Original(source, run.json("inputs")["inputs"])
    with localcontext(Context(prec=40)):
        cash = cents(d(p["initial_cash"]))
        budget = cents(cash * d(p["weight"]))
        check(len(group) * budget <= cash * d(p["max_exposure"]), "固定资金有竞争")
        rows = [_short_trade(origin, s, p, budget, buy, sell) for s in group]
        picked = [r for r in rows if r["rank"] <= p["top_k"]]
        net = sum(d(r["net"]) for r in picked)
        base = sum(d(r["net"]) for r in rows)
        check(
            len(picked) == chosen["round_trips"] == chosen["selected"],
            "留出入选和平仓数",
        )
        check(
            all(
                sum(d(r[k]) for r in picked) == d(chosen[k])
                for k in ("fees", "slippage")
            ),
            "留出窗成本",
        )
        check(
            abs(net / cash - d(chosen["eligible_return"])) < d("1e-10")
            and abs(base / cash - d(chosen["baseline"])) < d("1e-10"),
            "留出和基准净收益",
        )
    return {
        "signal_day": start,
        "buy": buy,
        "sell": sell,
        "trial": i,
        "verified_round_trips": len(picked),
        "net": float(net),
        "baseline_net": float(base),
        "rows": rows,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--source-root", type=Path, default=Path(__file__).resolve().parents[2]
    )
    p.add_argument("--runs", required=True, nargs="+")
    args = p.parse_args()
    output = destination()
    print(
        json.dumps(
            [verify(args.source_root, output, i) for i in args.runs],
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
