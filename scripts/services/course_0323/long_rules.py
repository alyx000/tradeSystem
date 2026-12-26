"""0323 第 2、3、10、12 集。形态、量能和财务条件分列，不推断行业地位或超预期。"""

import math
from statistics import fmean

from services.monthly_pattern.indicator_watch import macd_state_series
from services.monthly_pattern.service import (
    _minimum_annual_period,
    _minimum_financial_period,
)

MONTHS = 48
POSITION_MONTHS = 36
LOW_PCT = 25
STABLE_PP = 5
QUARTERS = ("03-31", "06-30", "09-30", "12-31")


def finite(x, *, positive=False):
    if type(x) not in (int, float) or not math.isfinite(x) or positive and x <= 0:
        raise ValueError("字段不是有效数值")
    return float(x)


def dead_before_gold(states):
    """只承认刚发生的金叉。最近一次下穿要有已预热的前值，期间不能跌回零轴。"""
    if len(states) < 3 or not states[-1]["golden_cross"] or not states[-1]["above_zero"]:
        return None
    for i in range(len(states) - 2, 0, -1):
        now, prev = states[i], states[i - 1]
        if not (now["ready"] and now["above_zero"] and prev["ready"] and prev["above_zero"]):
            break
        if now["dif"] > now["dea"]:
            break
        if now["dif"] < now["dea"] and prev["dif"] >= prev["dea"]:
            return now["date"]
    return None


def _prices(bars, factor):
    anchor = finite(factor, positive=True)
    return [finite(x["close"], positive=True) * finite(x["factor"], positive=True) / anchor for x in bars]


def monthly(bars):
    if len(bars) != MONTHS:
        raise ValueError("月线不足")
    prices = _prices(bars, bars[-1]["factor"])
    volume = [finite(b["volume"], positive=True) for b in bars[-13:]]
    states = macd_state_series(prices, dates=[b["date"] for b in bars])
    m = states[-1]
    dead = dead_before_gold(states)
    ma5, ma10, ma20 = (fmean(prices[-n:]) for n in (5, 10, 20))
    v5, v13 = fmean(volume[-5:]), fmean(volume)
    aligned = ma5 > ma10 > ma20
    return {
        "date": bars[-1]["date"],
        "close": prices[-1],
        "ma5": ma5,
        "ma10": ma10,
        "ma20": ma20,
        "aligned": aligned,
        "dif": m["dif"],
        "dea": m["dea"],
        "above_zero": m["above_zero"],
        "golden_cross": m["golden_cross"],
        "dead": dead,
        "volume": volume[-1],
        "volume5": v5,
        "volume13": v13,
        "expanded": volume[-1] > max(v5, v13),
        "hit": aligned and dead is not None,
    }


def position(bars, close, factor):
    """只用已完成月收盘，按当日因子统一口径。突破历史区间时保留原始百分位。"""
    if len(bars) < POSITION_MONTHS:
        raise ValueError("区间月线不足")
    prices = _prices(bars[-POSITION_MONTHS:], factor)
    lo, hi = min(prices), max(prices)
    if not hi > lo:
        raise ValueError("月收盘区间无宽度")
    pct = 100 * (finite(close, positive=True) - lo) / (hi - lo)
    return {"close": close, "high": hi, "low": lo, "pct": pct}


def offset(period, quarters):
    year, index = divmod(int(period[:4]) * 4 + QUARTERS.index(period[5:]) + quarters, 4)
    return f"{year:04d}-{QUARTERS[index]}"


def periods(day):
    """报告期只取当天以前的标准季末。披露季内允许不同个股的最新可见报告期不同。"""
    y = int(day[:4])
    return sorted(
        (f"{i}-{q}" for i in range(y - 4, y + 1) for q in QUARTERS if f"{i}-{q}" < day), reverse=True
    )


def refresh_periods(day):
    return [p for p in periods(day) if p >= _minimum_financial_period(day)]


def single(facts, period):
    def cum(p):
        return finite(facts.get(p, {}).get("profit"))

    return cum(period) if period.endswith("-03-31") else cum(period) - cum(offset(period, -1))


def earnings(facts, day):
    available = [p for p in periods(day) if p in facts]
    years = [p for p in available if p.endswith("-12-31")][:3][::-1]
    if not available or available[0] < _minimum_financial_period(day):
        raise ValueError("当期季报待核")
    if len(years) != 3 or years[-1] < _minimum_annual_period(day) or years[0] != offset(years[-1], -8):
        raise ValueError("连续三年年报待核")
    margins = [finite(facts[p].get("margin")) for p in years]
    spread = max(margins) - min(margins)
    period = available[0]
    points = [offset(period, n) for n in (0, -1, -4, -5)]
    current, previous, prior, old = (single(facts, p) for p in points)
    used = sorted(set(years + points + [offset(p, -1) for p in points if not p.endswith("-03-31")]))
    turn = None
    if current > 0 and current > prior:
        if prior <= 0:
            turn = "同比扭亏" if prior < 0 else "由零转正"
        elif previous <= old:
            turn = "同比转增"
    return {
        "period": period,
        "years": years,
        "margins": margins,
        "spread_pp": spread,
        "stable": spread <= STABLE_PP,
        "profit": current,
        "prior_year": prior,
        "previous": previous,
        "previous_year": old,
        "sequential_change": current - previous,
        "yoy_change": current - prior,
        "yoy_pct": 100 * (current / prior - 1) if prior > 0 else None,
        "turn": turn,
        "used": used,
    }


def low_hit(result, position_pct):
    return bool(result["stable"] and result["turn"] and finite(position_pct) <= LOW_PCT)
