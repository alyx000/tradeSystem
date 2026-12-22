"""过大阴跨日跟踪纯函数规则：前复权五线折算、MA5/MA10、事件检测与生命周期状态机。"""
from __future__ import annotations

import copy
import math
from typing import Any

from utils.course_models import (
    evaluate_yin_pullback_doji,
    resolve_same_basis_turnover_ratio,
)

SCHEMA_VERSION = "yin-break-tracker-v1"

DEFAULT_MAX_TRACK_DAYS = 15
DEFAULT_EXTENDED_MAX_DAYS = 30
DEFAULT_YIN_OPEN_BREAK_DAYS = 2
DEFAULT_MA10_BREAK_DAYS = 2
DEFAULT_INCLUDE_VARIANTS = True
DEFAULT_ARCHIVE_RETENTION_DAYS = 60

EPS = 1e-9

LEVEL_KEYS = ("yin_high", "yin_open", "breakout_low", "ma5", "ma10")

LEVEL_LABELS = {
    "yin_high": "大阴最高价",
    "yin_open": "阴线实体上沿",
    "breakout_low": "突破日最低价",
    "ma5": "MA5",
    "ma10": "MA10",
}

LEVEL_SHORT_LABELS = {
    "yin_high": "阴高",
    "yin_open": "阴实",
    "breakout_low": "突低",
    "ma5": "MA5",
    "ma10": "MA10",
}

LEVEL_STATUS_LABELS = {
    "above": "上方",
    "intraday_touch_hold": "回踩收回",
    "at": "贴线",
    "below": "跌破",
    "missing": "待核",
}

STAGE_LABELS = {
    "new_breakout": "今日入池",
    "strong_trend": "强势延续",
    "pullback_watch": "回踩蓄势",
    "relaunch": "二次启动",
    "weak_warning": "走弱预警",
    "unverified": "待核均线",
    "exited": "已退出",
}

EXIT_REASON_LABELS = {
    "lost_yin_open_2d": "连续破阴线实体上沿",
    "lost_ma10_below_yin_high_2d": "连续破MA10且低于阴高",
    "expired": "满基础跟踪期到期归档",
    "extended_lost_ma10": "强势顺延后跌破MA10或阴高",
    "expired_extended": "满强势顺延上限归档",
    "risk_excluded": "触发选股风控移出",
    "superseded": "同股新大阴突破替换",
}

EVENT_LABELS = {
    "new_breakout": "突破入池",
    "variant_reclaim": "次日反包",
    "limit_up": "涨停",
    "new_high": "创跟踪新高",
    "pullback_doji": "组合②缩量十字星",
    "pullback_hold": "缩量回踩守线",
    "relaunch": "二次启动",
    "extended_hold": "进入强势顺延",
    "first_below_yin_high": "首破阴高",
    "first_below_yin_open": "首破实体上沿",
    "first_below_breakout_low": "首破突破低",
    "first_below_ma5": "首破MA5",
    "first_below_ma10": "首破MA10",
}

SIGNAL_TYPE_LABELS = {
    "breakout": "标准突破",
    "variant": "次日反包",
}


def format_exit_reason_label(reason: str | None, params: dict[str, Any] | None = None) -> str:
    """按实际生效参数渲染退出原因文案，避免硬编码默认天数。"""
    p = params or {}
    if reason == "lost_yin_open_2d":
        return f"连续{p.get('yin_open_break_days', DEFAULT_YIN_OPEN_BREAK_DAYS)}日破阴线实体上沿"
    if reason == "lost_ma10_below_yin_high_2d":
        return f"连续{p.get('ma10_break_days', DEFAULT_MA10_BREAK_DAYS)}日破MA10且低于阴高"
    if reason == "expired":
        return f"满{p.get('max_track_days', DEFAULT_MAX_TRACK_DAYS)}交易日到期归档"
    if reason == "expired_extended":
        return f"满{p.get('extended_max_days', DEFAULT_EXTENDED_MAX_DAYS)}交易日顺延上限归档"
    return EXIT_REASON_LABELS.get(reason or "", reason or "—")


