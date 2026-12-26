"""鞠磊 2025-05-06 线下课程第一期数据监控与历史验证服务（只读分析 + 可选本地原子归档）。

覆盖范围：
- 模式一 `macd-cyq`：T 日涨停股（剔 ST/退市/北交所）中，前复权日线满足
  ① DIF 与收盘价双突破且此前 20 根日 K 均未突破、② 均线多头排列、③ CYQ 获利比例 >= 95% 且主峰位于现价下方。
- 模式二 `amp-20cm`：T 日 20cm（300/301/688/689）非一字涨停股，在 T+1 日满足
  ① 振幅 > 8%、② 跌幅 < 5%（涨跌幅 > -5%）、③ 默认排除已封 20cm 连板。
  同时支持 `post`（T+1 日线复盘/历史）与 `live`（T+1 盘中实时快照 + 新鲜度守卫）两种模式。
- 历史只读回看 `backtest`：基于严格交易日历对近期区间命中样本做次日/隔日 OHLC `[事实]` 表现统计。

合规与红线：
- 纯只读分析与可选本地归档，不写 SQLite 业务表/关注池/`TradeDraft`/`TradePlan`；
- 不新增调度或外部推送；归档强制要求 `--input-by` 并原子落 `data/reports/course-models/`；
- 缺源/缺日历/缺复权因子/陈旧行情显式 fail-closed 或 `partial/source_failed`，绝不伪装空池。
"""
from __future__ import annotations

from datetime import date as dt_date, datetime, timedelta
from functools import partial
from inspect import signature
import math
from pathlib import Path
import re
from typing import Any, Literal, NamedTuple
from zoneinfo import ZoneInfo

from services.selection_risk import SelectionRisk
from providers.adj_factor_evidence import FactorDayEvidence
from providers.tencent_provider import normalize_trade_date
from services.chip_distribution import fetch_stock_cyq_bars
from services.course_factor_check import verify_flat_window

# 保留旧入口，现有 CLI、历史信号库与离线研究可以继续按原路径导入。
from services.course_model_archive import (
    DEFAULT_ARCHIVE_ROOT,
    REPO_ROOT,
    VALID_MODELS,
    _SHA256_RE,
    _archive_stem,
    _atomic_write_text,
    _canonical_json_sha256,
    archive_course_model_report,
    load_archived_course_model_report,
)
from services.course_model_backtest import (
    _coverage,
    _metric_stats,
    backtest_20cm_amplitude,
    backtest_macd_cyq_limit_up,
)
from services.course_model_reports import (
    _fmt_bool,
    _fmt_num,
    render_20cm_amplitude_markdown,
    render_backtest_markdown,
    render_macd_cyq_intraday_markdown,
    render_macd_cyq_markdown,
)
from utils.course_models import (
    DEFAULT_DIF_LOOKBACK,
    DEFAULT_INTRADAY_STOP_DROP_PCT,
    DEFAULT_MA_WINDOWS,
    DEFAULT_MAX_CONC_70,
    DEFAULT_MAX_DROP_20CM,
    DEFAULT_MIN_AMPLITUDE_20CM,
    DEFAULT_MIN_PROFIT_RATIO,
    STRICT_MA_WINDOWS,
    VALID_INTRADAY_SLOTS,
    evaluate_20cm_amplitude,
    evaluate_cyq_structure,
    evaluate_macd_cyq_intraday,
    format_seal_time,
    is_20cm_code,
    is_early_seal_time,
    is_one_word_limit_up,
    is_st_or_delisting,
    evaluate_first_wave, first_wave_history, FIRST_WAVE_PARAMS,
)
from utils.cyq import compute_cyq
from utils.pattern import ma_alignment
from utils.realtime_quote import quote_is_fresh, shanghai_now

_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _fmt_iso_date(raw: Any) -> str:
    text = str(raw or "").strip()
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    return text


def _safe_float(raw: Any) -> float | None:
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _norm_ts_code(raw: Any) -> str:
    return str(raw or "").strip().upper()


def _comparable(bar, entry):
    # 除权日昨收与前收不在同一价格坐标，不能直接算收益。
    prev = _safe_float(bar.get("pre_close")) if bar else None
    return bool(prev and entry and entry > 0 and abs(prev - entry) < 0.005)


# ---------------------------------------------------------------------------
# 严格 SSE 交易日历核验（跨年完整校验，绝不猜测上一交易日）
# ---------------------------------------------------------------------------


def load_verified_calendar_map(
    tushare_provider: Any,
    years: set[int],
) -> dict[str, bool]:
    """拉取并验证指定自然年的上交所完整交易日历，返回 `{YYYY-MM-DD: is_open}`。"""
    cal_map: dict[str, bool] = {}
    for yr in sorted(years):
        res = tushare_provider.get_trade_calendar(f"{yr}-06-15")
        if not res.success or not res.data:
            raise RuntimeError(f"获取 {yr} 年上交所交易日历失败: {res.error or '空结果'}")
        year_dates: set[str] = set()
        for row in res.data:
            cal_day = _fmt_iso_date(row.get("cal_date") or row.get("date"))
            if not cal_day or len(cal_day) != 10:
                continue
            try:
                parsed = dt_date.fromisoformat(cal_day)
            except ValueError:
                continue
            if parsed.year != yr:
                continue
            if cal_day in year_dates or row.get("exchange", "SSE") != "SSE":
                raise RuntimeError(f"交易日历重复或交易所不符: {cal_day}")
            raw_open = row.get("is_open")
            if raw_open not in (0, 1, "0", "1", True, False):
                raise RuntimeError(f"{yr} 年交易日历包含非法 is_open 值: {cal_day}={raw_open!r}")
            cal_map[cal_day] = bool(int(raw_open))
            year_dates.add(cal_day)
        expected_days = 366 if (yr % 4 == 0 and (yr % 100 != 0 or yr % 400 == 0)) else 365
        if len(year_dates) != expected_days:
            raise RuntimeError(
                f"{yr} 年上交所交易日历不完整（期望 {expected_days} 天，实际 {len(year_dates)} 天）"
            )
    return cal_map


