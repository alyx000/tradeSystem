"""0811 盘后全市场梯量、第一波固定样本与长均线跟踪。"""

import re
from collections import defaultdict
from datetime import date
from time import monotonic

from analyzers.theme_launch import rankings
from analyzers.tracked_theme_members import _stored
from services import course_0811_rules as rules
from services.board_break_intraday.data import limit_rows, number
from services.course_daily_history import history_rows, prices
from services.selection_risk import SelectionRisk
from utils.qfq import OHLC_PRICE_KEYS, apply_qfq

MIN_UNIVERSE = 4000


def universe(tp, day, *, archived_names=None):
    basic = tp.get_stock_universe_as_of(day, exact_day=True)
    risks = tp.get_stock_st(day)
    if (
        not basic.success
        or basic.source != "tushare:stock_basic:L+D+P:as_of"
        or not risks.success
        or risks.source != "tushare:stock_st"
        or not risks.data
    ):
        raise ValueError("上市身份或风险警示来源缺失")
    excluded = set()
    for r in risks.data:
        code = r["ts_code"]
        if (
            not code
            or code in excluded
            or r.get("code", code) != code
            or date.fromisoformat(r["trade_date"]).isoformat() != day
        ):
            raise ValueError("风险警示名单冲突")
        excluded.add(code)
    eligible, known = {}, set()
    for row in basic.data:
        code = row["ts_code"]
        if not re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", code) or code in known or row.get("code", code) != code:
            raise ValueError("股票身份缺失或重复")
        known.add(code)
        listed = date.fromisoformat(row["list_date"]).isoformat()
        # stock_basic 的名称可能已改名、戴帽或退市。历史资格仅采信当日风险名单和上市区间。
        name = (archived_names or {}).get(code) or row["name"].strip()
        if not name or listed > day:
            raise ValueError("股票名称或上市日非法")
        if (
            code in excluded
            or code.endswith(".BJ")
            or code.startswith(("200", "201", "900"))
            or (row.get("delist_date") and date.fromisoformat(row["delist_date"]).isoformat() <= day)
        ):
            continue
        eligible[code] = {"code": code, "name": name, "listed": listed}
    if len(eligible) < MIN_UNIVERSE:
        raise ValueError("沪深股票范围疑似截断")
    return eligible, known


def scan_ladders(days, stocks, daily):
    hits, unknown = [], defaultdict(list)
    for code, stock in stocks.items():
        rows = [daily[d].get(code) for d in days[-5:]]
        if not all(rows):
            unknown["缺连续五日行情或因子"].append(code)
            continue
        try:
            match = rules.ladder(rows)
        except ValueError:
            unknown["五日内复权因子变化"].append(code)
            continue
        if match:
            hits.append(dict(stock, close=rows[-1]["close"], **match))
    expected = len(stocks)
    evaluated = expected - sum(map(len, unknown.values()))
    return {
        "expected": expected,
        "evaluated": evaluated,
        "unknown": dict(unknown),
        "hits": hits,
        "status": "source_failed" if not evaluated else "partial" if unknown else "complete",
    }


def rank_group(members, eligible, today, base):
    """前五必须来自相同起终日，不能从残缺排名中确定前五。"""
    results, gaps = [], []
    for code in sorted(members):
        if code not in eligible:
            continue
        if code not in base or code not in today:
            gaps.append(code)
            continue
        pair = [base[code], today[code]]
        adj = apply_qfq(pair, pair, keys=("close",))
        if not adj:
            gaps.append(code)
            continue
        gain = (adj[1]["close"] / adj[0]["close"] - 1) * 100
        results.append(
            {
                "code": code,
                "name": members[code],
                "gain_pct": gain,
                "base_adjusted": adj[0]["close"],
                "close": adj[1]["close"],
            }
        )
    results.sort(key=lambda r: (-r["gain_pct"], r["code"]))
    return results[:5] if not gaps and len(results) >= 5 else [], gaps