def default_params(
    *,
    max_track_days: int = DEFAULT_MAX_TRACK_DAYS,
    extended_max_days: int = DEFAULT_EXTENDED_MAX_DAYS,
    yin_open_break_days: int = DEFAULT_YIN_OPEN_BREAK_DAYS,
    ma10_break_days: int = DEFAULT_MA10_BREAK_DAYS,
    include_variants: bool = DEFAULT_INCLUDE_VARIANTS,
    archive_retention_days: int = DEFAULT_ARCHIVE_RETENTION_DAYS,
) -> dict[str, Any]:
    if type(max_track_days) is not int or not 3 <= max_track_days <= 60:
        raise ValueError("max_track_days 必须在 3..60 之间")
    if type(extended_max_days) is not int or not max_track_days <= extended_max_days <= 90:
        raise ValueError("extended_max_days 必须在 max_track_days..90 之间")
    if type(yin_open_break_days) is not int or not 1 <= yin_open_break_days <= 10:
        raise ValueError("yin_open_break_days 必须在 1..10 之间")
    if type(ma10_break_days) is not int or not 1 <= ma10_break_days <= 10:
        raise ValueError("ma10_break_days 必须在 1..10 之间")
    if type(archive_retention_days) is not int or not 1 <= archive_retention_days <= 260:
        raise ValueError("archive_retention_days 必须在 1..260 之间")
    return {
        "max_track_days": max_track_days,
        "extended_max_days": extended_max_days,
        "yin_open_break_days": yin_open_break_days,
        "ma10_break_days": ma10_break_days,
        "include_variants": bool(include_variants),
        "archive_retention_days": archive_retention_days,
    }


def safe_float(raw: Any) -> float | None:
    if isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def positive_float(raw: Any) -> float | None:
    val = safe_float(raw)
    return val if (val is not None and val > 0) else None


def valid_ohlc(bar: dict[str, Any] | None) -> bool:
    if not isinstance(bar, dict):
        return False
    o = positive_float(bar.get("open"))
    h = positive_float(bar.get("high"))
    l = positive_float(bar.get("low"))
    c = positive_float(bar.get("close"))
    v = positive_float(bar.get("vol"))
    if any(x is None for x in (o, h, l, c, v)):
        return False
    assert o and h and l and c
    return l <= min(o, c) + EPS and max(o, c) <= h + EPS


def missing_levels_map() -> dict[str, dict[str, Any]]:
    return {
        k: {"price": None, "raw": None, "status": "missing", "dist_pct": None}
        for k in LEVEL_KEYS
    }


def compute_qfq_ma(
    recent_valid_pairs: list[tuple[float, float]],
    cur_adj_factor: float | None,
    window: int,
    *,
    has_unexplained_gap: bool = False,
) -> float | None:
    """按前复权收盘价计算 N 日均线（归一至当前观察日复权因子）。"""
    cur_af = positive_float(cur_adj_factor)
    if has_unexplained_gap or cur_af is None or len(recent_valid_pairs) < window:
        return None
    slice_pairs = recent_valid_pairs[-window:]
    total = 0.0
    for close_val, af_val in slice_pairs:
        c = positive_float(close_val)
        af = positive_float(af_val)
        if c is None or af is None:
            return None
        qfq_close = c * (af / cur_af)
        if not math.isfinite(qfq_close) or qfq_close <= 0:
            return None
        total += qfq_close
    return total / window


def evaluate_level_status(
    bar: dict[str, Any] | None,
    level_price: float | None,
    *,
    is_t0: bool = False,
) -> dict[str, Any]:
    """判定单条关键位在观察日的守破状态（未舍入精确比较）。

    优先级：
    1. `close < lvl` -> `below`（收盘跌破）
    2. `abs(close - lvl) <= EPS` -> `at`（收盘贴线）
    3. 非 T+0 且 `low <= lvl` -> `intraday_touch_hold`（盘中回踩触及/下穿后收盘收回上方）
    4. 其余 -> `above`（全天在上方）
    """
    lvl = positive_float(level_price)
    if lvl is None or not valid_ohlc(bar):
        return {"price": None, "raw": None, "status": "missing", "dist_pct": None}
    assert bar is not None
    close = float(bar["close"])
    low = float(bar["low"])
    dist_pct = round((close - lvl) / lvl * 100.0, 2)
    if close < lvl - EPS:
        status = "below"
    elif abs(close - lvl) <= EPS:
        status = "at"
    elif not is_t0 and low <= lvl + EPS:
        status = "intraday_touch_hold"
    else:
        status = "above"
    return {
        "price": round(lvl, 2),
        "raw": round(lvl, 6),
        "status": status,
        "dist_pct": dist_pct,
    }


def compute_levels_for_day(
    anchors: dict[str, Any],
    bar: dict[str, Any] | None,
    cur_adj_factor: float | None,
    *,
    ma5: float | None,
    ma10: float | None,
    is_t0: bool = False,
) -> dict[str, dict[str, Any]]:
    """计算五条关键位在观察日的前复权参考价与守破状态。"""
    cur_af = positive_float(cur_adj_factor)
    yin_af = positive_float(anchors.get("yin_adj_factor"))
    brk_af = positive_float(anchors.get("breakout_adj_factor"))

    yin_high = positive_float(anchors.get("yin_high"))
    yin_open = positive_float(anchors.get("yin_open"))
    brk_low = positive_float(anchors.get("breakout_low"))

    yin_ratio = (yin_af / cur_af) if (yin_af and cur_af) else None
    brk_ratio = (brk_af / cur_af) if (brk_af and cur_af) else None

    yin_high_adj = (yin_high * yin_ratio) if (yin_high and yin_ratio) else None
    yin_open_adj = (yin_open * yin_ratio) if (yin_open and yin_ratio) else None
    brk_low_adj = (brk_low * brk_ratio) if (brk_low and brk_ratio) else None

    return {
        "yin_high": evaluate_level_status(bar, yin_high_adj, is_t0=is_t0),
        "yin_open": evaluate_level_status(bar, yin_open_adj, is_t0=is_t0),
        "breakout_low": evaluate_level_status(bar, brk_low_adj, is_t0=is_t0),
        "ma5": evaluate_level_status(bar, ma5, is_t0=is_t0),
        "ma10": evaluate_level_status(bar, ma10, is_t0=is_t0),
    }


