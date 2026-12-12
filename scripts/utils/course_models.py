"""鞠磊 2025-05-06 线下课程第一期（模式一 MACD+CYQ 涨停 / 模式二 20cm 高振幅尾盘）纯函数指标引擎。

出处：`teacher_notes#1493` 鞠磊 20250506 线下课。
- 模式一（MACD 涨停买入法·第一波）：
  1. 涨停当日 MACD（主看 DIF）在零轴上方且创近期新高；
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
DEFAULT_MA_WINDOWS = (5, 10, 20)
STRICT_MA_WINDOWS = (5, 10, 20, 30, 55)
DEFAULT_MIN_PROFIT_RATIO = 95.0
DEFAULT_MAX_CONC_70 = 25.0
DEFAULT_MIN_AMPLITUDE_20CM = 8.0
DEFAULT_MAX_DROP_20CM = 5.0
DEFAULT_INTRADAY_STOP_DROP_PCT = 3.0
VALID_INTRADAY_SLOTS = ("0935", "1400")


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

    vals = [_finite(c) for c in (closes or [])]
    required = max(min_bars, lookback + 1)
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
    if len(dif_series) >= 121:
        dif_120d_high = dif_above_zero and dif_today > max(dif_series[-121:-1])

    return {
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
    if up_limit is None or up_limit <= 0 or high > up_limit + 1e-6:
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
