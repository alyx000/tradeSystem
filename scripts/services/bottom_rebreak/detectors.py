"""低位换手再突破检测器（纯函数）。

输入必须是按交易日升序、完整 OHLC 已前复权的日线。检测器只重建最近一条时序合法链：

相对低位且均线空头发散 → 放量上推并突破前平台 → 4～25 日缩量挖坑 →
均线收敛 → 一阳穿至少三线 → 1～3 日内收盘再突破且 MACD 零轴上转强。

这里只产生算术事实；形态名称和阶段属于 [判断]，由渲染层明确标注。
"""
from __future__ import annotations

import math
from collections import Counter

from services.bottom_rebreak import constants as C
from services.trend_leader.detectors import accel_threshold
from utils.pattern import macd_state


def _finite(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _ma(values: list[float], window: int, index: int) -> float | None:
    start = index - window + 1
    if start < 0:
        return None
    return _mean(values[start:index + 1])


def _ma_values(closes: list[float], windows: tuple[int, ...], index: int) -> dict[str, float] | None:
    values = {f"ma{window}": _ma(closes, window, index) for window in windows}
    return None if any(value is None for value in values.values()) else values  # type: ignore[return-value]


def _volume_ratio(bars: list[dict], index: int, lookback: int = 5) -> float | None:
    if index < lookback:
        return None
    current = _finite(bars[index].get("vol"))
    baseline = _mean([_finite(bar.get("vol")) or 0.0 for bar in bars[index - lookback:index]])
    if current is None or baseline is None or baseline <= 0:
        return None
    return current / baseline


def _validate(bars: list[dict], target_date: str) -> dict | None:
    if len(bars or []) < C.MIN_HISTORY_BARS:
        return {"reason": "insufficient_history", "bar_count": len(bars or [])}
    dates = [str(bar.get("trade_date") or "") for bar in bars]
    if len(set(dates)) != len(dates):
        return {"reason": "duplicate_bar", "bar_count": len(bars)}
    if dates != sorted(dates):
        return {"reason": "unordered_bar", "bar_count": len(bars)}
    if dates[-1] != target_date:
        return {"reason": "stale_last_bar", "last_trade_date": dates[-1], "target_date": target_date}

    for bar in bars:
        values = [_finite(bar.get(key)) for key in ("open", "high", "low", "close", "vol")]
        if any(value is None for value in values):
            return {"reason": "suspended_or_invalid", "bad_trade_date": bar.get("trade_date")}
        open_px, high, low, close, vol = values
        if vol <= 0 or high < max(open_px, close) or low > min(open_px, close) or low <= 0:
            return {"reason": "suspended_or_invalid", "bad_trade_date": bar.get("trade_date")}
    return None


def _setup_detail(bars: list[dict], setup_idx: int) -> tuple[dict | None, str, int]:
    closes = [_finite(bar.get("close")) for bar in bars]
    assert all(value is not None for value in closes)
    closes_f = [float(value) for value in closes]
    prior_idx = setup_idx - 1
    prior_mas = _ma_values(closes_f, C.CONVERGENCE_MA_WINDOWS, prior_idx)
    if prior_mas is None:
        return None, "insufficient_history", 1
    prior_close = closes_f[prior_idx]
    ma_spread = (max(prior_mas.values()) - min(prior_mas.values())) / prior_close
    if ma_spread > C.MA_SPREAD_MAX:
        return None, "ma_not_converged", 2

    ma20_now = prior_mas["ma20"]
    ma20_then = _ma(closes_f, 20, prior_idx - C.MA20_FLAT_LOOKBACK)
    if ma20_then is None:
        return None, "insufficient_history", 1
    ma20_change = abs(ma20_now / ma20_then - 1.0)
    if ma20_change > C.MA20_FLAT_MAX:
        return None, "ma20_not_flat", 3

    current = bars[setup_idx]
    open_px = float(current["open"])
    close = float(current["close"])
    if close <= open_px:
        return None, "setup_not_bullish", 4
    current_mas = _ma_values(closes_f, C.CONVERGENCE_MA_WINDOWS, setup_idx)
    assert current_mas is not None
    crossed = [name for name, ma in current_mas.items() if open_px <= ma < close]
    if len(crossed) < C.MIN_CROSSED_MAS:
        return None, "setup_crossed_mas_below_min", 5
    setup_volume_ratio = _volume_ratio(bars, setup_idx)
    if setup_volume_ratio is None or setup_volume_ratio < C.SETUP_VOLUME_RATIO_MIN:
        return None, "setup_volume_weak", 6

    setup_macd = macd_state(closes_f[:setup_idx + 1])
    previous_macd = macd_state(closes_f[:setup_idx])
    if setup_macd["state"] != "ok" or previous_macd["state"] != "ok":
        return None, "insufficient_history", 1
    if setup_macd["above_zero"] is not True:
        return None, "setup_macd_not_above_zero", 7
    if setup_macd["hist"] is None or previous_macd["hist"] is None or setup_macd["hist"] <= previous_macd["hist"]:
        return None, "setup_macd_not_improving", 8

    return {
        "setup_date": current.get("trade_date"),
        "setup_high": float(current["high"]),
        "prior_ma_values": prior_mas,
        "current_ma_values": current_mas,
        "ma_spread": ma_spread,
        "ma20_change": ma20_change,
        "crossed_mas": crossed,
        "crossed_ma_count": len(crossed),
        "setup_volume_ratio": setup_volume_ratio,
        "setup_macd": setup_macd,
    }, "matched", 9


def _find_chain(bars: list[dict], setup_idx: int) -> tuple[dict | None, str, int]:
    closes = [float(bar["close"]) for bar in bars]
    best_reason, best_depth = "chain_not_found", 0

    first_peak = setup_idx - C.PIT_MAX_BARS - 1
    last_peak = setup_idx - C.PIT_MIN_BARS - 1
    for peak_idx in range(last_peak, first_peak - 1, -1):
        if peak_idx <= C.POSITION_WINDOW:
            continue
        pit_bars = bars[peak_idx + 1:setup_idx]
        if len(pit_bars) < C.PIT_MIN_BARS:
            continue
        peak_high = float(bars[peak_idx]["high"])
        if any(float(bar["high"]) > peak_high for bar in pit_bars):
            continue

        bottom_start = peak_idx - C.PUSH_MAX_BARS
        bottom_end = peak_idx - C.PUSH_MIN_BARS
        if bottom_start < C.POSITION_WINDOW - 1 or bottom_end < bottom_start:
            continue
        bottom_idx = min(range(bottom_start, bottom_end + 1), key=lambda idx: float(bars[idx]["low"]))
        bottom_low = float(bars[bottom_idx]["low"])

        trailing = bars[bottom_idx - C.POSITION_WINDOW + 1:bottom_idx + 1]
        range_low = min(float(bar["low"]) for bar in trailing)
        range_high = max(float(bar["high"]) for bar in trailing)
        span = range_high - range_low
        low_position = (bottom_low - range_low) / span if span > 0 else 1.0
        high_drawdown = 1.0 - bottom_low / range_high if range_high > 0 else 0.0
        if low_position > C.LOW_POSITION_MAX or high_drawdown < C.DRAWDOWN_FROM_HIGH_MIN:
            if best_depth < 1:
                best_reason, best_depth = "not_relative_low", 1
            continue

        start_mas = _ma_values(closes, C.START_MA_WINDOWS, bottom_idx)
        if start_mas is None:
            continue
        pairs = list(zip(C.START_MA_WINDOWS, C.START_MA_WINDOWS[1:]))
        bearish_pairs = sum(start_mas[f"ma{short}"] < start_mas[f"ma{long}"] for short, long in pairs)
        start_spread = (max(start_mas.values()) - min(start_mas.values())) / closes[bottom_idx]
        if bearish_pairs < C.MIN_BEARISH_PAIRS or start_spread < C.START_MA_SPREAD_MIN:
            if best_depth < 2:
                best_reason, best_depth = "start_not_bearish_spread", 2
            continue

        push_bars = bars[bottom_idx + 1:peak_idx + 1]
        push_gain = peak_high / bottom_low - 1.0
        if push_gain < C.PUSH_GAIN_MIN:
            if best_depth < 3:
                best_reason, best_depth = "push_gain_weak", 3
            continue
        prior_vols = [float(bar["vol"]) for bar in bars[bottom_idx - C.PLATFORM_LOOKBACK_BARS:bottom_idx]]
        push_vols = [float(bar["vol"]) for bar in push_bars]
        prior_volume = _mean(prior_vols) or 0.0
        push_volume = _mean(push_vols) or 0.0
        push_volume_ratio = push_volume / prior_volume if prior_volume > 0 else 0.0
        if push_volume_ratio < C.PUSH_VOLUME_RATIO_MIN:
            if best_depth < 4:
                best_reason, best_depth = "push_volume_weak", 4
            continue
        platform_high = max(float(bar["high"]) for bar in bars[bottom_idx - C.PLATFORM_LOOKBACK_BARS:bottom_idx])
        if max(float(bar["close"]) for bar in push_bars) <= platform_high:
            if best_depth < 5:
                best_reason, best_depth = "platform_not_broken", 5
            continue

        pit_low = min(float(bar["low"]) for bar in pit_bars)
        if pit_low < bottom_low:
            if best_depth < 6:
                best_reason, best_depth = "pit_broke_bottom", 6
            continue
        pit_drawdown = 1.0 - pit_low / peak_high
        if pit_drawdown < C.PIT_DRAWDOWN_MIN:
            if best_depth < 7:
                best_reason, best_depth = "pit_too_shallow", 7
            continue
        retrace = (peak_high - pit_low) / (peak_high - bottom_low)
        if retrace > C.PIT_RETRACE_MAX:
            if best_depth < 8:
                best_reason, best_depth = "pit_retrace_too_deep", 8
            continue
        pit_volume = _mean([float(bar["vol"]) for bar in pit_bars]) or 0.0
        tail_volume = _mean([float(bar["vol"]) for bar in pit_bars[-5:]]) or 0.0
        pit_volume_ratio = pit_volume / push_volume if push_volume > 0 else math.inf
        tail_volume_ratio = tail_volume / push_volume if push_volume > 0 else math.inf
        if max(pit_volume_ratio, tail_volume_ratio) > C.PIT_VOLUME_RATIO_MAX:
            if best_depth < 9:
                best_reason, best_depth = "pit_volume_not_contracted", 9
            continue

        pit_high = max(float(bar["high"]) for bar in pit_bars)
        return {
            "bottom_date": bars[bottom_idx].get("trade_date"),
            "push_peak_date": bars[peak_idx].get("trade_date"),
            "pit_days": len(pit_bars),
            "low_position_250": low_position,
            "drawdown_from_250_high": high_drawdown,
            "bearish_ma_pairs": bearish_pairs,
            "start_ma_spread": start_spread,
            "push_gain": push_gain,
            "push_volume_ratio": push_volume_ratio,
            "platform_high": platform_high,
            "pit_drawdown": pit_drawdown,
            "pit_retrace": retrace,
            "pit_low": pit_low,
            "pit_volume_ratio": pit_volume_ratio,
            "pit_tail_volume_ratio": tail_volume_ratio,
            "pit_high": pit_high,
        }, "matched", 10

    return None, best_reason, best_depth


def _today_accelerated(bars: list[dict], code: str, is_st: bool | None) -> bool | None:
    threshold = accel_threshold(code, is_st)
    pct = _finite(bars[-1].get("pct_chg"))
    if threshold is None or pct is None:
        return None
    return pct >= threshold


def _confirmation_state(bars: list[dict], index: int, level: float) -> dict:
    closes = [float(bar["close"]) for bar in bars[:index + 1]]
    macd = macd_state(closes)
    volume_ratio = _volume_ratio(bars, index)
    price_up = index > 0 and float(bars[index]["close"]) > float(bars[index - 1]["close"])
    price_breakout = float(bars[index]["close"]) > level
    confirmed = bool(
        price_breakout
        and price_up
        and volume_ratio is not None
        and volume_ratio >= C.CONFIRM_VOLUME_RATIO_MIN
        and macd["zero_axis_bullish"] is True
    )
    return {
        "price_breakout": price_breakout,
        "price_up": price_up,
        "volume_ratio": volume_ratio,
        "macd": macd,
        "confirmed": confirmed,
    }


def detect(
    bars: list[dict],
    code: str,
    *,
    target_date: str,
    is_st: bool | None = None,
) -> tuple[bool, dict]:
    """检测目标日最近一条完整链；返回 `(是否值得展示, detail)`。"""
    invalid = _validate(bars, target_date)
    if invalid:
        return False, invalid

    latest_idx = len(bars) - 1
    first_setup = max(0, latest_idx - C.CONFIRM_MAX_BARS - 1)
    failures: Counter[str] = Counter()
    best_reason, best_depth = "setup_not_found", 0
    best_match: dict | None = None
    best_match_priority = -1
    expired_match: dict | None = None
    stage_priority = {"breakout_unconfirmed": 4, "touched": 3, "ready": 2, "waiting": 1}

    for setup_idx in range(latest_idx, first_setup - 1, -1):
        chain, chain_reason, chain_depth = _find_chain(bars, setup_idx)
        if chain is None:
            failures[chain_reason] += 1
            if chain_depth > best_depth:
                best_reason, best_depth = chain_reason, chain_depth
            continue
        setup, setup_reason, setup_depth = _setup_detail(bars, setup_idx)
        if setup is None:
            failures[setup_reason] += 1
            # setup 是链条更晚的门，深度整体后移，避免早期链条失败覆盖更接近完成的诊断。
            effective_depth = 10 + setup_depth
            if effective_depth > best_depth:
                best_reason, best_depth = setup_reason, effective_depth
            continue

        detail = {**chain, **setup, "bar_count": len(bars), "reason": "matched"}
        lag = latest_idx - setup_idx
        detail["days_since_setup"] = lag
        level = max(float(setup["setup_high"]), float(chain["pit_high"]))
        detail["breakout_level_basis"] = "max(setup_high,pit_high)"
        detail["accelerated_today"] = _today_accelerated(bars, code, is_st)

        if lag > 0 and any(
            float(bars[idx]["low"]) < float(chain["pit_low"])
            for idx in range(setup_idx + 1, latest_idx + 1)
        ):
            failures["post_setup_broke_pit"] += 1
            if best_depth < 20:
                best_reason, best_depth = "post_setup_broke_pit", 20
            continue

        if lag == 0:
            detail["stage"] = "ready"
            if stage_priority["ready"] > best_match_priority:
                best_match, best_match_priority = detail, stage_priority["ready"]
            continue

        window_indices = range(setup_idx + 1, min(latest_idx, setup_idx + C.CONFIRM_MAX_BARS) + 1)
        confirmation_states = {idx: _confirmation_state(bars, idx, level) for idx in window_indices}
        confirmed_idx = next((idx for idx in window_indices if confirmation_states[idx]["confirmed"]), None)
        if confirmed_idx is not None and confirmed_idx < latest_idx:
            detail.update(stage="already_confirmed", reason="already_confirmed",
                          confirm_date=bars[confirmed_idx].get("trade_date"))
            failures["already_confirmed"] += 1
            continue
        if confirmed_idx == latest_idx:
            current = confirmation_states[latest_idx]
            current_macd = current["macd"]
            detail["confirmation_macd"] = current_macd
            detail["confirm_date"] = bars[-1].get("trade_date")
            volume_ratio = current["volume_ratio"]
            detail["confirm_volume_ratio"] = volume_ratio
            detail["stage"] = "confirmed"
            detail["macd_golden_cross_near"] = bool(current_macd.get("golden_cross"))
            return True, detail

        current = confirmation_states.get(latest_idx)
        if current and current["price_breakout"]:
            detail["confirmation_macd"] = current["macd"]
            detail["confirm_date"] = bars[-1].get("trade_date")
            detail["confirm_volume_ratio"] = current["volume_ratio"]
            detail["stage"] = "breakout_unconfirmed"
            detail["reason"] = "breakout_without_volume_or_macd"
            if stage_priority["breakout_unconfirmed"] > best_match_priority:
                best_match, best_match_priority = detail, stage_priority["breakout_unconfirmed"]
            continue

        if lag <= C.CONFIRM_MAX_BARS:
            detail["stage"] = "touched" if float(bars[-1]["high"]) > level else "waiting"
            priority = stage_priority[detail["stage"]]
            if priority > best_match_priority:
                best_match, best_match_priority = detail, priority
            continue

        detail.update(stage="expired", reason="confirmation_expired")
        expired_match = expired_match or detail

    if best_match is not None:
        return True, best_match
    if expired_match is not None:
        return False, expired_match
    return False, {"reason": best_reason, "failures": dict(failures), "bar_count": len(bars)}
