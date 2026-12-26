"""MACD + CYQ 与 20cm 振幅的历史回看。按交易日复用扫描规则。"""
from __future__ import annotations

import statistics
from typing import Any

from utils.course_models import (
    DEFAULT_DIF_LOOKBACK,
    FIRST_WAVE_PARAMS,
    DEFAULT_MA_WINDOWS,
    DEFAULT_MAX_CONC_70,
    DEFAULT_MAX_DROP_20CM,
    DEFAULT_MIN_AMPLITUDE_20CM,
    DEFAULT_MIN_PROFIT_RATIO,
)


def _metric_stats(values: list[float]) -> dict[str, float | int | None]:
    if not values:
        return {"count": 0, "mean": None, "median": None, "min": None, "max": None}
    return {
        "count": len(values),
        "mean": round(sum(values) / len(values), 2),
        "median": round(statistics.median(values), 2),
        "min": round(min(values), 2),
        "max": round(max(values), 2),
    }


def _coverage(days, missing):
    failed = sum(r["status"] == "source_failed" for r in days)
    partial = sum(r["status"] == "partial" for r in days)
    status = "partial" if failed or partial or missing else "complete"
    if failed == len(days):
        status = "source_failed"
    return dict(status=status, failed_days=failed, partial_days=partial, missing_outcomes=missing)


def backtest_20cm_amplitude(
    tushare_provider: Any,
    *,
    end_date: str,
    days: int = 10,
    min_amplitude: float = DEFAULT_MIN_AMPLITUDE_20CM,
    max_drop: float = DEFAULT_MAX_DROP_20CM,
    max_gain: float | None = None,
    exclude_limit_up: bool = True,
) -> dict[str, Any]:
    """对最近 `days` 个有次日收盘结果的观察日做模式二只读事实回看（T 日涨停 → T+1 命中 → T+2 反馈）。"""
    # 原扫描模块也导出回测入口，调用时再取扫描函数，避免初始化相互依赖。
    from services.course_model_scanner import (
        _comparable, _quotes_by_code, _safe_float, resolve_open_dates_ending_at, scan_20cm_amplitude,
    )

    if days < 1 or days > 60:
        raise ValueError("days 必须在 1..60 之间")
    # 需要 days + 2 个连续开放日：每个观察日 i 需要 prev=i-1、signal=i、outcome=i+1
    open_days, cal_map = resolve_open_dates_ending_at(tushare_provider, end_date, days + 2)
    daily_cache: dict[str, dict[str, dict[str, Any]]] = {}

    def _get_daily_map(d: str) -> dict[str, dict[str, Any]]:
        if d not in daily_cache:
            res = tushare_provider.get_market_daily_quotes(d)
            daily_cache[d] = _quotes_by_code(res.data, d) if (res.success and res.data) else {}
        return daily_cache[d]

    samples: list[dict[str, Any]] = []
    day_reports: list[dict[str, Any]] = []
    for idx in range(1, len(open_days) - 1):
        prev_day = open_days[idx - 1]
        sig_day = open_days[idx]
        out_day = open_days[idx + 1]
        rep = scan_20cm_amplitude(
            tushare_provider,
            sig_day,
            mode="post",
            prev_trade_date=prev_day,
            min_amplitude=min_amplitude,
            max_drop=max_drop,
            max_gain=max_gain,
            exclude_limit_up=exclude_limit_up,
            cal_map=cal_map,
        )
        out_map = _get_daily_map(out_day)
        day_hits = 0
        for hit in rep.get("hits") or []:
            day_hits += 1
            out_bar = out_map.get(hit["ts_code"])
            entry = hit["price"]
            outcome: dict[str, Any] = {"outcome_date": out_day, "available": False}
            if _comparable(out_bar, entry):
                o_open = _safe_float(out_bar.get("open"))
                o_high = _safe_float(out_bar.get("high"))
                o_low = _safe_float(out_bar.get("low"))
                o_close = _safe_float(out_bar.get("close"))
                if all(v is not None and v > 0 for v in (o_open, o_high, o_low, o_close)):
                    assert o_open and o_high and o_low and o_close
                    open_pct = round((o_open - entry) / entry * 100.0, 2)
                    high_pct = round((o_high - entry) / entry * 100.0, 2)
                    low_pct = round((o_low - entry) / entry * 100.0, 2)
                    close_pct = round((o_close - entry) / entry * 100.0, 2)
                    outcome = {
                        "outcome_date": out_day,
                        "available": True,
                        "open_pct": open_pct,
                        "high_pct": high_pct,
                        "low_pct": low_pct,
                        "close_pct": close_pct,
                        "hit_up_3pct": o_high >= entry * 1.03 - 1e-9,
                        "hit_stop_5pct": o_low <= entry * 0.95 + 1e-9,
                        "close_below_3pct": o_close <= entry * 0.97 + 1e-9,
                    }
            samples.append({
                "signal_date": sig_day,
                "prev_limit_up_date": prev_day,
                "ts_code": hit["ts_code"],
                "name": hit["name"],
                "signal_pct_chg": hit["pct_chg"],
                "signal_amplitude_pct": hit["amplitude_pct"],
                "tight_close": hit["tight_close"],
                "outcome": outcome,
            })
        day_reports.append({
            "signal_date": sig_day,
            "prev_date": prev_day,
            "outcome_date": out_day,
            "status": rep["status"],
            "hit_count": day_hits if rep["status"] != "source_failed" else None,
            "error": rep.get("error"),
        })

    def _summarize_group(group_samples: list[dict[str, Any]]) -> dict[str, Any]:
        g_valid = [s["outcome"] for s in group_samples if s["outcome"].get("available")]
        gn = len(g_valid)
        return {
            "total_hits": len(group_samples),
            "outcome_available": gn,
            "hit_up_3pct_count": sum(1 for o in g_valid if o["hit_up_3pct"]),
            "hit_up_3pct_rate": round(sum(1 for o in g_valid if o["hit_up_3pct"]) / gn * 100.0, 1) if gn else None,
            "positive_close_rate": round(sum(1 for o in g_valid if o["close_pct"] > 0) / gn * 100.0, 1) if gn else None,
            "hit_stop_5pct_rate": round(sum(1 for o in g_valid if o["hit_stop_5pct"]) / gn * 100.0, 1) if gn else None,
            "next_high_pct": _metric_stats([o["high_pct"] for o in g_valid]),
            "next_close_pct": _metric_stats([o["close_pct"] for o in g_valid]),
            "next_low_pct": _metric_stats([o["low_pct"] for o in g_valid]),
        }

    overall_summary = _summarize_group(samples)
    tight_summary = _summarize_group([s for s in samples if s.get("tight_close")])
    return {
        **_coverage(day_reports, len(samples) - overall_summary["outcome_available"]),
        "schema": "course-model-backtest-amp-20cm-v1",
        "model": "amp-20cm",
        "window": {
            "start_signal_date": open_days[1],
            "end_signal_date": open_days[-2],
            "last_outcome_date": open_days[-1],
            "signal_days": days,
        },
        "summary": {
            **overall_summary,
            "total_hits": len(samples) if any(r["hit_count"] is not None for r in day_reports) else None,
            "tight_close_subgroup": tight_summary,
        },
        "days": day_reports,
        "samples": samples,
    }


