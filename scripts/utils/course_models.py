"""鞠磊 2025-05-06 线下课程第一期（模式一 MACD+CYQ 涨停 / 模式二 20cm 高振幅尾盘）纯函数指标引擎。

出处：`teacher_notes#1493` 鞠磊 20250506 线下课。
- 模式一（MACD 涨停买入法·第一波）：
  1. 涨停日 DIF 零上创新高且收盘突破前高，前 20 根日 K 两者均未突破；
  2. 均线多头排列（默认 MA5>MA10>MA20，附带 MA5>10>20>30>55 强形态标注）；
  3. 筹码获利比例 >= 95%，且主筹码峰位于涨停价下方（附带 70% 集中度单峰密集标注）。
- 模式二（20cm 涨停次日高振幅尾盘观察）：
  1. T 日为 20cm 非一字涨停（`300/301/688/689`，剔除全天一字板）；
  2. T+1 日振幅严格 > 8% 且涨跌幅严格 > -5%（即跌幅 < 5%），默认排除已封 20cm 连板。

本模块全 `[事实]` 算术统计，零外部网络与数据库依赖，绝不输出买卖建议。
"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
import math
from typing import Any

from utils.pattern import (
    MACD_FAST,
    MACD_SIGNAL,
    MACD_SLOW,
    MIN_BARS_MACD,
    _ema_series,
    _finite,
)

DEFAULT_DIF_LOOKBACK = 60
FIRST_WAVE_DAYS = 20
PRICE_LOOKBACK = 60
FIRST_WAVE_PARAMS = {"prior_days": FIRST_WAVE_DAYS, "close_above_high_days": PRICE_LOOKBACK}
DEFAULT_MA_WINDOWS = (5, 10, 20)
STRICT_MA_WINDOWS = (5, 10, 20, 30, 55)
DEFAULT_MIN_PROFIT_RATIO = 95.0
DEFAULT_MAX_CONC_70 = 25.0
DEFAULT_MIN_AMPLITUDE_20CM = 8.0
DEFAULT_MAX_DROP_20CM = 5.0
LIMIT_UP_20CM_PCT_THRESHOLD = 19.5
LIMIT_UP_10CM_PCT_THRESHOLD = 9.5
DEFAULT_INTRADAY_STOP_DROP_PCT = 3.0
VALID_INTRADAY_SLOTS = ("0935", "1400")

# 模式三（涨停后放量大阴线突破 + 次日反包变体）默认口径
DEFAULT_YIN_MAX_LIMIT_TIMES = 3
DEFAULT_YIN_MAX_MV_BILLION = 200.0
DEFAULT_YIN_MIN_BODY_PCT = 3.0
DEFAULT_YIN_MIN_VOL_RATIO = 2.0
DEFAULT_YIN_MIN_BREAK_PCT = 5.0
DEFAULT_YIN_WATCH_DAYS = 40
DEFAULT_YIN_VARIANT_MIN_OPEN_PCT = -3.0
DEFAULT_YIN_VARIANT_MAX_LOWER_WICK_PCT = 3.0


def is_20cm_code(ts_code: str) -> bool:
    """判断是否为创业板（300/301.SZ）或科创板（688/689.SH）20cm 标的。"""
    code = str(ts_code or "").strip().upper()
    symbol, sep, exchange = code.partition(".")
    if not sep or len(symbol) != 6 or not symbol.isdigit():
        return False
    if exchange == "SZ" and symbol.startswith(("300", "301")):
        return True
    if exchange == "SH" and symbol.startswith(("688", "689")):
        return True
    return False


def is_st_or_delisting(name: str) -> bool:
    """剔除 ST / *ST / 退市风险警示与退市整理股。"""
    text = str(name or "").strip().upper()
    if not text:
        return False
    return "ST" in text or "退" in text


def is_early_seal_time(first_time: str | None, *, cutoff: str = "10:00:00") -> bool | None:
    """判断首次封板时间是否不晚于截止时间（默认 10:00:00）。

    支持 `HH:MM:SS`、`HHMMSS` 以及 Tushare 上午 9 点常见的 5 位 `HMMSS`（如 `94703` → `094703`）；
    空或非法返回 None。
    """
    raw = str(first_time or "").strip()
    if not raw:
        return None
    digits = raw.replace(":", "")
    if len(digits) == 5 and digits.isdigit():
        digits = "0" + digits
    elif len(digits) == 4 and digits.isdigit():
        digits += "00"
    if len(digits) != 6 or not digits.isdigit():
        return None
    hh, mm, ss = int(digits[:2]), int(digits[2:4]), int(digits[4:6])
    if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
        return None
    cut_digits = cutoff.replace(":", "")
    if len(cut_digits) == 4:
        cut_digits += "00"
    return digits <= cut_digits


def format_seal_time(first_time: str | None) -> str:
    """将 `093512` / `94703` 规范化为 `09:35:12` / `09:47:03`；非法或空则原样返回。"""
    raw = str(first_time or "").strip()
    digits = raw.replace(":", "")
    if len(digits) == 5 and digits.isdigit():
        digits = "0" + digits
    if len(digits) == 6 and digits.isdigit():
        return f"{digits[:2]}:{digits[2:4]}:{digits[4:6]}"
    return raw


def macd_dif_breakout(
    closes: list[Any],
    *,
    lookback: int = DEFAULT_DIF_LOOKBACK,
    min_bars: int = MIN_BARS_MACD,
    prior_days: int = 0,
) -> dict[str, Any]:
    """判定前复权收盘价序列末根 MACD（DIF）是否位于零轴上方且严格创近 lookback 个交易日新高。

    - 与 `utils.pattern.macd_state` 共用同一 `_ema_series`（12/26/9，adjust=False）与暖机门槛。
    - 样本不足或含非有限值时返回 `state="insufficient"`，各判定字段为 `None`，绝不折叠为 `False`。
    """
    none_result: dict[str, Any] = {
        "dif": None,
        "dea": None,
        "hist": None,
        "prev_dif_max": None,
        "dif_breakout_diff": None,
        "dif_above_zero": None,
        "dif_new_high": None,
        "dif_120d_high": None,
        "hist_new_high": None,
        "lookback": lookback,
        "valid_bars": 0,
        "state": "insufficient",
    }
    if not isinstance(lookback, int) or isinstance(lookback, bool) or lookback < 5:
        raise ValueError("lookback 必须为 >= 5 的整数")
    if not isinstance(min_bars, int) or isinstance(min_bars, bool) or min_bars < 35:
        raise ValueError("min_bars 必须为 >= 35 的整数")
    if type(prior_days) is not int or prior_days < 0:
        raise ValueError("prior_days 必须为非负整数")

    vals = [_finite(c) for c in (closes or [])]
    # 独立预留至少 60 根纯 EMA 暖机，再比较近 lookback 日 DIF 最高，避免截断翻转判定
    warmup_bars = max(min_bars - 60, 60)
    required = max(min_bars, warmup_bars + lookback + 1) + prior_days
    if len(vals) < required or any(v is None for v in vals):
        none_result["valid_bars"] = sum(1 for v in vals if v is not None)
        return none_result

    clean_vals: list[float] = [float(v) for v in vals if v is not None]
    ema_fast = _ema_series(clean_vals, MACD_FAST)
    ema_slow = _ema_series(clean_vals, MACD_SLOW)
    dif_series = [f - s for f, s in zip(ema_fast, ema_slow)]
    dea_series = _ema_series(dif_series, MACD_SIGNAL)
    hist_series = [(d - e) * 2.0 for d, e in zip(dif_series, dea_series)]

    dif_today = dif_series[-1]
    dea_today = dea_series[-1]
    hist_today = hist_series[-1]
    prev_dif_window = dif_series[-(lookback + 1) : -1]
    prev_hist_window = hist_series[-(lookback + 1) : -1]
    if not all(math.isfinite(v) for v in (dif_today, dea_today, hist_today)):
        return none_result

    prev_dif_max = max(prev_dif_window)
    prev_hist_max = max(prev_hist_window)
    dif_above_zero = dif_today > 0.0
    dif_new_high = dif_above_zero and dif_today > prev_dif_max
    hist_new_high = hist_today > 0.0 and hist_today > prev_hist_max

    dif_120d_high: bool | None = None
    if len(dif_series) >= warmup_bars + 121:
        dif_120d_high = dif_above_zero and dif_today > max(dif_series[-121:-1])

    # 同一条 EMA 序列，每根 K 线只使用它自己之前的窗口。
    rolling = [
        (i, dif_series[i], max(dif_series[i - lookback:i]), dea_series[i])
        for i in range(len(dif_series) - 1 - prior_days, len(dif_series))
    ]
    prior_indices = [i for i, dif, ceiling, _ in rolling[:-1] if dif > max(0, ceiling)]
    return {
        **({"prior_dif_indices": prior_indices, "rolling_dif": rolling,
            "peak_index": -2 - prev_dif_window[::-1].index(prev_dif_max)} if prior_days else {}),
        "dif": round(dif_today, 4),
        "dea": round(dea_today, 4),
        "hist": round(hist_today, 4),
        "prev_dif_max": round(prev_dif_max, 4),
        "dif_breakout_diff": round(dif_today - prev_dif_max, 4),
        "dif_above_zero": dif_above_zero,
        "dif_new_high": dif_new_high,
        "dif_120d_high": dif_120d_high,
        "hist_new_high": hist_new_high,
        "lookback": lookback,
        "valid_bars": len(clean_vals),
        "state": "ok",
    }


def first_wave_history(lookback: int = DEFAULT_DIF_LOOKBACK) -> int:
    """最早一次排查也须满足 MACD 暖机长度。"""
    return FIRST_WAVE_DAYS + max(MIN_BARS_MACD, 60 + lookback + 1, PRICE_LOOKBACK + 1)


def evaluate_first_wave(
    bars: list[dict[str, Any]], expected_days: list[str], *, lookback: int = DEFAULT_DIF_LOOKBACK,
) -> dict[str, Any]:
    """前复权日 K 双突破。历史任一单项已突破即排除，无须当时涨停。"""
    width = first_wave_history(lookback)
    missing = {"state": "insufficient", "first_wave": None}
    if (len(expected_days) != width
            or [row.get("trade_date") for row in bars[-width:]] != expected_days):
        return {**missing, "reason": "突破窗口日线未对齐开放日"}
    # 固定经日历核验的暖机长度，使单日、定时和年度的 DIF 计算起点相同。
    bars = bars[-width:]
    closes = [_finite(b.get("close")) for b in bars]
    highs = [_finite(b.get("high")) for b in bars]
    if any(c is None or h is None or c <= 0 or h < c for c, h in zip(closes, highs)):
        return {**missing, "reason": "前复权价格缺失或高低不符"}
    info = macd_dif_breakout(closes, lookback=lookback, prior_days=FIRST_WAVE_DAYS)
    if info["state"] != "ok":
        return {**info, **missing, "reason": "DIF 历史不足"}
    prior_dif = [bars[i]["trade_date"] for i in info.pop("prior_dif_indices")]
    prior_price = [
        bars[i]["trade_date"] for i in range(len(bars) - FIRST_WAVE_DAYS - 1, len(bars) - 1)
        if closes[i] > max(highs[i - PRICE_LOOKBACK:i])
    ]
    threshold = max(highs[-PRICE_LOOKBACK - 1:-1])
    breakout = closes[-1] > threshold
    # 数值比较全用原精度。DIF 以今日收盘为分母换算基点，前高接近零时也可比。
    rolling = info.pop("rolling_dif")
    peak = info.pop("peak_index")
    wave = info["dif_new_high"] and breakout and not prior_dif and not prior_price
    path = []
    if wave:
        for i, dif, ceiling, dea in rolling:
            path.append([
                i + 1 - len(bars), round(closes[i] / threshold * 100, 8),
                round(max(highs[i - PRICE_LOOKBACK:i]) / threshold * 100, 8),
                *[round(v / closes[-1] * 10000, 8) for v in (dif, ceiling, dea)],
            ])
    return {
        **info, "prior_dif_breakouts": prior_dif, "prior_price_breakouts": prior_price,
        "previous_high": threshold, "price_breakout": breakout,
        "previous_high_date": bars[-2 - highs[-PRICE_LOOKBACK - 1:-1][::-1].index(threshold)]["trade_date"],
        "previous_dif_high_date": bars[peak]["trade_date"],
        "price_break_pct": round((closes[-1] / threshold - 1) * 100, 6),
        "dif_margin_bp": round((rolling[-1][1] - rolling[-1][2]) / closes[-1] * 10000, 6),
        "first_wave": wave, **({"breakout_path": path} if wave else {}),
    }


def evaluate_cyq_structure(
    cyq: dict[str, Any] | None,
    *,
    min_profit_ratio: float = DEFAULT_MIN_PROFIT_RATIO,
    max_conc_70: float = DEFAULT_MAX_CONC_70,
    require_dense: bool = False,
) -> dict[str, Any]:
    """基于 `utils.cyq.compute_cyq` 输出评估筹码获利比例、主峰位置与单峰密集结构。"""
    if not isinstance(cyq, dict):
        return {
            "passed": None,
            "profit_ok": None,
            "peak_below_price": None,
            "single_peak_dense": None,
            "profit_ratio_pct": None,
            "locked_ratio_pct": None,
            "concentration_70_pct": None,
            "concentration_90_pct": None,
            "peak_price": None,
            "peak_diff_pct": None,
            "peak_bin_weight_pct": None,
            "upper_weight_pct": None,
            "state": "insufficient",
        }

    profit_ratio = _finite(cyq.get("profit_ratio_pct"))
    locked_ratio = _finite(cyq.get("locked_ratio_pct"))
    price = _finite(cyq.get("price"))
    peak_price = _finite(cyq.get("peak_price"))
    conc_70 = _finite(cyq.get("concentration_70_pct"))
    conc_90 = _finite(cyq.get("concentration_90_pct"))
    peak_diff_pct = _finite(cyq.get("peak_diff_pct"))

    if (profit_ratio is None or not 0 <= profit_ratio <= 100 or price is None or peak_price is None
            or price <= 0 or peak_price <= 0 or (require_dense and conc_70 is None)):
        return {
            "passed": None,
            "profit_ok": None,
            "peak_below_price": None,
            "single_peak_dense": None,
            "profit_ratio_pct": profit_ratio,
            "locked_ratio_pct": locked_ratio,
            "concentration_70_pct": conc_70,
            "concentration_90_pct": conc_90,
            "peak_price": peak_price,
            "peak_diff_pct": peak_diff_pct,
            "peak_bin_weight_pct": None,
            "upper_weight_pct": None,
            "state": "insufficient",
        }

    histogram = cyq.get("histogram") or []
    bin_weights = [
        float(w) for b in histogram if isinstance(b, dict) and (w := _finite(b.get("weight_pct"))) is not None
    ]
    peak_bin_weight = round(max(bin_weights), 2) if bin_weights else None
    upper_weights = [
        float(w)
        for b in histogram
        if isinstance(b, dict)
        and not bool(b.get("is_profit", True))
        and (w := _finite(b.get("weight_pct"))) is not None
    ]
    upper_weight_pct = round(sum(upper_weights), 2) if histogram else None

    profit_ok = profit_ratio >= min_profit_ratio - 1e-9
    peak_below_price = peak_price < price
    single_peak_dense = (
        conc_70 is not None and conc_70 <= max_conc_70 + 1e-9 and peak_below_price
    )
    passed = profit_ok and peak_below_price and (single_peak_dense if require_dense else True)

    return {
        "passed": passed,
        "profit_ok": profit_ok,
        "peak_below_price": peak_below_price,
        "single_peak_dense": single_peak_dense,
        "profit_ratio_pct": round(profit_ratio, 2),
        "locked_ratio_pct": round(locked_ratio, 2) if locked_ratio is not None else None,
        "concentration_70_pct": round(conc_70, 2) if conc_70 is not None else None,
        "concentration_90_pct": round(conc_90, 2) if conc_90 is not None else None,
        "peak_price": round(peak_price, 4),
        "peak_diff_pct": round(peak_diff_pct, 2) if peak_diff_pct is not None else None,
        "peak_bin_weight_pct": peak_bin_weight,
        "upper_weight_pct": upper_weight_pct,
        "window_turnover_warning": bool(cyq.get("window_turnover_warning", False)),
        "state": "ok",
    }


def is_one_word_limit_up(bar: dict[str, Any] | None) -> bool | None:
    """判定 T 日涨停是否为全天一字板（open == high == low == close）。

    缺少 OHLC 或含非法值时返回 None（未知不硬判）。
    """
    if not isinstance(bar, dict):
        return None
    o = _finite(bar.get("open"))
    h = _finite(bar.get("high"))
    l = _finite(bar.get("low"))
    c = _finite(bar.get("close"))
    if any(v is None or v <= 0 for v in (o, h, l, c)):
        return None
    assert o is not None and h is not None and l is not None and c is not None
    if not l <= min(o, c) <= max(o, c) <= h:
        return None
    return abs(h - l) <= 1e-6 and abs(o - c) <= 1e-6


def evaluate_20cm_amplitude(
    quote: dict[str, Any] | None,
    *,
    min_amplitude: float = DEFAULT_MIN_AMPLITUDE_20CM,
    max_drop: float = DEFAULT_MAX_DROP_20CM,
    max_gain: float | None = None,
    exclude_limit_up: bool = True,
) -> dict[str, Any]:
    """评估 20cm 涨停次日是否满足「振幅 > 8% 且 跌幅 < 5%」（可选上限 max_gain，默认排除已封 20cm 连板）。

    同时兼容实时行情 dict（`price`）与日线行情 dict（`close`）。
    """
    invalid_result: dict[str, Any] = {
        "passed": None,
        "amp_ok": None,
        "drop_ok": None,
        "gain_ok": None,
        "hit_limit_up": None,
        "tight_close": None,
        "price": None,
        "open": None,
        "high": None,
        "low": None,
        "pre_close": None,
        "pct_chg": None,
        "amplitude_pct": None,
        "ref_prices": None,
        "state": "invalid",
    }
    if not isinstance(quote, dict):
        return invalid_result

    price = _finite(quote.get("price"))
    if price is None:
        price = _finite(quote.get("close"))
    open_ = _finite(quote.get("open"))
    high = _finite(quote.get("high"))
    low = _finite(quote.get("low"))
    pre_close = _finite(quote.get("pre_close"))

    if any(v is None or v <= 0 for v in (price, high, low, pre_close)):
        return invalid_result
    assert price is not None and high is not None and low is not None and pre_close is not None
    if not low <= price <= high or (quote.get("open") is not None and
                                  (open_ is None or not low <= open_ <= high)):
        return invalid_result

    amplitude_pct = (high - low) / pre_close * 100.0
    pct_chg = (price - pre_close) / pre_close * 100.0

    up_limit = _finite(quote.get("up_limit"))
    if "up_limit" not in quote:
        # 独立纯函数仅在明确为普通 20% 限价时按分取整。实际扫描传入当日限价表。
        up_limit = float((Decimal(str(pre_close)) * Decimal("1.20")).quantize(Decimal("0.01"), ROUND_HALF_UP))
    down_limit = _finite(quote.get("down_limit"))
    if "down_limit" not in quote:
        down_limit = float((Decimal(str(pre_close)) * Decimal("0.80")).quantize(Decimal("0.01"), ROUND_HALF_UP))
    if (up_limit is None or up_limit <= 0 or high > up_limit + 1e-6
            or down_limit is None or down_limit <= 0 or low < down_limit - 1e-6):
        return invalid_result
    hit_limit_up = abs(price - up_limit) <= 1e-6

    amp_ok = amplitude_pct > min_amplitude + 1e-9
    drop_ok = pct_chg > -max_drop + 1e-9
    gain_ok = True if max_gain is None else (pct_chg <= max_gain + 1e-9)
    passed = amp_ok and drop_ok and gain_ok and (not exclude_limit_up or not hit_limit_up)
    tight_close = -3.0 - 1e-9 <= pct_chg <= 3.0 + 1e-9

    return {
        "passed": passed,
        "amp_ok": amp_ok,
        "drop_ok": drop_ok,
        "gain_ok": gain_ok,
        "hit_limit_up": hit_limit_up,
        "tight_close": tight_close,
        "price": round(price, 4),
        "open": round(open_, 4) if open_ is not None and open_ > 0 else None,
        "high": round(high, 4),
        "low": round(low, 4),
        "pre_close": round(pre_close, 4),
        "pct_chg": round(pct_chg, 2),
        "amplitude_pct": round(amplitude_pct, 2),
        "ref_prices": {
            "up_3pct": round(price * 1.03, 2),
            "down_3pct": round(price * 0.97, 2),
            "down_5pct": round(price * 0.95, 2),
        },
        "state": "ok",
    }


def evaluate_macd_cyq_intraday(
    quote: dict[str, Any] | None,
    *,
    slot: str = "0935",
    prev_limit_up_close: float | None = None,
    board: str = "10cm",
    stop_drop_pct: float = DEFAULT_INTRADAY_STOP_DROP_PCT,
) -> dict[str, Any]:
    """评估模式一（MACD+CYQ 涨停）候选股在 T+1 日 09:35 或 14:00 的盘中状态。

    纯 `[事实]` 状态机：
    - `0935` 槽位：`sealed_limit_up` / `above_open` / `reclaimed_open` / `below_open_ok` / `broken_3pct`
    - `1400` 槽位：`sealed_limit_up` / `intact_afternoon` / `recovered_from_dip` / `still_broken`
    """
    if slot not in VALID_INTRADAY_SLOTS:
        raise ValueError(f"slot 仅支持 {', '.join(VALID_INTRADAY_SLOTS)}")
    if not math.isfinite(stop_drop_pct) or stop_drop_pct <= 0 or stop_drop_pct >= 20:
        raise ValueError("stop_drop_pct 必须在 (0, 20) 之间")

    invalid_result: dict[str, Any] = {
        "slot": slot,
        "bucket": None,
        "bucket_label": None,
        "price": None,
        "open": None,
        "high": None,
        "low": None,
        "pre_close": None,
        "open_stop_price": None,
        "pct_chg": None,
        "open_pct_chg": None,
        "pct_vs_open": None,
        "low_vs_open_pct": None,
        "pct_vs_prev_limit_up": None,
        "broke_minus_3pct": None,
        "below_minus_3pct_now": None,
        "hit_limit_up": None,
        "state": "invalid",
    }
    if not isinstance(quote, dict):
        return invalid_result

    price = _finite(quote.get("price"))
    if price is None:
        price = _finite(quote.get("close"))
    open_ = _finite(quote.get("open"))
    high = _finite(quote.get("high"))
    low = _finite(quote.get("low"))
    pre_close = _finite(quote.get("pre_close"))

    if any(v is None or v <= 0 for v in (price, open_, high, low, pre_close)):
        return invalid_result
    assert (
        price is not None
        and open_ is not None
        and high is not None
        and low is not None
        and pre_close is not None
    )
    if not low <= min(open_, price) <= max(open_, price) <= high:
        return invalid_result

    stop_mult = 1.0 - stop_drop_pct / 100.0
    stop_line = open_ * stop_mult
    pct_chg = (price - pre_close) / pre_close * 100.0
    open_pct_chg = (open_ - pre_close) / pre_close * 100.0
    pct_vs_open = (price - open_) / open_ * 100.0
    low_vs_open_pct = (low - open_) / open_ * 100.0

    prev_lu = _finite(prev_limit_up_close)
    pct_vs_prev_lu = (
        round((price - prev_lu) / prev_lu * 100.0, 2)
        if prev_lu is not None and prev_lu > 0
        else None
    )

    up_limit = _finite(quote.get("up_limit"))
    if "up_limit" not in quote:
        multiplier = Decimal("1.20" if board == "20cm" else "1.10")
        up_limit = float((Decimal(str(pre_close)) * multiplier).quantize(Decimal("0.01"), ROUND_HALF_UP))
    if up_limit is None or up_limit <= 0 or high > up_limit + 1e-6:
        return invalid_result
    hit_limit_up = abs(price - up_limit) <= 1e-6

    broke_minus_3pct = low < stop_line - 1e-9
    below_minus_3pct_now = price < stop_line - 1e-9

    if slot == "0935":
        if hit_limit_up:
            bucket, label = "sealed_limit_up", "现价等于涨停价，封单待核"
        elif broke_minus_3pct:
            bucket, label = "broken_3pct", f"已破开盘-{stop_drop_pct:g}%"
        elif low >= open_ - 1e-9 and price >= open_ - 1e-9:
            bucket, label = "above_open", "截至报价时最低价不低于开盘价"
        elif price >= open_ - 1e-9:
            bucket, label = "reclaimed_open", "下探未破红线并收复开盘价"
        else:
            bucket, label = "below_open_ok", f"开盘价下震荡（未破-{stop_drop_pct:g}%）"
    else:
        if hit_limit_up:
            bucket, label = "sealed_limit_up", "现价等于涨停价，封单待核"
        elif not broke_minus_3pct:
            bucket, label = "intact_afternoon", f"截至报价时未破开盘-{stop_drop_pct:g}%"
        elif not below_minus_3pct_now:
            bucket, label = "recovered_from_dip", f"曾破-{stop_drop_pct:g}%，现已收回"
        else:
            bucket, label = "still_broken", f"仍在开盘-{stop_drop_pct:g}%下方"

    return {
        "slot": slot,
        "bucket": bucket,
        "bucket_label": label,
        "price": round(price, 4),
        "open": round(open_, 4),
        "high": round(high, 4),
        "low": round(low, 4),
        "pre_close": round(pre_close, 4),
        "open_stop_price": round(stop_line, 2),
        "pct_chg": round(pct_chg, 2),
        "open_pct_chg": round(open_pct_chg, 2),
        "pct_vs_open": round(pct_vs_open, 2),
        "low_vs_open_pct": round(low_vs_open_pct, 2),
        "pct_vs_prev_limit_up": pct_vs_prev_lu,
        "broke_minus_3pct": broke_minus_3pct,
        "below_minus_3pct_now": below_minus_3pct_now,
        "hit_limit_up": hit_limit_up,
        "state": "ok",
    }


# ---------------------------------------------------------------------------
# 模式三：涨停后放量大阴线入池 / 突破 / 缩量回踩十字星 / 次日反包变体
# ---------------------------------------------------------------------------


def resolve_same_basis_turnover_ratio(
    base_tr_f: Any,
    base_tr_t: Any,
    cur_tr_f: Any,
    cur_tr_t: Any,
) -> tuple[float | None, str | None, float | None, float | None]:
    """双日期同口径换手率比值：两端同有自由流通换手率才用 free，否则两端同用 total，绝不跨口径混用。"""
    bf, bt = _finite(base_tr_f), _finite(base_tr_t)
    cf, ct = _finite(cur_tr_f), _finite(cur_tr_t)
    if bf is not None and cf is not None and bf > 0 and cf > 0:
        return cf / bf, "turnover_rate_f", bf, cf
    if bt is not None and ct is not None and bt > 0 and ct > 0:
        return ct / bt, "turnover_rate", bt, ct
    return None, None, None, None


def evaluate_yin_bar_entry(
    prev_bar: dict[str, Any] | None,
    yin_bar: dict[str, Any] | None,
    *,
    prev_limit_times: int | None,
    total_mv_billion: float | None = None,
    min_limit_times: int = 1,
    max_limit_times: int = DEFAULT_YIN_MAX_LIMIT_TIMES,
    max_mv_billion: float | None = DEFAULT_YIN_MAX_MV_BILLION,
    min_body_pct: float = DEFAULT_YIN_MIN_BODY_PCT,
    min_vol_ratio: float = DEFAULT_YIN_MIN_VOL_RATIO,
    prev_turnover: float | None = None,
    yin_turnover: float | None = None,
    prev_turnover_f: float | None = None,
    prev_turnover_t: float | None = None,
    yin_turnover_f: float | None = None,
    yin_turnover_t: float | None = None,
    cross_ex_date: bool = False,
    factor_known: bool = True,
) -> dict[str, Any]:
    """判定 T0 涨停后的 T1 日是否为合格的「放量大阴线」入池标的。

    条件（出处 `teacher_notes#1493`）：
    1. T0 连板高度 min_limit_times <= limit_times <= max_limit_times（默认 1..3 板，排除高位连板）；
    2. 总市值 <= max_mv_billion（默认 200 亿；若 max_mv_billion 不为 None 且缺失市值则 fail-closed 返回 invalid）；
    3. T1 为实体阴线（close < open）且阴线实体跌幅 >= min_body_pct（默认 3%）；
    4. T1 放量：优先使用双日期同口径自由流通换手率（或双日期同口径总换手率，绝不混用）；
       跨除权日或复权因子不明（`not factor_known`）且无法组成同口径换手率时 fail-closed 返回 invalid。
    """
    invalid: dict[str, Any] = {
        "passed": None,
        "prev_was_one_word": None,
        "vol_ratio": None,
        "volume_metric": None,
        "body_pct": None,
        "pct_chg": None,
        "is_bald_head": None,
        "total_mv_billion": None,
        "state": "invalid",
    }
    if not isinstance(prev_bar, dict) or not isinstance(yin_bar, dict):
        return invalid
    if type(prev_limit_times) is not int or prev_limit_times < 1:
        return invalid

    one_word = is_one_word_limit_up(prev_bar)
    prev_vol = _finite(prev_bar.get("vol"))
    o = _finite(yin_bar.get("open"))
    h = _finite(yin_bar.get("high"))
    l = _finite(yin_bar.get("low"))
    c = _finite(yin_bar.get("close"))
    pre_c = _finite(yin_bar.get("pre_close"))
    v = _finite(yin_bar.get("vol"))

    if one_word is None or any(x is None or x <= 0 for x in (prev_vol, o, h, l, c, pre_c, v)):
        return invalid
    assert prev_vol and o and h and l and c and pre_c and v
    if not l <= min(o, c) <= max(o, c) <= h:
        return invalid

    mv = _finite(total_mv_billion)
    if max_mv_billion is not None and (mv is None or mv <= 0):
        return invalid

    # 同口径双换手率优先（兼容旧单参数 prev_turnover/yin_turnover 作为同口径 free 传入）
    pf = prev_turnover_f if prev_turnover_f is not None else prev_turnover
    yf = yin_turnover_f if yin_turnover_f is not None else yin_turnover
    tr_ratio, tr_basis, tr_base_val, tr_cur_val = resolve_same_basis_turnover_ratio(
        pf, prev_turnover_t, yf, yin_turnover_t
    )
    if tr_ratio is not None and tr_basis is not None:
        vol_ratio = tr_ratio
        volume_metric = tr_basis
    elif cross_ex_date or not factor_known:
        # 跨除权或前日/当日因子不明且无法组成同口径换手率 -> fail-closed 拒绝回退未复权 vol
        return invalid
    else:
        vol_ratio = v / prev_vol
        volume_metric = "vol"

    body_pct = (o - c) / o * 100.0
    pct_chg = (c - pre_c) / pre_c * 100.0
    upper_wick_pct = (h - o) / o * 100.0
    is_bald_head = upper_wick_pct <= 1.0 + 1e-9

    board_ok = min_limit_times <= prev_limit_times <= max_limit_times
    mv_ok = True if max_mv_billion is None else (mv is not None and mv <= max_mv_billion + 1e-9)
    yin_ok = c < o - 1e-9 and body_pct >= min_body_pct - 1e-9
    vol_ok = vol_ratio >= min_vol_ratio - 1e-9
    passed = board_ok and mv_ok and yin_ok and vol_ok

    yf_clean = _finite(yf)
    yt_clean = _finite(yin_turnover_t)
    return {
        "passed": passed,
        "board_ok": board_ok,
        "mv_ok": mv_ok,
        "yin_ok": yin_ok,
        "vol_ok": vol_ok,
        "prev_was_one_word": one_word,
        "prev_limit_times": int(prev_limit_times),
        "total_mv_billion": round(mv, 2) if mv is not None else None,
        "yin_open": round(o, 4),
        "yin_high": round(h, 4),
        "yin_low": round(l, 4),
        "yin_close": round(c, 4),
        "yin_vol": v,
        "yin_turnover_f": yf_clean if (yf_clean is not None and yf_clean > 0) else None,
        "yin_turnover_t": yt_clean if (yt_clean is not None and yt_clean > 0) else None,
        "vol_ratio": vol_ratio,
        "volume_metric": volume_metric,
        "base_turnover": tr_base_val,
        "cur_turnover": tr_cur_val,
        "body_pct": round(body_pct, 2),
        "pct_chg": round(pct_chg, 2),
        "is_bald_head": is_bald_head,
        "state": "ok",
    }


def evaluate_yin_breakout(
    bar: dict[str, Any] | None,
    yin_high: float,
    yin_vol: float,
    *,
    adj_ratio: float = 1.0,
    min_break_pct: float = DEFAULT_YIN_MIN_BREAK_PCT,
    board: str = "10cm",
    is_limit_up: bool | None = None,
    yin_turnover: float | None = None,
    cur_turnover: float | None = None,
    yin_turnover_f: float | None = None,
    yin_turnover_t: float | None = None,
    cur_turnover_f: float | None = None,
    cur_turnover_t: float | None = None,
    is_intraday_cumulative: bool = False,
) -> dict[str, Any]:
    """判定后续某交易日是否以涨幅 > 5% 的阳线有效突破大阴线最高价。

    `adj_ratio = adj_factor_yin / adj_factor_today`（无除权时为 1.0），
    将大阴线最高价折算至突破日未复权坐标，避免跨除权误判。
    量能比较采用双日期同口径换手率（绝不混用自由流通与总换手）；跨除权且无同口径换手率时判为 None。
    """
    invalid = {
        "passed": None,
        "yin_high_adj": None,
        "pct_chg": None,
        "is_shrink_vol": None,
        "vol_vs_yin": None,
        "volume_metric": None,
        "is_limit_up": None,
        "state": "invalid",
    }
    if not isinstance(bar, dict) or not math.isfinite(yin_high) or yin_high <= 0:
        return invalid
    if not math.isfinite(yin_vol) or yin_vol <= 0 or not math.isfinite(adj_ratio) or adj_ratio <= 0:
        return invalid

    o = _finite(bar.get("open"))
    h = _finite(bar.get("high"))
    l = _finite(bar.get("low"))
    c = _finite(bar.get("close"))
    if c is None:
        c = _finite(bar.get("price"))
    pre_c = _finite(bar.get("pre_close"))
    v = _finite(bar.get("vol"))
    if any(x is None or x <= 0 for x in (o, c, pre_c)):
        return invalid
    assert o and c and pre_c

    yin_high_adj = yin_high * adj_ratio
    pct_chg = (c - pre_c) / pre_c * 100.0
    is_yang = c > o + 1e-9
    pct_ok = pct_chg > min_break_pct + 1e-9
    above_yin_high = c > yin_high_adj + 1e-9

    cross_ex = abs(adj_ratio - 1.0) > 1e-9
    yf = yin_turnover_f if yin_turnover_f is not None else yin_turnover
    cf = cur_turnover_f if cur_turnover_f is not None else cur_turnover
    tr_ratio, tr_basis, tr_base_val, tr_cur_val = resolve_same_basis_turnover_ratio(
        yf, yin_turnover_t, cf, cur_turnover_t
    )
    if is_intraday_cumulative:
        vol_vs_yin = round(v / yin_vol, 2) if (v is not None and v > 0 and not cross_ex) else None
        is_shrink_vol = None
        is_expand_vol = None
        volume_metric = "intraday_cumulative_uncomparable"
    elif tr_ratio is not None and tr_basis is not None:
        vol_vs_yin = round(tr_ratio, 2)
        is_shrink_vol = tr_ratio < 1.0 - 1e-9
        is_expand_vol = tr_ratio > 1.0 + 1e-9
        volume_metric = tr_basis
    elif cross_ex:
        vol_vs_yin = None
        is_shrink_vol = None
        is_expand_vol = None
        volume_metric = "unknown_cross_ex_date"
    elif v is not None and v > 0:
        vol_vs_yin = round(v / yin_vol, 2)
        is_shrink_vol = v < yin_vol - 1e-9
        is_expand_vol = v > yin_vol + 1e-9
        volume_metric = "vol"
    else:
        vol_vs_yin = None
        is_shrink_vol = None
        is_expand_vol = None
        volume_metric = None

    return {
        "passed": is_yang and pct_ok and above_yin_high,
        "is_yang": is_yang,
        "pct_ok": pct_ok,
        "above_yin_high": above_yin_high,
        "breakout_margin_pct": round((c / yin_high_adj - 1) * 100, 6),
        "pct_chg_raw": pct_chg,
        "yin_high_adj": round(yin_high_adj, 2),
        "open": round(o, 4),
        "high": round(h, 4) if h is not None and h > 0 else None,
        "low": round(l, 4) if l is not None and l > 0 else None,
        "close": round(c, 4),
        "pct_chg": round(pct_chg, 2),
        "vol_vs_yin": vol_vs_yin,
        "is_shrink_vol": is_shrink_vol,
        "is_expand_vol": is_expand_vol,
        "volume_metric": volume_metric,
        "base_turnover": tr_base_val,
        "cur_turnover": tr_cur_val,
        "is_limit_up": is_limit_up,
        "state": "ok",
    }


def evaluate_yin_pullback_doji(
    bar: dict[str, Any] | None,
    yin_high: float,
    yin_close: float,
    breakout_vol: float,
    *,
    adj_ratio: float = 1.0,
    breakout_adj_ratio: float = 1.0,
    breakout_close: float | None = None,
    breakout_turnover: float | None = None,
    cur_turnover: float | None = None,
    breakout_turnover_f: float | None = None,
    breakout_turnover_t: float | None = None,
    cur_turnover_f: float | None = None,
    cur_turnover_t: float | None = None,
    max_body_pct: float = 2.0,
    max_vol_ratio: float = 0.75,
    require_pullback: bool = True,
    is_intraday_cumulative: bool = False,
) -> dict[str, Any]:
    """判定突破后回踩是否出现「非一字板 + 真实回踩不破大阴线关键位 + 缩量小实体十字星」。

    - `require_pullback=True` 时必须提供合法正数 `breakout_close`，否则 fail-closed 返回 `invalid`（B1 修复）。
    """
    invalid = {"passed": None, "state": "invalid"}
    if not isinstance(bar, dict) or not all(
        math.isfinite(x) and x > 0 for x in (yin_high, yin_close, breakout_vol, adj_ratio, breakout_adj_ratio)
    ):
        return invalid
    o = _finite(bar.get("open"))
    h = _finite(bar.get("high"))
    l = _finite(bar.get("low"))
    c = _finite(bar.get("close"))
    v = _finite(bar.get("vol"))
    if any(x is None or x <= 0 for x in (o, h, l, c, v)):
        return invalid
    assert o and h and l and c and v
    if not l <= min(o, c) <= max(o, c) <= h:
        return invalid

    # B1 修复：require_pullback=True 时缺合法突破收盘价或传 bool 不得默认通过
    if isinstance(breakout_close, bool):
        return invalid
    brk_cl = _finite(breakout_close)
    if require_pullback and (brk_cl is None or brk_cl <= 0):
        return invalid

    # 严格排除四价相同的一字涨跌停（M2 修复）
    not_one_word = h > l + 1e-9

    yin_close_adj = yin_close * adj_ratio
    yin_high_adj = yin_high * adj_ratio
    body_pct = abs(c - o) / o * 100.0

    # 同口径双换手率优先（绝不混用自由流通与总换手）；跨除权且缺同口径换手率时 fail-closed 返回 invalid
    cross_brk_ex = abs(breakout_adj_ratio - 1.0) > 1e-9
    bf = breakout_turnover_f if breakout_turnover_f is not None else breakout_turnover
    cf = cur_turnover_f if cur_turnover_f is not None else cur_turnover
    if is_intraday_cumulative:
        return invalid
    tr_ratio, tr_basis, tr_base_val, tr_cur_val = resolve_same_basis_turnover_ratio(
        bf, breakout_turnover_t, cf, cur_turnover_t
    )
    if tr_ratio is not None and tr_basis is not None:
        vol_vs_break = tr_ratio
        volume_metric = tr_basis
    elif cross_brk_ex:
        return invalid
    else:
        vol_vs_break = v / breakout_vol
        volume_metric = "vol"

    pullback_depth_pct: float | None = None
    recovered_breakout_close: bool | None = None
    if brk_cl is not None and brk_cl > 0:
        brk_cl_adj = brk_cl * breakout_adj_ratio
        pulled_back = l < brk_cl_adj - 1e-9
        pullback_depth_pct = round((l - brk_cl_adj) / brk_cl_adj * 100.0, 2)
        recovered_breakout_close = c >= brk_cl_adj - 1e-9
    else:
        pulled_back = None

    has_both_shadows = (h > max(o, c) + 1e-9) and (l < min(o, c) - 1e-9)
    not_deep = l >= yin_close_adj - 1e-9 and c >= yin_high_adj * 0.95 - 1e-9
    shrink_ok = vol_vs_break <= max_vol_ratio + 1e-9
    doji_ok = body_pct <= max_body_pct + 1e-9
    pullback_ok = bool(pulled_back) if require_pullback else True
    return {
        "passed": not_one_word and pullback_ok and not_deep and shrink_ok and doji_ok,
        "not_one_word": not_one_word,
        "pulled_back": pulled_back,
        "pullback_depth_pct": pullback_depth_pct,
        "recovered_breakout_close": recovered_breakout_close,
        "has_both_shadows": has_both_shadows,
        "not_deep": not_deep,
        "shrink_ok": shrink_ok,
        "doji_ok": doji_ok,
        "open": round(o, 4),
        "high": round(h, 4),
        "low": round(l, 4),
        "close": round(c, 4),
        "body_pct": round(body_pct, 2),
        "vol_vs_break": round(vol_vs_break, 2),
        "volume_metric": volume_metric,
        "base_turnover": tr_base_val,
        "cur_turnover": tr_cur_val,
        "yin_high_adj": round(yin_high_adj, 2),
        "state": "ok",
    }


def evaluate_yin_variant_next_day(
    quote: dict[str, Any] | None,
    yin_high: float,
    *,
    prev_was_one_word: bool,
    adj_ratio: float = 1.0,
    min_open_pct: float = DEFAULT_YIN_VARIANT_MIN_OPEN_PCT,
    max_lower_wick_pct: float = DEFAULT_YIN_VARIANT_MAX_LOWER_WICK_PCT,
    mode: str = "post",
) -> dict[str, Any]:
    """判定模式三变体（一字板次日放量大阴线 → 紧邻次日直接反包大阴线最高价）。

    - 严格要求 `prev_was_one_word=True` 且仅限大阴线紧邻次日 T2；
    - 要求未大幅低开（`open_pct_chg >= min_open_pct`）、近开盘即最低价（`(open - low)/open <= max_lower_wick_pct`），
      且突破大阴线最高价（`live` 看 `price > yin_high_adj`，`post` 既记录 `high > yin_high_adj` 也记录 `close > yin_high_adj`）。
    """
    invalid: dict[str, Any] = {
        "passed": None,
        "yin_high_adj": None,
        "open_pct_chg": None,
        "lower_wick_pct": None,
        "broke_intraday": None,
        "closed_above": None,
        "pct_chg": None,
        "state": "invalid",
    }
    if not isinstance(quote, dict) or not math.isfinite(yin_high) or yin_high <= 0:
        return invalid
    if not math.isfinite(adj_ratio) or adj_ratio <= 0:
        return invalid

    o = _finite(quote.get("open"))
    h = _finite(quote.get("high"))
    l = _finite(quote.get("low"))
    p = _finite(quote.get("price"))
    if p is None:
        p = _finite(quote.get("close"))
    pre_c = _finite(quote.get("pre_close"))
    if any(x is None or x <= 0 for x in (o, h, l, p, pre_c)):
        return invalid
    assert o and h and l and p and pre_c
    if not l <= min(o, p) <= max(o, p) <= h:
        return invalid

    yin_high_adj = yin_high * adj_ratio
    open_pct_chg = (o - pre_c) / pre_c * 100.0
    lower_wick_pct = max(0.0, (o - l) / o * 100.0)
    pct_chg = (p - pre_c) / pre_c * 100.0

    open_ok = open_pct_chg >= min_open_pct - 1e-9
    near_open_low = lower_wick_pct <= max_lower_wick_pct + 1e-9
    broke_intraday = h > yin_high_adj + 1e-9
    price_above = p > yin_high_adj + 1e-9
    break_ok = price_above if mode == "live" else broke_intraday
    passed = bool(prev_was_one_word) and open_ok and near_open_low and break_ok

    return {
        "passed": passed,
        "prev_was_one_word": bool(prev_was_one_word),
        "open_ok": open_ok,
        "near_open_low": near_open_low,
        "broke_intraday": broke_intraday,
        "closed_above": price_above if mode == "post" else None,
        "price_above": price_above,
        "yin_high_adj": round(yin_high_adj, 2),
        "reference_price": round(yin_high_adj, 2),
        "open": round(o, 4),
        "high": round(h, 4),
        "low": round(l, 4),
        "price": round(p, 4),
        "open_pct_chg": round(open_pct_chg, 2),
        "lower_wick_pct": round(lower_wick_pct, 2),
        "pct_chg": round(pct_chg, 2),
        "state": "ok",
    }