def discover(raw, days, stocks, known, active, today, base):
    """只读当日盘后已核验分页的成分。活跃期内不重排既有前五名单。"""
    day = days[-1]
    hot = rankings(raw["limit_cpt_list"], day)
    limits = {r["code"] for r in limit_rows(raw, day)} & stocks.keys()
    eligible = {c for c, r in stocks.items() if r["listed"] <= days[-rules.MIN_LISTED]}
    new, evidence, gaps = [], [], []
    for board in hot:
        key = board["code"]
        snap, members = _stored(raw, key, day)
        if not members:
            gaps.append(board["name"] + "缺可核验的同日成分")
            continue
        hits = sorted(limits.intersection(members))
        info = dict(
            board,
            member_count=len(members),
            eligible_count=len(eligible.intersection(members)),
            captured=snap["fetched_at"],
            limits=hits,
            frozen=key in active,
        )
        evidence.append(info)
        if key in active:
            continue
        missing = sorted(set(members) - known)
        if missing:
            info["unknown"] = missing
            gaps.append(f"{board['name']} 缺身份 {len(missing)} 只")
            continue
        if len(hits) < rules.MIN_LIMITS:
            continue
        selected, gaps_in_rank = rank_group(members, eligible, today, base)
        if not selected:
            info["unknown"] = gaps_in_rank
            gaps.append(f"{board['name']} 区间涨幅缺 {len(gaps_in_rank)} 只或可排名不足五只，暂不定榜")
            continue
        new.append(
            {
                "code": key,
                "name": board["name"],
                "date": day,
                "start": days[-rules.RANK_DAYS - 1],
                "top": selected,
                "limit_count": len(hits),
            }
        )
    return new, evidence, gaps


def history(tp, code, days, today, *, snapshots=None, missing_dates=None):
    """只保留严格连续的尾段，行情、因子和收盘当日批量来源交叉核对。"""
    rows, supplemented = history_rows(tp, code, days, timeout=10, snapshots=snapshots)
    mapped, allowed = {}, set(days)
    for row in rows:
        d = date.fromisoformat(row["trade_date"]).isoformat()
        if row["ts_code"] != code or d not in allowed:
            raise ValueError("长窗身份或日期异常")
        b = dict(
            trade_date=d,
            **{k: number(row[k], positive=True) for k in (*OHLC_PRICE_KEYS, "adj_factor", "vol")},
        )
        if not b["low"] <= min(b["open"], b["close"]) <= max(b["open"], b["close"]) <= b["high"]:
            raise ValueError("长窗高低点矛盾")
        # 镜像可能重复同一条记录。只合并全部使用字段都完全相同的行。
        if mapped.setdefault(d, b) != b:
            raise ValueError("同日行情或复权因子冲突")
    tail = []
    for d in reversed(days):
        if d not in mapped:
            if missing_dates is not None:
                missing_dates[code] = d
            break
        tail.append(mapped[d])
    if not tail or any(abs(tail[0][k] - today[k]) > 1e-6 for k in (*OHLC_PRICE_KEYS, "adj_factor", "vol")):
        raise ValueError("长窗收盘与批量来源不一致")
    if supplemented:
        tail[0]["close_source"] = "tushare:daily+adj_factor"
    return tail[::-1]


def follow(tp, days, groups, today, gaps, *, snapshots=None):
    cache, waves, missing_dates = {}, [], {}
    end = monotonic() + 300
    for g in groups:
        for rank, stock in enumerate(g["top"], 1):
            code = stock["code"]
            record = {
                "code": code,
                "name": stock["name"],
                "theme": g["name"],
                "theme_code": g["code"],
                "frozen": g["date"],
                "rank": rank,
            }
            waves.append(record)
            if code in today:
                record["close"] = today[code]["close"]
            try:
                if code not in cache:
                    cache[code] = None
                    if code in today and monotonic() < end:
                        cache[code] = history(tp, code, days, today[code], snapshots=snapshots,
                                              missing_dates=missing_dates)
                    elif code not in today:
                        missing_dates[code] = days[-1]
                if not cache[code]:
                    raise ValueError("缺长窗")
                record["close_source"] = cache[code][-1].get("close_source", "tushare:stk_factor_pro")
                result = rules.wave(cache[code], days, g["date"])
                record.update(result)
                if result["missing_ma"] or result["vol_ratio"] is None or not result["peak_date"]:
                    gaps.append(f"{code} 长均线、量比或建档以来峰值窗口未核全")
            except Exception as exc:  # noqa: BLE001 - 单只股票失败保留固定席位。
                record["gap"] = type(exc).__name__
                gaps.append(f"{code} 身份、日线或长窗缺口（{record['gap']}）")
            if code in missing_dates:
                record["missing_date"] = missing_dates[code]
    return waves