def resolve_prev_trade_date(
    tushare_provider: Any,
    trade_date: str,
    *,
    cal_map: dict[str, bool] | None = None,
) -> tuple[str, dict[str, bool]]:
    """严格基于完整 SSE 日历解析 `trade_date` 的上一开放日（且校验 `trade_date` 自身为开放日）。"""
    day_iso = normalize_trade_date(trade_date)
    if not day_iso:
        raise ValueError("trade_date 不能为空")
    d = dt_date.fromisoformat(day_iso)
    years = {d.year}
    if d.month == 1:
        years.add(d.year - 1)
    cal = cal_map if cal_map is not None else load_verified_calendar_map(tushare_provider, years)
    if day_iso not in cal:
        cal = {**cal, **load_verified_calendar_map(tushare_provider, years)}
    if not cal.get(day_iso, False):
        raise ValueError(f"{day_iso} 非上交所开放交易日")
    for delta in range(1, 30):
        cand = (d - timedelta(days=delta)).isoformat()
        if cand not in cal:
            cand_year = dt_date.fromisoformat(cand).year
            cal = {**cal, **load_verified_calendar_map(tushare_provider, {cand_year})}
        if cal.get(cand):
            return cand, cal
    raise RuntimeError(f"在 {day_iso} 前 30 自然日内未找到开放交易日")


def resolve_open_dates_ending_at(
    tushare_provider: Any,
    end_date: str,
    count: int,
    *,
    cal_map: dict[str, bool] | None = None,
) -> tuple[list[str], dict[str, bool]]:
    """返回截至 `end_date`（含，若为休市日则自动回退到最近开放日）的连续 `count` 个开放日升序列表。"""
    if count <= 0:
        raise ValueError("count 必须为正整数")
    end_iso = normalize_trade_date(end_date)
    if not end_iso:
        raise ValueError("end_date 不能为空")
    if end_iso > shanghai_now().date().isoformat():
        raise ValueError("回看截止日不能晚于上海当日")
    d = dt_date.fromisoformat(end_iso)
    approx_start = d - timedelta(days=max(count * 3 + 30, 60))
    years = set(range(approx_start.year, d.year + 1))
    cal = cal_map if cal_map is not None else load_verified_calendar_map(tushare_provider, years)
    missing_years = years - {dt_date.fromisoformat(k).year for k in cal}
    if missing_years:
        cal = {**cal, **load_verified_calendar_map(tushare_provider, missing_years)}
    open_days = sorted(k for k, v in cal.items() if v and k <= end_iso)
    if len(open_days) < count:
        raise RuntimeError(f"截至 {end_iso} 可用开放日不足 {count} 个（仅 {len(open_days)} 个）")
    return open_days[-count:], cal


def _quotes_by_code(records, day, *, kind="daily"):
    """同票重复、错日、错码或 OHLC 矛盾时整票隔离，实时日期另由新鲜度校验。"""
    out, seen = {}, set()
    for row in (records if isinstance(records, list) else []):
        if not isinstance(row, dict):
            continue
        code = _norm_ts_code(row.get("ts_code") or row.get("code"))
        alt = _norm_ts_code(row.get("code", code))
        conflict = code in seen or (alt and alt != code) or (alt and alt in seen)
        if code:
            seen.add(code)
        if alt:
            seen.add(alt)
        if conflict:
            # 交叉代码冲突时同时隔离双方身份，防止坏行污染已有正常记录
            if code:
                out.pop(code, None)
            if alt:
                out.pop(alt, None)
            continue
        if not code or (kind != "live" and _fmt_iso_date(row.get("trade_date")) != day):
            continue
        if kind == "daily" and (is_one_word_limit_up(row) is None
                                or ("price" in row and _safe_float(row["price"]) != _safe_float(row["close"]))):
            continue
        out[code] = row
    return out


def _valid_list(result, day):
    if not result.success or not isinstance(result.data, dict):
        return False
    rows = result.data.get("stocks")
    if (not isinstance(rows, list) or not rows or result.data.get("count", len(rows)) != len(rows)
            or _fmt_iso_date(result.data.get("trade_date", day)) != day):
        return False
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            return False
        code = _norm_ts_code(row.get("code") or row.get("ts_code"))
        if (not re.fullmatch(r"[0-9]{6}[.](SZ|SH|BJ)", code) or code in seen
                or _norm_ts_code(row.get("ts_code", code)) != code or not str(row.get("name") or "").strip()
                or _fmt_iso_date(row.get("trade_date", day)) != day):
            return False
        seen.add(code)
    return True


def _streak(item):
    raw = item.get("limit_times")
    if isinstance(raw, bool):
        return None
    n = _safe_float(raw)
    return int(n) if item.get("limit_times_verified", True) and n and n > 0 and n.is_integer() else None


def _matches_close(item, bar):
    close = _safe_float(item.get("close"))
    return bool(bar and close and abs(close - float(bar["close"])) < 1e-6)


def _turnover(item):
    # 旧涨停榜适配层把缺失的换手写为 0。已成交涨停股不能据此断言零换手。
    value = _safe_float(item.get("turnover_rate"))
    return value if value is not None and value > 0 else None


def _amount(bar):
    value = _safe_float(bar.get("amount"))
    return round(value / 1e5, 2) if value is not None and value >= 0 else None


# ---------------------------------------------------------------------------
# 模式一：MACD（DIF）新高 + 均线多头 + CYQ 筹码涨停扫描
# ---------------------------------------------------------------------------


class _MacdEvaluation(NamedTuple):
    state: Literal["error", "insufficient", "hit", "near_miss", "miss"]
    record: dict[str, Any]
    verification: dict[str, Any] | None = None


class _MacdSettings(NamedTuple):
    dif_lookback: int
    ma_windows: tuple[int, ...]
    min_profit_ratio: float
    max_conc_70: float
    require_dense: bool
    lookback_calendar_days: int
    turnover_mode: str
    decay: float
    max_limit_times: int | None


