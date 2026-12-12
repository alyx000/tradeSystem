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
from backtest.reports.archive import OUTPUT, load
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


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--source-root", type=Path, default=Path(__file__).resolve().parents[2]
    )
    p.add_argument("--runs", required=True, nargs="+")
    args = p.parse_args()
    print(
        json.dumps(
            [verify(args.source_root, OUTPUT, i) for i in args.runs],
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
