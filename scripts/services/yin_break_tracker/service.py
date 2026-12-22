"""过大阴跨日跟踪编排服务：复用闭市行情缓存、增量推进、历史重建与汇总统计。"""
from __future__ import annotations

import gzip
import hashlib
import json
import statistics
import threading
import zlib
from datetime import date, datetime, time as dt_time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from providers.base import DataResult
from services.course_model_scanner import (
    DEFAULT_ARCHIVE_ROOT,
    load_archived_course_model_report,
    resolve_open_dates_ending_at,
)
from services.course_model_yin_break import (
    _MarketDayCache,
    scan_yin_break,
    simulate_yin_break_window,
)
from services.course_yin_history import MAX_BYTES, VERSION as YIN_CACHE_VERSION, _complete
from services.selection_risk import SelectionRisk
from utils.course_models import (
    DEFAULT_YIN_MAX_LIMIT_TIMES,
    DEFAULT_YIN_MAX_MV_BILLION,
    DEFAULT_YIN_MIN_BODY_PCT,
    DEFAULT_YIN_MIN_BREAK_PCT,
    DEFAULT_YIN_MIN_VOL_RATIO,
    DEFAULT_YIN_WATCH_DAYS,
)
from utils.realtime_quote import shanghai_now

from .rules import (
    DEFAULT_ARCHIVE_RETENTION_DAYS,
    DEFAULT_EXTENDED_MAX_DAYS,
    DEFAULT_INCLUDE_VARIANTS,
    DEFAULT_MA10_BREAK_DAYS,
    DEFAULT_MAX_TRACK_DAYS,
    DEFAULT_YIN_OPEN_BREAK_DAYS,
    LEVEL_KEYS,
    SCHEMA_VERSION,
    STAGE_LABELS,
    advance_track_item,
    build_new_track_item,
    compute_qfq_ma,
    default_params,
    mark_superseded,
    positive_float,
    safe_float,
    valid_ohlc,
)
from .store import (
    DEFAULT_TRACKER_ROOT,
    list_snapshot_dates,
    load_snapshot,
    save_tracker_bundle,
    stamp_snapshot,
)

_SHANGHAI = ZoneInfo("Asia/Shanghai")
MA_LOOKBACK_OPEN_DAYS = 24
STAGE_ORDER = (
    "relaunch",
    "new_breakout",
    "strong_trend",
    "pullback_watch",
    "weak_warning",
    "unverified",
)
_NON_DATA_GAP_KINDS = frozenset({"risk_excluded", "entry_risk_excluded"})

FORMAL_YIN_BREAK_PARAMS = {
    "mode": "post",
    "first_close_only": True,
    "watch_days": DEFAULT_YIN_WATCH_DAYS,
    "min_limit_times": 1,
    "max_limit_times": DEFAULT_YIN_MAX_LIMIT_TIMES,
    "max_mv_billion": DEFAULT_YIN_MAX_MV_BILLION,
    "min_body_pct": DEFAULT_YIN_MIN_BODY_PCT,
    "min_vol_ratio": DEFAULT_YIN_MIN_VOL_RATIO,
    "min_break_pct": DEFAULT_YIN_MIN_BREAK_PCT,
}


class _ReadOnlyYinCacheProvider:
    """只读复用 `yin-day-v1` 已核验闭市缓存，沿用 YinHistory 同等完整性与时效校验。"""

    _METHOD_TO_KEY = {
        "get_market_daily_quotes": "daily",
        "get_daily_basic": "daily_basic",
        "get_adj_factor": "adj_factor",
        "get_limit_up_list": "limit_list_d",
    }

    def __init__(self, provider: Any, cache_root: Path | None = None, *, target_day: str | None = None):
        self.provider = provider
        self.cache_root = Path(cache_root) if cache_root else None
        self.target_day = target_day
        self._loaded: dict[str, dict[str, Any] | None] = {}
        self.cache_hits: list[str] = []

    def _read_day(self, day: str) -> dict[str, Any] | None:
        if day in self._loaded:
            return self._loaded[day]
        if self.cache_root is None:
            self._loaded[day] = None
            return None
        slot = f"{date.fromisoformat(day).toordinal() % 96:02}.json.gz"
        path = self.cache_root / YIN_CACHE_VERSION / slot
        try:
            with gzip.open(path, "rb") as f:
                raw = f.read(MAX_BYTES + 1)
            checksum, body = raw.split(b"\n", 1)
            if len(raw) > MAX_BYTES or hashlib.sha256(body).hexdigest().encode() != checksum:
                raise ValueError("checksum mismatch")
            obj = json.loads(body)
            if (
                obj.get("day") != day
                or obj.get("version") != YIN_CACHE_VERSION
                or obj.get("board_type") != "U"
                or obj.get("input_by") not in ("USER", "codex_automation")
            ):
                self._loaded[day] = None
                return None
            stamp = datetime.fromisoformat(str(obj.get("captured_at") or ""))
            now = shanghai_now()
            close_dt = datetime.combine(date.fromisoformat(day), dt_time(15, 0), _SHANGHAI)
            if not (close_dt <= stamp <= now):
                self._loaded[day] = None
                return None
            if self.target_day and stamp.astimezone(_SHANGHAI).date().isoformat() > self.target_day:
                self._loaded[day] = None
                return None
            if (now - stamp).days >= 35:
                self._loaded[day] = None
                return None
            if not _complete(day, obj.get("data") or {}):
                self._loaded[day] = None
                return None
            self._loaded[day] = obj["data"]
            self.cache_hits.append(day)
            return obj["data"]
        except (FileNotFoundError, OSError, EOFError, zlib.error, ValueError, KeyError, TypeError):
            self._loaded[day] = None
            return None

    def _get(self, method: str, day: str) -> DataResult:
        cached = self._read_day(day)
        key = self._METHOD_TO_KEY[method]
        if cached is not None and cached.get(key) is not None:
            return DataResult(cached[key], f"tushare:{key}")
        return getattr(self.provider, method)(day)

    def get_market_daily_quotes(self, day: str) -> DataResult:
        return self._get("get_market_daily_quotes", day)

    def get_daily_basic(self, day: str) -> DataResult:
        return self._get("get_daily_basic", day)

    def get_adj_factor(self, day: str) -> DataResult:
        return self._get("get_adj_factor", day)

    def get_limit_up_list(self, day: str) -> DataResult:
        return self._get("get_limit_up_list", day)

    def get_suspend_list(self, day: str) -> DataResult:
        return self.provider.get_suspend_list(day)

    def get_trade_calendar(self, *args: Any, **kwargs: Any) -> DataResult:
        return self.provider.get_trade_calendar(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.provider, name)