def _evaluate_macd_stock(
    item, daily_map, *, tushare_provider, day_iso, verifier, settings: _MacdSettings, expected_days,
) -> _MacdEvaluation:
    """单股核验。缺证据、计算失败和已核验未命中分别计数。"""
    ts_code = _norm_ts_code(item.get("code") or item.get("ts_code"))
    name = str(item.get("name") or "").strip()
    first_time_raw = str(item.get("first_time") or "").strip()
    first_time_fmt = format_seal_time(first_time_raw)
    early_seal = is_early_seal_time(first_time_raw)
    limit_times = _streak(item)
    day_quote = daily_map.get(ts_code)
    if not _matches_close(item, day_quote) or (settings.max_limit_times is not None and limit_times is None):
        return _MacdEvaluation("error", {"ts_code": ts_code, "name": name, "error": "日榜与当日日线未核对或连板次数缺失"})
    one_word = is_one_word_limit_up(day_quote)
    raw_close = float(day_quote["close"])
    amount_billion = _amount(day_quote)

    try:
        bars, cyq_meta = fetch_stock_cyq_bars(
            tushare_provider,
            ts_code,
            end_date=day_iso,
            lookback_calendar_days=settings.lookback_calendar_days,
            turnover_mode=settings.turnover_mode,
            conflict_verifier=verifier,
        )
    except Exception as exc:
        return _MacdEvaluation("error", {"ts_code": ts_code, "name": name, "error": str(exc)})

    if not bars or bars[-1]["trade_date"] != day_iso:
        latest = bars[-1]["trade_date"] if bars else "无"
        return _MacdEvaluation("error", {
            "ts_code": ts_code,
            "name": name,
            "error": f"前复权区间日线末日为 {latest}，与目标日 {day_iso} 不一致",
        })

    dates = [b["trade_date"] for b in bars]
    if (cyq_meta.get("missing_turnover_days") or dates != sorted(set(dates))
            or abs(bars[-1]["close"] - raw_close) > 0.005):
        return _MacdEvaluation("error", {"ts_code": ts_code, "name": name, "error": "换手缺日、日期重复或价格与日线不符"})
    closes = [b["close"] for b in bars]
    macd_info = evaluate_first_wave(bars, expected_days, lookback=settings.dif_lookback)
    ma_main = ma_alignment(closes, windows=settings.ma_windows)
    ma_strict = ma_alignment(closes, windows=STRICT_MA_WINDOWS)

    if macd_info["state"] != "ok" or ma_main["state"] != "ok":
        return _MacdEvaluation("insufficient", {
            "ts_code": ts_code,
            "name": name,
            "valid_bars": len(bars),
            "required_bars": len(expected_days),
            "missing_open_dates": [d for d in expected_days if d not in dates],
            "macd_state": macd_info["state"], "reason": macd_info.get("reason"),
            "ma_state": ma_main["state"],
        })

    try:
        cyq_raw = compute_cyq(bars, grid_size=300, decay=settings.decay)
    except Exception as exc:
        return _MacdEvaluation("error", {"ts_code": ts_code, "name": name, "error": f"CYQ 计算失败: {exc}"})
    cyq_eval = evaluate_cyq_structure(
        cyq_raw,
        min_profit_ratio=settings.min_profit_ratio,
        max_conc_70=settings.max_conc_70,
        require_dense=settings.require_dense,
    )
    if cyq_eval["state"] != "ok" or cyq_raw.get("skipped_days"):
        return _MacdEvaluation("insufficient", {
            "ts_code": ts_code,
            "name": name,
            "valid_bars": len(bars),
            "required_bars": len(expected_days),
            "missing_open_dates": [d for d in expected_days if d not in dates],
            "macd_state": macd_info["state"], "reason": macd_info.get("reason"),
            "ma_state": ma_main["state"],
            "cyq_state": cyq_eval["state"],
        })

    cond_macd = bool(macd_info["first_wave"])
    cond_ma = bool(ma_main["aligned"])
    cond_cyq = bool(cyq_eval["passed"])
    passed_count = int(cond_macd) + int(cond_ma) + int(cond_cyq)

    record = {
        "ts_code": ts_code,
        "name": name,
        "board": "20cm" if is_20cm_code(ts_code) else "10cm",
        "industry": str(item.get("industry") or "").strip(),
        "close": round(raw_close, 2) if raw_close is not None else None,
        "pct_chg": _safe_float(item.get("pct_chg")),
        "amount_billion": amount_billion,
        "turnover_rate": _turnover(item),
        "limit_times": limit_times,
        "limit_stat": str(item.get("limit_stat") or "").strip(),
        "first_time": first_time_fmt,
        "early_seal": early_seal,
        "is_one_word": one_word,
        "macd": macd_info,
        "ma_aligned": cond_ma,
        "ma_strict_55": ma_strict.get("aligned"),
        "ma_broken_at": ma_main.get("broken_at"),
        "cyq": cyq_eval,
        "cyq_meta": {
            "valid_days": cyq_raw["valid_days"],
            "cumulative_turnover_pct": cyq_raw["cumulative_turnover_pct"],
            "fallback_total_days": cyq_meta.get("fallback_total_days", 0),
        },
        "conditions": {
            "first_wave": cond_macd,
            "ma_aligned": cond_ma,
            "cyq_passed": cond_cyq,
        },
    }

    verification = None
    if cyq_meta.get("factor_verification"):
        verification = {
            "ts_code": ts_code, "name": name, **cyq_meta["factor_verification"],
            "conditions": record["conditions"], "hit": passed_count == 3,
        }
    if passed_count == 3:
        return _MacdEvaluation("hit", record, verification)
    if passed_count == 2:
        record["missing_condition"] = next(k for k, ok in record["conditions"].items() if not ok)
        return _MacdEvaluation("near_miss", record, verification)
    return _MacdEvaluation("miss", record, verification)