def _holds(level: dict[str, Any]) -> bool:
    return level.get("status") in ("above", "at", "intraday_touch_hold")


def _is_below(level: dict[str, Any]) -> bool:
    return level.get("status") == "below"


def _is_missing(level: dict[str, Any]) -> bool:
    return level.get("status") == "missing"


def _resolve_vol_vs_breakout(
    anchors: dict[str, Any],
    cur_vol: float,
    cur_af: float,
    cur_turnover_f: float | None,
    cur_turnover_t: float | None,
) -> tuple[float | None, str | None]:
    """返回未舍入精确量比及口径，供规则判定与展示分别使用。"""
    tr_ratio, tr_basis, _, _ = resolve_same_basis_turnover_ratio(
        anchors.get("breakout_turnover_f"),
        anchors.get("breakout_turnover_t"),
        cur_turnover_f,
        cur_turnover_t,
    )
    if tr_ratio is not None and tr_basis is not None:
        return tr_ratio, tr_basis
    brk_vol = positive_float(anchors.get("breakout_vol"))
    brk_af = positive_float(anchors.get("breakout_adj_factor"))
    if brk_vol and brk_af and abs(brk_af - cur_af) <= EPS:
        return cur_vol / brk_vol, "vol"
    return None, None


def _bar_pct_chg(bar: dict[str, Any]) -> float | None:
    c = positive_float(bar.get("close"))
    pre = positive_float(bar.get("pre_close"))
    if c is not None and pre is not None:
        return round((c - pre) / pre * 100.0, 2)
    pct = safe_float(bar.get("pct_chg"))
    return round(pct, 2) if pct is not None else None


def build_new_track_item(
    *,
    ts_code: str,
    name: str,
    board: str,
    industry: str,
    yin_date: str,
    breakout_date: str,
    signal_type: str,
    also_variant: bool,
    anchors: dict[str, Any],
    breakout_meta: dict[str, Any],
    cur_bar: dict[str, Any],
    cur_adj_factor: float,
    ma5: float | None,
    ma10: float | None,
    is_limit_up: bool | None,
    entry_origin: str = "formal_2015",
) -> dict[str, Any]:
    """在 T+0 突破确认日构建新的跟踪条目。"""
    if not valid_ohlc(cur_bar) or positive_float(cur_adj_factor) is None:
        raise ValueError(f"{breakout_date} {ts_code} 突破日行情或复权因子无效，无法入池")

    levels = compute_levels_for_day(
        anchors, cur_bar, cur_adj_factor, ma5=ma5, ma10=ma10, is_t0=True
    )
    close = float(cur_bar["close"])
    high = float(cur_bar["high"])
    low = float(cur_bar["low"])
    open_px = float(cur_bar["open"])
    pct_chg = _bar_pct_chg(cur_bar)
    cur_af = float(cur_adj_factor)

    brk_close_base = close * cur_af
    brk_high_base = high * cur_af

    events = ["new_breakout"]
    if signal_type == "variant" or also_variant:
        events.append("variant_reclaim")
    if is_limit_up is True:
        events.append("limit_up")

    signal_tags = [SIGNAL_TYPE_LABELS.get(signal_type, signal_type)]
    if signal_type == "breakout" and also_variant:
        signal_tags.append(SIGNAL_TYPE_LABELS["variant"])

    t0_log = {
        "trade_date": breakout_date,
        "open_day_age": 0,
        "trading_day_age": 0,
        "day_status": "ok",
        "open": round(open_px, 2),
        "high": round(high, 2),
        "low": round(low, 2),
        "close": round(close, 2),
        "adj_factor": round(cur_af, 6),
        "pct_chg": pct_chg,
        "cum_return_pct": 0.0,
        "drawdown_from_peak_pct": 0.0,
        "vol_vs_breakout": 1.0,
        "volume_metric": breakout_meta.get("volume_metric"),
        "is_limit_up": is_limit_up,
        "levels": levels,
        "events": events,
        "stage": "new_breakout",
    }

    return {
        "track_id": f"{ts_code}@{breakout_date}@{yin_date}",
        "ts_code": ts_code,
        "name": name,
        "board": board,
        "industry": industry,
        "signal_type": signal_type,
        "also_variant": bool(also_variant),
        "signal_tags": signal_tags,
        "entry_origin": entry_origin,
        "yin_date": yin_date,
        "breakout_date": breakout_date,
        "anchors": dict(anchors),
        "breakout_meta": dict(breakout_meta),
        "pool_status": "active",
        "stage": "new_breakout",
        "in_extended_window": False,
        "track_open_days": 0,
        "track_trading_days": 0,
        "streak_below_yin_open": 0,
        "streak_below_ma10_and_yin_high": 0,
        "ever_pullback": False,
        "pullback_doji_triggered": False,
        "first_below_seen": [],
        "peak_close_base": round(brk_close_base, 8),
        "max_high_base": round(brk_high_base, 8),
        "max_close_return_pct": 0.0,
        "max_high_return_pct": round((high / close - 1.0) * 100.0, 2),
        "max_drawdown_pct": 0.0,
        "last_valid": {
            "trade_date": breakout_date,
            "close": round(close, 2),
            "cum_return_pct": 0.0,
            "drawdown_from_peak_pct": 0.0,
        },
        "latest": {
            "trade_date": breakout_date,
            "day_status": "ok",
            "close": round(close, 2),
            "pct_chg": pct_chg,
            "cum_return_pct": 0.0,
            "max_close_return_pct": 0.0,
            "max_high_return_pct": round((high / close - 1.0) * 100.0, 2),
            "drawdown_from_peak_pct": 0.0,
            "max_drawdown_pct": 0.0,
            "vol_vs_breakout": 1.0,
            "volume_metric": breakout_meta.get("volume_metric"),
            "is_limit_up": is_limit_up,
            "levels": levels,
            "events": events,
            "stage": "new_breakout",
        },
        "exit_date": None,
        "exit_reason": None,
        "exit_detail": None,
        "daily_logs": [t0_log],
    }


