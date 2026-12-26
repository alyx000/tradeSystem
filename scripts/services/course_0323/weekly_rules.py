"""0323 第八、九集的周线试算。周中和周末都使用本周开始前已知的两道压力位。"""

import math
from collections import defaultdict
from statistics import median

from services.monthly_pattern.indicator_watch import (
    aggregate_weekly_bars_as_of,
    macd_state_series,
)

LENGTH = 52
NEAR = 8
BAND = 0.03
LABELS = {
    "double": "首次双突破",
    "repeat": "此前已过远端",
    "no_platform": "过双线，远端触点不足",
    "lost": "越双线后回落",
    "near": "仅过近端",
    "far": "仅过远端",
    "below": "未过两线",
}


def _above(a, b):
    return a > b and not math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-10)


def _volume(weeks, field):
    seq = [b[field] for b in weeks]
    short, long = (math.fsum(seq[-n:]) / n for n in (5, 13))
    old_short, old_long = (math.fsum(seq[-n - 1 : -1]) / n for n in (5, 13))
    last_cross = None
    active = False
    for i in range(13, len(seq) + 1):
        bullish = _above(math.fsum(seq[i - 5 : i]) / 5, math.fsum(seq[i - 13 : i]) / 13)
        if i > 13 and bullish and not active:
            last_cross = weeks[i - 1]["trade_date"]
        active = bullish
    return {
        "ma5": short,
        "ma13": long,
        "prev_ma5": old_short,
        "prev_ma13": old_long,
        "short_above": active,
        "last_cross": last_cross,
        "cross": _above(short, long) and not _above(old_short, old_long),
        "above": _above(seq[-1], max(short, long)),
        "total": seq[-1],
    }


def _drawdown(rows):
    # 只用峰值之后的最低价，日内高低点先后未知。
    peak = rows[0]["high"]
    worst = 0.0
    for row in rows[1:]:
        worst = max(worst, 1 - row["low"] / peak)
        peak = max(peak, row["high"])
    return 100 * worst


def _touches(far, high):
    # 相邻多周在同一带内，只取该段最高的一周。中间至少离带一周才重新计数。
    touches = []
    active = False
    for bar in far:
        if _above(high * (1 - BAND), bar["high"]):
            active = False
        else:
            if not active:
                touches.append(bar)
            elif bar["high"] > touches[-1]["high"]:
                touches[-1] = bar
            active = True
    return [{"date": b["trade_date"], "high": b["high"]} for b in touches]


def signal(rows):
    """入参为按严格开放日对齐、向观察日复权的日线。量、额保留原值。"""
    dates = [row["trade_date"] for row in rows]
    if not dates or dates != sorted(set(dates)):
        raise ValueError("日线应严格升序且唯一")
    weeks = aggregate_weekly_bars_as_of(rows, dates[-1])
    if len(weeks) != LENGTH:
        raise ValueError("需完整覆盖 52 个交易周")
    i = 0
    for bar in weeks:
        n = bar["trading_days"]
        bar["amount"] = math.fsum(x["amount"] for x in rows[i : i + n])
        i += n
    far, near, now = weeks[: -(NEAR + 1)], weeks[-(NEAR + 1) : -1], weeks[-1]
    recent = [x for x in rows if far[-1]["trade_date"] < x["trade_date"] <= near[-1]["trade_date"]]
    this = rows[-now["trading_days"] :]
    far_high = max(x["high"] for x in far)
    near_high = max(x["high"] for x in near)
    limit = max(far_high, near_high)
    touches = _touches(far, far_high)
    platform = len(touches) >= 2
    old_break = next((b["trade_date"] for b in near if _above(b["close"], far_high)), None)
    # 周线标签为该周最后开放日。原始高点日期另从相应日线取回，同价取最近一次。
    older = rows[: len(rows) - len(recent) - len(this)]
    peak = next((b for b in this if _above(b["high"], limit)), None)
    first_high = peak["trade_date"] if peak else None
    first_close = next((b["trade_date"] for b in this if _above(b["close"], limit)), None)
    near_ok, far_ok = _above(now["close"], near_high), _above(now["close"], far_high)
    if near_ok and far_ok:
        status = "no_platform" if not platform else "repeat" if old_break else "double"
    elif first_high:
        status = "lost"
    else:
        status = "near" if near_ok else "far" if far_ok else "below"
    macd = macd_state_series([b["close"] for b in weeks])[-1]
    return {
        "status": status,
        "close": now["close"],
        "near_high": near_high,
        "far_high": far_high,
        "near_day": max((b["high"], b["trade_date"]) for b in recent)[1],
        "far_day": max((b["high"], b["trade_date"]) for b in older)[1],
        "first_over_near": next((b["trade_date"] for b in this if _above(b["close"], near_high)), None),
        "first_over_far": next((b["trade_date"] for b in this if _above(b["close"], far_high)), None),
        "passed_near": near_ok,
        "passed_far": far_ok,
        "passed_both": near_ok and far_ok,
        "gap_pct": 100 * (now["close"] / limit - 1),
        "drawdown_pct": _drawdown(recent),
        "touches": touches,
        "platform": platform,
        "spread_pct": 100 * (1 - min(t["high"] for t in touches) / far_high) if platform else None,
        "prior_far_close": old_break,
        "first_high": first_high,
        "first_high_close": peak["close"] if peak else None,
        "first_high_price": peak["high"] if peak else None,
        "first_close": first_close,
        "volume": _volume(weeks, "volume"),
        "amount": _volume(weeks, "amount"),
        "macd": macd,
        "weeks": weeks,
    }


def compare(stocks):
    """只比较该日榜内、同一申万二级、能完整核对的股票。同日站上并列。"""
    groups = defaultdict(list)
    for row in stocks:
        row["peer"] = None
        if row["industry"] != "未分类":
            groups[row["industry"]].append(row)
    for members in groups.values():
        scored = [s for s in members if s["signal"]]
        if len(scored) < 2:
            continue
        drops = [s["signal"]["drawdown_pct"] for s in scored]
        dates = [s["signal"]["first_close"] for s in scored if s["signal"]["status"] == "double"]
        for s in scored:
            x = s["signal"]
            d = x["first_close"] if x["status"] == "double" else None
            s["peer"] = {
                "listed": len(members),
                "size": len(scored),
                "median_pct": median(drops),
                "drawdown_rank": 1 + sum(_above(x["drawdown_pct"], v) for v in drops),
                "order": 1 + sum(t < d for t in dates) if d else None,
                "tied": dates.count(d) if d else None,
                "double_count": len(dates),
            }
