"""低位换手再突破检测器：状态链与失败边界。"""
from __future__ import annotations

import datetime

from services.bottom_rebreak import detectors


def _bar(date: str, close: float, *, open_: float | None = None,
         high: float | None = None, low: float | None = None,
         vol: float = 1000.0, amount: float = 5.0e5) -> dict:
    open_px = close * 0.997 if open_ is None else open_
    high_px = max(open_px, close) * 1.005 if high is None else high
    low_px = min(open_px, close) * 0.995 if low is None else low
    return {
        "trade_date": date,
        "open": open_px,
        "high": high_px,
        "low": low_px,
        "close": close,
        "vol": vol,
        "amount": amount,
        "pct_chg": 0.0,
    }


def _sequence(*, breakout: bool = True) -> list[dict]:
    """空头下行 → 放量脱底 → 25 日缩量坑 → 一阳穿线 → 再突破。"""
    start = datetime.date(2025, 11, 16)
    closes: list[tuple[float, float]] = []

    # 260 根缓慢下行，末端形成完整 250 日区间相对低点与空头均线。
    for i in range(260):
        closes.append((100.0 - 40.0 * i / 259, 1000.0))

    # 15 根放量上推，收盘突破低点前平台。
    for i in range(15):
        closes.append((61.2 + (78.0 - 61.2) * i / 14, 2600.0))

    # 25 根缩量挖坑，先回撤后在 69.5 附近收敛均线。
    pit = [74.0, 71.0, 68.2] + [69.5] * 22
    closes.extend((px, 650.0) for px in pit)

    bars = [_bar((start + datetime.timedelta(days=i)).isoformat(), px, vol=vol)
            for i, (px, vol) in enumerate(closes)]

    # 锁定关键高低点，避免默认影线让边界随浮点漂移。
    bars[259].update(open=60.3, high=60.6, low=59.5, close=60.0)
    bars[274].update(open=76.8, high=78.5, low=76.5, close=78.0)
    for i in range(275, 300):
        bars[i]["low"] = max(67.5, min(bars[i]["open"], bars[i]["close"]) * 0.995)

    t0_date = (start + datetime.timedelta(days=len(bars))).isoformat()
    bars.append(_bar(t0_date, 71.2, open_=68.8, high=71.6, low=68.5,
                     vol=1800.0, amount=1.6e7))
    if breakout:
        t1_date = (start + datetime.timedelta(days=len(bars))).isoformat()
        bars.append(_bar(t1_date, 83.5, open_=72.0, high=84.0, low=71.8,
                         vol=3500.0, amount=8.0e7))
        bars[-1]["pct_chg"] = 17.28
    return bars


def test_ready_after_bullish_candle_crosses_converged_mas():
    bars = _sequence(breakout=False)
    matched, detail = detectors.detect(bars, "301047", target_date=bars[-1]["trade_date"])

    assert matched is True
    assert detail["stage"] == "ready"
    assert detail["crossed_ma_count"] >= 3
    assert detail["pit_volume_ratio"] <= 0.75
    assert detail["setup_macd"]["above_zero"] is True


def test_next_day_close_breakout_and_zero_axis_macd_confirms():
    bars = _sequence()
    matched, detail = detectors.detect(bars, "301047", target_date=bars[-1]["trade_date"])

    assert matched is True
    assert detail["stage"] == "confirmed"
    assert detail["days_since_setup"] == 1
    assert detail["confirmation_macd"]["zero_axis_bullish"] is True
    assert detail["accelerated_today"] is True  # 加速日保留，只做展示标签


def test_weak_price_breakout_does_not_block_next_day_full_confirmation():
    bars = _sequence(breakout=False)
    first_day = datetime.date.fromisoformat(bars[-1]["trade_date"]) + datetime.timedelta(days=1)
    bars.append(_bar(first_day.isoformat(), 82.0, open_=72.0, high=82.5, low=71.8, vol=400.0))
    second_day = first_day + datetime.timedelta(days=1)
    bars.append(_bar(second_day.isoformat(), 84.0, open_=82.2, high=84.5, low=82.0, vol=4000.0))

    matched, detail = detectors.detect(bars, "301047", target_date=bars[-1]["trade_date"])

    assert matched is True
    assert detail["stage"] == "confirmed"
    assert detail["confirm_date"] == second_day.isoformat()
    assert detail["confirm_volume_ratio"] >= 1.2


def test_intraday_touch_without_close_breakout_is_not_confirmed():
    bars = _sequence()
    level = bars[-2]["high"]
    bars[-1].update(open=70.8, high=level + 1.0, close=level, low=70.5, vol=2200.0)
    matched, detail = detectors.detect(bars, "301047", target_date=bars[-1]["trade_date"])

    assert matched is True
    assert detail["stage"] == "touched"


def test_fourth_day_without_confirmation_is_expired():
    bars = _sequence(breakout=False)
    for i in range(4):
        day = datetime.date.fromisoformat(bars[-1]["trade_date"]) + datetime.timedelta(days=1)
        bars.append(_bar(day.isoformat(), 70.0 + i * 0.1, open_=69.8,
                         high=71.0, low=69.5, vol=700.0))
    matched, detail = detectors.detect(bars, "301047", target_date=bars[-1]["trade_date"])

    assert matched is False
    assert detail["stage"] == "expired"
    assert detail["reason"] == "confirmation_expired"


def test_breaking_pit_floor_after_setup_invalidates_waiting_state():
    bars = _sequence(breakout=False)
    day = datetime.date.fromisoformat(bars[-1]["trade_date"]) + datetime.timedelta(days=1)
    bars.append(_bar(day.isoformat(), 68.0, open_=69.5, high=70.0, low=60.0, vol=900.0))

    matched, detail = detectors.detect(bars, "301047", target_date=bars[-1]["trade_date"])

    assert matched is False
    assert detail["reason"] == "post_setup_broke_pit"


def test_volume_without_price_escape_is_rejected_separately():
    bars = _sequence(breakout=False)
    for bar in bars[260:300]:
        bar["close"] = min(bar["close"], 61.0)
        bar["open"] = min(bar["open"], 60.8)
        bar["high"] = max(bar["open"], bar["close"]) * 1.002
        bar["low"] = min(bar["open"], bar["close"]) * 0.998
    matched, detail = detectors.detect(bars, "301047", target_date=bars[-1]["trade_date"])

    assert matched is False
    assert detail["reason"] in {"push_gain_weak", "platform_not_broken"}


def test_pit_without_volume_contraction_is_rejected_separately():
    bars = _sequence(breakout=False)
    for bar in bars[275:300]:
        bar["vol"] = 2400.0
    bars[-1]["vol"] = 3600.0
    matched, detail = detectors.detect(bars, "301047", target_date=bars[-1]["trade_date"])

    assert matched is False
    assert detail["reason"] == "pit_volume_not_contracted"


def test_stale_duplicate_and_zero_volume_are_not_silent_empty_results():
    bars = _sequence(breakout=False)
    matched, stale = detectors.detect(bars, "301047", target_date="2099-01-01")
    assert matched is False and stale["reason"] == "stale_last_bar"

    duplicate = bars + [dict(bars[-1])]
    matched, dup = detectors.detect(duplicate, "301047", target_date=duplicate[-1]["trade_date"])
    assert matched is False and dup["reason"] == "duplicate_bar"

    bars[-1]["vol"] = 0.0
    matched, suspended = detectors.detect(bars, "301047", target_date=bars[-1]["trade_date"])
    assert matched is False and suspended["reason"] == "suspended_or_invalid"