def _non_ok_latest(
    updated: dict[str, Any],
    *,
    trade_date: str,
    day_status: str,
    stage: str,
) -> dict[str, Any]:
    """非正常交易日（停牌/缺行情/风控）不把昨日涨跌和五线状态伪装为当日事实。"""
    return {
        "trade_date": trade_date,
        "day_status": day_status,
        "close": None,
        "pct_chg": None,
        "cum_return_pct": None,
        "max_close_return_pct": updated.get("max_close_return_pct"),
        "max_high_return_pct": updated.get("max_high_return_pct"),
        "drawdown_from_peak_pct": None,
        "max_drawdown_pct": updated.get("max_drawdown_pct"),
        "vol_vs_breakout": None,
        "volume_metric": None,
        "is_limit_up": None,
        "levels": missing_levels_map(),
        "events": [],
        "stage": stage,
    }


def advance_track_item(
    item: dict[str, Any],
    *,
    trade_date: str,
    bar: dict[str, Any] | None,
    cur_adj_factor: float | None,
    ma5: float | None,
    ma10: float | None,
    is_limit_up: bool | None,
    cur_turnover_f: float | None,
    cur_turnover_t: float | None,
    suspended: bool = False,
    risk_reason: str | None = None,
    params: dict[str, Any] | None = None,
    current_name: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """按严格下一开放日推进单只活跃跟踪标的（纯函数，不修改入参）。

    返回 `(updated_item, gap_or_none)`。
    """
    cfg = default_params(**(params or {}))
    updated = copy.deepcopy(item)
    if updated.get("pool_status") != "active":
        return updated, None

    if current_name and str(current_name).strip():
        updated["name"] = str(current_name).strip()

    updated["track_open_days"] = int(updated.get("track_open_days", 0)) + 1
    open_age = updated["track_open_days"]
    trading_age = int(updated.get("track_trading_days", 0))

    # 1) 风控剔除优先：当日触发 ST / 退市 / 重大立案风控立即移出
    if risk_reason:
        updated["pool_status"] = "exited"
        updated["stage"] = "exited"
        updated["exit_date"] = trade_date
        updated["exit_reason"] = "risk_excluded"
        updated["exit_detail"] = str(risk_reason)
        log = {
            "trade_date": trade_date,
            "open_day_age": open_age,
            "trading_day_age": trading_age,
            "day_status": "risk_excluded",
            "events": [],
            "stage": "exited",
            "note": str(risk_reason),
        }
        updated["daily_logs"].append(log)
        updated["latest"] = _non_ok_latest(
            updated, trade_date=trade_date, day_status="risk_excluded", stage="exited"
        )
        gap = {
            "trade_date": trade_date,
            "ts_code": updated["ts_code"],
            "name": updated["name"],
            "kind": "risk_excluded",
            "detail": str(risk_reason),
        }
        return updated, gap

    # 2) 已核实全天停牌：保持活跃、保持连续计数、不消耗有效交易日、不伪装当日五线
    if suspended and bar is None:
        log = {
            "trade_date": trade_date,
            "open_day_age": open_age,
            "trading_day_age": trading_age,
            "day_status": "suspended",
            "events": [],
            "stage": updated["stage"],
            "note": "已核实全天停牌",
        }
        updated["daily_logs"].append(log)
        updated["latest"] = _non_ok_latest(
            updated, trade_date=trade_date, day_status="suspended", stage=updated["stage"]
        )
        gap = {
            "trade_date": trade_date,
            "ts_code": updated["ts_code"],
            "name": updated["name"],
            "kind": "suspended",
            "detail": "已核实全天停牌（不计有效交易日与破位）",
        }
        return updated, gap

    # 3) 未经核实的行情或复权因子缺失/非法：fail-closed 保留阶段、清零连破计数并终止组合②首次回踩资格
    cur_af = positive_float(cur_adj_factor)
    if not valid_ohlc(bar) or cur_af is None:
        updated["streak_below_yin_open"] = 0
        updated["streak_below_ma10_and_yin_high"] = 0
        updated["pullback_doji_triggered"] = True
        log = {
            "trade_date": trade_date,
            "open_day_age": open_age,
            "trading_day_age": trading_age,
            "day_status": "missing_data",
            "events": [],
            "stage": updated["stage"],
            "note": "当日行情或复权因子缺失/非法（已重置连破计数防跨缺口误退出）",
        }
        updated["daily_logs"].append(log)
        updated["latest"] = _non_ok_latest(
            updated, trade_date=trade_date, day_status="missing_data", stage=updated["stage"]
        )
        gap = {
            "trade_date": trade_date,
            "ts_code": updated["ts_code"],
            "name": updated["name"],
            "kind": "missing_data",
            "detail": "当日行情或复权因子缺失/非法，保留上一阶段并重置连破计数",
        }
        return updated, gap

    # 4) 正常有效交易日推进
    assert bar is not None
    updated["track_trading_days"] = trading_age + 1
    trading_age = updated["track_trading_days"]

    anchors = updated["anchors"]
    levels = compute_levels_for_day(
        anchors, bar, cur_af, ma5=ma5, ma10=ma10, is_t0=False
    )

    close = float(bar["close"])
    high = float(bar["high"])
    low = float(bar["low"])
    open_px = float(bar["open"])
    vol = float(bar["vol"])
    pct_chg = _bar_pct_chg(bar)

    brk_close = positive_float(anchors.get("breakout_close"))
    brk_high = positive_float(anchors.get("breakout_high"))
    brk_af = positive_float(anchors.get("breakout_adj_factor"))
    brk_close_base = (brk_close * brk_af) if (brk_close and brk_af) else None
    brk_high_base = (brk_high * brk_af) if (brk_high and brk_af) else None

    cur_close_base = close * cur_af
    cur_high_base = high * cur_af

    prev_peak_base = positive_float(updated.get("peak_close_base")) or cur_close_base
    prev_max_high_base = positive_float(updated.get("max_high_base")) or cur_high_base
    is_new_high = cur_close_base > prev_peak_base + EPS

    peak_base = max(prev_peak_base, cur_close_base)
    max_high_base = max(prev_max_high_base, cur_high_base)
    updated["peak_close_base"] = round(peak_base, 8)
    updated["max_high_base"] = round(max_high_base, 8)

    cum_return_pct = (
        round((cur_close_base / brk_close_base - 1.0) * 100.0, 2)
        if brk_close_base
        else None
    )
    max_close_return_pct = (
        round((peak_base / brk_close_base - 1.0) * 100.0, 2)
        if brk_close_base
        else None
    )
    max_high_return_pct = (
        round((max_high_base / brk_close_base - 1.0) * 100.0, 2)
        if brk_close_base
        else None
    )
    drawdown_from_peak_pct = round((cur_close_base / peak_base - 1.0) * 100.0, 2)
    prev_max_dd = safe_float(updated.get("max_drawdown_pct"))
    max_drawdown_pct = (
        min(prev_max_dd, drawdown_from_peak_pct)
        if prev_max_dd is not None
        else drawdown_from_peak_pct
    )

    updated["max_close_return_pct"] = max_close_return_pct
    updated["max_high_return_pct"] = max_high_return_pct
    updated["max_drawdown_pct"] = round(max_drawdown_pct, 2)
    updated["last_valid"] = {
        "trade_date": trade_date,
        "close": round(close, 2),
        "cum_return_pct": cum_return_pct,
        "drawdown_from_peak_pct": drawdown_from_peak_pct,
    }

    vol_ratio_raw, vol_metric = _resolve_vol_vs_breakout(
        anchors, vol, cur_af, cur_turnover_f, cur_turnover_t
    )
    vol_vs_breakout = round(vol_ratio_raw, 2) if vol_ratio_raw is not None else None
    is_shrink_vs_breakout = vol_ratio_raw is not None and vol_ratio_raw < 1.0 - EPS

    # 组合②缩量回踩十字星：严格对齐原课程卡片口径（标准突破 + 涨停突破 + 缩量突破 + 5日内首次触发）
    pullback_doji_hit = False
    meta = updated.get("breakout_meta") or {}
    combo2_eligible = (
        updated.get("signal_type") == "breakout"
        and meta.get("is_limit_up") is True
        and meta.get("is_shrink_vol") is True
        and not updated.get("pullback_doji_triggered")
        and open_age <= 5
    )
    yin_high = positive_float(anchors.get("yin_high"))
    yin_close = positive_float(anchors.get("yin_close"))
    yin_af = positive_float(anchors.get("yin_adj_factor"))
    brk_vol = positive_float(anchors.get("breakout_vol"))
    if combo2_eligible and yin_high and yin_close and yin_af and brk_af and brk_vol:
        ev_doji = evaluate_yin_pullback_doji(
            bar,
            yin_high,
            yin_close,
            brk_vol,
            adj_ratio=yin_af / cur_af,
            breakout_adj_ratio=brk_af / cur_af,
            breakout_close=brk_close,
            breakout_turnover_f=anchors.get("breakout_turnover_f"),
            breakout_turnover_t=anchors.get("breakout_turnover_t"),
            cur_turnover_f=cur_turnover_f,
            cur_turnover_t=cur_turnover_t,
            require_pullback=True,
            is_intraday_cumulative=False,
        )
        pullback_doji_hit = ev_doji.get("state") == "ok" and bool(ev_doji.get("passed"))
        if pullback_doji_hit:
            updated["pullback_doji_triggered"] = True

    # 更新连续跌破计数：缺失不累计、任一否定条件立即清零（杜绝跨缺口合并非连续破位）
    if _is_below(levels["yin_open"]):
        updated["streak_below_yin_open"] = int(updated.get("streak_below_yin_open", 0)) + 1
    else:
        updated["streak_below_yin_open"] = 0

    if _is_below(levels["ma10"]) and _is_below(levels["yin_high"]):
        updated["streak_below_ma10_and_yin_high"] = (
            int(updated.get("streak_below_ma10_and_yin_high", 0)) + 1
        )
    else:
        updated["streak_below_ma10_and_yin_high"] = 0

    # 客观事件集合
    events: list[str] = []
    if is_limit_up is True:
        events.append("limit_up")
    if is_new_high:
        events.append("new_high")
    if pullback_doji_hit:
        events.append("pullback_doji")

    touched_support = (
        levels["yin_high"]["status"] == "intraday_touch_hold"
        or levels["ma5"]["status"] == "intraday_touch_hold"
    )
    if (
        is_limit_up is not True
        and _holds(levels["yin_open"])
        and is_shrink_vs_breakout
        and (touched_support or drawdown_from_peak_pct <= -2.0 + EPS)
    ):
        events.append("pullback_hold")

    # 首次跌破五线事件
    first_seen = set(updated.get("first_below_seen") or [])
    for key in LEVEL_KEYS:
        if _is_below(levels[key]) and key not in first_seen:
            first_seen.add(key)
            events.append(f"first_below_{key}")
    updated["first_below_seen"] = sorted(first_seen)

    # 二次启动：此前经历过回踩/走弱，当日收阳且双均线均已知守住，突破突破日高点或守住阴高且涨幅>3%
    is_yang = close > open_px + EPS
    ma_both_known = not _is_missing(levels["ma5"]) and not _is_missing(levels["ma10"])
    broke_brk_high = brk_high_base is not None and cur_close_base > brk_high_base + EPS
    strong_reclaim = (
        _holds(levels["yin_high"])
        and _holds(levels["ma5"])
        and pct_chg is not None
        and pct_chg > 3.0 + EPS
    )
    if (
        updated.get("ever_pullback")
        and is_yang
        and ma_both_known
        and _holds(levels["ma5"])
        and _holds(levels["ma10"])
        and (broke_brk_high or strong_reclaim)
    ):
        events.append("relaunch")

    # 阶段判定 [判断]：单缺或双缺均线均不得判强/二次启动/回踩蓄势，仅在明确破位时标走弱预警
    if "relaunch" in events:
        stage = "relaunch"
    elif (
        _is_below(levels["yin_open"])
        or _is_below(levels["breakout_low"])
        or _is_below(levels["ma10"])
    ):
        stage = "weak_warning"
    elif not ma_both_known:
        stage = "weak_warning" if (_is_below(levels["yin_high"]) or _is_below(levels["ma5"])) else "unverified"
    elif (
        _holds(levels["yin_high"])
        and _holds(levels["ma5"])
        and _holds(levels["ma10"])
        and (is_limit_up is True or is_new_high or (pct_chg is not None and pct_chg >= 0.0))
    ):
        stage = "strong_trend"
    elif (
        _holds(levels["yin_open"])
        and _holds(levels["ma10"])
        and (
            _holds(levels["yin_high"])
            or "pullback_doji" in events
            or "pullback_hold" in events
        )
    ):
        stage = "pullback_watch"
    elif _is_below(levels["yin_high"]) or _is_below(levels["ma5"]):
        stage = "weak_warning"
    else:
        stage = "pullback_watch"

    if stage == "relaunch":
        updated["ever_pullback"] = False
    elif stage in ("pullback_watch", "weak_warning"):
        updated["ever_pullback"] = True

    # 退出条件判定（按优先级）
    exit_reason: str | None = None
    exit_detail: str | None = None
    gap: dict[str, Any] | None = None

    if updated["streak_below_yin_open"] >= cfg["yin_open_break_days"]:
        exit_reason = "lost_yin_open_2d"
        exit_detail = f"连续 {updated['streak_below_yin_open']} 个有效交易日收盘低于大阴线实体上沿"
    elif updated["streak_below_ma10_and_yin_high"] >= cfg["ma10_break_days"]:
        exit_reason = "lost_ma10_below_yin_high_2d"
        exit_detail = f"连续 {updated['streak_below_ma10_and_yin_high']} 个有效交易日收盘同时低于MA10与大阴最高价"
    elif trading_age >= cfg["extended_max_days"]:
        exit_reason = "expired_extended"
        exit_detail = f"已达强势顺延上限 {cfg['extended_max_days']} 个有效交易日"
    elif trading_age >= cfg["max_track_days"]:
        # 只要已明确跌破任一顺延守线（MA10 或阴高），即使另一条线缺失也立即退出
        if _is_below(levels["ma10"]) or _is_below(levels["yin_high"]):
            if updated.get("in_extended_window"):
                exit_reason = "extended_lost_ma10"
                exit_detail = "强势顺延期间收盘跌破 MA10 或大阴线最高价"
            else:
                exit_reason = "expired"
                exit_detail = f"满 {cfg['max_track_days']} 个有效交易日且未同时站稳大阴最高价与MA10"
        elif _is_missing(levels["ma10"]) or _is_missing(levels["yin_high"]):
            gap = {
                "trade_date": trade_date,
                "ts_code": updated["ts_code"],
                "name": updated["name"],
                "kind": "expiry_deferred_missing_level",
                "detail": "到期/顺延核验日 MA10 或大阴最高价待核，暂缓到期判定",
            }
        elif _holds(levels["yin_high"]) and _holds(levels["ma10"]):
            if not updated.get("in_extended_window"):
                updated["in_extended_window"] = True
                events.append("extended_hold")

    if exit_reason is not None:
        updated["pool_status"] = "exited"
        updated["stage"] = "exited"
        updated["exit_date"] = trade_date
        updated["exit_reason"] = exit_reason
        updated["exit_detail"] = exit_detail
    else:
        updated["stage"] = stage

    day_log = {
        "trade_date": trade_date,
        "open_day_age": open_age,
        "trading_day_age": trading_age,
        "day_status": "ok",
        "open": round(open_px, 2),
        "high": round(high, 2),
        "low": round(low, 2),
        "close": round(close, 2),
        "adj_factor": round(cur_af, 6),
        "pct_chg": pct_chg,
        "cum_return_pct": cum_return_pct,
        "drawdown_from_peak_pct": drawdown_from_peak_pct,
        "vol_vs_breakout": vol_vs_breakout,
        "volume_metric": vol_metric,
        "is_limit_up": is_limit_up,
        "levels": levels,
        "events": events,
        "stage": updated["stage"],
    }
    updated["daily_logs"].append(day_log)
    updated["latest"] = {
        "trade_date": trade_date,
        "day_status": "ok",
        "close": round(close, 2),
        "pct_chg": pct_chg,
        "cum_return_pct": cum_return_pct,
        "max_close_return_pct": max_close_return_pct,
        "max_high_return_pct": max_high_return_pct,
        "drawdown_from_peak_pct": drawdown_from_peak_pct,
        "max_drawdown_pct": round(max_drawdown_pct, 2),
        "vol_vs_breakout": vol_vs_breakout,
        "volume_metric": vol_metric,
        "is_limit_up": is_limit_up,
        "levels": levels,
        "events": events,
        "stage": updated["stage"],
    }

    if gap is None and any(_is_missing(levels[k]) for k in LEVEL_KEYS):
        missing_keys = [LEVEL_LABELS[k] for k in LEVEL_KEYS if _is_missing(levels[k])]
        gap = {
            "trade_date": trade_date,
            "ts_code": updated["ts_code"],
            "name": updated["name"],
            "kind": "partial_levels",
            "detail": f"部分关键位待核：{'、'.join(missing_keys)}",
        }
    return updated, gap


def mark_superseded(
    item: dict[str, Any],
    *,
    trade_date: str,
    new_track_id: str,
    bar: dict[str, Any] | None = None,
    cur_adj_factor: float | None = None,
    ma5: float | None = None,
    ma10: float | None = None,
    is_limit_up: bool | None = None,
) -> dict[str, Any]:
    """同股出现新的大阴线突破时，用单条当日日志将旧活跃跟踪条目归档为 superseded。"""
    updated = copy.deepcopy(item)
    open_age = int(updated.get("track_open_days", 0)) + 1
    trading_age = int(updated.get("track_trading_days", 0))
    updated["track_open_days"] = open_age
    updated["pool_status"] = "exited"
    updated["stage"] = "exited"
    updated["exit_date"] = trade_date
    updated["exit_reason"] = "superseded"
    updated["exit_detail"] = f"被新突破 {new_track_id} 替换"

    cur_af = positive_float(cur_adj_factor)
    if valid_ohlc(bar) and cur_af is not None:
        assert bar is not None
        trading_age += 1
        updated["track_trading_days"] = trading_age
        close = float(bar["close"])
        high = float(bar["high"])
        low = float(bar["low"])
        open_px = float(bar["open"])
        pct_chg = _bar_pct_chg(bar)
        anchors = updated["anchors"]
        brk_close = positive_float(anchors.get("breakout_close"))
        brk_af = positive_float(anchors.get("breakout_adj_factor"))
        brk_close_base = (brk_close * brk_af) if (brk_close and brk_af) else None
        cur_close_base = close * cur_af
        cur_high_base = high * cur_af
        peak_base = max(positive_float(updated.get("peak_close_base")) or cur_close_base, cur_close_base)
        max_high_base = max(positive_float(updated.get("max_high_base")) or cur_high_base, cur_high_base)
        updated["peak_close_base"] = round(peak_base, 8)
        updated["max_high_base"] = round(max_high_base, 8)
        cum_ret = round((cur_close_base / brk_close_base - 1.0) * 100.0, 2) if brk_close_base else None
        max_close_ret = round((peak_base / brk_close_base - 1.0) * 100.0, 2) if brk_close_base else None
        max_high_ret = round((max_high_base / brk_close_base - 1.0) * 100.0, 2) if brk_close_base else None
        dd_from_peak = round((cur_close_base / peak_base - 1.0) * 100.0, 2)
        prev_dd = safe_float(updated.get("max_drawdown_pct"))
        max_dd = round(min(prev_dd, dd_from_peak) if prev_dd is not None else dd_from_peak, 2)
        updated["max_close_return_pct"] = max_close_ret
        updated["max_high_return_pct"] = max_high_ret
        updated["max_drawdown_pct"] = max_dd
        updated["last_valid"] = {
            "trade_date": trade_date,
            "close": round(close, 2),
            "cum_return_pct": cum_ret,
            "drawdown_from_peak_pct": dd_from_peak,
        }
        levels = compute_levels_for_day(anchors, bar, cur_af, ma5=ma5, ma10=ma10, is_t0=False)
        log = {
            "trade_date": trade_date,
            "open_day_age": open_age,
            "trading_day_age": trading_age,
            "day_status": "superseded",
            "open": round(open_px, 2),
            "high": round(high, 2),
            "low": round(low, 2),
            "close": round(close, 2),
            "adj_factor": round(cur_af, 6),
            "pct_chg": pct_chg,
            "cum_return_pct": cum_ret,
            "drawdown_from_peak_pct": dd_from_peak,
            "is_limit_up": is_limit_up,
            "levels": levels,
            "events": [],
            "stage": "exited",
            "note": updated["exit_detail"],
        }
        updated["daily_logs"].append(log)
        updated["latest"] = {
            "trade_date": trade_date,
            "day_status": "superseded",
            "close": round(close, 2),
            "pct_chg": pct_chg,
            "cum_return_pct": cum_ret,
            "max_close_return_pct": max_close_ret,
            "max_high_return_pct": max_high_ret,
            "drawdown_from_peak_pct": dd_from_peak,
            "max_drawdown_pct": max_dd,
            "vol_vs_breakout": None,
            "volume_metric": None,
            "is_limit_up": is_limit_up,
            "levels": levels,
            "events": [],
            "stage": "exited",
        }
    else:
        updated["daily_logs"].append(
            {
                "trade_date": trade_date,
                "open_day_age": open_age,
                "trading_day_age": trading_age,
                "day_status": "superseded",
                "events": [],
                "stage": "exited",
                "note": updated["exit_detail"],
            }
        )
        updated["latest"] = _non_ok_latest(
            updated, trade_date=trade_date, day_status="superseded", stage="exited"
        )
    return updated