def feedback(parent, today):
    """核对昨日形态今日的极值，不能用日线排序盘中事件。保留越线后下一日观察对象。"""
    observations, followups = [], []
    for hit in parent["ladder"]["hits"]:
        code = hit["code"]
        if code not in today:
            observations.append({"code": code, "name": hit["name"], "gap": "缺当日日线"})
            continue
        b = today[code]
        scale = b["pre_close"] / hit["close"]
        line, floor = hit["line"] * scale, hit["floor"] * scale
        crossed = b["high"] > line + 1e-8
        broken = b["low"] < floor - 1e-8
        status = {
            "code": code,
            "name": hit["name"],
            "crossed": crossed,
            "broken": broken,
            "closed_above": b["close"] > line + 1e-8,
            "gap_open": b["open"] > line + 1e-8,
            "third_yin": hit["yin"] == 2 and b["close"] < b["open"],
            "line": line,
            "floor": floor,
        }
        observations.append(status)
        if crossed and not (hit["broken"] or hit["already_crossed"] or broken or status["third_yin"]):
            followups.append(
                {
                    "code": code,
                    "name": hit["name"],
                    "close": b["close"],
                    "line": line,
                    "floor": floor,
                    "first_yin": hit["first_yin"],
                }
            )
    return observations, followups


def scan(tp, days, raw, active, parent, blocked):
    day, gaps = days[-1], []
    strength = raw.get("market_strength")
    names = {}
    if (
        isinstance(strength, dict)
        and strength.get("trade_date") == day
        and isinstance(strength.get("rows"), list)
    ):
        names = {
            r["code"]: r["name"].strip()
            for r in (strength.get("rows") or [])
            if isinstance(r, dict) and isinstance(r.get("code"), str) and isinstance(r.get("name"), str)
        }
    stocks, known = universe(tp, day, archived_names=names)
    daily = {}
    for d in [*days[-5:], days[-rules.RANK_DAYS - 1]]:
        try:
            daily[d] = prices(tp, d, stocks)
            if len(daily[d]) < len(stocks) * 0.98:
                gaps.append(d + " 行情及因子覆盖不足98%")
        except Exception as exc:  # noqa: BLE001 - 远端按日隔离，不保留失败原文。
            daily[d] = {}
            gaps.append(d + " 行情或复权因子缺失 " + type(exc).__name__)
    today = daily[day]
    risk = SelectionRisk(day, "2015")
    ladder = scan_ladders(days, stocks, daily)
    ladder["hits"] = [r for r in ladder["hits"] if not risk.excludes(r["code"], names.get(r["code"]))]
    if ladder["status"] != "complete":
        reasons = "、".join(f"{reason} {len(codes)} 只" for reason, codes in ladder["unknown"].items())
        gaps.append(f"梯量未计算 {ladder['expected'] - ladder['evaluated']} 只（{reasons}）")
    try:
        new, evidence, problems = discover(
            raw, days, stocks, known, set(active) | blocked, today, daily[days[-rules.RANK_DAYS - 1]]
        )
        gaps.extend(problems)
        discovery = "partial" if problems or blocked else "complete"
    except (KeyError, TypeError, ValueError, AttributeError):
        new, evidence, discovery = [], [], "source_failed"
        gaps.append("题材榜、成分或涨停来源待核，已冻结名单仍独立跟踪")
    groups = list(active.values()) + new
    # 保留原始前五席位与名次，仅过滤实际跟踪和信号。
    waves = [r for r in follow(tp, days, groups, today, gaps, snapshots=daily) if not risk.excludes(r["code"], names.get(r["code"]))]
    observed, followups = feedback(parent, today) if parent else ([], [])
    if not parent or parent["ladder"]["status"] == "source_failed":
        gaps.append("无严格上一开放日有效梯量名单，次日反馈未计算")
    elif any(r.get("gap") for r in observed) or parent["ladder"]["status"] == "partial":
        gaps.append("前日形态或本日反馈未核全")
    return {
        "selection_risk": risk.audit,
        "ladder": ladder,
        "seeds": new,
        "groups": groups,
        "discovery": discovery,
        "themes": evidence,
        "waves": waves,
        "feedback": observed,
        "followups": risk.keep(followups),
        "gaps": gaps,
        "expected": len(stocks),
        "evaluated": ladder["evaluated"],
        "coverage": {k: len(v) for k, v in daily.items()},
        "status": "source_failed"
        if not today or (not ladder["evaluated"] and not waves)
        else "partial"
        if gaps
        else "complete",
    }