def scan_macd_cyq_limit_up(
    tushare_provider: Any,
    trade_date: str,
    *,
    dif_lookback: int = DEFAULT_DIF_LOOKBACK,
    ma_windows: tuple[int, ...] = DEFAULT_MA_WINDOWS,
    min_profit_ratio: float = DEFAULT_MIN_PROFIT_RATIO,
    max_conc_70: float = DEFAULT_MAX_CONC_70,
    require_dense: bool = False,
    lookback_calendar_days: int = 210,
    turnover_mode: str = "free",
    decay: float = 1.0,
    max_limit_times: int | None = None,
    retrospective: bool = False,
) -> dict[str, Any]:
    """扫描 T 日涨停股中满足模式一（收盘价与 DIF 双突破 + 均线多头 + CYQ 获利≥95%单峰）的标的。"""
    day_iso = normalize_trade_date(trade_date)
    if not day_iso:
        raise ValueError("trade_date 不能为空")

    settings = _MacdSettings(
        dif_lookback=dif_lookback, ma_windows=ma_windows, min_profit_ratio=min_profit_ratio,
        max_conc_70=max_conc_70, require_dense=require_dense, lookback_calendar_days=lookback_calendar_days,
        turnover_mode=turnover_mode, decay=decay, max_limit_times=max_limit_times,
    )
    params = {**settings._asdict(), "ma_windows": list(ma_windows)}

    params["first_wave"] = dict(FIRST_WAVE_PARAMS)
    limit_res = tushare_provider.get_limit_up_list(day_iso)
    calendar_error = None
    try:
        expected_days, _ = resolve_open_dates_ending_at(
            tushare_provider, day_iso, first_wave_history(dif_lookback),
        )
        if expected_days[-1] != day_iso:
            calendar_error = "目标日非开放日"
    except Exception:  # noqa: BLE001 - 日历接口异常时隔离整日，不依赖周历猜测。
        calendar_error = "突破窗口开放日历未核全"
    if calendar_error or not _valid_list(limit_res, day_iso):
        return {
            "schema": "course-model-macd-cyq-v1",
            "model": "macd-cyq",
            "trade_date": day_iso,
            "generated_at": datetime.now(_SHANGHAI).isoformat(),
            "status": "source_failed",
            "error": calendar_error or f"获取 {day_iso} 涨停名单失败: {limit_res.error or '空结果'}",
            "params": params,
            "summary": {},
            "hits": [],
            "near_misses": [],
            "insufficient": [],
            "errors": [],
        }

    # 长假可能让默认的 210 自然日短于 60 根暖机 + 60 根前高 + 20 根回查 + 今日。
    # 仅延长日历不足的默认区间，不因个股缺数改变窗口，也不放宽因子校验。
    fetch_days = lookback_calendar_days
    if lookback_calendar_days == 210 and dif_lookback == DEFAULT_DIF_LOOKBACK:
        span = dt_date.fromisoformat(day_iso) - dt_date.fromisoformat(expected_days[0])
        fetch_days = max(fetch_days, span.days)
    settings = settings._replace(lookback_calendar_days=fetch_days)
    raw_stocks = list(limit_res.data.get("stocks") or [])

    # 同步拉取当日全市场日线（1 次调用），用于标注当日是否一字板及核对未复权收盘价
    daily_res = tushare_provider.get_market_daily_quotes(day_iso)
    daily_map = _quotes_by_code(daily_res.data, day_iso) if (daily_res.success and daily_res.data) else {}
    daily_source_ok = bool(daily_res.success and daily_map)

    candidates: list[dict[str, Any]] = []
    excluded_st_or_bj = 0
    excluded_high_board = 0
    for item in raw_stocks:
        code = _norm_ts_code(item.get("code") or item.get("ts_code"))
        name = str(item.get("name") or "").strip()
        if not code or code.endswith(".BJ") or is_st_or_delisting(name):
            excluded_st_or_bj += 1
            continue
        limit_times = _streak(item)
        if max_limit_times is not None and limit_times is not None and limit_times > max_limit_times:
            excluded_high_board += 1
            continue
        candidates.append(item)

    hits: list[dict[str, Any]] = []
    near_misses: list[dict[str, Any]] = []
    insufficient: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    verifications = []
    # 独立缓存，不占用常规全市场同日核验的日期额度。
    verifier = partial(
        verify_flat_window, calendar_loader=load_verified_calendar_map, day_evidence=FactorDayEvidence(),
    ) if retrospective else None
    evaluated_count = 0

    risk = SelectionRisk(day_iso)
    candidates = risk.keep(candidates)
    for item in candidates:
        evaluation = _evaluate_macd_stock(
            item, daily_map, tushare_provider=tushare_provider, day_iso=day_iso,
            verifier=verifier, settings=settings, expected_days=expected_days,
        )
        if evaluation.state == "error":
            errors.append(evaluation.record)
            continue
        if evaluation.state == "insufficient":
            insufficient.append(evaluation.record)
            continue
        evaluated_count += 1
        if evaluation.verification is not None:
            verifications.append(evaluation.verification)
        if evaluation.state == "hit":
            hits.append(evaluation.record)
        elif evaluation.state == "near_miss":
            near_misses.append(evaluation.record)

    hits.sort(
        key=lambda r: (
            0 if r["early_seal"] is True else 1,
            0 if r["is_one_word"] is False else 1,
            -(r["cyq"]["profit_ratio_pct"] or 0.0),
            r["cyq"]["concentration_70_pct"] if r["cyq"]["concentration_70_pct"] is not None else 999.0,
            -(r["amount_billion"] or 0.0),
        )
    )
    near_misses.sort(
        key=lambda r: (
            -(r["cyq"]["profit_ratio_pct"] or 0.0),
            -(r["amount_billion"] or 0.0),
        )
    )

    if candidates and evaluated_count == 0 and errors:
        status = "source_failed"
    elif errors or insufficient or not daily_source_ok:
        status = "partial"
    elif not hits:
        status = "empty"
    else:
        status = "complete"

    return {
        "schema": "course-model-macd-cyq-v1",
        "model": "macd-cyq",
        "trade_date": day_iso,
        "generated_at": datetime.now(_SHANGHAI).isoformat(),
        "status": status,
        "params": params,
        "summary": {
            "fetch_calendar_days": fetch_days,
            "raw_limit_up_count": len(raw_stocks),
            "excluded_st_or_bj": excluded_st_or_bj,
            "excluded_high_board": excluded_high_board,
            "candidate_count": len(candidates),
            "evaluated_count": evaluated_count,
            "insufficient_count": len(insufficient),
            "error_count": len(errors),
            "hit_count": len(hits) if evaluated_count or status == "empty" else None,
            "near_miss_count": len(near_misses),
            "daily_ohlc_available": daily_source_ok,
        },
        "selection_risk": risk.audit,
        "hits": hits,
        "near_misses": near_misses[:10],
        **({"factor_verifications": verifications} if verifications else {}),
        "insufficient": insufficient,
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# 模式二：20cm 非一字涨停次日高振幅小回撤扫描（支持 post / live）
# ---------------------------------------------------------------------------


def _quote_gap(cand, quote, day_iso, *, mode, check_now, slot=None):
    """行情缺口按原模型记录。仅 MACD 盘中复核要求精确到指定分钟。"""
    identity = {"ts_code": cand["ts_code"], "name": cand.get("name", "")}
    if not quote:
        return {**identity, "reason": f"{day_iso} 行情缺失（可能停牌或接口未返回）"}
    if mode != "live":
        return None
    fresh, reason, quoted_at = quote_is_fresh(quote, check_now)
    if (not fresh or quoted_at is None or quoted_at.date().isoformat() != day_iso
            or (slot is not None and quoted_at.strftime("%H%M") != slot) or quoted_at > check_now):
        fallback = (f"实时报价与 {day_iso} 目标分钟 {slot} 不一致" if slot is not None
                    else f"实时行情日期与目标日 {day_iso} 不一致")
        return {
            **identity,
            "reason": reason or fallback,
            "quote_date": quote.get("quote_date"),
            "quote_time": quote.get("quote_time"),
        }
    return None


def _amplitude_candidates(stocks, prev_daily_map, prev_iso):
    """核对上一开放日涨停与日线，区分一字板、待评估和无法判定。"""
    prev_20cm_all: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    excluded_one_word: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    for item in stocks:
        ts_code = _norm_ts_code(item.get("code") or item.get("ts_code"))
        name = str(item.get("name") or "").strip()
        if not is_20cm_code(ts_code) or is_st_or_delisting(name):
            continue
        prev_20cm_all.append(item)
        prev_bar = prev_daily_map.get(ts_code)
        one_word = is_one_word_limit_up(prev_bar) if _matches_close(item, prev_bar) else None
        if one_word is None:
            errors.append({
                "ts_code": ts_code,
                "name": name,
                "error": f"上一交易日 {prev_iso} 缺少完整 OHLC 或收盘价冲突，无法判定是否一字板",
            })
            continue
        if one_word:
            excluded_one_word.append({
                "ts_code": ts_code,
                "name": name,
                "prev_close": _safe_float(prev_bar.get("close")) if prev_bar else None,
                "limit_times": _streak(item),
            })
            continue
        candidates.append({
            "ts_code": ts_code,
            "name": name,
            "industry": str(item.get("industry") or "").strip(),
            "prev_limit_times": _streak(item),
            "prev_first_time": format_seal_time(item.get("first_time")),
            "prev_turnover_rate": _turnover(item),
            "prev_amount_billion": _amount(prev_bar),
        })

    return prev_20cm_all, candidates, excluded_one_word, errors


def _classify_amplitude(
    candidates, quote_map, ceilings, *, day_iso, mode, check_now,
    min_amplitude, max_drop, max_gain, exclude_limit_up,
):
    hits: list[dict[str, Any]] = []
    excluded_limit_up: list[dict[str, Any]] = []
    non_hits: list[dict[str, Any]] = []
    stale_or_missing: list[dict[str, Any]] = []
    evaluated_count = 0

    for cand in candidates:
        ts_code = cand["ts_code"]
        quote = quote_map.get(ts_code)
        gap = _quote_gap(cand, quote, day_iso, mode=mode, check_now=check_now)
        if gap:
            stale_or_missing.append(gap)
            continue
        lim_row = ceilings.get(ts_code, {})
        up = _safe_float(lim_row.get("up_limit"))
        down = _safe_float(lim_row.get("down_limit"))
        if up is None or not 0 < up < 99999 or not _safe_float(quote.get("open")):
            stale_or_missing.append({"ts_code": ts_code, "name": cand["name"], "reason": "当日限价或开盘价未核实"})
            continue
        if "down_limit" in lim_row and (down is None or not 0 < down < up):
            stale_or_missing.append({"ts_code": ts_code, "name": cand["name"], "reason": "当日跌停价未核实或矛盾"})
            continue
        quote_with_limits = dict(quote, up_limit=up)
        if down is not None:
            quote_with_limits["down_limit"] = down
        ev = evaluate_20cm_amplitude(
            quote_with_limits,
            min_amplitude=min_amplitude,
            max_drop=max_drop,
            max_gain=max_gain,
            exclude_limit_up=exclude_limit_up,
        )
        if ev["state"] != "ok":
            stale_or_missing.append({
                "ts_code": ts_code,
                "name": cand["name"],
                "reason": "OHLC 或昨收缺失/非法",
            })
            continue

        evaluated_count += 1
        # Tushare daily amount 单位千元 → 亿元 (/1e5)；Sina realtime amount 单位元 → 亿元 (/1e8)
        raw_amount = _safe_float(quote.get("amount"))
        if raw_amount is not None:
            amount_billion = round(raw_amount / (1e8 if mode == "live" else 1e5), 2)
        else:
            amount_billion = None

        row = {
            **cand,
            "price": ev["price"],
            "open": ev["open"],
            "high": ev["high"],
            "low": ev["low"],
            "pre_close": ev["pre_close"],
            "pct_chg": ev["pct_chg"],
            "amplitude_pct": ev["amplitude_pct"],
            "amount_billion": amount_billion,
            "tight_close": ev["tight_close"],
            "up_limit": up,
            "hit_limit_up": ev["hit_limit_up"],
            "amp_ok": ev["amp_ok"],
            "drop_ok": ev["drop_ok"],
            "gain_ok": ev["gain_ok"],
            "ref_prices": ev["ref_prices"],
            "quote_time": str(quote.get("quote_time") or "") if mode == "live" else "收盘",
        }

        if ev["passed"]:
            hits.append(row)
        elif exclude_limit_up and ev["hit_limit_up"]:
            excluded_limit_up.append(row)
        else:
            non_hits.append(row)

    hits.sort(
        key=lambda r: (
            0 if r["tight_close"] else 1,
            -(r["amplitude_pct"] or 0.0),
            abs(r["pct_chg"] or 0.0),
        )
    )
    non_hits.sort(key=lambda r: -(r["amplitude_pct"] or 0.0))

    return hits, excluded_limit_up, non_hits, stale_or_missing, evaluated_count


def scan_20cm_amplitude(
    tushare_provider: Any,
    trade_date: str,
    *,
    mode: str = "post",
    sina_provider: Any | None = None,
    prev_trade_date: str | None = None,
    min_amplitude: float = DEFAULT_MIN_AMPLITUDE_20CM,
    max_drop: float = DEFAULT_MAX_DROP_20CM,
    max_gain: float | None = None,
    exclude_limit_up: bool = True,
    now: datetime | None = None,
    cal_map: dict[str, bool] | None = None,
) -> dict[str, Any]:
    """扫描 T 日 20cm 非一字涨停股在 T+1 日是否满足「振幅 > 8% 且 跌幅 < 5%」。"""
    if mode not in ("post", "live"):
        raise ValueError("mode 仅支持 'post'（日线复盘）或 'live'（盘中实时快照）")
    day_iso = normalize_trade_date(trade_date)
    if not day_iso:
        raise ValueError("trade_date 不能为空")

    params = {
        "mode": mode,
        "min_amplitude": min_amplitude,
        "max_drop": max_drop,
        "max_gain": max_gain,
        "exclude_limit_up": exclude_limit_up,
    }

    try:
        prev_iso, _ = resolve_prev_trade_date(tushare_provider, day_iso, cal_map=cal_map)
        if prev_trade_date is not None and normalize_trade_date(prev_trade_date) != prev_iso:
            raise ValueError(f"指定前日与上一开放日 {prev_iso} 不一致")
    except (RuntimeError, ValueError) as exc:
        return {
            "schema": "course-model-amp-20cm-v1",
            "model": "amp-20cm",
            "trade_date": day_iso,
            "prev_trade_date": None,
            "mode": mode,
            "generated_at": datetime.now(_SHANGHAI).isoformat(),
            "status": "source_failed",
            "error": f"解析严格上一开放日失败: {exc}",
            "params": params,
            "summary": {},
            "hits": [],
            "excluded_one_word": [],
            "excluded_limit_up": [],
            "non_hits": [],
            "stale_or_missing": [],
            "errors": [],
        }

    # 1) 取 T 日涨停名单与 T 日 OHLC（判定一字板所必需）
    prev_limit_res = tushare_provider.get_limit_up_list(prev_iso)
    if not _valid_list(prev_limit_res, prev_iso):
        return {
            "schema": "course-model-amp-20cm-v1",
            "model": "amp-20cm",
            "trade_date": day_iso,
            "prev_trade_date": prev_iso,
            "mode": mode,
            "generated_at": datetime.now(_SHANGHAI).isoformat(),
            "status": "source_failed",
            "error": f"获取上一交易日 {prev_iso} 涨停名单失败: {prev_limit_res.error or '空结果'}",
            "params": params,
            "summary": {},
            "hits": [],
            "excluded_one_word": [],
            "excluded_limit_up": [],
            "non_hits": [],
            "stale_or_missing": [],
            "errors": [],
        }

    prev_daily_res = tushare_provider.get_market_daily_quotes(prev_iso)
    if not prev_daily_res.success or not prev_daily_res.data:
        return {
            "schema": "course-model-amp-20cm-v1",
            "model": "amp-20cm",
            "trade_date": day_iso,
            "prev_trade_date": prev_iso,
            "mode": mode,
            "generated_at": datetime.now(_SHANGHAI).isoformat(),
            "status": "source_failed",
            "error": f"获取上一交易日 {prev_iso} 全市场 OHLC 失败（无法核验一字板）: {prev_daily_res.error or '空结果'}",
            "params": params,
            "summary": {},
            "hits": [],
            "excluded_one_word": [],
            "excluded_limit_up": [],
            "non_hits": [],
            "stale_or_missing": [],
            "errors": [],
        }
    prev_daily_map = _quotes_by_code(prev_daily_res.data, prev_iso)

    prev_20cm_all, candidates, excluded_one_word, errors = _amplitude_candidates(
        prev_limit_res.data.get("stocks") or [], prev_daily_map, prev_iso,
    )
    risk = SelectionRisk(day_iso, "1450" if mode == "live" else None)
    candidates = risk.keep(candidates)
    if not candidates:
        status = "partial" if errors else "empty"
        if errors and len(errors) == len(prev_20cm_all):
            status = "source_failed"
        return {
            "schema": "course-model-amp-20cm-v1",
            "model": "amp-20cm",
            "trade_date": day_iso,
            "prev_trade_date": prev_iso,
            "mode": mode,
            "generated_at": datetime.now(_SHANGHAI).isoformat(),
            "status": status,
            "params": params,
            "selection_risk": risk.audit,
            "summary": {
                "prev_20cm_limit_up_count": len(prev_20cm_all),
                "excluded_one_word_count": len(excluded_one_word),
                "candidate_count": 0,
                "evaluated_count": 0,
                "hit_count": 0,
                "excluded_limit_up_count": 0,
                "stale_or_missing_count": 0,
                "error_count": len(errors),
            },
            "hits": [],
            "excluded_one_word": excluded_one_word,
            "excluded_limit_up": [],
            "non_hits": [],
            "stale_or_missing": [],
            "errors": errors,
        }

    # 2) 拉取 T+1 日行情（post 日线 / live 新浪实时 + 新鲜度守卫）
    quote_map: dict[str, dict[str, Any]] = {}
    quote_source = ""
    check_now = None
    if mode == "post":
        today_res = tushare_provider.get_market_daily_quotes(day_iso)
        if not today_res.success or not today_res.data:
            return {
                "schema": "course-model-amp-20cm-v1",
                "model": "amp-20cm",
                "trade_date": day_iso,
                "prev_trade_date": prev_iso,
                "mode": mode,
                "generated_at": datetime.now(_SHANGHAI).isoformat(),
                "status": "source_failed",
                "error": f"获取目标日 {day_iso} 全市场日线失败: {today_res.error or '空结果'}",
                "params": params,
                "summary": {},
                "hits": [],
                "excluded_one_word": excluded_one_word,
                "excluded_limit_up": [],
                "non_hits": [],
                "stale_or_missing": [],
                "errors": errors,
            }
        quote_map = _quotes_by_code(today_res.data, day_iso)
        quote_source = today_res.source or "tushare:daily"
    else:
        if sina_provider is None:
            raise ValueError("live 模式必须传入 sina_provider")
        codes = [c["ts_code"] for c in candidates]
        rt_res = sina_provider.get_realtime_quotes(codes)
        check_now = shanghai_now(now)
        if not rt_res.success or not rt_res.data:
            return {
                "schema": "course-model-amp-20cm-v1",
                "model": "amp-20cm",
                "trade_date": day_iso,
                "prev_trade_date": prev_iso,
                "mode": mode,
                "generated_at": datetime.now(_SHANGHAI).isoformat(),
                "status": "source_failed",
                "error": f"获取实时快照失败: {rt_res.error or '空结果'}",
                "params": params,
                "summary": {},
                "hits": [],
                "excluded_one_word": excluded_one_word,
                "excluded_limit_up": [],
                "non_hits": [],
                "stale_or_missing": [],
                "errors": errors,
            }
        quote_map = _quotes_by_code(rt_res.data, day_iso, kind="live")
        quote_source = rt_res.source or "sina:realtime"

    limits = tushare_provider.get_stock_limit_prices(day_iso)
    ceilings = _quotes_by_code(limits.data, day_iso, kind="limits") if limits.success else {}
    hits, excluded_limit_up, non_hits, stale_or_missing, evaluated_count = _classify_amplitude(
        candidates, quote_map, ceilings, day_iso=day_iso, mode=mode, check_now=check_now,
        min_amplitude=min_amplitude, max_drop=max_drop, max_gain=max_gain, exclude_limit_up=exclude_limit_up,
    )

    if evaluated_count == 0 and stale_or_missing:
        status = "source_failed"
    elif stale_or_missing or errors:
        status = "partial"
    elif not hits:
        status = "empty"
    else:
        status = "complete"

    return {
        "schema": "course-model-amp-20cm-v1",
        "model": "amp-20cm",
        "trade_date": day_iso,
        "prev_trade_date": prev_iso,
        "mode": mode,
        "quote_source": quote_source,
        "generated_at": datetime.now(_SHANGHAI).isoformat(),
        "status": status,
        "params": params,
        "summary": {
            "prev_20cm_limit_up_count": len(prev_20cm_all),
            "excluded_one_word_count": len(excluded_one_word),
            "candidate_count": len(candidates),
            "evaluated_count": evaluated_count,
            "hit_count": len(hits) if evaluated_count or status == "empty" else None,
            "tight_close_hit_count": sum(1 for h in hits if h["tight_close"]),
            "excluded_limit_up_count": len(excluded_limit_up),
            "non_hit_count": len(non_hits),
            "stale_or_missing_count": len(stale_or_missing),
            "error_count": len(errors),
        },
        "selection_risk": risk.audit,
        "hits": hits,
        "excluded_one_word": excluded_one_word,
        "excluded_limit_up": excluded_limit_up,
        "non_hits": non_hits,
        "stale_or_missing": stale_or_missing,
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# 模式一次日盘中状态检查（09:35 前5分钟强弱 / 14:00 全天-3%底线与午后承接）
# ---------------------------------------------------------------------------

_SLOT_BUCKET_ORDER: dict[str, tuple[str, ...]] = {
    "0935": (
        "above_open",
        "reclaimed_open",
        "below_open_ok",
        "sealed_limit_up",
        "broken_3pct",
    ),
    "1400": (
        "intact_afternoon",
        "recovered_from_dip",
        "sealed_limit_up",
        "still_broken",
    ),
}


# 与定时入口共同核验完整参数，禁止缺字段或旧版父池进入当日复核。
DEFAULT_MACD_PARAMS = {
    k: list(p.default) if isinstance(p.default, tuple) else p.default
    for k, p in signature(scan_macd_cyq_limit_up).parameters.items()
    if p.kind == p.KEYWORD_ONLY and k != "retrospective"
}
DEFAULT_MACD_PARAMS["first_wave"] = dict(FIRST_WAVE_PARAMS)


def _previous_macd_pool(tushare_provider, prev_iso, *, archive_root, auto_scan_prev):
    """仅缺档或事后核验版允许重算。损坏和来源失败须保留原原因。"""
    reason = "未找到本地归档"
    try:
        envelope = load_archived_course_model_report("macd-cyq", prev_iso, archive_root=archive_root)
        # 事后价格核验只用于单日复查。盘中池严格重算，禁用重算时按缺档处理。
        if envelope["report"].get("factor_verifications"):
            reason = "仅有事后核验版，不能用于盘中"
            raise FileNotFoundError(reason)
        if envelope["report"].get("status") != "source_failed" and envelope["report"].get("params") != DEFAULT_MACD_PARAMS:
            reason = "前日归档缺少双突破条件或参数与默认值不符"
            raise FileNotFoundError(reason)
        prev_report = envelope["report"]
        prev_pool_source = f"archived:{prev_iso}"
    except FileNotFoundError:
        if not auto_scan_prev:
            return None, "missing", f"{prev_iso} 的 macd-cyq {reason}（已关闭自动重算）"
        prev_report = scan_macd_cyq_limit_up(tushare_provider, prev_iso)
        prev_pool_source = f"recomputed:{prev_iso}"
    except Exception as exc:
        return None, "corrupted", f"读取 {prev_iso} macd-cyq 本地归档失败: {exc}"
    if prev_report.get("status") == "source_failed":
        return None, prev_pool_source, f"前日 {prev_iso} macd-cyq 扫描来源失败: {prev_report.get('error') or '未知错误'}"
    return prev_report, prev_pool_source, None


def scan_macd_cyq_intraday(
    tushare_provider: Any,
    trade_date: str,
    *,
    slot: str = "0935",
    mode: str = "live",
    sina_provider: Any | None = None,
    prev_trade_date: str | None = None,
    archive_root: Path = DEFAULT_ARCHIVE_ROOT,
    auto_scan_prev: bool = True,
    stop_drop_pct: float = DEFAULT_INTRADAY_STOP_DROP_PCT,
    now: datetime | None = None,
    cal_map: dict[str, bool] | None = None,
) -> dict[str, Any]:
    """对前一日 `macd-cyq` 命中池做 T+1 盘中 09:35 或 14:00 状态核验。

    候选名单优先复用前日已验签本地归档；若未归档且 `auto_scan_prev=True`，则按需重算前日 `macd-cyq`。
    """
    if slot not in VALID_INTRADAY_SLOTS:
        raise ValueError(f"slot 仅支持 {', '.join(VALID_INTRADAY_SLOTS)}")
    if mode not in ("live", "post"):
        raise ValueError("mode 仅支持 'live'（实时快照）或 'post'（盘后日线复盘）")
    day_iso = normalize_trade_date(trade_date)
    if not day_iso:
        raise ValueError("trade_date 不能为空")

    params = {
        "slot": slot,
        "mode": mode,
        "stop_drop_pct": stop_drop_pct,
        "auto_scan_prev": auto_scan_prev,
        "first_wave": dict(FIRST_WAVE_PARAMS),
    }

    try:
        prev_iso, _ = resolve_prev_trade_date(tushare_provider, day_iso, cal_map=cal_map)
        if prev_trade_date is not None and normalize_trade_date(prev_trade_date) != prev_iso:
            raise ValueError(f"指定前日与上一开放日 {prev_iso} 不一致")
    except (ValueError, RuntimeError) as exc:
        return {
            "schema": "course-model-macd-cyq-intraday-v1",
            "model": "macd-cyq-intraday",
            "trade_date": day_iso,
            "prev_trade_date": None,
            "slot": slot,
            "mode": mode,
            "generated_at": datetime.now(_SHANGHAI).isoformat(),
            "status": "source_failed",
            "error": f"解析严格上一开放日失败: {exc}",
            "params": params,
            "prev_pool_source": None,
            "summary": {},
            "items": [],
            "stale_or_missing": [],
        }

    # 1) 读取前一日 macd-cyq 命中池（本地归档优先，缺档时可选现算）
    prev_report, prev_pool_source, error = _previous_macd_pool(
        tushare_provider, prev_iso, archive_root=archive_root, auto_scan_prev=auto_scan_prev,
    )
    if error is not None:
        return {
            "schema": "course-model-macd-cyq-intraday-v1",
            "model": "macd-cyq-intraday",
            "trade_date": day_iso,
            "prev_trade_date": prev_iso,
            "slot": slot,
            "mode": mode,
            "generated_at": datetime.now(_SHANGHAI).isoformat(),
            "status": "source_failed",
            "error": error,
            "params": params,
            "prev_pool_source": prev_pool_source,
            "summary": {},
            "items": [],
            "stale_or_missing": [],
        }

    risk = SelectionRisk(day_iso, slot)
    candidates = risk.keep(prev_report.get("hits") or [])
    prev_partial = prev_report.get("status") == "partial"
    if not candidates:
        return {
            "schema": "course-model-macd-cyq-intraday-v1",
            "model": "macd-cyq-intraday",
            "trade_date": day_iso,
            "prev_trade_date": prev_iso,
            "slot": slot,
            "mode": mode,
            "generated_at": datetime.now(_SHANGHAI).isoformat(),
            "selection_risk": risk.audit,
            "status": "partial" if prev_partial else "empty",
            "params": params,
            "prev_pool_source": prev_pool_source,
            "summary": {
                "candidate_count": 0,
                "evaluated_count": 0,
                "stale_or_missing_count": 0,
                "bucket_counts": {},
                "prev_pool_partial": prev_partial,
            },
            "items": [],
            "stale_or_missing": [],
        }

    # 2) 拉取当日行情（live 新浪实时 / post 全市场日线）
    check_now = None
    if mode == "live":
        if sina_provider is None:
            raise ValueError("live 模式必须传入 sina_provider")
        codes = [c["ts_code"] for c in candidates]
        rt_res = sina_provider.get_realtime_quotes(codes)
        check_now = shanghai_now(now)
        if not rt_res.success or not rt_res.data:
            return {
                "schema": "course-model-macd-cyq-intraday-v1",
                "model": "macd-cyq-intraday",
                "trade_date": day_iso,
                "prev_trade_date": prev_iso,
                "slot": slot,
                "mode": mode,
                "generated_at": datetime.now(_SHANGHAI).isoformat(),
                "status": "source_failed",
                "error": f"获取实时行情失败: {rt_res.error or '空结果'}",
                "params": params,
                "prev_pool_source": prev_pool_source,
                "summary": {"candidate_count": len(candidates)},
                "items": [],
                "stale_or_missing": [],
            }
        quote_map = _quotes_by_code(rt_res.data, day_iso, kind="live")
        quote_source = rt_res.source or "sina:realtime"
    else:
        daily_res = tushare_provider.get_market_daily_quotes(day_iso)
        if not daily_res.success or not daily_res.data:
            return {
                "schema": "course-model-macd-cyq-intraday-v1",
                "model": "macd-cyq-intraday",
                "trade_date": day_iso,
                "prev_trade_date": prev_iso,
                "slot": slot,
                "mode": mode,
                "generated_at": datetime.now(_SHANGHAI).isoformat(),
                "status": "source_failed",
                "error": f"获取目标日 {day_iso} 全市场日线失败: {daily_res.error or '空结果'}",
                "params": params,
                "prev_pool_source": prev_pool_source,
                "summary": {"candidate_count": len(candidates)},
                "items": [],
                "stale_or_missing": [],
            }
        quote_map = _quotes_by_code(daily_res.data, day_iso)
        quote_source = daily_res.source or "tushare:daily"

    limits = tushare_provider.get_stock_limit_prices(day_iso)
    ceilings = _quotes_by_code(limits.data, day_iso, kind="limits") if limits.success else {}
    items: list[dict[str, Any]] = []
    stale_or_missing: list[dict[str, Any]] = []
    bucket_counts: dict[str, int] = {b: 0 for b in _SLOT_BUCKET_ORDER[slot]}

    for cand in candidates:
        ts_code = cand["ts_code"]
        quote = quote_map.get(ts_code)
        gap = _quote_gap(cand, quote, day_iso, mode=mode, check_now=check_now, slot=slot)
        if gap:
            stale_or_missing.append(gap)
            continue

        up = _safe_float(ceilings.get(ts_code, {}).get("up_limit"))
        if up is None or not 0 < up < 99999:
            stale_or_missing.append({"ts_code": ts_code, "name": cand.get("name", ""), "reason": "当日限价未核实"})
            continue
        comparable = _comparable(quote, _safe_float(cand.get("close")))
        ev = evaluate_macd_cyq_intraday(
            dict(quote, up_limit=up),
            slot=slot,
            prev_limit_up_close=cand.get("close") if comparable else None,
            board=str(cand.get("board") or "10cm"),
            stop_drop_pct=stop_drop_pct,
        )
        if ev["state"] != "ok":
            stale_or_missing.append({
                "ts_code": ts_code,
                "name": cand.get("name", ""),
                "reason": "OHLC 或开盘/昨收缺失/非法",
            })
            continue

        bucket = str(ev["bucket"])
        bucket_counts[bucket] = bucket_counts.get(bucket, 0) + 1
        items.append({
            "ts_code": ts_code,
            "name": cand.get("name", ""),
            "board": cand.get("board", "10cm"),
            "industry": cand.get("industry", ""),
            "prev_limit_times": cand.get("limit_times"),
            "prev_early_seal": cand.get("early_seal"),
            "prev_is_one_word": cand.get("is_one_word"),
            "up_limit": up,
            "prev_limit_up_close": cand.get("close"),
            "comparison_gap": None if comparable else "昨日涨停价与今日行情昨收不可比",
            "prev_profit_ratio_pct": (cand.get("cyq") or {}).get("profit_ratio_pct"),
            "quote_time": str(quote.get("quote_time") or "") if mode == "live" else "收盘(全天口径)",
            **ev,
        })

    order_map = {b: idx for idx, b in enumerate(_SLOT_BUCKET_ORDER[slot])}
    items.sort(
        key=lambda r: (
            order_map.get(str(r["bucket"]), 99),
            0 if r.get("prev_early_seal") is True else 1,
            -(r.get("pct_vs_open") if r.get("pct_vs_open") is not None else -999.0),
        )
    )

    if not items and stale_or_missing:
        status = "source_failed"
    elif stale_or_missing or prev_partial or any(r["comparison_gap"] for r in items):
        status = "partial"
    else:
        status = "complete"

    return {
        "schema": "course-model-macd-cyq-intraday-v1",
        "model": "macd-cyq-intraday",
        "trade_date": day_iso,
        "prev_trade_date": prev_iso,
        "slot": slot,
        "mode": mode,
        "quote_source": quote_source,
        "time_basis": "daily_ohlc" if mode == "post" else "live_minute",
        "observed_slot": slot if mode == "live" else None,
        "prev_pool_source": prev_pool_source,
        "generated_at": datetime.now(_SHANGHAI).isoformat(),
        "status": status,
        "params": params,
        "summary": {
            "candidate_count": len(candidates),
            "evaluated_count": len(items),
            "stale_or_missing_count": len(stale_or_missing),
            "bucket_counts": bucket_counts,
            "prev_pool_partial": prev_partial,
        },
        "selection_risk": risk.audit,
        "items": items,
        "stale_or_missing": stale_or_missing,
    }
