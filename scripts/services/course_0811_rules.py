"""鞠磊 0811，笔记 #1503。纯计算，观察条件与交易决策分开。"""

from statistics import mean

from utils.qfq import OHLC_PRICE_KEYS, apply_qfq

MA_WINDOWS = (144, 233)
NEAR_DAYS = 10
NEAR_PCT = 3
DEEP_PCT = 5
VOLUME_MULTIPLE = 1.5
RANK_DAYS = 20
MIN_LISTED = 120
MIN_LIMITS = 10
TRACK_DAYS = 120
HISTORY = max(MA_WINDOWS) + NEAR_DAYS + 1


def ladder(rows):
    """输入严格连续、按日期升序的五根日线。以最后三根梯量阳线识别更长序列。"""
    if len(rows) != 5 or len({r["adj_factor"] for r in rows}) != 1:
        raise ValueError("量价窗口不完整或跨复权因子变动")
    for yin in (1, 2):
        up, down = rows[-yin - 3 : -yin], rows[-yin:]
        if not all(r["close"] > r["open"] for r in up):
            continue
        if not all(r["close"] < r["open"] for r in down):
            continue
        centers = [round((r["open"] + r["close"]) / 2, 6) for r in up]
        if not centers[0] < centers[1] < centers[2] or not up[0]["vol"] < up[1]["vol"] < up[2]["vol"]:
            continue
        if down[0]["vol"] >= up[-1]["vol"] or (yin == 2 and down[1]["vol"] >= down[0]["vol"]):
            continue
        floor, line = up[-1]["low"], down[0]["open"]
        return {
            "yin": yin,
            "line": line,
            "floor": floor,
            "first_yin": down[0]["trade_date"],
            "broken": any(b["low"] < floor for b in down),
            "already_crossed": yin == 2 and down[1]["high"] > line,
            "centers": centers,
            "bars": up + down,
        }
    return None


def _touches(bars, start, end):
    """只认建档后回踩。每根都用当时可知的均线，连续三日收下方或深破则取消该线。"""
    near, missing = [], []
    start = max(start, end - NEAR_DAYS)
    for w in MA_WINDOWS:
        if start < w - 1:
            missing.append(w)
            continue
        touch = invalid = False
        below = 0
        for i in range(start, end):
            ma = mean(r["close"] for r in bars[i - w + 1 : i + 1])
            below = below + 1 if bars[i]["close"] < ma else 0
            if bars[i]["close"] < ma * (1 - DEEP_PCT / 100) or below > 2:
                invalid = True
            if bars[i]["low"] <= ma * (1 + NEAR_PCT / 100) and bars[i]["high"] >= ma * (1 - NEAR_PCT / 100):
                touch = True
        if touch and not invalid:
            near.append(w)
    return near, missing


def wave(rows, days, frozen):
    """以截至当日的连续尾段计算。缺口不能向前凑根，也不能把前一波的回踩沿用到新名单。"""
    if len(rows) < 6 or [r["trade_date"] for r in rows] != days[-len(rows) :]:
        raise ValueError("长窗日期缺失或错位")
    bars = apply_qfq(rows, rows, keys=OHLC_PRICE_KEYS)
    if not bars:
        raise ValueError("复权因子异常")
    start = next((i for i, b in enumerate(bars) if b["trade_date"] > frozen), len(bars))
    near, missing = _touches(bars, start, len(bars) - 1)
    watch, next_missing = _touches(bars, start, len(bars))
    close, prev = bars[-1]["close"], bars[-2]["close"]
    ma5 = mean(b["close"] for b in bars[-5:])
    prior = mean(b["close"] for b in bars[-6:-1])
    reclaim = prev <= prior and close > ma5
    vol = [b["vol"] for b in rows[-6:]]
    ratio = vol[-1] / mean(vol[:-1]) if len({b["adj_factor"] for b in rows[-6:]}) == 1 else None
    volume_base = mean(vol[1:]) if len({b["adj_factor"] for b in rows[-5:]}) == 1 else None
    # 连续尾段必须覆盖建档日，否则局部高点不能当作建档以来的最高价。
    since = [b for b in bars if b["trade_date"] >= frozen]
    peak = (
        max(since, key=lambda r: (r["high"], r["trade_date"]))
        if since and since[0]["trade_date"] == frozen
        else None
    )
    distances = {
        str(w): round((close / mean(b["close"] for b in bars[-w:]) - 1) * 100, 2)
        for w in MA_WINDOWS
        if len(bars) >= w
    }
    return {
        "close": close,
        "ma5": ma5,
        "prev_ma5": prior,
        "reclaim": reclaim,
        "distance_pct": distances,
        "peak_date": peak["trade_date"] if peak else None,
        "days_since_peak": len(bars) - 1 - bars.index(peak) if peak else None,
        "drawdown_pct": round((close / peak["high"] - 1) * 100, 2) if peak else None,
        "near": near,
        "missing_ma": sorted(set(missing + next_missing)),
        "vol_ratio": ratio,
        "restart": None
        if ratio is None or (not near and missing)
        else bool(near and reclaim and ratio >= VOLUME_MULTIPLE),
        "watch_ma": watch if close <= ma5 else [],
        "next_line": mean(b["close"] for b in bars[-4:]),
        "next_mean_vol": volume_base,
    }


def intraday(bars, opening, scale, setup, *, followup=False):
    """完整分钟数据找第一次越线、破位和量价梯度，价格取当日未复权坐标。"""
    line, floor = setup["line"] * scale, setup["floor"] * scale
    gap_open = opening > line + 1e-8
    breakout = "09:30" if gap_open else None
    breach = "09:30" if opening < floor - 1e-8 else None
    last, attack, reverse = opening, None, None
    rising, falling, red, green = [], [], [], []
    for b in bars:
        stamp = b["time"][11:16]
        if stamp == "13:01":
            rising.clear()
            falling.clear()
        if b["vol"] == b["amount"] == 0:
            rising.clear()
            falling.clear()
            continue
        if b["vol"] <= 0 or b["amount"] <= 0:
            raise ValueError("无成交分钟，不能确认量价")
        if not breakout and b["high"] > line + 1e-8:
            breakout = stamp
        if not breach and b["low"] < floor - 1e-8:
            breach = stamp
        if b["close"] > last:
            red.append(b["vol"])
            rising.append(b["vol"])
            falling.clear()
        elif b["close"] < last:
            green.append(b["vol"])
            falling.append(b["vol"])
            rising.clear()
        else:
            rising.clear()
            falling.clear()
        if (
            not attack
            and breakout
            and len(rising) >= 3
            and rising[-3] < rising[-2] < rising[-1]
            and b["close"] > line + 1e-8
        ):
            attack = stamp
        if (
            (followup or breakout)
            and not reverse
            and len(falling) >= 3
            and falling[-3] < falling[-2] < falling[-1]
        ):
            reverse = stamp
        last = b["close"]
    order = None
    if breakout and breach:
        order = (
            "同分钟先后待核"
            if breach == breakout
            else "先破位后越线"
            if breach < breakout
            else "先越线后破位"
        )
    return {
        "line": line,
        "floor": floor,
        "breakout": breakout,
        "breach": breach,
        "order": order,
        "gap_open": gap_open,
        "attack": attack,
        "reverse": reverse,
        "above": last > line + 1e-8,
        "red_minutes": len(red),
        "green_minutes": len(green),
        "red_mean": mean(red) if red else None,
        "green_mean": mean(green) if green else None,
    }
