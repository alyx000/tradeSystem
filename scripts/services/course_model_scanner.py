"""鞠磊 2025-05-06 线下课程第一期数据监控与历史验证服务（只读分析 + 可选本地原子归档）。

覆盖范围：
- 模式一 `macd-cyq`：T 日涨停股（剔 ST/退市/北交所）中，前复权日线满足
  ① MACD(DIF) 零上创近 N 日新高、② 均线多头排列、③ CYQ 获利比例 >= 95% 且主峰位于现价下方。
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
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import statistics
import tempfile
from typing import Any
from zoneinfo import ZoneInfo

from services.selection_risk import SelectionRisk
from providers.adj_factor_evidence import FactorDayEvidence
from providers.tencent_provider import normalize_trade_date
from services.board_break_intraday.store import lock
from services.chip_distribution import fetch_stock_cyq_bars
from services.course_factor_check import verify_flat_window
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
    macd_dif_breakout,
)
from utils.cyq import compute_cyq
from utils.pattern import ma_alignment
from utils.realtime_quote import quote_is_fresh, shanghai_now

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ARCHIVE_ROOT = REPO_ROOT / "data" / "reports" / "course-models"
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
VALID_MODELS = ("macd-cyq", "amp-20cm", "macd-cyq-intraday", "yin-break")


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


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _canonical_json_sha256(payload: dict[str, Any]) -> str:
    blob = json.dumps(payload, allow_nan=False, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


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
    """扫描 T 日涨停股中满足模式一（MACD DIF 新高 + 均线多头 + CYQ 获利≥95%单峰）的标的。"""
    day_iso = normalize_trade_date(trade_date)
    if not day_iso:
        raise ValueError("trade_date 不能为空")

    params = {
        "dif_lookback": dif_lookback,
        "ma_windows": list(ma_windows),
        "min_profit_ratio": min_profit_ratio,
        "max_conc_70": max_conc_70,
        "require_dense": require_dense,
        "lookback_calendar_days": lookback_calendar_days,
        "turnover_mode": turnover_mode,
        "decay": decay,
        "max_limit_times": max_limit_times,
    }

    limit_res = tushare_provider.get_limit_up_list(day_iso)
    if not _valid_list(limit_res, day_iso):
        return {
            "schema": "course-model-macd-cyq-v1",
            "model": "macd-cyq",
            "trade_date": day_iso,
            "generated_at": datetime.now(_SHANGHAI).isoformat(),
            "status": "source_failed",
            "error": f"获取 {day_iso} 涨停名单失败: {limit_res.error or '空结果'}",
            "params": params,
            "summary": {},
            "hits": [],
            "near_misses": [],
            "insufficient": [],
            "errors": [],
        }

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
        ts_code = _norm_ts_code(item.get("code") or item.get("ts_code"))
        name = str(item.get("name") or "").strip()
        first_time_raw = str(item.get("first_time") or "").strip()
        first_time_fmt = format_seal_time(first_time_raw)
        early_seal = is_early_seal_time(first_time_raw)
        limit_times = _streak(item)
        day_quote = daily_map.get(ts_code)
        if not _matches_close(item, day_quote) or (max_limit_times is not None and limit_times is None):
            errors.append({"ts_code": ts_code, "name": name, "error": "日榜与当日日线未核对或连板次数缺失"})
            continue
        one_word = is_one_word_limit_up(day_quote)
        raw_close = float(day_quote["close"])
        amount_billion = _amount(day_quote)

        try:
            bars, cyq_meta = fetch_stock_cyq_bars(
                tushare_provider,
                ts_code,
                end_date=day_iso,
                lookback_calendar_days=lookback_calendar_days,
                turnover_mode=turnover_mode,
                conflict_verifier=verifier,
            )
        except Exception as exc:
            errors.append({"ts_code": ts_code, "name": name, "error": str(exc)})
            continue

        if not bars or bars[-1]["trade_date"] != day_iso:
            latest = bars[-1]["trade_date"] if bars else "无"
            errors.append({
                "ts_code": ts_code,
                "name": name,
                "error": f"前复权区间日线末日为 {latest}，与目标日 {day_iso} 不一致",
            })
            continue

        dates = [b["trade_date"] for b in bars]
        if (cyq_meta.get("missing_turnover_days") or dates != sorted(set(dates))
                or abs(bars[-1]["close"] - raw_close) > 0.005):
            errors.append({"ts_code": ts_code, "name": name, "error": "换手缺日、日期重复或价格与日线不符"})
            continue
        closes = [b["close"] for b in bars]
        macd_info = macd_dif_breakout(closes, lookback=dif_lookback)
        ma_main = ma_alignment(closes, windows=ma_windows)
        ma_strict = ma_alignment(closes, windows=STRICT_MA_WINDOWS)

        if macd_info["state"] != "ok" or ma_main["state"] != "ok":
            insufficient.append({
                "ts_code": ts_code,
                "name": name,
                "valid_bars": len(bars),
                "macd_state": macd_info["state"],
                "ma_state": ma_main["state"],
            })
            continue

        try:
            cyq_raw = compute_cyq(bars, grid_size=300, decay=decay)
        except Exception as exc:
            errors.append({"ts_code": ts_code, "name": name, "error": f"CYQ 计算失败: {exc}"})
            continue
        cyq_eval = evaluate_cyq_structure(
            cyq_raw,
            min_profit_ratio=min_profit_ratio,
            max_conc_70=max_conc_70,
            require_dense=require_dense,
        )
        if cyq_eval["state"] != "ok" or cyq_raw.get("skipped_days"):
            insufficient.append({
                "ts_code": ts_code,
                "name": name,
                "valid_bars": len(bars),
                "macd_state": macd_info["state"],
                "ma_state": ma_main["state"],
                "cyq_state": cyq_eval["state"],
            })
            continue

        evaluated_count += 1
        cond_macd = bool(macd_info["dif_new_high"])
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
                "macd_dif_new_high": cond_macd,
                "ma_aligned": cond_ma,
                "cyq_passed": cond_cyq,
            },
        }

        if cyq_meta.get("factor_verification"):
            verifications.append({
                "ts_code": ts_code, "name": name, **cyq_meta["factor_verification"],
                "conditions": record["conditions"], "hit": passed_count == 3,
            })
        if cond_macd and cond_ma and cond_cyq:
            hits.append(record)
        elif passed_count == 2:
            missing = [
                k
                for k, ok in (
                    ("macd_dif_new_high", cond_macd),
                    ("ma_aligned", cond_ma),
                    ("cyq_passed", cond_cyq),
                )
                if not ok
            ]
            record["missing_condition"] = missing[0]
            near_misses.append(record)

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

    prev_20cm_all: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    excluded_one_word: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    for item in prev_limit_res.data.get("stocks") or []:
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
    hits: list[dict[str, Any]] = []
    excluded_limit_up: list[dict[str, Any]] = []
    non_hits: list[dict[str, Any]] = []
    stale_or_missing: list[dict[str, Any]] = []
    evaluated_count = 0

    for cand in candidates:
        ts_code = cand["ts_code"]
        quote = quote_map.get(ts_code)
        if not quote:
            stale_or_missing.append({
                "ts_code": ts_code,
                "name": cand["name"],
                "reason": f"{day_iso} 行情缺失（可能停牌或接口未返回）",
            })
            continue

        if mode == "live":
            fresh, reason, quoted_at = quote_is_fresh(quote, check_now)
            if not fresh or quoted_at is None or quoted_at.date().isoformat() != day_iso or quoted_at > check_now:
                stale_or_missing.append({
                    "ts_code": ts_code,
                    "name": cand["name"],
                    "reason": reason or f"实时行情日期与目标日 {day_iso} 不一致",
                    "quote_date": quote.get("quote_date"),
                    "quote_time": quote.get("quote_time"),
                })
                continue

        up = _safe_float(ceilings.get(ts_code, {}).get("up_limit"))
        if up is None or not 0 < up < 99999 or not _safe_float(quote.get("open")):
            stale_or_missing.append({"ts_code": ts_code, "name": cand["name"], "reason": "当日限价或开盘价未核实"})
            continue
        ev = evaluate_20cm_amplitude(
            dict(quote, up_limit=up),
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
    prev_report: dict[str, Any] | None = None
    prev_pool_source = ""
    reason = "未找到本地归档"
    try:
        envelope = load_archived_course_model_report("macd-cyq", prev_iso, archive_root=archive_root)
        # 事后价格核验只用于单日复查。盘中池严格重算，禁用重算时按缺档处理。
        if envelope["report"].get("factor_verifications"):
            reason = "仅有事后核验版，不能用于盘中"
            raise FileNotFoundError(reason)
        prev_report = envelope["report"]
        prev_pool_source = f"archived:{prev_iso}"
    except FileNotFoundError:
        if not auto_scan_prev:
            return {
                "schema": "course-model-macd-cyq-intraday-v1",
                "model": "macd-cyq-intraday",
                "trade_date": day_iso,
                "prev_trade_date": prev_iso,
                "slot": slot,
                "mode": mode,
                "generated_at": datetime.now(_SHANGHAI).isoformat(),
                "status": "source_failed",
                "error": f"{prev_iso} 的 macd-cyq {reason}（已关闭自动重算）",
                "params": params,
                "prev_pool_source": "missing",
                "summary": {},
                "items": [],
                "stale_or_missing": [],
            }
        prev_report = scan_macd_cyq_limit_up(tushare_provider, prev_iso)
        prev_pool_source = f"recomputed:{prev_iso}"
    except Exception as exc:
        return {
            "schema": "course-model-macd-cyq-intraday-v1",
            "model": "macd-cyq-intraday",
            "trade_date": day_iso,
            "prev_trade_date": prev_iso,
            "slot": slot,
            "mode": mode,
            "generated_at": datetime.now(_SHANGHAI).isoformat(),
            "status": "source_failed",
            "error": f"读取 {prev_iso} macd-cyq 本地归档失败: {exc}",
            "params": params,
            "prev_pool_source": "corrupted",
            "summary": {},
            "items": [],
            "stale_or_missing": [],
        }

    if prev_report.get("status") == "source_failed":
        return {
            "schema": "course-model-macd-cyq-intraday-v1",
            "model": "macd-cyq-intraday",
            "trade_date": day_iso,
            "prev_trade_date": prev_iso,
            "slot": slot,
            "mode": mode,
            "generated_at": datetime.now(_SHANGHAI).isoformat(),
            "status": "source_failed",
            "error": f"前日 {prev_iso} macd-cyq 扫描来源失败: {prev_report.get('error') or '未知错误'}",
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
        if not quote:
            stale_or_missing.append({
                "ts_code": ts_code,
                "name": cand.get("name", ""),
                "reason": f"{day_iso} 行情缺失（可能停牌或接口未返回）",
            })
            continue
        if mode == "live":
            fresh, reason, quoted_at = quote_is_fresh(quote, check_now)
            if (not fresh or quoted_at is None or quoted_at.date().isoformat() != day_iso
                    or quoted_at.strftime("%H%M") != slot or quoted_at > check_now):
                stale_or_missing.append({
                    "ts_code": ts_code,
                    "name": cand.get("name", ""),
                    "reason": reason or f"实时报价与 {day_iso} 目标分钟 {slot} 不一致",
                    "quote_date": quote.get("quote_date"),
                    "quote_time": quote.get("quote_time"),
                })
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


def render_macd_cyq_intraday_markdown(report: dict[str, Any]) -> str:
    day = report.get("trade_date", "")
    prev_day = report.get("prev_trade_date") or "—"
    slot = report.get("slot", "0935")
    mode = report.get("mode", "live")
    status = report.get("status", "")
    summary = report.get("summary") or {}
    params = report.get("params") or {}
    stop_pct = params.get("stop_drop_pct", DEFAULT_INTRADAY_STOP_DROP_PCT)
    slot_title = "09:35 前5分钟强弱" if slot == "0935" else "14:00 全天底线与午后承接"
    mode_label = "实时快照" if mode == "live" else "盘后全天日线复盘"
    if mode == "post":
        slot_title = f"全天区间对照（使用 {slot} 分类规则）"

    lines = [
        f"# 模式一次日盘中状态检查：{slot_title}（{day} · {mode_label}）",
        "",
        f"> 出处：`teacher_notes#1493`｜前日涨停池：`{prev_day}`（来源 `{report.get('prev_pool_source')}`）｜状态：`{status}`",
        "> 定位：纯 `[事实]` 盘中状态分桶与算术红线参考，不构成买卖指令，不自动写入关注池或交易计划。",
        "",
    ]
    if status == "source_failed":
        lines.append(f"**[来源失败]** {report.get('error') or '前置涨停池或实时行情不可用。'}")
        return "\n".join(lines)

    if mode == "post":
        lines.append("> 采用全天开高低收，仅供收盘后对照。目标分钟的实际状态未核验。")
        lines.append("")

    bc = summary.get("bucket_counts") or {}
    bc_parts = [f"`{k}`={v}" for k, v in bc.items() if v]
    lines.extend([
        "## 一、样本与状态分布 [事实]",
        "",
        f"- **候选总数**：`{summary.get('candidate_count', 0)}` 只 → 完成核验 `{summary.get('evaluated_count', 0)}` 只（陈旧/缺失 `{summary.get('stale_or_missing_count', 0)}` 只）｜开盘回撤红线：`-{stop_pct:g}%`",
        f"- **分桶汇总**：{' ｜ '.join(bc_parts) if bc_parts else '无有效标的'}",
        "",
        "## 二、逐股盘中状态明细 [事实]",
        "",
    ])

    items = report.get("items") or []
    if not items:
        lines.append("前日无命中标的或无有效行情。")
    else:
        lines.append(f"| 状态 | 代码 | 名称 | 早封 | 开盘价 | -{stop_pct:g}%红线 | 现价 | 较开盘% | 日低较开盘% | 较T日涨停% | 当日涨跌% | 时点 |")
        lines.append("|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|")
        for r in items:
            lines.append(
                f"| {r['bucket_label']} | {r['ts_code']} | {r['name']} | "
                f"{_fmt_bool(r.get('prev_early_seal'))} | {_fmt_num(r['open'])} | "
                f"{_fmt_num(r['open_stop_price'])} | {_fmt_num(r['price'])} | "
                f"{_fmt_num(r['pct_vs_open'], '%')} | {_fmt_num(r['low_vs_open_pct'], '%')} | "
                f"{_fmt_num(r['pct_vs_prev_limit_up'], '%')} | {_fmt_num(r['pct_chg'], '%')} | "
                f"{r['quote_time']} |"
            )

    for item in items:
        if item.get("comparison_gap"):
            lines.append(f"- {item['ts_code']} {item['comparison_gap']}，仅显示当日变化。")
    if report.get("stale_or_missing"):
        lines.extend(["", "## 三、陈旧/缺失隔离项 [事实]", ""])
        for item in report["stale_or_missing"]:
            lines.append(f"- `{item['ts_code']}` {item['name']}: {item['reason']}")

    lines.extend([
        "",
        "## 四、课程观察条件",
        "",
        f"- 观察最低价是否跌破开盘价下方 {stop_pct:g}%，并核对报价时是否收回。",
        "- 涨停价成交与封单状态分开，单次行情无法确认封单。",
    ])
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 历史区间只读事实回看（统计样本数 + 次日/隔日 OHLC 真实表现）
# ---------------------------------------------------------------------------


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


def _comparable(bar, entry):
    # 除权日昨收与前收不在同一价格坐标，不能直接算收益。
    prev = _safe_float(bar.get("pre_close")) if bar else None
    return bool(prev and entry and entry > 0 and abs(prev - entry) < 0.005)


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
            "hit_count": len(rep["hits"]) if rep["status"] != "source_failed" else None,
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


# ---------------------------------------------------------------------------
# Markdown 渲染与原子归档
# ---------------------------------------------------------------------------


def _fmt_num(val: float | None, suffix: str = "", digits: int = 2) -> str:
    if val is None:
        return "—"
    return f"{val:.{digits}f}{suffix}"


def _fmt_bool(val: bool | None, yes: str = "是", no: str = "否") -> str:
    if val is None:
        return "—"
    return yes if val else no


def render_macd_cyq_markdown(report: dict[str, Any]) -> str:
    day = report.get("trade_date", "")
    status = report.get("status", "")
    params = report.get("params") or {}
    summary = report.get("summary") or {}
    lines = [
        f"# 模式一观察清单：MACD(DIF)新高 + 筹码单峰涨停（{day}）",
        "",
        f"> 出处：`teacher_notes#1493`（鞠磊 20250506 线下课）｜状态：`{status}`｜全量前复权日线 + 本地 CYQ 推演",
        "> 定位：纯 `[事实]` 条件筛选与 `[判断]` 观察参考，不构成买卖建议，不自动写入关注池或交易计划。",
        "",
    ]
    if status == "source_failed":
        lines.append(f"**[来源失败]** {report.get('error') or '核心行情源不可用，不代表已完成筛选后的空池。'}")
        return "\n".join(lines)

    ma_str = "/".join(str(w) for w in (params.get("ma_windows") or DEFAULT_MA_WINDOWS))
    lines.extend([
        "## 一、筛选口径与样本统计 [事实]",
        "",
        f"- **筛选口径**：涨停日（剔 ST/退市/北交所）∩ MACD(DIF) 零上创近 `{params.get('dif_lookback')}` 交易日新高 ∩ MA `{ma_str}` 多头排列 ∩ CYQ 获利比例 ≥ `{params.get('min_profit_ratio')}%` 且主筹码峰位于涨停价下方",
        f"- **样本统计**：当日原始涨停 `{summary.get('raw_limit_up_count', 0)}` 只 → 剔 ST/北交所 `{summary.get('excluded_st_or_bj', 0)}` 只 → 待评估 `{summary.get('candidate_count', 0)}` 只 → 完成评估 `{summary.get('evaluated_count', 0)}` 只（样本不足 `{summary.get('insufficient_count', 0)}` / 异常 `{summary.get('error_count', 0)}`）→ **命中 `{summary.get('hit_count') if summary.get('hit_count') is not None else '未核验'}` 只**",
        "",
    ])

    for check in report.get("factor_verifications", []):
        days = "、".join(item["trade_date"] for item in check["conflicts"])
        lines.append(
            f"- [事后核验] {check['name']}（{check['ts_code']}）{days} 绝对因子仍冲突。"
            f"全窗 {check['days']} 个开放日的前复权开高低收与 Tushare stk_factor 一致，"
            f"相对倍数为 1，{'命中' if check['hit'] else '未命中'}。仅用于本次复查。"
        )
    hits = report.get("hits") or []
    if params.get("max_limit_times") is not None:
        lines.append(f"- 启用连板上限 {params['max_limit_times']} 板。")
    if params.get("require_dense"):
        lines.append(f"- 要求 70% 筹码集中度 ≤ {params['max_conc_70']}%。")
    lines.append("## 二、命中标的清单 [事实]")
    lines.append("")
    if not hits and status == "partial":
        lines.append("当前仅有部分证据，未核实全部候选。")
    elif not hits:
        lines.append("当日无满足全部条件的涨停标的。")
    else:
        lines.append("| 代码 | 名称 | 板型 | 行业 | 连板 | 首封 | 一字 | 涨停价 | 成交额(亿) | DIF/前高 | 获利% | 70%集中度 | 主峰距现价 | 单峰密集 | 55线多头 |")
        lines.append("|---|---|---|---|---:|---|---|---:|---:|---|---:|---:|---:|---|---|")
        for r in hits:
            m = r["macd"]
            c = r["cyq"]
            seal = f"{r['first_time']}{'(早)' if r['early_seal'] else ''}" if r["first_time"] else "—"
            dif_str = f"{_fmt_num(m['dif'])}/{_fmt_num(m['prev_dif_max'])}"
            lines.append(
                f"| {r['ts_code']} | {r['name']} | {r['board']} | {r['industry'] or '—'} | "
                f"{r['limit_times']} | {seal} | {_fmt_bool(r['is_one_word'])} | "
                f"{_fmt_num(r['close'])} | {_fmt_num(r['amount_billion'])} | {dif_str} | "
                f"{_fmt_num(c['profit_ratio_pct'], '%')} | {_fmt_num(c['concentration_70_pct'], '%')} | "
                f"{_fmt_num(c['peak_diff_pct'], '%')} | {_fmt_bool(c['single_peak_dense'])} | "
                f"{_fmt_bool(r['ma_strict_55'])} |"
            )

    near_misses = report.get("near_misses") or []
    if near_misses:
        lines.extend(["", "## 三、仅缺一项条件的临近标的（最多 10 只）[事实]", ""])
        lines.append("| 代码 | 名称 | 缺失条件 | 连板 | 获利% | 70%集中度 | DIF/前高 | MA多头 |")
        lines.append("|---|---|---|---:|---:|---:|---|---|")
        for r in near_misses:
            m = r["macd"]
            c = r["cyq"]
            lines.append(
                f"| {r['ts_code']} | {r['name']} | `{r.get('missing_condition')}` | "
                f"{r['limit_times']} | {_fmt_num(c['profit_ratio_pct'], '%')} | "
                f"{_fmt_num(c['concentration_70_pct'], '%')} | "
                f"{_fmt_num(m['dif'])}/{_fmt_num(m['prev_dif_max'])} | {_fmt_bool(r['ma_aligned'])} |"
            )

    if report.get("errors"):
        lines.extend(["", "## 四、取数异常隔离项（未参与判定）[事实]", ""])
        for err in report["errors"][:15]:
            lines.append(f"- `{err['ts_code']}` {err['name']}: {err['error']}")

    lines.extend([
        "",
        "## 五、次日盘中观察框架参考 [判断·课程方法论]",
        "",
        "- 记录不同首封时段的次日表现，比较开盘后五分钟的价格与开盘价。",
    ])
    return "\n".join(lines)


def render_20cm_amplitude_markdown(report: dict[str, Any]) -> str:
    day = report.get("trade_date", "")
    prev_day = report.get("prev_trade_date") or "—"
    mode = report.get("mode", "post")
    status = report.get("status", "")
    params = report.get("params") or {}
    summary = report.get("summary") or {}
    mode_label = "盘中实时快照" if mode == "live" else "盘后日线复盘"

    lines = [
        f"# 模式二观察清单：20cm 涨停次日高振幅观察（{day} · {mode_label}）",
        "",
        f"> 出处：`teacher_notes#1493`（鞠磊 20250506 线下课）｜前日涨停日：`{prev_day}`｜状态：`{status}`",
        "> 定位：纯 `[事实]` 指标筛选与算术参考线，不构成买卖建议，不自动写入关注池或交易计划。",
        "",
    ]
    if status == "source_failed":
        lines.append(f"**[来源失败]** {report.get('error') or '核心行情源不可用，不代表已完成筛选后的空池。'}")
        return "\n".join(lines)

    lines.extend([
        "## 一、筛选口径与样本统计 [事实]",
        "",
        f"- **筛选口径**：`{prev_day}` 20cm（300/301/688/689）非一字涨停 ∩ `{day}` 振幅 > `{params.get('min_amplitude')}%` 且涨跌幅 > `-{params.get('max_drop')}%`（{'排除已封连板' if params.get('exclude_limit_up') else '含连板'}）",
        f"- **样本统计**：前日 20cm 涨停 `{summary.get('prev_20cm_limit_up_count', 0)}` 只 → 剔一字板 `{summary.get('excluded_one_word_count', 0)}` 只 → 待评估 `{summary.get('candidate_count', 0)}` 只 → 完成评估 `{summary.get('evaluated_count', 0)}` 只（缺失/陈旧 `{summary.get('stale_or_missing_count', 0)}`）→ **命中 `{summary.get('hit_count') if summary.get('hit_count') is not None else '未核验'}` 只**（黄金小幅区 `-3%~+3%`：`{summary.get('tight_close_hit_count', 0)}` 只）",
        "",
    ])

    hits = report.get("hits") or []
    if params.get("max_gain") is not None:
        lines.append(f"- 启用涨幅上限 ≤ {params['max_gain']}%。")
    lines.append("## 二、命中标的清单 [事实]")
    lines.append("")
    if not hits and status == "partial":
        lines.append("当前仅有部分证据，未核实全部候选。")
    elif not hits:
        lines.append("当日无满足条件的 20cm 高振幅标的。")
    else:
        lines.append("| 代码 | 名称 | 行业 | 现价/收盘 | 涨跌幅% | 振幅% | 黄金区 | 成交额(亿) | 时点 | +3%参考 | -3%参考 | -5%参考 |")
        lines.append("|---|---|---|---:|---:|---:|---|---:|---|---:|---:|---:|")
        for r in hits:
            rp = r["ref_prices"] or {}
            lines.append(
                f"| {r['ts_code']} | {r['name']} | {r['industry'] or '—'} | "
                f"{_fmt_num(r['price'])} | {_fmt_num(r['pct_chg'], '%')} | "
                f"{_fmt_num(r['amplitude_pct'], '%')} | {_fmt_bool(r['tight_close'], '★', '—')} | "
                f"{_fmt_num(r['amount_billion'])} | {r['quote_time']} | "
                f"{_fmt_num(rp.get('up_3pct'))} | {_fmt_num(rp.get('down_3pct'))} | {_fmt_num(rp.get('down_5pct'))} |"
            )

    non_hits = report.get("non_hits") or []
    if non_hits:
        lines.extend(["", "## 三、前日 20cm 非一字涨停未命中明细 [事实]", ""])
        lines.append("| 代码 | 名称 | 涨跌幅% | 振幅% | 振幅>8% | 跌幅<5% |")
        lines.append("|---|---|---:|---:|---|---|")
        for r in non_hits:
            lines.append(
                f"| {r['ts_code']} | {r['name']} | {_fmt_num(r['pct_chg'], '%')} | "
                f"{_fmt_num(r['amplitude_pct'], '%')} | {_fmt_bool(r['amp_ok'])} | {_fmt_bool(r['drop_ok'])} |"
            )

    if report.get("stale_or_missing") or report.get("errors"):
        lines.extend(["", "## 四、缺失/陈旧隔离项 [事实]", ""])
        for item in report.get("stale_or_missing") or []:
            lines.append(f"- `{item['ts_code']}` {item['name']}: {item['reason']}")
        for err in report.get("errors") or []:
            lines.append(f"- `{err['ts_code']}` {err['name']}: {err['error']}")

    lines.extend([
        "",
        "## 五、次日节奏与纪律参考 [判断·课程方法论]",
        "",
        "- 核对次日最高、最低与收盘价相对信号日收盘价的变化，日线不能确认盘中先后顺序。",
    ])
    return "\n".join(lines)


def render_backtest_markdown(result: dict[str, Any]) -> str:
    model = result.get("model", "")
    win = result.get("window") or {}
    s = result.get("summary") or {}
    lines = [
        f"# 历史只读事实回看：{model}（{win.get('start_signal_date')} ~ {win.get('end_signal_date')}）",
        "",
        "> 纯 `[事实]` 历史样本统计（以收盘价/次日 OHLC 算术核算，不含滑点与手续费，不构成策略收益承诺）。",
        "",
    ]
    lines.append(f"状态 {result['status']}，来源失败 {result['failed_days']} 日，部分覆盖 {result['partial_days']} 日，"
                 f"缺少可比反馈 {result['missing_outcomes']} 项。")
    for row in result["days"]:
        if row["status"] not in ("complete", "empty"):
            reason = row.get("error") or "明细有未核验项"
            lines.append(f"- {row['signal_date']} {row['status']}，{reason}")
    if result["status"] == "source_failed":
        return "\n".join(lines + ["信号日均未核验，无法统计命中数。"])
    if model == "amp-20cm":
        hi = s.get("next_high_pct") or {}
        cl = s.get("next_close_pct") or {}
        lo = s.get("next_low_pct") or {}
        ts = s.get("tight_close_subgroup") or {}
        thi = ts.get("next_high_pct") or {}
        tcl = ts.get("next_close_pct") or {}
        lines.extend([
            "## 汇总指标 [事实]",
            "",
            f"- 观察交易日数：`{win.get('signal_days')}`｜总命中样本：`{s.get('total_hits')}`｜有次日行情样本：`{s.get('outcome_available')}`",
            f"- **全样本**：T+2 冲高 ≥ +3% 占比 `{_fmt_num(s.get('hit_up_3pct_rate'), '%', 1)}`（`{s.get('hit_up_3pct_count')}/{s.get('outcome_available')}`）｜收盘收红 `{_fmt_num(s.get('positive_close_rate'), '%', 1)}`｜破 -5% 占比 `{_fmt_num(s.get('hit_stop_5pct_rate'), '%', 1)}`",
            f"- **全样本幅度**：T+2 最高均值/中位 `{_fmt_num(hi.get('mean'), '%')}` / `{_fmt_num(hi.get('median'), '%')}`｜收盘 `{_fmt_num(cl.get('mean'), '%')}` / `{_fmt_num(cl.get('median'), '%')}`｜最低 `{_fmt_num(lo.get('mean'), '%')}` / `{_fmt_num(lo.get('median'), '%')}`",
            f"- **黄金小幅区（信号日 -3%~+3%）**：样本 `{ts.get('outcome_available', 0)}` 只｜T+2 冲高 ≥ +3% 占比 `{_fmt_num(ts.get('hit_up_3pct_rate'), '%', 1)}`（`{ts.get('hit_up_3pct_count', 0)}/{ts.get('outcome_available', 0)}`）｜收盘收红 `{_fmt_num(ts.get('positive_close_rate'), '%', 1)}`｜破 -5% 占比 `{_fmt_num(ts.get('hit_stop_5pct_rate'), '%', 1)}`｜最高均值/中位 `{_fmt_num(thi.get('mean'), '%')}` / `{_fmt_num(thi.get('median'), '%')}`｜收盘均值/中位 `{_fmt_num(tcl.get('mean'), '%')}` / `{_fmt_num(tcl.get('median'), '%')}`",
            "",
            "## 逐笔样本明细 [事实]",
            "",
            "| 信号日 | 代码 | 名称 | 信号日涨跌% | 信号日振幅% | 黄金区 | T+2开盘% | T+2最高% | T+2最低% | T+2收盘% | 冲高≥3% | 破-5% |",
            "|---|---|---|---:|---:|---|---:|---:|---:|---:|---|---|",
        ])
        for row in result.get("samples") or []:
            o = row["outcome"]
            lines.append(
                f"| {row['signal_date']} | {row['ts_code']} | {row['name']} | "
                f"{_fmt_num(row['signal_pct_chg'], '%')} | {_fmt_num(row['signal_amplitude_pct'], '%')} | "
                f"{_fmt_bool(row['tight_close'], '★', '—')} | "
                f"{_fmt_num(o.get('open_pct'), '%')} | {_fmt_num(o.get('high_pct'), '%')} | "
                f"{_fmt_num(o.get('low_pct'), '%')} | {_fmt_num(o.get('close_pct'), '%')} | "
                f"{_fmt_bool(o.get('hit_up_3pct'))} | {_fmt_bool(o.get('hit_stop_5pct'))} |"
            )
    else:
        t1o = s.get("t1_open_pct") or {}
        t1h = s.get("t1_high_pct") or {}
        t1c = s.get("t1_close_pct") or {}
        t2h = s.get("t2_high_vs_t1_open_pct") or {}
        t2c = s.get("t2_close_vs_t1_open_pct") or {}
        lines.extend([
            "## 汇总指标 [事实]",
            "",
            f"- 观察交易日数：`{win.get('signal_days')}`｜总命中样本：`{s.get('total_hits')}`｜有效 T+1 样本：`{s.get('t1_available')}`",
            f"- T+1 高开占比：`{_fmt_num(s.get('t1_positive_open_rate'), '%', 1)}`｜T+1 开盘均值/中位：`{_fmt_num(t1o.get('mean'), '%')}` / `{_fmt_num(t1o.get('median'), '%')}`",
            f"- T+1 最高冲高（较T收盘）：均值 `{_fmt_num(t1h.get('mean'), '%')}` / 中位 `{_fmt_num(t1h.get('median'), '%')}`",
            f"- T+1 收盘涨跌（较T收盘）：均值 `{_fmt_num(t1c.get('mean'), '%')}` / 中位 `{_fmt_num(t1c.get('median'), '%')}`",
            f"- T+2 最高冲高（较T+1开盘价）：均值 `{_fmt_num(t2h.get('mean'), '%')}` / 中位 `{_fmt_num(t2h.get('median'), '%')}`（为正占比 `{_fmt_num(s.get('t2_positive_high_rate'), '%', 1)}`）",
            f"- T+2 收盘涨跌（较T+1开盘价）：均值 `{_fmt_num(t2c.get('mean'), '%')}` / 中位 `{_fmt_num(t2c.get('median'), '%')}`",
            "",
            "## 逐笔样本明细 [事实]",
            "",
            "| 涨停日 | 代码 | 名称 | 板型 | 连板 | 早封 | 获利% | T+1开盘% | T+1最高% | T+1收盘% | 破开盘-3% | T+2最高/T+1开 |",
            "|---|---|---|---|---:|---|---:|---:|---:|---:|---|---:|",
        ])
        for row in result.get("samples") or []:
            t1 = row["t1"]
            t2 = row["t2"]
            lines.append(
                f"| {row['signal_date']} | {row['ts_code']} | {row['name']} | {row['board']} | "
                f"{row['limit_times']} | {_fmt_bool(row['early_seal'])} | {_fmt_num(row['profit_ratio_pct'], '%')} | "
                f"{_fmt_num(t1.get('open_pct'), '%')} | {_fmt_num(t1.get('high_pct'), '%')} | "
                f"{_fmt_num(t1.get('close_pct'), '%')} | {_fmt_bool(t1.get('broke_open_minus_3pct'))} | "
                f"{_fmt_num(t2.get('high_vs_t1_open_pct'), '%')} |"
            )
    return "\n".join(lines)


def _archive_stem(model: str, day_iso: str, slot: str | None = None) -> str:
    if model == "macd-cyq-intraday":
        if slot not in VALID_INTRADAY_SLOTS:
            raise ValueError(f"macd-cyq-intraday 归档必须指定 slot ({'/'.join(VALID_INTRADAY_SLOTS)})")
        return f"{day_iso}-{slot}"
    if slot is not None:
        raise ValueError("只有盘中模型允许指定 slot")
    return day_iso


def archive_course_model_report(
    report: dict[str, Any],
    markdown_text: str,
    *,
    input_by: str,
    archive_root: Path = DEFAULT_ARCHIVE_ROOT,
) -> dict[str, Any]:
    """原子落盘 JSON + MD 到 `data/reports/course-models/<model>/<stem>.{json,md}`。"""
    actor = str(input_by or "").strip()
    if not actor:
        raise ValueError("归档写入必须提供非空 --input-by")
    model = str(report.get("model") or "").strip()
    if model not in VALID_MODELS:
        raise ValueError(f"非法 model: {model!r}")
    day_iso = normalize_trade_date(report.get("trade_date"))
    if not day_iso:
        raise ValueError("report 缺少合法 trade_date")
    slot = report.get("slot") if model == "macd-cyq-intraday" else None
    stem = _archive_stem(model, day_iso, slot)

    out_dir = Path(archive_root) / model
    json_path = out_dir / f"{stem}.json"
    md_path = out_dir / f"{stem}.md"

    envelope = {
        "schema": "course-model-archive-v1",
        "model": model,
        "trade_date": day_iso,
        "slot": slot,
        "archived_at": datetime.now(_SHANGHAI).isoformat(),
        "input_by": actor,
        "content_sha256": _canonical_json_sha256(report),
        "report": report,
    }
    if (report.get("schema") != f"course-model-{model}-v1" or report.get("trade_date") != day_iso
            or report.get("slot") != slot or report["model"] != model or report.get("status") not in ("partial", "source_failed", "complete", "empty")):
        raise ValueError("报告模型或日期不符")
    with lock(out_dir, stem):
        old = load_archived_course_model_report(model, day_iso, slot=slot, archive_root=archive_root) if json_path.exists() else None
        prior = old["report"] if old else {}
        # 分钟任务优先实采，日档优先收盘。失败请求只留尝试，参数不同或退化不覆盖。
        preferred_mode = "live" if slot else "post"
        prev_params = dict(prior.get("params") or {})
        next_params = dict(report.get("params") or {})
        prev_params.pop("mode", None)
        next_params.pop("mode", None)
        promote = (prev_params == next_params and prior.get("mode") != preferred_mode
                   and report.get("mode") == preferred_mode
                   and report["status"] in ("complete", "empty"))
        preserve = (prior.get("params") != report.get("params") or prior.get("mode") != report.get("mode")
                    or report["status"] == "partial")
        # 事后复核不能顶替原始盘中父池，即便从 partial 提升到 complete。
        retrospective_copy = report.get("factor_verifications") and old and not prior.get("factor_verifications")
        if report["status"] == "source_failed" or retrospective_copy or (old and preserve and not promote):
            folder = out_dir / "attempts" / day_iso
            json_path = folder / (envelope["content_sha256"] + ".json")
            md_path = json_path.with_suffix(".md")
        elif old and old["content_sha256"] != envelope["content_sha256"]:
            revision = out_dir / "revisions" / day_iso / old["content_sha256"]
            _atomic_write_text(revision.with_suffix(".json"), json_path.read_text(encoding="utf-8"))
            if md_path.exists():
                _atomic_write_text(revision.with_suffix(".md"), md_path.read_text(encoding="utf-8"))
        _atomic_write_text(md_path, markdown_text.rstrip() + "\n")
        _atomic_write_text(json_path, json.dumps(envelope, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    return {
        "model": model,
        "trade_date": day_iso,
        "slot": slot,
        "input_by": actor,
        "canonical": json_path.parent == out_dir,
        "json_path": str(json_path),
        "md_path": str(md_path),
        "content_sha256": envelope["content_sha256"],
    }


def load_archived_course_model_report(
    model: str,
    trade_date: str,
    *,
    slot: str | None = None,
    archive_root: Path = DEFAULT_ARCHIVE_ROOT,
) -> dict[str, Any]:
    """只读读取本地归档并校验 SHA-256 完整性。"""
    if model not in VALID_MODELS:
        raise ValueError(f"model 仅支持 {', '.join(VALID_MODELS)}")
    day_iso = normalize_trade_date(trade_date)
    if not day_iso:
        raise ValueError("trade_date 不能为空")
    stem = _archive_stem(model, day_iso, slot)
    json_path = Path(archive_root) / model / f"{stem}.json"
    if not json_path.exists():
        raise FileNotFoundError(f"未找到本地归档: {json_path}")
    data = json.loads(json_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("report"), dict):
        raise ValueError(f"归档格式损坏: {json_path}")
    if (data.get("schema") != "course-model-archive-v1" or data.get("model") != model
            or data.get("slot") != slot or data["report"].get("slot") != slot
            or data.get("trade_date") != day_iso or data["report"].get("trade_date") != day_iso
            or data["report"].get("schema") != f"course-model-{model}-v1" or data["report"].get("model") != model):
        raise ValueError("归档模型或日期与查询不符")
    expected = str(data.get("content_sha256") or "")
    if not _SHA256_RE.fullmatch(expected):
        raise ValueError(f"归档缺少合法 content_sha256: {json_path}")
    actual = _canonical_json_sha256(data["report"])
    if not hmac.compare_digest(expected, actual):
        raise ValueError(f"归档内容 SHA-256 校验失败: {json_path}")
    return data