def _norm_code(raw: Any) -> str:
    return str(raw or "").strip().upper()


def _data_gaps_only(gaps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [g for g in gaps if g.get("kind") not in _NON_DATA_GAP_KINDS]


def _params_match_formal_yin_break(params: Any) -> bool:
    if not isinstance(params, dict):
        return False
    return all(params.get(k) == v for k, v in FORMAL_YIN_BREAK_PARAMS.items())


def _signals_match_date(report: dict[str, Any], trade_date: str) -> bool:
    for key in ("breakouts", "variants"):
        for row in report.get(key) or []:
            if not isinstance(row, dict) or row.get("signal_date") != trade_date:
                return False
    return True


def _extract_astra_map(yin_report: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    if not isinstance(yin_report, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for row in yin_report.get("breakouts") or []:
        code = _norm_code(row.get("ts_code"))
        review = row.get("review")
        if code and isinstance(review, dict):
            out[code] = {
                "verdict": review.get("verdict"),
                "status": review.get("status"),
                "reason": review.get("reason"),
                "model": review.get("model"),
            }
    return out


def _load_scheduled_2015_yin_report(
    trade_date: str, *, course_root: Path = DEFAULT_ARCHIVE_ROOT
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    scan_file = Path(course_root) / "scheduled" / "runs" / trade_date / "2015" / "scan.json"
    if not scan_file.exists():
        return None, None
    try:
        raw = scan_file.read_bytes()
        obj = json.loads(raw)
        if obj.get("day") != trade_date or obj.get("slot") != "2015" or obj.get("sample") is not False:
            return None, None
        yin = (obj.get("reports") or {}).get("yin-break")
        if (
            not isinstance(yin, dict)
            or yin.get("mode") != "post"
            or yin.get("trade_date") != trade_date
            or not _params_match_formal_yin_break(yin.get("params"))
            or not _signals_match_date(yin, trade_date)
        ):
            return None, None
        if yin.get("status") not in ("complete", "empty", "partial"):
            return None, None
        meta = {
            "kind": "scheduled_2015",
            "path": str(scan_file),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "status": yin.get("status"),
        }
        return yin, meta
    except (OSError, ValueError, TypeError, KeyError):
        return None, None


def _load_archived_yin_report(
    trade_date: str, *, course_root: Path = DEFAULT_ARCHIVE_ROOT
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    try:
        env = load_archived_course_model_report(
            "yin-break", trade_date, archive_root=Path(course_root)
        )
        rep = env.get("report")
        if (
            isinstance(rep, dict)
            and rep.get("mode") == "post"
            and rep.get("trade_date") == trade_date
            and _params_match_formal_yin_break(rep.get("params"))
            and _signals_match_date(rep, trade_date)
            and rep.get("status") in ("complete", "empty", "partial")
        ):
            meta = {
                "kind": "archived_yin_break",
                "path": str(Path(course_root) / "yin-break" / f"{trade_date}.json"),
                "sha256": env.get("content_sha256"),
                "status": rep.get("status"),
            }
            return rep, meta
    except (FileNotFoundError, OSError, ValueError, TypeError, KeyError):
        return None, None
    return None, None


def _lookup_current_names(
    provider: Any,
    codes: list[str],
    *,
    lu_list: list[dict[str, Any]] | None,
    daily_map: dict[str, dict[str, Any]] | None,
    allow_live_basic: bool = True,
) -> dict[str, str]:
    """收集观察日可核验的最新证券简称（历史回放关闭非 as-of 的 stock_basic 查询，防未来更名倒灌）。"""
    names: dict[str, str] = {}
    for row in lu_list or []:
        c = _norm_code(row.get("code") or row.get("ts_code"))
        n = str(row.get("name") or "").strip()
        if c and n:
            names[c] = n
    if daily_map:
        for c in codes:
            bar = daily_map.get(c)
            if isinstance(bar, dict):
                n = str(bar.get("name") or "").strip()
                if n:
                    names.setdefault(c, n)
    missing = [c for c in codes if c not in names]
    if allow_live_basic and missing and hasattr(provider, "get_stock_basic_batch"):
        try:
            res = provider.get_stock_basic_batch(missing)
            if res and getattr(res, "success", False) and isinstance(res.data, list):
                for row in res.data:
                    if not isinstance(row, dict):
                        continue
                    c = _norm_code(row.get("ts_code") or row.get("code"))
                    n = str(row.get("name") or "").strip()
                    if c and n:
                        names[c] = n
        except Exception:  # noqa: BLE001 - 名称补充失败不中断，回退已有名称与公告风控索引
            pass
    return names


def _compute_ma_pair(
    cache: _MarketDayCache,
    open_days: list[str],
    day_idx: int,
    code: str,
    cur_af: float | None,
) -> tuple[float | None, float | None]:
    """从 day_idx 向前收集连续有效交易日收盘与复权因子，已核全天停牌跳过，未核缺口立即停步。"""
    if positive_float(cur_af) is None:
        return None, None
    pairs_rev: list[tuple[float, float]] = []
    for i in range(day_idx, -1, -1):
        d = open_days[i]
        daily = cache.get_daily_map(d)
        adj = cache.get_adj_factor_map(d)
        bar = daily.get(code) if daily else None
        af = adj.get(code) if adj else None
        if valid_ohlc(bar) and positive_float(af) is not None:
            assert bar is not None
            pairs_rev.append((float(bar["close"]), float(af)))
            if len(pairs_rev) >= 10:
                break
            continue
        if daily and bar is None and cache.suspended_without_bar(d, code):
            continue
        break
    pairs = list(reversed(pairs_rev))
    ma5 = compute_qfq_ma(pairs, cur_af, 5)
    ma10 = compute_qfq_ma(pairs, cur_af, 10)
    return ma5, ma10


def _resolve_anchors_for_signal(
    rec: dict[str, Any],
    *,
    cache: _MarketDayCache,
    cur_bar: dict[str, Any],
    cur_af: float,
    cur_turnover_f: float | None,
    cur_turnover_t: float | None,
) -> dict[str, Any]:
    """严格提取原始阴线四价与大阴日复权因子；缺源留 None（绝不混用舍入价或突破日因子）。"""
    code = _norm_code(rec.get("ts_code"))
    yin_date = str(rec.get("yin_date") or "").strip()

    yin_af = positive_float(rec.get("yin_adj_factor"))
    yin_open = positive_float(rec.get("yin_open"))
    yin_high = positive_float(rec.get("yin_high"))
    yin_low = positive_float(rec.get("yin_low"))
    yin_close = positive_float(rec.get("yin_close"))

    if yin_date and any(x is None for x in (yin_af, yin_open, yin_high, yin_low, yin_close)):
        y_daily = cache.get_daily_map(yin_date)
        y_adj = cache.get_adj_factor_map(yin_date)
        y_bar = y_daily.get(code) if y_daily else None
        if y_bar and valid_ohlc(y_bar):
            yin_open = yin_open or positive_float(y_bar.get("open"))
            yin_high = yin_high or positive_float(y_bar.get("high"))
            yin_low = yin_low or positive_float(y_bar.get("low"))
            yin_close = yin_close or positive_float(y_bar.get("close"))
        if y_adj and yin_af is None:
            yin_af = positive_float(y_adj.get(code))

    return {
        "yin_open": round(yin_open, 4) if yin_open is not None else None,
        "yin_high": round(yin_high, 4) if yin_high is not None else None,
        "yin_low": round(yin_low, 4) if yin_low is not None else None,
        "yin_close": round(yin_close, 4) if yin_close is not None else None,
        "yin_adj_factor": round(yin_af, 6) if yin_af is not None else None,
        "breakout_open": round(float(cur_bar["open"]), 4),
        "breakout_high": round(float(cur_bar["high"]), 4),
        "breakout_low": round(float(cur_bar["low"]), 4),
        "breakout_close": round(float(cur_bar["close"]), 4),
        "breakout_vol": float(cur_bar["vol"]),
        "breakout_turnover_f": positive_float(cur_turnover_f),
        "breakout_turnover_t": positive_float(cur_turnover_t),
        "breakout_adj_factor": round(cur_af, 6),
    }


def _extract_breakout_meta(
    rec: dict[str, Any],
    *,
    signal_type: str,
    astra_info: dict[str, Any] | None,
) -> dict[str, Any]:
    review = rec.get("review") if isinstance(rec.get("review"), dict) else astra_info
    return {
        "days_since_yin": rec.get("days_since_yin") if signal_type == "breakout" else 1,
        "prev_was_one_word": rec.get("prev_was_one_word"),
        "prev_limit_times": rec.get("prev_limit_times"),
        "yin_vol_ratio": safe_float(rec.get("yin_vol_ratio") or rec.get("vol_ratio")),
        "yin_body_pct": safe_float(rec.get("yin_body_pct")),
        "breakout_pct_chg": safe_float(rec.get("pct_chg")),
        "vol_vs_yin": safe_float(rec.get("vol_vs_yin")),
        "is_shrink_vol": rec.get("is_shrink_vol"),
        "is_expand_vol": rec.get("is_expand_vol"),
        "volume_metric": rec.get("volume_metric"),
        "is_limit_up": rec.get("is_limit_up"),
        "breakout_amount_yi": safe_float(rec.get("breakout_amount_yi")),
        "breakout_total_mv_yi": safe_float(rec.get("breakout_total_mv_yi") or rec.get("total_mv_billion")),
        "variant_closed_above": rec.get("closed_above") if signal_type == "variant" else None,
        "astra_verdict": review.get("verdict") if isinstance(review, dict) else None,
        "astra_status": review.get("status") if isinstance(review, dict) else None,
        "astra_reason": review.get("reason") if isinstance(review, dict) else None,
    }


def _collect_day_signals(
    breakouts: list[dict[str, Any]],
    variants: list[dict[str, Any]],
    *,
    include_variants: bool,
) -> list[tuple[str, bool, dict[str, Any]]]:
    """合并当日标准突破与次日反包变体，同日同股唯一。"""
    variant_codes = {
        _norm_code(v.get("ts_code")) for v in (variants or []) if _norm_code(v.get("ts_code"))
    }
    seen: set[str] = set()
    merged: list[tuple[str, bool, dict[str, Any]]] = []
    for rec in breakouts or []:
        code = _norm_code(rec.get("ts_code"))
        if not code or code in seen:
            continue
        seen.add(code)
        merged.append(("breakout", code in variant_codes, rec))
    if include_variants:
        for rec in variants or []:
            code = _norm_code(rec.get("ts_code"))
            if not code or code in seen:
                continue
            seen.add(code)
            merged.append(("variant", True, rec))
    return merged


def _risk_reason_for(
    risk: SelectionRisk | None, code: str, *names: str
) -> str | None:
    if risk is None:
        return None
    checked_names = [n for n in names if str(n or "").strip()] or [""]
    for nm in checked_names:
        if risk.excludes(code, nm):
            bare = _norm_code(code).split(".")[0]
            info = risk.audit.get("excluded", {}).get(bare)
            if isinstance(info, dict):
                return str(info.get("reason") or "选股风控过滤")
            return "选股风控过滤"
    return None


def _group_stats(items: list[dict[str, Any]]) -> dict[str, Any]:
    cum_vals = [
        v
        for it in items
        if (v := safe_float((it.get("latest") or {}).get("cum_return_pct"))) is not None
    ]
    max_vals = [
        v for it in items if (v := safe_float(it.get("max_high_return_pct"))) is not None
    ]
    dd_vals = [
        v for it in items if (v := safe_float(it.get("max_drawdown_pct"))) is not None
    ]
    wins = sum(1 for v in cum_vals if v > 0)
    return {
        "count": len(items),
        "return_sample_count": len(cum_vals),
        "win_rate_pct": round(wins / len(cum_vals) * 100.0, 1) if cum_vals else None,
        "median_cum_return_pct": round(statistics.median(cum_vals), 2) if cum_vals else None,
        "mean_cum_return_pct": round(sum(cum_vals) / len(cum_vals), 2) if cum_vals else None,
        "median_max_high_return_pct": round(statistics.median(max_vals), 2) if max_vals else None,
        "median_max_drawdown_pct": round(statistics.median(dd_vals), 2) if dd_vals else None,
    }


def _build_summary(
    active_items: list[dict[str, Any]],
    newly_added_ids: set[str],
    exited_today: list[dict[str, Any]],
    archived_items: list[dict[str, Any]],
    gaps: list[dict[str, Any]],
) -> dict[str, Any]:
    by_stage = {k: 0 for k in STAGE_ORDER}
    all_five_held = 0
    extended_count = 0
    pullback_doji_today = 0
    relaunch_today = 0
    variant_active = 0
    for it in active_items:
        st = it.get("stage")
        if st in by_stage:
            by_stage[st] += 1
        if it.get("in_extended_window"):
            extended_count += 1
        if it.get("signal_type") == "variant" or it.get("also_variant"):
            variant_active += 1
        latest = it.get("latest") or {}
        if latest.get("day_status") == "ok":
            levels = latest.get("levels") or {}
            if all(
                (levels.get(k) or {}).get("status") in ("above", "at", "intraday_touch_hold")
                for k in LEVEL_KEYS
            ):
                all_five_held += 1
            evs = latest.get("events") or []
            if "pullback_doji" in evs:
                pullback_doji_today += 1
            if "relaunch" in evs:
                relaunch_today += 1

    all_exited = exited_today + archived_items
    by_exit_reason: dict[str, dict[str, Any]] = {}
    reasons = sorted({str(it.get("exit_reason") or "unknown") for it in all_exited})
    for r in reasons:
        by_exit_reason[r] = _group_stats([it for it in all_exited if it.get("exit_reason") == r])

    by_signal_type = {
        "breakout": _group_stats([it for it in all_exited if it.get("signal_type") == "breakout"]),
        "variant": _group_stats([it for it in all_exited if it.get("signal_type") == "variant"]),
    }
    by_shrink = {
        "shrink": _group_stats(
            [it for it in all_exited if (it.get("breakout_meta") or {}).get("is_shrink_vol") is True]
        ),
        "non_shrink": _group_stats(
            [it for it in all_exited if (it.get("breakout_meta") or {}).get("is_shrink_vol") is False]
        ),
    }

    data_gap_count = len(_data_gaps_only(gaps))
    risk_audit_count = len(gaps) - data_gap_count
    return {
        "active_count": len(active_items),
        "new_today_count": len(newly_added_ids),
        "exited_today_count": len(exited_today),
        "archived_count": len(archived_items),
        "variant_active_count": variant_active,
        "extended_window_count": extended_count,
        "all_five_held_count": all_five_held,
        "pullback_doji_today_count": pullback_doji_today,
        "relaunch_today_count": relaunch_today,
        "gap_count": data_gap_count,
        "risk_excluded_count": risk_audit_count,
        "by_stage": by_stage,
        "exited_stats": {
            "overall": _group_stats(all_exited),
            "by_exit_reason": by_exit_reason,
            "by_signal_type": by_signal_type,
            "by_shrink": by_shrink,
        },
    }


def _sort_active_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    stage_rank = {st: idx for idx, st in enumerate(STAGE_ORDER)}
    return sorted(
        items,
        key=lambda it: (
            stage_rank.get(it.get("stage", ""), 99),
            -(safe_float((it.get("latest") or {}).get("cum_return_pct")) or -999.0),
            it.get("ts_code", ""),
        ),
    )


def _prune_archived(
    archived: list[dict[str, Any]],
    cutoff_date: str | None,
) -> list[dict[str, Any]]:
    if not cutoff_date:
        return archived
    kept = [
        it
        for it in archived
        if not it.get("exit_date") or str(it["exit_date"]) >= cutoff_date
    ]
    return sorted(
        kept,
        key=lambda it: (str(it.get("exit_date") or ""), it.get("ts_code", "")),
        reverse=True,
    )


def _step_one_day(
    *,
    trade_date: str,
    day_idx: int,
    open_days: list[str],
    cache: _MarketDayCache,
    provider: Any,
    prev_active: list[dict[str, Any]],
    prev_archived: list[dict[str, Any]],
    day_breakouts: list[dict[str, Any]],
    day_variants: list[dict[str, Any]],
    astra_map: dict[str, dict[str, Any]],
    risk: SelectionRisk | None,
    params: dict[str, Any],
    entry_origin: str,
    allow_live_name_lookup: bool = True,
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    set[str],
    list[dict[str, Any]],
]:
    daily_map = cache.get_daily_map(trade_date)
    adj_map = cache.get_adj_factor_map(trade_date)
    turn_map = cache.get_turnover_pair_map(trade_date)
    lu_list = cache.get_limit_up_list(trade_date)
    lu_codes = (
        {
            _norm_code(r.get("code") or r.get("ts_code"))
            for r in lu_list
            if _norm_code(r.get("code") or r.get("ts_code"))
        }
        if lu_list is not None
        else None
    )

    gaps: list[dict[str, Any]] = []
    next_active_by_code: dict[str, dict[str, Any]] = {}
    exited_today: list[dict[str, Any]] = []
    newly_added_ids: set[str] = set()

    # 预先获取观察日最新股票名称（用于捕捉 ST/*ST 更名风控）
    signals = _collect_day_signals(
        day_breakouts, day_variants, include_variants=params["include_variants"]
    )
    all_codes = sorted(
        {_norm_code(it["ts_code"]) for it in prev_active}
        | {_norm_code(rec.get("ts_code")) for _, _, rec in signals if _norm_code(rec.get("ts_code"))}
    )
    current_names = _lookup_current_names(
        provider,
        all_codes,
        lu_list=lu_list,
        daily_map=daily_map,
        allow_live_basic=allow_live_name_lookup,
    )

    # 先校验当日可合法入池的新突破/反包，确保同股替换拥有唯一当日日志且优先于普通退出
    prepared_new_items: dict[str, dict[str, Any]] = {}
    for signal_type, also_variant, rec in signals:
        code = _norm_code(rec.get("ts_code"))
        name = current_names.get(code) or str(rec.get("name") or "").strip()
        risk_reason = _risk_reason_for(risk, code, name, str(rec.get("name") or ""))
        if risk_reason:
            gaps.append(
                {
                    "trade_date": trade_date,
                    "ts_code": code,
                    "name": name,
                    "kind": "entry_risk_excluded",
                    "detail": f"突破当日触发风控未入池: {risk_reason}",
                }
            )
            continue

        bar = daily_map.get(code) if daily_map else None
        cur_af = adj_map.get(code) if adj_map else None
        if not valid_ohlc(bar) or positive_float(cur_af) is None:
            gaps.append(
                {
                    "trade_date": trade_date,
                    "ts_code": code,
                    "name": name,
                    "kind": "entry_missing_market",
                    "detail": "突破日行情或复权因子缺失，暂未入池",
                }
            )
            continue
        assert bar is not None and cur_af is not None

        tr_f, tr_t = (turn_map.get(code) or (None, None)) if turn_map else (None, None)
        ma5, ma10 = _compute_ma_pair(cache, open_days, day_idx, code, cur_af)
        is_lu = (code in lu_codes) if lu_codes is not None else rec.get("is_limit_up")
        anchors = _resolve_anchors_for_signal(
            rec,
            cache=cache,
            cur_bar=bar,
            cur_af=float(cur_af),
            cur_turnover_f=tr_f,
            cur_turnover_t=tr_t,
        )
        meta = _extract_breakout_meta(
            rec, signal_type=signal_type, astra_info=astra_map.get(code)
        )
        new_item = build_new_track_item(
            ts_code=code,
            name=name,
            board=str(rec.get("board") or "10cm"),
            industry=str(rec.get("industry") or "").strip(),
            yin_date=str(rec.get("yin_date") or "").strip(),
            breakout_date=trade_date,
            signal_type=signal_type,
            also_variant=also_variant,
            anchors=anchors,
            breakout_meta=meta,
            cur_bar=bar,
            cur_adj_factor=float(cur_af),
            ma5=ma5,
            ma10=ma10,
            is_limit_up=is_lu,
            entry_origin=entry_origin,
        )
        prepared_new_items[code] = new_item

    # 1) 推进既有活跃条目（同日有新突破接替且未触发风控的旧条目直接单条日志 superseded）
    for item in prev_active:
        code = _norm_code(item["ts_code"])
        cur_name = current_names.get(code) or item.get("name", "")
        bar = daily_map.get(code) if daily_map else None
        cur_af = adj_map.get(code) if adj_map else None
        tr_f, tr_t = (turn_map.get(code) or (None, None)) if turn_map else (None, None)
        suspended = bool(daily_map and bar is None and cache.suspended_without_bar(trade_date, code))
        is_lu = (code in lu_codes) if lu_codes is not None else None
        ma5, ma10 = _compute_ma_pair(cache, open_days, day_idx, code, cur_af)
        risk_reason = _risk_reason_for(risk, code, cur_name, item.get("name", ""))

        replacement = prepared_new_items.get(code)
        if not risk_reason and replacement is not None and replacement["track_id"] != item["track_id"]:
            exited_today.append(
                mark_superseded(
                    item,
                    trade_date=trade_date,
                    new_track_id=replacement["track_id"],
                    bar=bar,
                    cur_adj_factor=cur_af,
                    ma5=ma5,
                    ma10=ma10,
                    is_limit_up=is_lu,
                )
            )
            continue

        updated, gap = advance_track_item(
            item,
            trade_date=trade_date,
            bar=bar,
            cur_adj_factor=cur_af,
            ma5=ma5,
            ma10=ma10,
            is_limit_up=is_lu,
            cur_turnover_f=tr_f,
            cur_turnover_t=tr_t,
            suspended=suspended,
            risk_reason=risk_reason,
            params=params,
            current_name=cur_name,
        )
        if gap is not None:
            gaps.append(gap)
        if updated["pool_status"] == "active":
            next_active_by_code[code] = updated
        else:
            exited_today.append(updated)

    # 2) 写入当日新入池条目
    for code, new_item in prepared_new_items.items():
        next_active_by_code[code] = new_item
        newly_added_ids.add(new_item["track_id"])
        if any(
            (new_item["latest"]["levels"].get(k) or {}).get("status") == "missing"
            for k in LEVEL_KEYS
        ):
            missing_names = [
                k
                for k in LEVEL_KEYS
                if (new_item["latest"]["levels"].get(k) or {}).get("status") == "missing"
            ]
            gaps.append(
                {
                    "trade_date": trade_date,
                    "ts_code": code,
                    "name": new_item["name"],
                    "kind": "entry_partial_levels",
                    "detail": f"入池当日部分关键位待核: {','.join(missing_names)}",
                }
            )

    active_sorted = _sort_active_items(list(next_active_by_code.values()))
    retention_idx = max(0, day_idx - params["archive_retention_days"])
    cutoff_date = open_days[retention_idx] if open_days else None
    archived_next = _prune_archived(prev_archived, cutoff_date)
    return active_sorted, exited_today, archived_next, newly_added_ids, gaps


def update_tracker(
    tushare_provider: Any,
    trade_date: str,
    *,
    yin_break_report: dict[str, Any] | None = None,
    cal_map: dict[str, bool] | None = None,
    tracker_root: Path = DEFAULT_TRACKER_ROOT,
    course_root: Path = DEFAULT_ARCHIVE_ROOT,
    cache_root: Path | None = None,
    origin: str = "manual_update",
    input_by: str = "USER",
    use_selection_risk: bool = True,
    max_track_days: int = DEFAULT_MAX_TRACK_DAYS,
    extended_max_days: int = DEFAULT_EXTENDED_MAX_DAYS,
    yin_open_break_days: int = DEFAULT_YIN_OPEN_BREAK_DAYS,
    ma10_break_days: int = DEFAULT_MA10_BREAK_DAYS,
    include_variants: bool = DEFAULT_INCLUDE_VARIANTS,
    archive_retention_days: int = DEFAULT_ARCHIVE_RETENTION_DAYS,
) -> dict[str, Any]:
    """按单日增量推进跟踪池（纯计算，不落盘；若历史链断裂则 fail-closed 拒绝静默重置空池）。"""
    params = default_params(
        max_track_days=max_track_days,
        extended_max_days=extended_max_days,
        yin_open_break_days=yin_open_break_days,
        ma10_break_days=ma10_break_days,
        include_variants=include_variants,
        archive_retention_days=archive_retention_days,
    )
    resolved_cache_root = cache_root if cache_root is not None else (Path(course_root) / ".cache")
    cached_provider = _ReadOnlyYinCacheProvider(
        tushare_provider, cache_root=resolved_cache_root, target_day=trade_date
    )

    # 仅扩展日历窗口以覆盖完整归档保留期与长停牌均线回看（按需懒加载行情，无额外网络开销）
    cal_window = max(MA_LOOKBACK_OPEN_DAYS, params["archive_retention_days"] + 5)
    open_days, cal = resolve_open_dates_ending_at(
        cached_provider, trade_date, cal_window, cal_map=cal_map
    )
    if not open_days or open_days[-1] != trade_date:
        raise ValueError(f"{trade_date} 不是 SSE 开放日")
    prev_trade_date = open_days[-2] if len(open_days) >= 2 else None

    # 载入严格前一开放日快照：区分首次空目录冷启动 vs 已有历史池但前驱缺失（断链阻断）
    prev_snapshot: dict[str, Any] | None = None
    prev_snapshot_sha: str | None = None
    extra_gaps: list[dict[str, Any]] = []
    earlier_dates = [d for d in list_snapshot_dates(root=tracker_root) if d < trade_date]
    dangling_latest: str | None = None
    latest_ptr_file = Path(tracker_root) / "latest.json"
    if latest_ptr_file.exists():
        try:
            ptr_obj = json.loads(latest_ptr_file.read_text(encoding="utf-8"))
            ptr_day = str(ptr_obj.get("trade_date") or "").strip()
            if ptr_day and ptr_day < trade_date:
                dangling_latest = ptr_day
        except (OSError, ValueError, TypeError):
            dangling_latest = "unknown(corrupted_latest.json)"
    if prev_trade_date:
        try:
            prev_snapshot = load_snapshot(prev_trade_date, root=tracker_root, verify_prev_link=True)
            prev_snapshot_sha = prev_snapshot.get("content_sha256")
            if prev_snapshot.get("params") and prev_snapshot["params"] != params:
                raise ValueError(
                    f"前驱快照 {prev_trade_date} 参数与当前不一致，拒绝跨口径续写"
                )
            prev_risk_status = (prev_snapshot.get("sources") or {}).get("selection_risk", {}).get("status")
            if use_selection_risk and prev_risk_status == "disabled":
                raise ValueError(
                    f"前驱快照 {prev_trade_date} 关闭了选股风控，禁止被正式增量任务继承"
                )
        except FileNotFoundError:
            if earlier_dates or dangling_latest:
                last_valid = earlier_dates[-1] if earlier_dates else dangling_latest
                broken_gap = {
                    "trade_date": trade_date,
                    "ts_code": None,
                    "name": None,
                    "kind": "broken_snapshot_chain",
                    "detail": (
                        f"历史跟踪链中断：缺失严格前一开放日 {prev_trade_date} 快照"
                        f"（最近已有快照 {last_valid}），拒绝从空池起步，请先补跑缺失日或重建"
                    ),
                }
                broken_snap = {
                    "schema": SCHEMA_VERSION,
                    "trade_date": trade_date,
                    "prev_trade_date": prev_trade_date,
                    "prev_snapshot_sha256": None,
                    "chain_broken": True,
                    "last_valid_snapshot_date": last_valid,
                    "origin": origin,
                    "status": "source_failed",
                    "input_by": input_by,
                    "generated_at": datetime.now(_SHANGHAI).isoformat(),
                    "params": params,
                    "summary": _build_summary([], set(), [], [], [broken_gap]),
                    "active_items": [],
                    "newly_added_ids": [],
                    "exited_today": [],
                    "archived_items": [],
                    "sources": {
                        "signal_source": {"kind": "aborted_broken_chain", "status": "source_failed"},
                        "yin_cache_hits": [],
                        "selection_risk": {"status": "not_run"},
                        "market_source_errors": [],
                    },
                    "gaps": [broken_gap],
                }
                return stamp_snapshot(broken_snap)
            extra_gaps.append(
                {
                    "trade_date": trade_date,
                    "ts_code": None,
                    "name": None,
                    "kind": "no_prev_snapshot",
                    "detail": f"首次冷启动：未找到 {prev_trade_date} 快照，仅从当日新突破起算（可用 rebuild 回建历史池）",
                }
            )

    prev_active = list(prev_snapshot.get("active_items") or []) if prev_snapshot else []
    prev_archived = (
        list(prev_snapshot.get("exited_today") or []) + list(prev_snapshot.get("archived_items") or [])
        if prev_snapshot
        else []
    )

    # 确定当日 yin-break 信号来源
    signal_source_meta: dict[str, Any]
    entry_origin = "formal_2015"
    report_obj = yin_break_report
    if report_obj is not None:
        if report_obj.get("mode") not in (None, "post"):
            raise ValueError("仅接受盘后(post)模式的 yin-break 报告")
        if report_obj.get("trade_date") not in (None, trade_date):
            raise ValueError(
                f"内联 yin-break 报告日期 {report_obj.get('trade_date')} 与目标日 {trade_date} 不符"
            )
        if report_obj.get("params") is not None and not _params_match_formal_yin_break(
            report_obj.get("params")
        ):
            raise ValueError("内联 yin-break 报告参数不符合正式默认口径")
        if not _signals_match_date(report_obj, trade_date):
            raise ValueError(f"内联 yin-break 报告含非 {trade_date} 的信号日期")
        signal_source_meta = {
            "kind": "inline_report",
            "status": report_obj.get("status"),
        }
        entry_origin = "formal_2015" if origin == "scheduled_2015" else "inline_post"
    else:
        report_obj, meta = _load_scheduled_2015_yin_report(trade_date, course_root=course_root)
        if report_obj is not None and meta is not None:
            signal_source_meta = meta
            entry_origin = "formal_2015"
        else:
            report_obj, meta = _load_archived_yin_report(trade_date, course_root=course_root)
            if report_obj is not None and meta is not None:
                signal_source_meta = meta
                entry_origin = "archived_post"
            else:
                report_obj = scan_yin_break(cached_provider, trade_date, cal_map=cal, mode="post")
                signal_source_meta = {
                    "kind": "live_post_scan",
                    "status": report_obj.get("status"),
                }
                entry_origin = "live_post_scan"

    if not isinstance(report_obj, dict) or report_obj.get("status") == "source_failed":
        extra_gaps.append(
            {
                "trade_date": trade_date,
                "ts_code": None,
                "name": None,
                "kind": "upstream_yin_break_failed",
                "detail": "当日模式三大阴线突破扫描来源失败，无法核验当日新入池标的",
            }
        )
        day_breakouts: list[dict[str, Any]] = []
        day_variants: list[dict[str, Any]] = []
    else:
        if report_obj.get("status") == "partial":
            extra_gaps.append(
                {
                    "trade_date": trade_date,
                    "ts_code": None,
                    "name": None,
                    "kind": "upstream_yin_break_partial",
                    "detail": "当日模式三大阴线突破扫描为部分覆盖，新入池名单可能不完整",
                }
            )
        day_breakouts = list(report_obj.get("breakouts") or [])
        day_variants = list(report_obj.get("variants") or [])

    astra_map = _extract_astra_map(report_obj)
    cache = _MarketDayCache(cached_provider)
    risk = SelectionRisk(trade_date) if use_selection_risk else None
    if risk is not None and risk.audit.get("status") not in ("ok", "complete"):
        extra_gaps.append(
            {
                "trade_date": trade_date,
                "ts_code": None,
                "name": None,
                "kind": "selection_risk_partial",
                "detail": f"选股风控来源未核全（status={risk.audit.get('status')}，cninfo={risk.audit.get('cninfo_status')}）",
            }
        )

    daily_today = cache.get_daily_map(trade_date)
    adj_today = cache.get_adj_factor_map(trade_date)
    core_failed = (not daily_today) or (not adj_today)

    active_items, exited_today, archived_items, newly_added_ids, step_gaps = _step_one_day(
        trade_date=trade_date,
        day_idx=len(open_days) - 1,
        open_days=open_days,
        cache=cache,
        provider=cached_provider,
        prev_active=prev_active,
        prev_archived=prev_archived,
        day_breakouts=day_breakouts,
        day_variants=day_variants,
        astra_map=astra_map,
        risk=risk,
        params=params,
        entry_origin=entry_origin,
        allow_live_name_lookup=(trade_date == shanghai_now().date().isoformat()),
    )
    all_gaps = extra_gaps + step_gaps

    data_gaps = _data_gaps_only(all_gaps)
    if core_failed or (report_obj and report_obj.get("status") == "source_failed" and not prev_active):
        status = "source_failed"
    elif data_gaps or cache.source_errors:
        status = "partial"
    elif not active_items and not exited_today:
        status = "empty"
    else:
        status = "complete"

    summary = _build_summary(active_items, newly_added_ids, exited_today, archived_items, all_gaps)

    snapshot = {
        "schema": SCHEMA_VERSION,
        "trade_date": trade_date,
        "prev_trade_date": prev_trade_date,
        "prev_snapshot_sha256": prev_snapshot_sha,
        "origin": origin,
        "status": status,
        "input_by": input_by,
        "generated_at": datetime.now(_SHANGHAI).isoformat(),
        "params": params,
        "summary": summary,
        "active_items": active_items,
        "newly_added_ids": sorted(newly_added_ids),
        "exited_today": exited_today,
        "archived_items": archived_items,
        "sources": {
            "signal_source": signal_source_meta,
            "yin_cache_hits": sorted(set(cached_provider.cache_hits)),
            "selection_risk": risk.audit if risk is not None else {"status": "disabled"},
            "market_source_errors": list(dict.fromkeys(cache.source_errors)),
        },
        "gaps": all_gaps,
    }
    return stamp_snapshot(snapshot)


def rebuild_tracker(
    tushare_provider: Any,
    end_date: str,
    *,
    days: int = DEFAULT_MAX_TRACK_DAYS,
    cal_map: dict[str, bool] | None = None,
    course_root: Path = DEFAULT_ARCHIVE_ROOT,
    cache_root: Path | None = None,
    input_by: str = "USER",
    use_selection_risk: bool = True,
    watch_days: int = DEFAULT_YIN_WATCH_DAYS,
    max_limit_times: int = DEFAULT_YIN_MAX_LIMIT_TIMES,
    max_mv_billion: float | None = DEFAULT_YIN_MAX_MV_BILLION,
    min_body_pct: float = DEFAULT_YIN_MIN_BODY_PCT,
    min_vol_ratio: float = DEFAULT_YIN_MIN_VOL_RATIO,
    min_break_pct: float = DEFAULT_YIN_MIN_BREAK_PCT,
    max_track_days: int = DEFAULT_MAX_TRACK_DAYS,
    extended_max_days: int = DEFAULT_EXTENDED_MAX_DAYS,
    yin_open_break_days: int = DEFAULT_YIN_OPEN_BREAK_DAYS,
    ma10_break_days: int = DEFAULT_MA10_BREAK_DAYS,
    include_variants: bool = DEFAULT_INCLUDE_VARIANTS,
    archive_retention_days: int = DEFAULT_ARCHIVE_RETENTION_DAYS,
) -> dict[str, Any]:
    """离线冷启动/区间回放：连续推演最近 N 个开放日的突破与每日五线状态机，产出 end_date 快照。"""
    if type(days) is not int or not 1 <= days <= 60:
        raise ValueError("days 必须在 1..60 之间")
    params = default_params(
        max_track_days=max_track_days,
        extended_max_days=extended_max_days,
        yin_open_break_days=yin_open_break_days,
        ma10_break_days=ma10_break_days,
        include_variants=include_variants,
        archive_retention_days=archive_retention_days,
    )
    resolved_cache_root = cache_root if cache_root is not None else (Path(course_root) / ".cache")
    cached_provider = _ReadOnlyYinCacheProvider(
        tushare_provider, cache_root=resolved_cache_root, target_day=end_date
    )

    warmup = max(watch_days + 5, MA_LOOKBACK_OPEN_DAYS)
    total_open_days = warmup + days
    open_days, _ = resolve_open_dates_ending_at(
        cached_provider, end_date, total_open_days, cal_map=cal_map
    )
    if not open_days or open_days[-1] != end_date:
        raise ValueError(f"{end_date} 不是 SSE 开放日")

    replay_start_idx = max(1, len(open_days) - days)
    replay_days = open_days[replay_start_idx:]

    cache = _MarketDayCache(cached_provider)
    sim = simulate_yin_break_window(
        cache,
        open_days,
        watch_days=watch_days,
        max_limit_times=max_limit_times,
        max_mv_billion=max_mv_billion,
        min_body_pct=min_body_pct,
        min_vol_ratio=min_vol_ratio,
        min_break_pct=min_break_pct,
        retain_outcomes_only=False,
    )

    breakouts_by_day: dict[str, list[dict[str, Any]]] = {}
    for rec in sim.get("all_breakouts") or []:
        breakouts_by_day.setdefault(str(rec.get("signal_date")), []).append(rec)
    variants_by_day: dict[str, list[dict[str, Any]]] = {}
    for rec in sim.get("all_variants") or []:
        variants_by_day.setdefault(str(rec.get("signal_date")), []).append(rec)

    active_items: list[dict[str, Any]] = []
    archived_items: list[dict[str, Any]] = []
    exited_today: list[dict[str, Any]] = []
    newly_added_ids: set[str] = set()
    all_gaps: list[dict[str, Any]] = []
    formal_astra_days: list[str] = []
    risk_day_statuses: dict[str, str] = {}
    last_risk: SelectionRisk | None = None

    for offset, d in enumerate(replay_days):
        day_idx = replay_start_idx + offset
        sched_yin, _ = _load_scheduled_2015_yin_report(d, course_root=course_root)
        astra_map = _extract_astra_map(sched_yin)
        if astra_map:
            formal_astra_days.append(d)

        risk = SelectionRisk(d) if use_selection_risk else None
        last_risk = risk
        if risk is not None:
            st = str(risk.audit.get("status") or "unknown")
            risk_day_statuses[d] = st

        prev_archived_pool = exited_today + archived_items
        active_items, exited_today, archived_items, newly_added_ids, step_gaps = _step_one_day(
            trade_date=d,
            day_idx=day_idx,
            open_days=open_days,
            cache=cache,
            provider=cached_provider,
            prev_active=active_items,
            prev_archived=prev_archived_pool,
            day_breakouts=breakouts_by_day.get(d) or [],
            day_variants=variants_by_day.get(d) or [],
            astra_map=astra_map,
            risk=risk,
            params=params,
            entry_origin="rebuilt_post",
            allow_live_name_lookup=False,
        )
        all_gaps.extend(step_gaps)

    if use_selection_risk:
        partial_risk_days = [d for d, st in risk_day_statuses.items() if st not in ("ok", "complete")]
        if partial_risk_days:
            all_gaps.append(
                {
                    "trade_date": end_date,
                    "ts_code": None,
                    "name": None,
                    "kind": "selection_risk_partial",
                    "detail": (
                        f"历史回放区间共 {len(partial_risk_days)}/{len(replay_days)} 个开放日"
                        f"选股风控窗口部分覆盖（历史日开盘啦预警非当日实时快照）"
                    ),
                }
            )

    daily_end = cache.get_daily_map(end_date)
    adj_end = cache.get_adj_factor_map(end_date)
    data_gaps = _data_gaps_only(all_gaps)
    if not daily_end or not adj_end:
        status = "source_failed"
    elif data_gaps or cache.source_errors:
        status = "partial"
    elif not active_items and not exited_today and not archived_items:
        status = "empty"
    else:
        status = "complete"

    summary = _build_summary(active_items, newly_added_ids, exited_today, archived_items, all_gaps)

    risk_source: dict[str, Any]
    if last_risk is not None:
        risk_source = {
            **last_risk.audit,
            "replay_day_statuses": risk_day_statuses,
        }
    else:
        risk_source = {"status": "disabled"}

    snapshot = {
        "schema": SCHEMA_VERSION,
        "trade_date": end_date,
        "prev_trade_date": open_days[-2] if len(open_days) >= 2 else None,
        "prev_snapshot_sha256": None,
        "origin": "rebuilt",
        "rebuilt_window": {
            "start_date": replay_days[0],
            "end_date": replay_days[-1],
            "days": len(replay_days),
        },
        "status": status,
        "input_by": input_by,
        "generated_at": datetime.now(_SHANGHAI).isoformat(),
        "params": params,
        "summary": summary,
        "active_items": active_items,
        "newly_added_ids": sorted(newly_added_ids),
        "exited_today": exited_today,
        "archived_items": archived_items,
        "sources": {
            "signal_source": {
                "kind": "rebuilt_simulation",
                "start_date": replay_days[0],
                "end_date": replay_days[-1],
                "formal_astra_days": formal_astra_days,
            },
            "yin_cache_hits": sorted(set(cached_provider.cache_hits)),
            "selection_risk": risk_source,
            "market_source_errors": list(dict.fromkeys(cache.source_errors)),
        },
        "gaps": all_gaps,
    }
    return stamp_snapshot(snapshot)


def summarize_status_text(snapshot: dict[str, Any], *, filter_code: str | None = None) -> str:
    """生成精简终端可读摘要。"""
    s = snapshot.get("summary") or {}
    by_st = s.get("by_stage") or {}
    lines = [
        f"过大阴跨日跟踪 · {snapshot.get('trade_date')} · 状态={snapshot.get('status')} · 来源={snapshot.get('origin')}",
        (
            f"活跃 {s.get('active_count', 0)} 只（今日新增 {s.get('new_today_count', 0)}｜"
            f"二次启动 {by_st.get('relaunch', 0)}｜"
            f"强势延续 {by_st.get('strong_trend', 0)}｜"
            f"回踩蓄势 {by_st.get('pullback_watch', 0)}｜"
            f"走弱预警 {by_st.get('weak_warning', 0)}｜"
            f"待核均线 {by_st.get('unverified', 0)}）｜"
            f"今日退出 {s.get('exited_today_count', 0)} 只｜历史归档 {s.get('archived_count', 0)} 只｜"
            f"数据缺口 {s.get('gap_count', 0)}｜风控 {s.get('risk_excluded_count', 0)}"
        ),
    ]
    items = list(snapshot.get("active_items") or [])
    if filter_code:
        norm = _norm_code(filter_code)
        items = [
            it
            for it in (
                items
                + list(snapshot.get("exited_today") or [])
                + list(snapshot.get("archived_items") or [])
            )
            if norm in _norm_code(it.get("ts_code"))
        ]
    if items:
        lines.append("")
        for it in items:
            lat = it.get("latest") or {}
            lv = lat.get("levels") or {}
            lv_brief = " ".join(
                f"{k}:{(lv.get(k) or {}).get('status', 'missing')}" for k in LEVEL_KEYS
            )
            st_lbl = STAGE_LABELS.get(it.get("stage", ""), it.get("stage", ""))
            cum = lat.get("cum_return_pct")
            cum_s = f"{cum:+.2f}%" if cum is not None else "待核"
            tags = "/".join(it.get("signal_tags") or [])
            lines.append(
                f"- {it['name']} {it['ts_code']} [{tags}] T+{it['track_open_days']}({it['track_trading_days']}交易日) "
                f"阶段={st_lbl} 累计={cum_s} ｜ {lv_brief}"
            )
    return "\n".join(lines)


def run_scheduled_post_update(
    tushare_provider: Any,
    trade_date: str,
    *,
    yin_break_report: dict[str, Any] | None,
    cal_map: dict[str, bool] | None,
    actor: str,
    course_root: Path = DEFAULT_ARCHIVE_ROOT,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """供 20:15 正式盘后任务收尾调用的纯本地跟踪更新（不推送、不写业务库；超时/断链/source_failed 均不落盘）。"""
    from .report import render_html, render_markdown

    tracker_root = Path(course_root) / "yin-break-tracker"
    snapshot = update_tracker(
        tushare_provider,
        trade_date,
        yin_break_report=yin_break_report,
        cal_map=cal_map,
        tracker_root=tracker_root,
        course_root=Path(course_root),
        cache_root=Path(course_root) / ".cache",
        origin="scheduled_2015",
        input_by=actor,
    )
    if cancel_event is not None and cancel_event.is_set():
        return {
            "model": "yin-break-tracker",
            "trade_date": trade_date,
            "status": "source_failed",
            "gap": "跨日跟踪已超时取消，未写入归档",
        }
    if snapshot.get("chain_broken") or snapshot.get("status") == "source_failed":
        return {
            "model": "yin-break-tracker",
            "trade_date": trade_date,
            "status": "source_failed",
            "chain_broken": bool(snapshot.get("chain_broken")),
            "last_valid_snapshot_date": snapshot.get("last_valid_snapshot_date"),
            "gaps": snapshot.get("gaps"),
        }
    receipt = save_tracker_bundle(
        snapshot,
        render_markdown(snapshot),
        render_html(snapshot),
        root=tracker_root,
        input_by=actor,
        cancel_event=cancel_event,
    )
    return {
        "model": "yin-break-tracker",
        "trade_date": trade_date,
        "status": snapshot["status"],
        "summary": {
            "active_count": snapshot["summary"]["active_count"],
            "new_today_count": snapshot["summary"]["new_today_count"],
            "exited_today_count": snapshot["summary"]["exited_today_count"],
            "gap_count": snapshot["summary"]["gap_count"],
            "risk_excluded_count": snapshot["summary"]["risk_excluded_count"],
        },
        "archive": receipt,
    }
