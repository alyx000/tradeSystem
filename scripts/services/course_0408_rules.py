"""鞠磊 0408 (#1505)。按严格开放日升序传入日线，缺日占位 None。"""

import itertools
import math
from statistics import fmean

from utils.qfq import apply_qfq


class Gap(ValueError):
    """当前条件无法判定。"""


def _positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _window(bars, size):
    rows = bars[-size:]
    if len(rows) != size or any(not r or not _positive(r.get("vol")) for r in rows):
        raise Gap("缺连续行情或成交量")
    if not _positive(rows[0]["adj_factor"]) or any(
        r["adj_factor"] != rows[0]["adj_factor"] or abs(r["pre_close"] - prior["close"]) >= 0.005
        for prior, r in itertools.pairwise(rows)
    ):
        raise Gap("复权因子变化或参考昨收不连续")
    return rows


def _trend(bars):
    rows = bars[-20:]
    if len(rows) != 20 or not all(rows):
        return None
    adjusted = apply_qfq(rows, rows, keys=("close",))
    if not adjusted:
        return None
    short, mid, long = (fmean(r["close"] for r in adjusted[-k:]) for k in (5, 10, 20))
    if short > mid > long:
        return "多头"
    return "空头" if short < mid < long else "交错"


def _limit(row, key="up_limit"):
    price = row.get(key)
    if not _positive(price):
        raise Gap("缺当日涨跌停价或无价格限制")
    return price


def _volume(rows):
    vol = [r["vol"] for r in rows]
    five, thirteen = fmean(vol[-5:]), fmean(vol[-13:])
    if not (fmean(vol[-6:-1]) <= fmean(vol[:-1]) and five > thirteen and vol[-1] > five):
        return None
    return {
        "vma5": round(five, 3),
        "vma13": round(thirteen, 3),
        "ratio": round(vol[-1] / five, 4),
        "strong": vol[-1] >= 1.5 * five,
    }


def volume_cross(bars):
    hit = _volume(_window(bars, 14))
    return dict(hit, trend=_trend(bars)) if hit else None


def unconfirmed_cross(bars):
    """仅列示量能符合但因子或昨收连续性未通过的数量。"""
    rows = bars[-14:]
    return len(rows) == 14 and all(r and _positive(r["vol"]) for r in rows) and bool(_volume(rows))


def reexpand(bars):
    """三日固定观察窗。先金叉，次日缩量阴，第三天重新放量收阳。"""
    rows = _window(bars, 16)
    initial, pullback, now = rows[-3:]
    if not (
        pullback["close"] < pullback["open"]
        and pullback["vol"] < initial["vol"]
        and now["close"] > now["open"]
        and now["vol"] > pullback["vol"]
    ):
        return None
    if not _volume(rows[:-2]):
        return None
    higher = max(fmean(r["vol"] for r in rows[-n:]) for n in (5, 13))
    if now["vol"] <= higher:
        return None
    return {
        "start": initial["trade_date"],
        "trend": _trend(bars[:-2]),
        "ratio": round(now["vol"] / higher, 4),
    }


def weak_seed(bars):
    """两次连续收在涨停价只是一种可核验子集。假阴和无缺口是偏好。"""
    a, b, t = _window(bars, 3)
    if any(abs(_limit(r) - r["close"]) >= 0.005 for r in (a, b)):
        return None
    if not (
        _limit(t, "down_limit") + 0.005 < t["close"] < _limit(t) - 0.005
        and t["close"] < t["open"]
        and t["vol"] > b["vol"]
    ):
        return None
    false_yin = t["close"] > t["pre_close"]
    no_gap = t["low"] <= b["high"] and t["high"] >= b["low"]
    try:
        avg = fmean(r["vol"] for r in _window(bars, 6)[:-1])
    except Gap:
        avg = None
    return {
        "false_yin": false_yin,
        "no_gap": no_gap,
        "preferred": false_yin and no_gap,
        "one_word": b["high"] == b["low"],
        "ratio": round(t["vol"] / b["vol"], 4),
        "vs_five": round(t["vol"] / avg, 4) if avg else None,
    }


def string_yin(bars):
    """用整个连续阳线段，不固定截取末五根。没有明确起点时保留待查。"""
    today = _window(bars, 6)[-1]
    if today["close"] >= today["open"]:
        return None
    n = 0
    for bar in reversed(bars[:-1]):
        if not bar:
            raise Gap("串阳起点未核全")
        if bar["close"] <= bar["open"]:
            break
        n += 1
    else:
        raise Gap("串阳起点超出窗口")
    if n < 5:
        return None
    seq = _window(bars, n + 1)[:-1]
    if any(r["pct_chg"] > 7 or r["close"] >= _limit(r) - 0.005 for r in seq):
        return None
    peak = max(r["vol"] for r in seq)
    last = seq[-1]["vol"]
    return {
        "length": n,
        "start": seq[0]["trade_date"],
        "max_pct": max(r["pct_chg"] for r in seq),
        "over_last": today["vol"] > last,
        "over_max": today["vol"] > peak,
        "vs_last": round(today["vol"] / last, 4),
        "vs_max": round(today["vol"] / peak, 4),
        "trend": _trend(bars[:-1]),
    }


def breadth(members, top, limits, quotes, conflicts=frozenset()):
    """按题材单独计算。成交额日线单位为千元。"""
    if top is not None and len(top) != 30:
        raise Gap("成交额前30名不完整")
    up = sorted(members & limits)
    counts = {10: 0, 20: 0}
    capacity = []
    for code in up:
        r = quotes.get(code)
        if not r or abs(r["close"] - _limit(r)) >= 0.005:
            raise Gap("涨停名单与价格不符")
        width = (_limit(r) / r["pre_close"] - 1) * 100
        for board in counts:
            if abs(width - board) < 0.5:
                counts[board] += 1
        if r["amount"] > 2_000_000:
            capacity.append(code)
    count = len(top & members) if top is not None else None
    doubtful = sorted((members & conflicts) - limits)

    def threshold(n):
        if len(up) >= n:
            return True
        return None if len(up) + len(doubtful) >= n else False

    unknown = doubtful and not up
    return {
        "top_count": count,
        "concentrated": count >= 22 if count is not None else None,
        "limits": up,
        "uncertain": doubtful,
        "at_least_ten": threshold(10),
        "over_ten": threshold(11),
        "n10": None if unknown else counts[10],
        "n20": None if unknown else counts[20],
        "mixed": True if all(counts.values()) else None if doubtful else False,
        "capacity": capacity,
    }