def backtest_macd_cyq_limit_up(
    tushare_provider: Any,
    *,
    end_date: str,
    days: int = 5,
    dif_lookback: int = DEFAULT_DIF_LOOKBACK,
    ma_windows: tuple[int, ...] = DEFAULT_MA_WINDOWS,
    min_profit_ratio: float = DEFAULT_MIN_PROFIT_RATIO,
    max_conc_70: float = DEFAULT_MAX_CONC_70,
    require_dense: bool = False,
    lookback_calendar_days: int = 210,
    turnover_mode: str = "free",
    decay: float = 1.0,
) -> dict[str, Any]:
    """对最近 `days` 个有 T+1 / T+2 收盘结果的交易日做模式一只读事实回看。"""
    from services.course_model_scanner import (
        _comparable, _quotes_by_code, _safe_float, resolve_open_dates_ending_at, scan_macd_cyq_limit_up,
    )

    if days < 1 or days > 30:
        raise ValueError("days 必须在 1..30 之间")
    open_days, _ = resolve_open_dates_ending_at(tushare_provider, end_date, days + 2)
    daily_cache: dict[str, dict[str, dict[str, Any]]] = {}

    def _get_daily_map(d: str) -> dict[str, dict[str, Any]]:
        if d not in daily_cache:
            res = tushare_provider.get_market_daily_quotes(d)
            daily_cache[d] = _quotes_by_code(res.data, d) if (res.success and res.data) else {}
        return daily_cache[d]

    samples: list[dict[str, Any]] = []
    day_reports: list[dict[str, Any]] = []
    for idx in range(0, days):
        sig_day = open_days[idx]
        t1_day = open_days[idx + 1]
        t2_day = open_days[idx + 2]
        rep = scan_macd_cyq_limit_up(
            tushare_provider,
            sig_day,
            dif_lookback=dif_lookback,
            ma_windows=ma_windows,
            min_profit_ratio=min_profit_ratio,
            max_conc_70=max_conc_70,
            require_dense=require_dense,
            lookback_calendar_days=lookback_calendar_days,
            turnover_mode=turnover_mode,
            decay=decay,
        )
        t1_map = _get_daily_map(t1_day)
        t2_map = _get_daily_map(t2_day)
        for hit in rep.get("hits") or []:
            t1_bar = t1_map.get(hit["ts_code"])
            t2_bar = t2_map.get(hit["ts_code"])
            entry = hit["close"]
            t1_out: dict[str, Any] = {"date": t1_day, "available": False}
            if _comparable(t1_bar, entry):
                o = _safe_float(t1_bar.get("open"))
                h = _safe_float(t1_bar.get("high"))
                l = _safe_float(t1_bar.get("low"))
                c = _safe_float(t1_bar.get("close"))
                if all(v is not None and v > 0 for v in (o, h, l, c)):
                    assert o and h and l and c
                    t1_out = {
                        "date": t1_day,
                        "available": True,
                        "open_pct": round((o - entry) / entry * 100.0, 2),
                        "high_pct": round((h - entry) / entry * 100.0, 2),
                        "close_pct": round((c - entry) / entry * 100.0, 2),
                        "broke_open_minus_3pct": l < o * 0.97,
                        "close_vs_open_pct": round((c - o) / o * 100.0, 2),
                    }
            t2_out: dict[str, Any] = {"date": t2_day, "available": False}
            if t1_out.get("available") and _comparable(t2_bar, _safe_float(t1_bar["close"])):
                t1_open = _safe_float(t1_bar.get("open")) if t1_bar else None
                h2 = _safe_float(t2_bar.get("high"))
                c2 = _safe_float(t2_bar.get("close"))
                if t1_open and h2 and c2:
                    t2_out = {
                        "date": t2_day,
                        "available": True,
                        "high_vs_t1_open_pct": round((h2 - t1_open) / t1_open * 100.0, 2),
                        "close_vs_t1_open_pct": round((c2 - t1_open) / t1_open * 100.0, 2),
                    }
            samples.append({
                "signal_date": sig_day,
                "ts_code": hit["ts_code"],
                "name": hit["name"],
                "board": hit["board"],
                "limit_times": hit["limit_times"],
                "early_seal": hit["early_seal"],
                "profit_ratio_pct": hit["cyq"]["profit_ratio_pct"],
                "concentration_70_pct": hit["cyq"]["concentration_70_pct"],
                "t1": t1_out,
                "t2": t2_out,
            })
        day_reports.append({
            "signal_date": sig_day,
            "t1_date": t1_day,
            "t2_date": t2_day,
            "status": rep["status"],
            "hit_count": rep["summary"].get("hit_count"),
            "error": rep.get("error"),
            "error_count": len(rep.get("errors") or []),
        })

    t1_valid = [s["t1"] for s in samples if s["t1"].get("available")]
    t2_valid = [s["t2"] for s in samples if s["t2"].get("available")]
    n1 = len(t1_valid)
    n2 = len(t2_valid)
    return {
        **_coverage(day_reports, 2 * len(samples) - n1 - n2),
        "schema": "course-model-backtest-macd-cyq-v1",
        "params": {"first_wave": dict(FIRST_WAVE_PARAMS), "dif_lookback": dif_lookback},
        "model": "macd-cyq",
        "window": {
            "start_signal_date": open_days[0],
            "end_signal_date": open_days[days - 1],
            "last_outcome_date": open_days[-1],
            "signal_days": days,
        },
        "summary": {
            "total_hits": len(samples) if any(r["hit_count"] is not None for r in day_reports) else None,
            "t1_available": n1,
            "t1_positive_open_rate": round(sum(1 for x in t1_valid if x["open_pct"] > 0) / n1 * 100.0, 1) if n1 else None,
            "t1_open_pct": _metric_stats([x["open_pct"] for x in t1_valid]),
            "t1_high_pct": _metric_stats([x["high_pct"] for x in t1_valid]),
            "t1_close_pct": _metric_stats([x["close_pct"] for x in t1_valid]),
            "t2_available": n2,
            "t2_high_vs_t1_open_pct": _metric_stats([x["high_vs_t1_open_pct"] for x in t2_valid]),
            "t2_close_vs_t1_open_pct": _metric_stats([x["close_vs_t1_open_pct"] for x in t2_valid]),
            "t2_positive_high_rate": round(sum(1 for x in t2_valid if x["high_vs_t1_open_pct"] > 0) / n2 * 100.0, 1) if n2 else None,
        },
        "days": day_reports,
        "samples": samples,
    }
