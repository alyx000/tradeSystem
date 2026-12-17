"""鞠磊 2025-05-06 线下课程第二期：涨停次日放量大阴线突破与次日反包的编排、渲染与历史验证。

出处：`teacher_notes#1493`。
- 核心引擎 `simulate_yin_break_window` 按严格 SSE 开放日顺序推进，同时服务单日只读扫描与多月/年度历史回测，
  盘中按实时行情观察，历史以收盘后证据核验。
- 跨日除权全部通过 `adj_factor` 换算到目标日未复权坐标，缺因子严格 fail-closed 隔离。
- 纯 `[事实]` 状态跟踪与 `[判断]` 观察参考，不写 SQLite 业务表/关注池/计划层，不推送。
"""
from __future__ import annotations

import math
import statistics
from datetime import datetime
from decimal import Decimal
from typing import Any, Callable
from zoneinfo import ZoneInfo

from services.selection_risk import SelectionRisk
from providers.tencent_provider import normalize_trade_date
from services import shape_review
from services.course_model_scanner import (
    _fmt_iso_date,
    _matches_close,
    _quotes_by_code,
    _streak,
    _valid_list,
    resolve_open_dates_ending_at,
)
from utils.course_models import (
    DEFAULT_YIN_MAX_LIMIT_TIMES,
    DEFAULT_YIN_MAX_MV_BILLION,
    DEFAULT_YIN_MIN_BODY_PCT,
    DEFAULT_YIN_MIN_BREAK_PCT,
    DEFAULT_YIN_MIN_VOL_RATIO,
    DEFAULT_YIN_VARIANT_MAX_LOWER_WICK_PCT,
    DEFAULT_YIN_VARIANT_MIN_OPEN_PCT,
    DEFAULT_YIN_WATCH_DAYS,
    evaluate_yin_bar_entry,
    evaluate_yin_breakout,
    evaluate_yin_pullback_doji,
    evaluate_yin_variant_next_day,
    is_20cm_code,
    is_st_or_delisting,
)
from utils.realtime_quote import quote_is_fresh, shanghai_now

_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _safe_float(raw: Any) -> float | None:
    if isinstance(raw, bool):
        return None
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _norm_ts_code(raw: Any) -> str:
    return str(raw or "").strip().upper()


def _fmt_num(val: float | None, suffix: str = "", digits: int = 2) -> str:
    if val is None:
        return "—"
    return f"{val:.{digits}f}{suffix}"


def _fmt_bool(val: bool | None, yes: str = "是", no: str = "否") -> str:
    if val is None:
        return "—"
    return yes if val else no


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


# ---------------------------------------------------------------------------
# 全市场按日批量数据缓存读取（高效支撑 40 日实盘重演与 240 日年度回测）
# ---------------------------------------------------------------------------


PULLBACK_DAYS = 5


def _breakout_path(cache, days, code, entry, bar, factor):
    """阴线最高价为 100。仅复用已核验日线，末根以本次实拍或收盘为准。"""
    level = entry["yin_high"] * entry["yin_adj_factor"]
    path, spikes = [], 0
    for i in range(entry["yin_day_idx"], len(days)):
        offset = i + 1 - len(days)
        if offset == 0:
            row, af = bar, factor
        else:
            row = (cache.get_daily_map(days[i]) or {}).get(code)
            if not row:  # 能走到突破的缺行仅限已核实全天停牌，保留日序间隔。
                continue
            af = cache.get_adj_factor_map(days[i])[code]
        prices = [float(row[k]) * af / level * 100 for k in ("open", "high", "low", "close")]
        if entry["yin_day_idx"] < i < len(days) - 1 and prices[1] > 100 + 1e-9:
            spikes += 1
        path.append([offset, *[round(v, 8) for v in prices]])
    return {"breakout_path": path, "prior_high_cross_count": spikes}


def validate_yin_params(watch_days, max_mv_billion, min_vol_ratio, max_limit_times=3,
                        min_body_pct=3.0, min_break_pct=5.0, min_limit_times=1):
    if type(watch_days) is not int or not 5 <= watch_days <= 120:
        raise ValueError("watch_days 必须在 5..120 之间")
    if type(min_limit_times) is not int or not 1 <= min_limit_times <= 10:
        raise ValueError("min_limit_times 必须在 1..10 之间")
    if type(max_limit_times) is not int or not 1 <= max_limit_times <= 10:
        raise ValueError("max_limit_times 必须在 1..10 之间")
    if min_limit_times > max_limit_times:
        raise ValueError("min_limit_times 不能大于 max_limit_times")
    if max_mv_billion is not None and (not math.isfinite(max_mv_billion) or max_mv_billion <= 0):
        raise ValueError("市值上限必须为正有限数或不限")
    if not math.isfinite(min_vol_ratio) or min_vol_ratio <= 0:
        raise ValueError("最小放量倍数必须为正有限数")
    if not all(math.isfinite(x) and x >= 0 for x in (min_body_pct, min_break_pct)):
        raise ValueError("阴线实体与突破阈值必须为非负有限数")


def _valid_bar(bar):
    if not bar:
        return False
    op, high, low, close, pre, vol = (
        _safe_float(bar.get(k)) for k in ("open", "high", "low", "close", "pre_close", "vol")
    )
    return (all(x is not None and x > 0 for x in (op, high, low, close, pre, vol))
            and low <= min(op, close) <= max(op, close) <= high)


class _MarketDayCache:
    """按交易日缓存全市场日线、涨停名单、总市值与复权因子（仅只读内存缓存）。"""

    def __init__(self, tushare_provider: Any):
        self._tp = tushare_provider
        self._daily: dict[str, dict[str, dict[str, Any]] | None] = {}
        self._limit_up: dict[str, list[dict[str, Any]] | None] = {}
        self._basic_raw: dict[str, list[dict[str, Any]] | None] = {}
        self._mv_billion: dict[str, dict[str, float] | None] = {}
        self._turnover_pair: dict[str, dict[str, tuple[float | None, float | None]] | None] = {}
        self._adj_factor: dict[str, dict[str, float] | None] = {}
        self.sources = set()
        self.source_errors: list[str] = []
        self.factor_conflicts: list[dict[str, Any]] = []
        self._suspended = {}
        self.exclusions = []

    def suspended_without_bar(self, day, code):
        if day not in self._suspended:
            query = getattr(self._tp, "get_suspend_list", None)
            result = query(day) if callable(query) else None
            rows = result.data if result and result.success and isinstance(result.data, list) else []
            self._suspended[day] = {
                row.get("ts_code") for row in rows
                if isinstance(row, dict)
                and _fmt_iso_date(row.get("trade_date")) == day and row.get("suspend_type") == "S"
                and "suspend_timing" in row and row["suspend_timing"] in (None, "")
                and row.get("ts_code") == row.get("code", row.get("ts_code"))
            }
        if code not in self._suspended[day]:
            return False
        record = {"trade_date": day, "ts_code": code, "reason": "无日线且同日有停牌记录", "source": "suspend_d"}
        if record not in self.exclusions:
            self.exclusions.append(record)
        return True

    def get_daily_map(self, day_iso):
        if day_iso not in self._daily:
            res = self._tp.get_market_daily_quotes(day_iso)
            rows = _quotes_by_code(res.data, day_iso) if res.success else {}
            self._daily[day_iso] = rows or None
            if not rows:
                self.source_errors.append(f"{day_iso} 无可核验日线")
            elif len(rows) != len(res.data):
                self.source_errors.append(f"{day_iso} 存在重复、错日或无效日线")
        return self._daily[day_iso]

    def get_limit_up_list(self, day_iso):
        if day_iso not in self._limit_up:
            res = self._tp.get_limit_up_list(day_iso)
            if _valid_list(res, day_iso):
                rows = res.data["stocks"]
                daily = self.get_daily_map(day_iso) or {}
                if any(not _matches_close(r, daily.get(_norm_ts_code(r.get("code") or r.get("ts_code"))))
                       for r in rows):
                    self.source_errors.append(f"{day_iso} 涨停榜与日线收盘不一致")
                    rows = None
            else:
                rows = None
                self.source_errors.append(f"{day_iso} 涨停榜未核验")
            self._limit_up[day_iso] = rows
        return self._limit_up[day_iso]

    def _load_daily_basic_day(self, day_iso: str) -> None:
        """单日全市场 daily_basic 一次拉取，同时保存 total_mv(亿元) 与 (turnover_rate_f, turnover_rate) 双换手率（绝不混用）。"""
        if day_iso in self._mv_billion and day_iso in self._turnover_pair:
            return
        res = self._tp.get_daily_basic(day_iso)
        rows = res.data if res and res.success and isinstance(res.data, list) else None
        if not rows:
            self._mv_billion[day_iso] = None
            self._turnover_pair[day_iso] = None
            self.source_errors.append(f"{day_iso} daily_basic 缺失或未核验")
            return
        mv_map: dict[str, float] = {}
        tr_pair_map: dict[str, tuple[float | None, float | None]] = {}
        seen: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                self.source_errors.append(f"{day_iso} daily_basic 含非 dict 异常行")
                self._mv_billion[day_iso] = None
                self._turnover_pair[day_iso] = None
                return
            code = _norm_ts_code(row.get("ts_code") or row.get("code"))
            alt = _norm_ts_code(row.get("code", code))
            if (not code or code in seen or _fmt_iso_date(row.get("trade_date")) != day_iso
                    or (alt and alt != code)):
                self.source_errors.append(f"{day_iso} daily_basic 日期或代码异常、重复")
                self._mv_billion[day_iso] = None
                self._turnover_pair[day_iso] = None
                return
            seen.add(code)
            mv_val = _safe_float(row.get("total_mv"))
            if mv_val is not None and mv_val > 0:
                mv_map[code] = mv_val / 10000.0
            tr_f_raw = _safe_float(row.get("turnover_rate_f"))
            tr_t_raw = _safe_float(row.get("turnover_rate"))
            tr_f = tr_f_raw if (tr_f_raw is not None and tr_f_raw > 0) else None
            tr_t = tr_t_raw if (tr_t_raw is not None and tr_t_raw > 0) else None
            if tr_f is not None or tr_t is not None:
                tr_pair_map[code] = (tr_f, tr_t)
        self._mv_billion[day_iso] = mv_map or None
        self._turnover_pair[day_iso] = tr_pair_map or None
        if mv_map:
            self.sources.add("total_mv")
        else:
            self.source_errors.append(f"{day_iso} total_mv 缺失或未核验")
        if tr_pair_map:
            self.sources.add("turnover_rate")

    def get_mv_billion_map(self, day_iso):
        if day_iso not in self._mv_billion:
            self._load_daily_basic_day(day_iso)
        return self._mv_billion[day_iso]

    def get_turnover_pair_map(self, day_iso):
        """返回 `{ts_code: (turnover_rate_f, turnover_rate)}`，供双日期同口径比较。"""
        if day_iso not in self._turnover_pair:
            self._load_daily_basic_day(day_iso)
        return self._turnover_pair[day_iso]

    def get_turnover_map(self, day_iso):
        """向后兼容：返回自由流通换手率优先的单值映射（仅供模式一 CYQ 连续换手使用，禁止用于跨日比值）。"""
        pairs = self.get_turnover_pair_map(day_iso)
        if not pairs:
            return None
        return {k: (vf if vf is not None else vt) for k, (vf, vt) in pairs.items() if (vf is not None or vt is not None)}

    def get_adj_factor_map(self, day_iso):
        """单日复权因子：逐行校验类型与日期；单股同日因子冲突仅隔离该票并记入 factor_conflicts 账本。"""
        if day_iso not in self._adj_factor:
            res = self._tp.get_adj_factor(day_iso)
            rows = res.data if res and res.success and isinstance(res.data, list) else None
            if not rows:
                self._adj_factor[day_iso] = None
                self.source_errors.append(f"{day_iso} adj_factor 缺失或未核验")
                return None
            values: dict[str, float] = {}
            seen: set[str] = set()
            conflicted: set[str] = set()
            for row in rows:
                if not isinstance(row, dict):
                    self.source_errors.append(f"{day_iso} adj_factor 含非 dict 异常行")
                    self._adj_factor[day_iso] = None
                    return None
                code = _norm_ts_code(row.get("ts_code") or row.get("code"))
                alt = _norm_ts_code(row.get("code", code))
                if not code or _fmt_iso_date(row.get("trade_date", day_iso)) != day_iso or (alt and alt != code):
                    self.source_errors.append(f"{day_iso} adj_factor 日期或代码异常")
                    self._adj_factor[day_iso] = None
                    return None
                val = _safe_float(row.get("adj_factor"))
                if code in seen:
                    if code in values and (val is None or abs(values[code] - val) > 1e-9):
                        prev_val = values.pop(code)
                        conflicted.add(code)
                        self.factor_conflicts.append({
                            "trade_date": day_iso,
                            "ts_code": code,
                            "prev_factor": prev_val,
                            "conflict_factor": val,
                        })
                    elif code not in conflicted:
                        # 重复同值视为冗余并记冲突隔离以保持保守
                        prev_val = values.pop(code, None)
                        conflicted.add(code)
                        self.factor_conflicts.append({
                            "trade_date": day_iso,
                            "ts_code": code,
                            "prev_factor": prev_val,
                            "conflict_factor": val,
                        })
                    continue
                seen.add(code)
                if val is not None and val > 0:
                    values[code] = val
            if conflicted:
                self.source_errors.append(f"{day_iso} adj_factor 冲突隔离 {len(conflicted)} 只")
            if values:
                self.sources.add("adj_factor")
            else:
                self.source_errors.append(f"{day_iso} adj_factor 缺失或未核验")
            self._adj_factor[day_iso] = values or None
        return self._adj_factor[day_iso]


# ---------------------------------------------------------------------------
# 核心状态机引擎（单日扫描与年度回测共享同一真源）
# ---------------------------------------------------------------------------


def _breakout_day_metrics(cache, day, code, bar):
    """复用突破日日线和换手率查询的同日缓存，金额统一用亿元。"""
    amount = _safe_float(bar.get("amount"))  # Tushare daily 以千元计
    return {
        "breakout_amount_yi": amount / 100_000 if amount is not None and amount > 0 else None,
        "breakout_total_mv_yi": (cache.get_mv_billion_map(day) or {}).get(code),
    }


def simulate_yin_break_window(
    cache: _MarketDayCache,
    open_days: list[str],
    *,
    watch_days: int = DEFAULT_YIN_WATCH_DAYS,
    pullback_watch_days: int = PULLBACK_DAYS,
    min_limit_times: int = 1,
    max_limit_times: int = DEFAULT_YIN_MAX_LIMIT_TIMES,
    max_mv_billion: float | None = DEFAULT_YIN_MAX_MV_BILLION,
    min_body_pct: float = DEFAULT_YIN_MIN_BODY_PCT,
    min_vol_ratio: float = DEFAULT_YIN_MIN_VOL_RATIO,
    min_break_pct: float = DEFAULT_YIN_MIN_BREAK_PCT,
    variant_min_open_pct: float = DEFAULT_YIN_VARIANT_MIN_OPEN_PCT,
    variant_max_lower_wick_pct: float = DEFAULT_YIN_VARIANT_MAX_LOWER_WICK_PCT,
    live_last_day_quotes: dict[str, dict[str, Any]] | None = None,
    live_last_day_stale: list[dict[str, Any]] | None = None,
    retain_outcomes_only: bool = False,
) -> dict[str, Any]:
    """在 `open_days` 上逐日更新涨停后大阴线名单，产出全周期事件及末日快照。

    状态流转：
    - `watching[ts_code]`：已录大阴线，等待突破（最多 `watch_days` 个开放日）；
      - 当 `age == 1` 且 `prev_was_one_word=True` 时，先检测**次日反包变体**；
      - 同一根大阴线只在首次收盘严格站上折算高点时判定，符合阳线和涨幅条件才移入 `post_breakout`；
    - `post_breakout[ts_code]`：已突破，后续 `1..pullback_watch_days` 日跟踪**非一字真实回踩缩量十字星**。
    """
    if not open_days:
        raise ValueError("open_days 不能为空")
    norm_days = [normalize_trade_date(d) for d in open_days]
    if any(not d for d in norm_days) or any(a >= b for a, b in zip(norm_days, norm_days[1:])):
        raise ValueError("open_days 必须非空且严格递增唯一")
    open_days = [str(d) for d in norm_days]
    watching: dict[str, dict[str, Any]] = {}
    post_breakout: dict[str, dict[str, Any]] = {}

    all_entries: list[dict[str, Any]] = []
    all_breakouts: list[dict[str, Any]] = []
    all_pullback_dojis: list[dict[str, Any]] = []
    all_variants: list[dict[str, Any]] = []
    superseded_entries: list[dict[str, Any]] = []
    superseded_breakouts: list[dict[str, Any]] = []
    day_summaries: list[dict[str, Any]] = []

    outcome_until = {}
    last_idx = len(open_days) - 1
    is_live_last = live_last_day_quotes is not None

    for idx in range(1, len(open_days)):
        prev_day = open_days[idx - 1]
        cur_day = open_days[idx]
        use_live = is_live_last and idx == last_idx

        today_daily = live_last_day_quotes if use_live else cache.get_daily_map(cur_day)
        today_adj = cache.get_adj_factor_map(cur_day)
        today_turn_pair = None if use_live else cache.get_turnover_pair_map(cur_day)
        today_lu_list = None if use_live else cache.get_limit_up_list(cur_day)
        today_lu_codes = {
            _norm_ts_code(r.get("code") or r.get("ts_code"))
            for r in (today_lu_list or [])
            if _norm_ts_code(r.get("code") or r.get("ts_code"))
        }

        day_entries: list[dict[str, Any]] = []
        day_breakouts: list[dict[str, Any]] = []
        day_dojis: list[dict[str, Any]] = []
        day_variants: list[dict[str, Any]] = []
        day_variant_watchlist: list[dict[str, Any]] = []

        # 1) 检查观察池中的大阴线标的（先变体、后标准突破）
        to_remove_watch: list[str] = []
        for code, entry in list(watching.items()):
            age = idx - entry["yin_day_idx"]
            if age > watch_days:
                to_remove_watch.append(code)
                continue

            bar = today_daily.get(code) if today_daily else None
            cur_af = today_adj.get(code) if today_adj else None
            yin_af = entry.get("yin_adj_factor")
            if not use_live and today_daily and not bar and cache.suspended_without_bar(cur_day, code):
                continue
            if not _valid_bar(bar) or not cur_af or not yin_af:
                cache.source_errors.append(f"{cur_day} {code} 突破窗口缺行情、量或复权因子")
                # 缺日后不能再确认是否首次突破。
                to_remove_watch.append(code)
                continue
            adj_ratio = yin_af / cur_af

            # 仅限大阴线紧邻次日（age == 1）且前置为一字板：次日反包变体
            if age == 1 and entry["prev_was_one_word"]:
                day_variant_watchlist.append({
                    "ts_code": code,
                    "name": entry["name"],
                    "board": entry["board"],
                    "industry": entry["industry"],
                    "yin_date": entry["yin_date"],
                    "yin_high_adj": round(entry["yin_high"] * adj_ratio, 2),
                    "vol_ratio": entry["vol_ratio"],
                    "is_bald_head": entry["is_bald_head"],
                    "total_mv_billion": entry["total_mv_billion"],
                })
                if bar is not None:
                    ev_var = evaluate_yin_variant_next_day(
                        bar,
                        entry["yin_high"],
                        prev_was_one_word=True,
                        adj_ratio=adj_ratio,
                        min_open_pct=variant_min_open_pct,
                        max_lower_wick_pct=variant_max_lower_wick_pct,
                        mode="live" if use_live else "post",
                    )
                    if ev_var["state"] == "ok" and ev_var["passed"]:
                        var_rec = {
                            "signal_date": cur_day,
                            "signal_day_idx": idx,
                            "ts_code": code,
                            "name": entry["name"],
                            "board": entry["board"],
                            "industry": entry["industry"],
                            "yin_date": entry["yin_date"],
                            "prev_limit_times": entry["prev_limit_times"],
                            "vol_ratio": entry["vol_ratio"],
                            "is_bald_head": entry["is_bald_head"],
                            "total_mv_billion": entry["total_mv_billion"],
                            "signal_adj_factor": cur_af,
                            "quote_time": str(bar.get("quote_time") or "") if use_live else "收盘",
                            **ev_var,
                        }
                        day_variants.append(var_rec)
                        all_variants.append(var_rec)

            # 标准突破检测（T_yin 之后 1..watch_days 日）
            if bar is not None:
                lu_flag = (code in today_lu_codes) if (today_lu_list is not None) else None
                cur_tr_f, cur_tr_t = (today_turn_pair.get(code) or (None, None)) if today_turn_pair else (None, None)
                ev_brk = evaluate_yin_breakout(
                    bar,
                    entry["yin_high"],
                    entry["yin_vol"],
                    adj_ratio=adj_ratio,
                    min_break_pct=min_break_pct,
                    board=entry["board"],
                    is_limit_up=lu_flag,
                    yin_turnover_f=entry.get("yin_turnover_f"),
                    yin_turnover_t=entry.get("yin_turnover_t"),
                    cur_turnover_f=cur_tr_f,
                    cur_turnover_t=cur_tr_t,
                    is_intraday_cumulative=use_live,
                )
                if ev_brk["state"] != "ok":
                    cache.source_errors.append(f"{cur_day} {code} 首次突破无法核验")
                    to_remove_watch.append(code)
                    continue
                # 用未舍入的复权阈值判断。首次收过即结束这根大阴线的观察，
                # 即使当日收阴或涨幅不足，也不能把后续再突破当作首次。
                if not use_live and ev_brk["above_yin_high"]:
                    to_remove_watch.append(code)
                if ev_brk["passed"]:
                    brk_vol = float(bar["vol"])
                    brk_rec = {
                        "signal_date": cur_day,
                        "signal_day_idx": idx,
                        "ts_code": code,
                        "name": entry["name"],
                        "board": entry["board"],
                        "industry": entry["industry"],
                        "yin_date": entry["yin_date"],
                        "days_since_yin": age,
                        "first_close_confirmed": None if use_live else True,
                        "prev_was_one_word": entry["prev_was_one_word"],
                        "prev_limit_times": entry["prev_limit_times"],
                        "yin_vol_ratio": entry["vol_ratio"],
                        "yin_volume_metric": entry.get("volume_metric"),
                        "yin_base_turnover": entry.get("base_turnover"),
                        "yin_cur_turnover": entry.get("cur_turnover"),
                        "yin_body_pct": entry["body_pct"],
                        "total_mv_billion": entry["total_mv_billion"],
                        "signal_adj_factor": cur_af,
                        "quote_time": str(bar.get("quote_time") or "") if use_live else "收盘",
                        **ev_brk,
                    }
                    if use_live:
                        brk_rec.update(price=brk_rec["close"], close=None)
                    else:
                        brk_rec.update(_breakout_day_metrics(cache, cur_day, code, bar))
                    if idx == last_idx and not retain_outcomes_only:
                        brk_rec.update(_breakout_path(cache, open_days, code, entry, bar, cur_af))
                    day_breakouts.append(brk_rec)
                    all_breakouts.append(brk_rec)
                    if use_live:
                        continue  # 盘中仅提示，收盘前不启动回踩观察。
                    if code in post_breakout:
                        superseded_breakouts.append({
                            "ts_code": code,
                            "old_breakout_date": post_breakout[code]["breakout_date"],
                            "new_breakout_date": cur_day,
                        })
                    post_breakout[code] = {
                        **entry,
                        "breakout_date": cur_day,
                        "breakout_day_idx": idx,
                        "breakout_vol": brk_vol,
                        "breakout_turnover_f": cur_tr_f,
                        "breakout_turnover_t": cur_tr_t,
                        "breakout_adj_factor": cur_af,
                        "breakout_close": ev_brk["close"],
                        "breakout_pct_chg": ev_brk["pct_chg"],
                        "breakout_is_shrink": ev_brk["is_shrink_vol"],
                        "breakout_is_lu": ev_brk["is_limit_up"],
                    }

        for code in to_remove_watch:
            watching.pop(code, None)

        # 2) 检查突破后的非一字真实回踩缩量十字星（live 盘中累计量能不判定全天缩量）
        to_remove_pb: list[str] = []
        for code, pb in list(post_breakout.items()):
            pb_age = idx - pb["breakout_day_idx"]
            if pb_age <= 0:
                continue
            if pb_age > pullback_watch_days:
                to_remove_pb.append(code)
                continue
            if use_live:
                continue
            bar = today_daily.get(code) if today_daily else None
            cur_af = today_adj.get(code) if today_adj else None
            yin_af = pb.get("yin_adj_factor")
            brk_af = pb.get("breakout_adj_factor") or yin_af
            if not use_live and today_daily and not bar and cache.suspended_without_bar(cur_day, code):
                continue
            if not _valid_bar(bar) or not cur_af or not yin_af or not brk_af:
                cache.source_errors.append(f"{cur_day} {code} 回踩窗口缺行情、量或复权因子")
                to_remove_pb.append(code)
                continue
            cur_tr_f, cur_tr_t = (today_turn_pair.get(code) or (None, None)) if today_turn_pair else (None, None)
            ev_doji = evaluate_yin_pullback_doji(
                bar,
                pb["yin_high"],
                pb["yin_close"],
                pb["breakout_vol"],
                adj_ratio=yin_af / cur_af,
                breakout_adj_ratio=brk_af / cur_af,
                breakout_close=pb.get("breakout_close"),
                breakout_turnover_f=pb.get("breakout_turnover_f"),
                breakout_turnover_t=pb.get("breakout_turnover_t"),
                cur_turnover_f=cur_tr_f,
                cur_turnover_t=cur_tr_t,
                require_pullback=True,
                is_intraday_cumulative=use_live,
            )
            if ev_doji["state"] == "invalid":
                # 跨除权缺同口径换手率等导致无法核验回踩，显式记缺口并移除防后续误报首次回踩（B2 修复）
                cache.source_errors.append(f"{cur_day} {code} 回踩量能或突破锚点无法同口径核验")
                to_remove_pb.append(code)
                continue
            if ev_doji["state"] == "ok" and ev_doji["passed"]:
                doji_rec = {
                    "signal_date": cur_day,
                    "signal_day_idx": idx,
                    "ts_code": code,
                    "name": pb["name"],
                    "board": pb["board"],
                    "industry": pb["industry"],
                    "yin_date": pb["yin_date"],
                    "breakout_date": pb["breakout_date"],
                    "breakout_is_shrink": pb["breakout_is_shrink"],
                    "breakout_is_lu": pb["breakout_is_lu"],
                    "days_since_breakout": pb_age,
                    "signal_adj_factor": cur_af,
                    **ev_doji,
                }
                day_dojis.append(doji_rec)
                all_pullback_dojis.append(doji_rec)
                to_remove_pb.append(code)

        for code in to_remove_pb:
            post_breakout.pop(code, None)

        # 3) 盘后扫描当日新入池的「涨停后放量大阴线」（live 盘中未收盘不建新大阴线池）
        if not use_live:
            prev_lu = cache.get_limit_up_list(prev_day)
            prev_daily = cache.get_daily_map(prev_day)
            prev_adj = cache.get_adj_factor_map(prev_day)
            prev_turn_pair = cache.get_turnover_pair_map(prev_day)
            today_mv = cache.get_mv_billion_map(cur_day) if max_mv_billion is not None else {}
            if prev_lu and prev_daily and today_daily and today_adj:
                for item in prev_lu:
                    code = _norm_ts_code(item.get("code") or item.get("ts_code"))
                    name = str(item.get("name") or "").strip()
                    if not code or code.endswith(".BJ") or is_st_or_delisting(name):
                        continue
                    prev_bar = prev_daily.get(code)
                    yin_bar = today_daily.get(code)
                    af = today_adj.get(code)
                    p_af = prev_adj.get(code) if prev_adj else None
                    mv_b = today_mv.get(code) if today_mv is not None else None
                    limit_times = _streak(item)
                    if not yin_bar and cache.suspended_without_bar(cur_day, code):
                        continue
                    if limit_times and (limit_times < min_limit_times or limit_times > max_limit_times):
                        continue
                    if (not _valid_bar(prev_bar) or not _valid_bar(yin_bar) or not af or not p_af or not limit_times
                            or isinstance(item.get("limit_times"), bool)
                            or (max_mv_billion is not None and not mv_b)):
                        cache.source_errors.append(f"{cur_day} {code} 入池所需行情、连板、市值或前/当日因子未核全")
                        continue
                    factor_known = bool(p_af and af)
                    cross_ex_entry = bool(factor_known and abs(p_af - af) > 1e-9)
                    p_tr_f, p_tr_t = (prev_turn_pair.get(code) or (None, None)) if prev_turn_pair else (None, None)
                    y_tr_f, y_tr_t = (today_turn_pair.get(code) or (None, None)) if today_turn_pair else (None, None)
                    ev_in = evaluate_yin_bar_entry(
                        prev_bar,
                        yin_bar,
                        prev_limit_times=limit_times,
                        total_mv_billion=mv_b,
                        min_limit_times=min_limit_times,
                        max_limit_times=max_limit_times,
                        max_mv_billion=max_mv_billion,
                        min_body_pct=min_body_pct,
                        min_vol_ratio=min_vol_ratio,
                        prev_turnover_f=p_tr_f,
                        prev_turnover_t=p_tr_t,
                        yin_turnover_f=y_tr_f,
                        yin_turnover_t=y_tr_t,
                        cross_ex_date=cross_ex_entry,
                        factor_known=factor_known,
                    )
                    if ev_in["state"] == "invalid":
                        cache.source_errors.append(f"{cur_day} {code} 入池量能或前日因子无法同口径核验")
                        continue
                    if ev_in["state"] == "ok" and ev_in["passed"]:
                        entry_rec = {
                            "ts_code": code,
                            "name": name,
                            "board": "20cm" if is_20cm_code(code) else "10cm",
                            "industry": str(item.get("industry") or "").strip(),
                            "limit_up_date": prev_day,
                            "yin_date": cur_day,
                            "yin_day_idx": idx,
                            "yin_adj_factor": af,
                            **ev_in,
                        }
                        if code in watching:
                            superseded_entries.append({
                                "ts_code": code,
                                "old_yin_date": watching[code]["yin_date"],
                                "new_yin_date": cur_day,
                            })
                        watching[code] = entry_rec
                        day_entries.append(entry_rec)
                        all_entries.append(entry_rec)

        if retain_outcomes_only:
            # 年度回看只保留近五日信号的后续价格，上一日全市场数据完成入池核对后即可释放。
            for signal in day_breakouts + day_dojis + day_variants:
                outcome_until[signal["ts_code"]] = idx + 6
            cache._mv_billion.pop(prev_day, None)
            cache._turnover_pair.pop(prev_day, None)
            cache._daily[prev_day] = {
                k: v for k, v in (cache._daily.get(prev_day) or {}).items()
                if outcome_until.get(k, -1) >= idx - 1
            }
            if cache._adj_factor.get(prev_day):
                cache._adj_factor[prev_day] = {
                    k: v for k, v in cache._adj_factor[prev_day].items()
                    if outcome_until.get(k, -1) >= idx - 1
                }
        day_summaries.append({
            "trade_date": cur_day,
            "new_entries": len(day_entries),
            "breakouts": len(day_breakouts),
            "pullback_dojis": len(day_dojis),
            "variants": len(day_variants),
            "active_pool_size": len(watching),
        })

        if idx == last_idx:
            # 构造末日活跃观察池按距大阴线高点远近排序，方便盘后次日盯盘
            active_watch_snapshot: list[dict[str, Any]] = []
            for code, entry in watching.items():
                bar = today_daily.get(code) if today_daily else None
                cur_af = today_adj.get(code) if today_adj else None
                yin_af = entry.get("yin_adj_factor")
                if not bar or not cur_af or not yin_af:
                    continue
                adj_ratio = yin_af / cur_af
                yin_high_adj = entry["yin_high"] * adj_ratio
                px = _safe_float(bar.get("price"))
                if px is None:
                    px = _safe_float(bar.get("close"))
                dist_pct = round((yin_high_adj - px) / px * 100.0, 2) if (px and px > 0) else None
                active_watch_snapshot.append({
                    "ts_code": code,
                    "name": entry["name"],
                    "board": entry["board"],
                    "industry": entry["industry"],
                    "yin_date": entry["yin_date"],
                    "age_days": idx - entry["yin_day_idx"],
                    "prev_was_one_word": entry["prev_was_one_word"],
                    "prev_limit_times": entry["prev_limit_times"],
                    "vol_ratio": entry["vol_ratio"],
                    "total_mv_billion": entry["total_mv_billion"],
                    "yin_high_adj": round(yin_high_adj, 2),
                    "latest_price": round(px, 2) if px else None,
                    "dist_to_high_pct": dist_pct,
                })
            active_watch_snapshot.sort(
                key=lambda r: (
                    r["dist_to_high_pct"] if r["dist_to_high_pct"] is not None else 999.0,
                    -r["vol_ratio"],
                )
            )
            last_day_snapshot = {
                "new_entries": day_entries,
                "breakouts": day_breakouts,
                "pullback_dojis": day_dojis,
                "variants": day_variants,
                "variant_watchlist": day_variant_watchlist,
                "active_pool": active_watch_snapshot,
                "stale_or_missing": list(live_last_day_stale or []),
            }

    return {
        "open_days": open_days,
        "next_live_codes": sorted(
            {k for k, e in watching.items() if last_idx - e["yin_day_idx"] < watch_days}
            | {k for k, e in post_breakout.items() if last_idx - e["breakout_day_idx"] < pullback_watch_days}
        ),
        "all_entries": all_entries,
        "all_breakouts": all_breakouts,
        "all_pullback_dojis": all_pullback_dojis,
        "all_variants": all_variants,
        "superseded_entries": superseded_entries,
        "superseded_breakouts": superseded_breakouts,
        "day_summaries": day_summaries,
        "last_day": last_day_snapshot if len(open_days) >= 2 else {},
    }


def scan_yin_break(
    tushare_provider: Any,
    trade_date: str,
    *,
    mode: str = "post",
    sina_provider: Any | None = None,
    watch_days: int = DEFAULT_YIN_WATCH_DAYS,
    min_limit_times: int = 1,
    max_limit_times: int = DEFAULT_YIN_MAX_LIMIT_TIMES,
    max_mv_billion: float | None = DEFAULT_YIN_MAX_MV_BILLION,
    min_body_pct: float = DEFAULT_YIN_MIN_BODY_PCT,
    min_vol_ratio: float = DEFAULT_YIN_MIN_VOL_RATIO,
    min_break_pct: float = DEFAULT_YIN_MIN_BREAK_PCT,
    now: datetime | None = None,
    cal_map: dict[str, bool] | None = None,
    before_live: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """扫描目标交易日的涨停次日放量大阴线突破（待突破名单 + 标准突破 + 回踩十字星 + 次日反包变体）。"""
    if mode not in ("post", "live"):
        raise ValueError("mode 仅支持 'post' 或 'live'")
    validate_yin_params(
        watch_days, max_mv_billion, min_vol_ratio, max_limit_times, min_body_pct, min_break_pct, min_limit_times
    )
    day_iso = normalize_trade_date(trade_date)
    if not day_iso:
        raise ValueError("trade_date 不能为空")

    params = {
        "mode": mode,
        "first_close_only": True,
        "watch_days": watch_days,
        "min_limit_times": min_limit_times,
        "max_limit_times": max_limit_times,
        "max_mv_billion": max_mv_billion,
        "min_body_pct": min_body_pct,
        "min_vol_ratio": min_vol_ratio,
        "min_break_pct": min_break_pct,
    }

    try:
        # 最早突破后还需覆盖完整回踩窗及入池前一日
        open_days, _ = resolve_open_dates_ending_at(
            tushare_provider, day_iso, watch_days + PULLBACK_DAYS + 2, cal_map=cal_map
        )
        if mode == "live" and shanghai_now(now).date().isoformat() != day_iso:
            raise ValueError("盘中模式仅支持上海当日")
        if open_days[-1] != day_iso:
            raise ValueError(f"{day_iso} 非上交所开放交易日（最近开放日为 {open_days[-1]}）")
    except Exception as exc:
        return {
            "schema": "course-model-yin-break-v1",
            "model": "yin-break",
            "trade_date": day_iso,
            "mode": mode,
            "generated_at": datetime.now(_SHANGHAI).isoformat(),
            "status": "source_failed",
            "error": f"交易日历核验失败: {exc}",
            "params": params,
            "summary": {},
            "new_entries": [],
            "breakouts": [],
            "pullback_dojis": [],
            "variants": [],
            "variant_watchlist": [],
            "active_pool": [],
            "stale_or_missing": [],
            "source_errors": [],
        }

    cache = _MarketDayCache(tushare_provider)

    live_quotes_map: dict[str, dict[str, Any]] | None = None
    live_stale: list[dict[str, Any]] = []
    if mode == "live":
        if sina_provider is None:
            raise ValueError("live 模式必须传入 sina_provider")
        # 先跑截至前一日的历史池，拿到所有需要盯盘的股票代码
        pre_sim = simulate_yin_break_window(
            cache,
            open_days[:-1],
            watch_days=watch_days,
            min_limit_times=min_limit_times,
            max_limit_times=max_limit_times,
            max_mv_billion=max_mv_billion,
            min_body_pct=min_body_pct,
            min_vol_ratio=min_vol_ratio,
            min_break_pct=min_break_pct,
        )
        pool_codes = pre_sim["next_live_codes"]
        # 定时任务可提前构建截至昨天的观察池，当日数据必须等到指定时点。
        if before_live is not None:
            before_live()
        if pool_codes:
            rt_res = sina_provider.get_realtime_quotes(pool_codes)
            if not rt_res.success or not rt_res.data:
                return {
                    "schema": "course-model-yin-break-v1",
                    "model": "yin-break",
                    "trade_date": day_iso,
                    "mode": mode,
                    "generated_at": datetime.now(_SHANGHAI).isoformat(),
                    "status": "source_failed",
                    "error": f"获取实时行情失败: {rt_res.error or '空结果'}",
                    "params": params,
                    "summary": {},
                    "new_entries": [],
                    "breakouts": [],
                    "pullback_dojis": [],
                    "variants": [],
                    "variant_watchlist": [],
                    "active_pool": [],
                    "stale_or_missing": [],
                    "source_errors": cache.source_errors,
                }
            check_now = shanghai_now(now)
            raw_map = _quotes_by_code(rt_res.data, day_iso, kind="live")
            live_quotes_map = {}
            for code in pool_codes:
                q = raw_map.get(code)
                if not q:
                    live_stale.append({"ts_code": code, "reason": "实时行情缺失"})
                    continue
                fresh, reason, quoted_at = quote_is_fresh(q, check_now)
                if not fresh or quoted_at is None or quoted_at.date().isoformat() != day_iso or quoted_at > check_now:
                    live_stale.append({
                        "ts_code": code,
                        "reason": reason or f"实时行情时间超前或与 {day_iso} 不一致",
                    })
                    continue
                # 仅构建明确单位字段，绝不继承未经核验的原始 vol（M6 修复）
                raw_v = _safe_float(q.get("volume"))
                if raw_v is None or raw_v <= 0:
                    live_stale.append({"ts_code": code, "reason": "实时成交量缺失或非法"})
                    continue
                q_norm = {
                    "code": code,
                    "ts_code": code,
                    "open": q.get("open"),
                    "high": q.get("high"),
                    "low": q.get("low"),
                    "close": q.get("price"),
                    "price": q.get("price"),
                    "pre_close": q.get("pre_close"),
                    "vol": raw_v / 100.0,  # Sina 股 -> 手
                    "quote_date": q.get("quote_date"),
                    "quote_time": q.get("quote_time"),
                }
                clock = quoted_at.strftime("%H:%M:%S")
                if not ("09:30:00" <= clock <= "11:30:00" or "13:00:00" <= clock <= "15:00:00") or not _valid_bar(q_norm):
                    live_stale.append({"ts_code": code, "reason": "非交易时段或实时量价无效"})
                    continue
                live_quotes_map[code] = q_norm
        else:
            live_quotes_map = {}

    sim = simulate_yin_break_window(
        cache,
        open_days,
        watch_days=watch_days,
        min_limit_times=min_limit_times,
        max_limit_times=max_limit_times,
        max_mv_billion=max_mv_billion,
        min_body_pct=min_body_pct,
        min_vol_ratio=min_vol_ratio,
        min_break_pct=min_break_pct,
        live_last_day_quotes=live_quotes_map,
        live_last_day_stale=live_stale,
    )
    ld = sim["last_day"]
    risk = SelectionRisk(day_iso, shanghai_now(now).strftime("%H%M%S") if mode == "live" else None)
    for key in ("breakouts", "variants", "new_entries", "pullback_dojis", "variant_watchlist", "active_pool"):
        ld[key] = risk.keep(ld.get(key) or [])

    cache.source_errors = list(dict.fromkeys(cache.source_errors))
    if (not any(cache._limit_up.values()) or "adj_factor" not in cache.sources
            or (max_mv_billion is not None and "total_mv" not in cache.sources)
            or (mode == "post" and not cache.get_daily_map(day_iso))
            or (mode == "live" and live_stale and not live_quotes_map)):
        status = "source_failed"
    elif cache.source_errors or live_stale:
        status = "partial"
    elif not (ld.get("breakouts") or ld.get("variants") or ld.get("new_entries") or ld.get("pullback_dojis")):
        status = "empty"
    else:
        status = "complete"

    return {
        "schema": "course-model-yin-break-v1",
        "model": "yin-break",
        "trade_date": day_iso,
        "window_start": open_days[0],
        "mode": mode,
        "generated_at": datetime.now(_SHANGHAI).isoformat(),
        "status": status,
        "params": params,
        "summary": {
            "new_entry_count": len(ld.get("new_entries") or []),
            "new_one_word_entry_count": sum(1 for x in (ld.get("new_entries") or []) if x.get("prev_was_one_word")),
            "breakout_count": len(ld.get("breakouts") or []),
            "pullback_doji_count": None if mode == "live" else len(ld.get("pullback_dojis") or []),
            "pullback_doji_status": "not_evaluated_intraday" if mode == "live" else "evaluated",
            "variant_watchlist_count": len(ld.get("variant_watchlist") or []),
            "variant_hit_count": len(ld.get("variants") or []),
            "active_pool_count": len(ld.get("active_pool") or []),
            "stale_or_missing_count": len(live_stale),
            "source_error_count": len(cache.source_errors),
        },
        "selection_risk": risk.audit,
        "new_entries": ld.get("new_entries") or [],
        "breakouts": ld.get("breakouts") or [],
        "pullback_dojis": ld.get("pullback_dojis") or [],
        "variants": ld.get("variants") or [],
        "variant_watchlist": ld.get("variant_watchlist") or [],
        "active_pool": ld.get("active_pool") or [],
        "stale_or_missing": live_stale,
        "suspended": cache.exclusions,
        "source_errors": cache.source_errors[:20],
    }


# ---------------------------------------------------------------------------
# 历史回测（支撑过去 20 ~ 250 个交易日全量只读实证，含前复权收益核算）
# ---------------------------------------------------------------------------


def _forward_qfq_outcomes(
    cache: _MarketDayCache,
    open_days: list[str],
    code: str,
    signal_idx: int,
    entry_price: float,
    entry_af: float,
    *,
    signal_high: float | None = None,
    board: str = "10cm",
    horizons: tuple[int, ...] = (1, 2, 3, 4, 5),
) -> dict[str, Any]:
    """基于前复权因子折算 `entry_price` 后的未来 1..5 日严格无前视 OHLC 表现。

    - 始终保存连续 `t1..t5`（A1 修复，绝不丢弃 `t4`）；
    - 记录 `is_one_word_up` / `is_one_word_down` / `open_at_limit_up` / `suspended_days`；
    - 记录 `broke_signal_high_3d`（严格突破信号日最高价）。
    """
    out: dict[str, Any] = {}
    covered: list[int] = []
    suspended_days: list[int] = []
    max_high_3d: float | None = None
    max_high_5d: float | None = None
    min_low_3d: float | None = None
    broke_sig_high_3d = False
    lu_thr = 19.5 if board == "20cm" else 9.5
    base = Decimal(str(entry_af)) * Decimal(str(entry_price))
    sig_hi_base = (
        Decimal(str(entry_af)) * Decimal(str(signal_high))
        if (signal_high is not None and math.isfinite(signal_high) and signal_high > 0)
        else None
    )

    max_h = max(horizons) if horizons else 5
    for h in range(1, max_h + 1):
        target_idx = signal_idx + h
        if target_idx >= len(open_days):
            break
        d = open_days[target_idx]
        dm = cache.get_daily_map(d)
        afm = cache.get_adj_factor_map(d)
        # 注意：retain_outcomes_only 精简缓存可能将当日 dm 收缩为空 dict {}，
        # 因此须判 `dm is not None`（而非 `if dm`），避免跳过已核实停牌检查！
        if dm is not None and code not in dm and cache.suspended_without_bar(d, code):
            suspended_days.append(h)
            continue
        if not dm or not afm or code not in dm or code not in afm:
            continue
        bar = dm[code]
        cur_af = afm[code]
        if not _valid_bar(bar) or cur_af <= 0 or entry_af <= 0:
            continue
        hi = float(bar["high"])
        lo = float(bar["low"])
        cl = float(bar["close"])
        op = float(bar["open"])
        pre_c = float(bar["pre_close"])
        day_pct = (cl - pre_c) / pre_c * 100.0 if pre_c > 0 else 0.0
        open_day_pct = (op - pre_c) / pre_c * 100.0 if pre_c > 0 else 0.0
        one_word_bar = abs(hi - lo) <= 1e-6 and abs(op - cl) <= 1e-6
        is_one_word_up = one_word_bar and day_pct >= lu_thr
        is_one_word_down = one_word_bar and day_pct <= -lu_thr
        open_at_limit_up = open_day_pct >= lu_thr

        # 按原始精度计算阈值，显示时才舍入。
        hi_pct, lo_pct, cl_pct, op_pct = (
            float((Decimal(str(px)) * Decimal(str(cur_af)) - base) * 100 / base)
            for px in (hi, lo, cl, op)
        )
        covered.append(h)
        if h <= 3:
            max_high_3d = hi_pct if max_high_3d is None else max(max_high_3d, hi_pct)
            min_low_3d = lo_pct if min_low_3d is None else min(min_low_3d, lo_pct)
            if sig_hi_base is not None and Decimal(str(hi)) * Decimal(str(cur_af)) > sig_hi_base:
                broke_sig_high_3d = True
        if h <= 5:
            max_high_5d = hi_pct if max_high_5d is None else max(max_high_5d, hi_pct)
        out[f"t{h}"] = {
            "date": d,
            "open_pct": op_pct,
            "high_pct": hi_pct,
            "low_pct": lo_pct,
            "close_pct": cl_pct,
            "is_one_word_up": is_one_word_up,
            "is_one_word_down": is_one_word_down,
            "open_at_limit_up": open_at_limit_up,
        }
    missing = [
        h for h in range(1, min(max_h + 1, len(open_days) - signal_idx))
        if h not in covered and h not in suspended_days
    ]
    if missing:
        cache.source_errors.append(f"{open_days[signal_idx]} {code} 后续缺日 {missing}")
    out["covered_days"] = covered
    out["suspended_days"] = suspended_days
    out["missing_days"] = missing
    if covered[:3] != [1, 2, 3]:
        max_high_3d = min_low_3d = None
        out["broke_signal_high_3d"] = None
    else:
        out["broke_signal_high_3d"] = broke_sig_high_3d if sig_hi_base is not None else None
    if covered[:5] != [1, 2, 3, 4, 5]:
        max_high_5d = None
    out["max_high_3d_pct"] = max_high_3d
    out["min_low_3d_pct"] = min_low_3d
    out["max_high_5d_pct"] = max_high_5d
    return out


def _apply_multiplicative_cost(gross_pct: float, cost_pct: float) -> float:
    """精确双边乘除费用模型（买入/卖出各半边费率 `half = cost_pct / 200`）。"""
    half = cost_pct / 200.0
    return ((1.0 + gross_pct / 100.0) * (1.0 - half) / (1.0 + half) - 1.0) * 100.0


def simulate_tradable_exit(
    fwd: dict[str, Any],
    *,
    entry_mode: str = "t1_open",
    hold_days: int = 1,
    cost_pct: float = 0.20,
) -> dict[str, Any]:
    """可执行成交与退出状态机（严格处理参数校验、T+1、一字涨跌停、停牌与缺日分离、精准双边费用）。

    - 校验 `entry_mode` ∈ `("t1_open", "t0_close")`、`hold_days` 合法正整数且不超 5 日窗口、`cost_pct` ∈ `[0, 10)`；
    - `holding_worst_low_pct`：覆盖从实际入场日（`t1_open` 含 T+1 当日！）至实际退出日全程最低偏离；
    - `exitable_max_high_pct`：仅统计可退出日（`h >= first_exit_h` 且非一字跌停）最高价扣费后净值，恒满足 `>= net_close_pct`；
    - 遇未经证实的数据缺失（非 `suspended_days`）立即返回 `exit_path_incomplete`，绝不静默顺延。
    """
    if entry_mode not in ("t1_open", "t0_close"):
        raise ValueError(f"非法 entry_mode: {entry_mode!r}")
    if type(hold_days) is not int or hold_days < 1:
        raise ValueError("hold_days 必须为正整数")
    max_hold = 4 if entry_mode == "t1_open" else 5
    if hold_days > max_hold:
        raise ValueError(f"{entry_mode} 模式下 hold_days 不能超过 {max_hold}")
    if not isinstance(cost_pct, (int, float)) or isinstance(cost_pct, bool) or not math.isfinite(cost_pct) or not 0.0 <= cost_pct < 10.0:
        raise ValueError("cost_pct 必须在 [0, 10) 之间")

    suspended_set = set(fwd.get("suspended_days") or [])
    entry_uncertain = False
    holding_worst_low_raw: float | None = None

    if entry_mode == "t1_open":
        t1 = fwd.get("t1")
        if not t1:
            return {
                "status": "entry_suspended" if 1 in suspended_set else "missing_entry",
                "exit_day": None,
                "entry_uncertain": False,
                "exit_blocked": False,
                "net_close_pct": None,
                "net_close_positive": None,
                "net_high_pct": None,
                "exitable_max_high_pct": None,
                "exitable_high_up3": None,
                "target_day_net_high_pct": None,
                "worst_low_pct": None,
                "holding_worst_low_pct": None,
            }
        if t1.get("is_one_word_up"):
            return {
                "status": "entry_blocked",
                "exit_day": None,
                "entry_uncertain": False,
                "exit_blocked": False,
                "net_close_pct": None,
                "net_close_positive": None,
                "net_high_pct": None,
                "exitable_max_high_pct": None,
                "exitable_high_up3": None,
                "target_day_net_high_pct": None,
                "worst_low_pct": None,
                "holding_worst_low_pct": None,
            }
        entry_uncertain = bool(t1.get("open_at_limit_up"))
        entry_mult = 1.0 + t1["open_pct"] / 100.0
        if entry_mult <= 0:
            return {
                "status": "invalid_entry",
                "exit_day": None,
                "entry_uncertain": entry_uncertain,
                "exit_blocked": False,
                "net_close_pct": None,
                "net_close_positive": None,
                "net_high_pct": None,
                "exitable_max_high_pct": None,
                "exitable_high_up3": None,
                "target_day_net_high_pct": None,
                "worst_low_pct": None,
                "holding_worst_low_pct": None,
            }
        # A4① 修复：T+1 开盘已成交，当日最低偏离必须计入持仓全程风险！
        holding_worst_low_raw = ((1.0 + t1["low_pct"] / 100.0) / entry_mult - 1.0) * 100.0
        first_exit_h = 2
        target_exit_h = 1 + hold_days
    else:
        entry_mult = 1.0
        first_exit_h = 1
        target_exit_h = hold_days

    exit_blocked = False
    block_reasons: list[str] = []
    chosen_exit: tuple[int, float] | None = None
    exitable_max_high_raw: float | None = None
    target_day_high_raw: float | None = None

    for h in range(first_exit_h, 6):
        bar = fwd.get(f"t{h}")
        if not bar:
            if h in suspended_set:
                # 已核实停牌：顺延并显式标记 exit_blocked
                if h >= target_exit_h:
                    exit_blocked = True
                    block_reasons.append(f"t{h}:suspended")
                continue
            # A2 修复：未经证实的普通数据缺失不得静默顺延，返回 exit_path_incomplete
            return {
                "status": "exit_path_incomplete",
                "missing_day": f"t{h}",
                "exit_day": None,
                "entry_uncertain": entry_uncertain,
                "exit_blocked": exit_blocked,
                "block_reasons": block_reasons,
                "net_close_pct": None,
                "net_close_positive": None,
                "net_high_pct": None,
                "exitable_max_high_pct": None,
                "exitable_high_up3": None,
                "target_day_net_high_pct": None,
                "worst_low_pct": round(holding_worst_low_raw, 2) if holding_worst_low_raw is not None else None,
                "holding_worst_low_pct": round(holding_worst_low_raw, 2) if holding_worst_low_raw is not None else None,
            }

        hi_vs_entry = ((1.0 + bar["high_pct"] / 100.0) / entry_mult - 1.0) * 100.0
        lo_vs_entry = ((1.0 + bar["low_pct"] / 100.0) / entry_mult - 1.0) * 100.0
        cl_vs_entry = ((1.0 + bar["close_pct"] / 100.0) / entry_mult - 1.0) * 100.0

        # 每个实际持有日均计入持仓全程风险
        holding_worst_low_raw = lo_vs_entry if holding_worst_low_raw is None else min(holding_worst_low_raw, lo_vs_entry)

        # A4② 修复：一字跌停锁死日不可退出，不得贡献可执行最高冲高！
        if not bar.get("is_one_word_down"):
            exitable_max_high_raw = hi_vs_entry if exitable_max_high_raw is None else max(exitable_max_high_raw, hi_vs_entry)
            if h == target_exit_h:
                target_day_high_raw = hi_vs_entry

        if h < target_exit_h:
            continue
        if bar.get("is_one_word_down"):
            exit_blocked = True
            block_reasons.append(f"t{h}:limit_down_locked")
            continue
        chosen_exit = (h, cl_vs_entry)
        break

    if chosen_exit is None:
        # 窗口末仍被一字跌停或停牌锁死，取最后可得日收盘作未平仓浮亏
        last_cl_raw: float | None = None
        for h in range(5, first_exit_h - 1, -1):
            bar = fwd.get(f"t{h}")
            if bar:
                last_cl_raw = ((1.0 + bar["close_pct"] / 100.0) / entry_mult - 1.0) * 100.0
                break
        net_cl_raw = _apply_multiplicative_cost(last_cl_raw, cost_pct) if last_cl_raw is not None else None
        net_hi_raw = _apply_multiplicative_cost(exitable_max_high_raw, cost_pct) if exitable_max_high_raw is not None else None
        tgt_hi_raw = _apply_multiplicative_cost(target_day_high_raw, cost_pct) if target_day_high_raw is not None else None
        return {
            "status": "exit_blocked_unresolved" if exit_blocked else "missing_exit",
            "exit_day": None,
            "entry_uncertain": entry_uncertain,
            "exit_blocked": exit_blocked,
            "block_reasons": block_reasons,
            "net_close_pct_raw": net_cl_raw,
            "net_close_pct": round(net_cl_raw, 2) if net_cl_raw is not None else None,
            "net_close_positive": (net_cl_raw > 0.0) if net_cl_raw is not None else None,
            "net_high_pct": round(net_hi_raw, 2) if net_hi_raw is not None else None,
            "exitable_max_high_pct_raw": net_hi_raw,
            "exitable_max_high_pct": round(net_hi_raw, 2) if net_hi_raw is not None else None,
            "exitable_high_up3": (net_hi_raw >= 3.0) if net_hi_raw is not None else None,
            "target_day_net_high_pct": round(tgt_hi_raw, 2) if tgt_hi_raw is not None else None,
            "worst_low_pct": round(holding_worst_low_raw, 2) if holding_worst_low_raw is not None else None,
            "holding_worst_low_pct": round(holding_worst_low_raw, 2) if holding_worst_low_raw is not None else None,
        }

    exit_h, raw_cl = chosen_exit
    net_cl_raw = _apply_multiplicative_cost(raw_cl, cost_pct)
    net_hi_raw = _apply_multiplicative_cost(exitable_max_high_raw, cost_pct) if exitable_max_high_raw is not None else None
    tgt_hi_raw = _apply_multiplicative_cost(target_day_high_raw, cost_pct) if target_day_high_raw is not None else None
    return {
        "status": "exited_after_block" if exit_blocked else "filled_and_exited",
        "exit_day": f"t{exit_h}",
        "entry_uncertain": entry_uncertain,
        "exit_blocked": exit_blocked,
        "block_reasons": block_reasons,
        "net_close_pct_raw": net_cl_raw,
        "net_close_pct": round(net_cl_raw, 2),
        "net_close_positive": net_cl_raw > 0.0,
        "net_high_pct": round(net_hi_raw, 2) if net_hi_raw is not None else None,
        "exitable_max_high_pct_raw": net_hi_raw,
        "exitable_max_high_pct": round(net_hi_raw, 2) if net_hi_raw is not None else None,
        "exitable_high_up3": (net_hi_raw >= 3.0) if net_hi_raw is not None else None,
        "target_day_net_high_pct": round(tgt_hi_raw, 2) if tgt_hi_raw is not None else None,
        "worst_low_pct": round(holding_worst_low_raw, 2) if holding_worst_low_raw is not None else None,
        "holding_worst_low_pct": round(holding_worst_low_raw, 2) if holding_worst_low_raw is not None else None,
    }


def backtest_yin_break(
    tushare_provider: Any,
    *,
    end_date: str,
    days: int = 60,
    watch_days: int = DEFAULT_YIN_WATCH_DAYS,
    min_limit_times: int = 1,
    max_limit_times: int = DEFAULT_YIN_MAX_LIMIT_TIMES,
    max_mv_billion: float | None = DEFAULT_YIN_MAX_MV_BILLION,
    min_body_pct: float = DEFAULT_YIN_MIN_BODY_PCT,
    min_vol_ratio: float = DEFAULT_YIN_MIN_VOL_RATIO,
    min_break_pct: float = DEFAULT_YIN_MIN_BREAK_PCT,
    cost_pct: float = 0.20,
) -> dict[str, Any]:
    """对过去 `days` 个交易日（含前置预热与尾部 5 日完整结算）做涨停次日放量大阴线突破全量事实与可执行回测。"""
    if days < 1 or days > 260:
        raise ValueError("days 必须在 1..260 之间")
    validate_yin_params(
        watch_days, max_mv_billion, min_vol_ratio, max_limit_times, min_body_pct, min_break_pct, min_limit_times
    )
    # 尾部预留 5 个完整结算开放日（t1..t5），避免右截尾（L1 修复）
    total_needed = watch_days + PULLBACK_DAYS + days + 6
    open_days, _ = resolve_open_dates_ending_at(tushare_provider, end_date, total_needed)
    cache = _MarketDayCache(tushare_provider)

    sim = simulate_yin_break_window(
        cache,
        open_days,
        watch_days=watch_days,
        min_limit_times=min_limit_times,
        max_limit_times=max_limit_times,
        max_mv_billion=max_mv_billion,
        min_body_pct=min_body_pct,
        min_vol_ratio=min_vol_ratio,
        min_break_pct=min_break_pct,
        retain_outcomes_only=True,
    )

    start_idx = watch_days + PULLBACK_DAYS + 1
    end_idx = len(open_days) - 6  # 保证每个信号日至少拥有完整 T+1..T+5

    breakout_samples: list[dict[str, Any]] = []
    for rec in sim["all_breakouts"]:
        sidx = rec["signal_day_idx"]
        if not (start_idx <= sidx <= end_idx):
            continue
        fwd = _forward_qfq_outcomes(
            cache, open_days, rec["ts_code"], sidx, rec["close"], rec["signal_adj_factor"],
            signal_high=rec.get("high"), board=rec.get("board", "10cm"),
        )
        trad = simulate_tradable_exit(fwd, entry_mode="t1_open", hold_days=1, cost_pct=cost_pct)
        breakout_samples.append({**rec, "forward": fwd, "tradable": trad})

    doji_samples: list[dict[str, Any]] = []
    for rec in sim["all_pullback_dojis"]:
        sidx = rec["signal_day_idx"]
        if not (start_idx <= sidx <= end_idx) or not rec.get("close"):
            continue
        fwd = _forward_qfq_outcomes(
            cache, open_days, rec["ts_code"], sidx, rec["close"], rec["signal_adj_factor"],
            signal_high=rec.get("high"), board=rec.get("board", "10cm"),
        )
        trad = simulate_tradable_exit(fwd, entry_mode="t0_close", hold_days=3, cost_pct=cost_pct)
        doji_samples.append({**rec, "forward": fwd, "tradable": trad})

    variant_samples: list[dict[str, Any]] = []
    for rec in sim["all_variants"]:
        sidx = rec["signal_day_idx"]
        if not (start_idx <= sidx <= end_idx):
            continue
        fwd_close = _forward_qfq_outcomes(
            cache, open_days, rec["ts_code"], sidx, rec["price"], rec["signal_adj_factor"],
            signal_high=rec.get("high"), board=rec.get("board", "10cm"),
        )
        trad = simulate_tradable_exit(fwd_close, entry_mode="t0_close", hold_days=1, cost_pct=cost_pct)
        variant_samples.append({**rec, "forward_vs_close": fwd_close, "tradable": trad})

    def _agg_forward(rows: list[dict[str, Any]], key: str = "forward") -> dict[str, Any]:
        valid = [r[key] for r in rows if r.get(key, {}).get("t1")]
        n = len(valid)
        if not n:
            return {"count": 0, "total": len(rows), "complete_3d": 0, "complete_5d": 0}
        t1_hi = [x["t1"]["high_pct"] for x in valid]
        t1_cl = [x["t1"]["close_pct"] for x in valid]
        h3 = [x["max_high_3d_pct"] for x in valid if x.get("max_high_3d_pct") is not None]
        l3 = [x["min_low_3d_pct"] for x in valid if x.get("min_low_3d_pct") is not None]
        h5 = [x["max_high_5d_pct"] for x in valid if x.get("max_high_5d_pct") is not None]
        t3_cl = [x["t3"]["close_pct"] for x in valid if x.get("t3")]
        bsh3 = [x["broke_signal_high_3d"] for x in valid if x.get("broke_signal_high_3d") is not None]

        # 可执行状态机汇总（全部采用未舍入原始布尔，修复 C2；单列路径不完整与开盘不确定）
        trads = [r["tradable"] for r in rows if isinstance(r.get("tradable"), dict)]
        entry_blocked = sum(1 for t in trads if t["status"] == "entry_blocked")
        entry_uncertain_cnt = sum(1 for t in trads if t.get("entry_uncertain"))
        exit_blocked_cnt = sum(1 for t in trads if t.get("exit_blocked"))
        exit_incomplete_cnt = sum(1 for t in trads if t["status"] == "exit_path_incomplete")
        unresolved_cnt = sum(1 for t in trads if t["status"] == "exit_blocked_unresolved")
        exited = [t for t in trads if t["status"] in ("filled_and_exited", "exited_after_block") and t.get("net_close_pct_raw") is not None]
        filled_net_cl = [t["net_close_pct_raw"] for t in exited]
        filled_net_hi = [t["exitable_max_high_pct_raw"] for t in exited if t.get("exitable_max_high_pct_raw") is not None]
        filled_worst_lo = [t["holding_worst_low_pct"] for t in exited if t.get("holding_worst_low_pct") is not None]
        pos_cl_cnt = sum(1 for t in exited if t.get("net_close_positive") is True)
        up3_hi_cnt = sum(1 for t in exited if t.get("exitable_high_up3") is True)

        return {
            "count": n, "total": len(rows), "complete_3d": len(h3), "complete_5d": len(h5),
            "t1_higher_high_rate": round(sum(1 for v in t1_hi if v > 0) / n * 100.0, 1),
            "t1_up3_rate": round(sum(1 for v in t1_hi if v >= 3.0) / n * 100.0, 1),
            "t1_pos_close_rate": round(sum(1 for v in t1_cl if v > 0) / n * 100.0, 1),
            "t1_high_pct": _metric_stats(t1_hi),
            "t1_close_pct": _metric_stats(t1_cl),
            "higher_high_3d_rate": round(sum(1 for v in h3 if v > 0) / len(h3) * 100.0, 1) if h3 else None,
            "broke_signal_high_3d_rate": round(sum(1 for v in bsh3 if v) / len(bsh3) * 100.0, 1) if bsh3 else None,
            "up3_3d_rate": round(sum(1 for v in h3 if v >= 3.0) / len(h3) * 100.0, 1) if h3 else None,
            "up5_3d_rate": round(sum(1 for v in h3 if v >= 5.0) / len(h3) * 100.0, 1) if h3 else None,
            "max_high_3d_pct": _metric_stats(h3),
            "min_low_3d_pct": _metric_stats(l3),
            "t3_close_pct": _metric_stats(t3_cl),
            "tradable": {
                "filled_count": len(exited),
                "entry_blocked_count": entry_blocked,
                "entry_uncertain_count": entry_uncertain_cnt,
                "exit_blocked_count": exit_blocked_cnt,
                "exit_path_incomplete_count": exit_incomplete_cnt,
                "unresolved_count": unresolved_cnt,
                "cost_pct": cost_pct,
                "cost_model": "multiplicative",
                "net_high_up3_rate": round(up3_hi_cnt / len(filled_net_hi) * 100.0, 1) if filled_net_hi else None,
                "net_pos_close_rate": round(pos_cl_cnt / len(exited) * 100.0, 1) if exited else None,
                "net_high_pct": _metric_stats(filled_net_hi),
                "net_close_pct": _metric_stats(filled_net_cl),
                "holding_worst_low_pct": _metric_stats(filled_worst_lo),
            },
        }

    return {
        "schema": "course-model-backtest-yin-break-v2",
        "model": "yin-break",
        "params": {
            "first_close_only": True,
            "watch_days": watch_days,
            "min_limit_times": min_limit_times,
            "max_limit_times": max_limit_times,
            "max_mv_billion": max_mv_billion,
            "min_vol_ratio": min_vol_ratio,
            "min_body_pct": min_body_pct,
            "min_break_pct": min_break_pct,
            "cost_pct": cost_pct,
        },
        "status": ("source_failed" if not any(cache._limit_up.values()) or "adj_factor" not in cache.sources
                   or (max_mv_billion is not None and "total_mv" not in cache.sources)
                   else "partial" if cache.source_errors else "complete"),
        "window": {
            "warmup_start": open_days[0],
            "start_signal_date": open_days[start_idx],
            "end_signal_date": open_days[end_idx],
            "last_outcome_date": open_days[-1],
            "signal_days": end_idx - start_idx + 1,
        },
        "summary": {
            "breakout_all": _agg_forward(breakout_samples),
            "breakout_limit_up": _agg_forward([r for r in breakout_samples if r.get("is_limit_up")]),
            "breakout_non_limit_up": _agg_forward([r for r in breakout_samples if r.get("is_limit_up") is False]),
            "breakout_shrink_vol": _agg_forward([r for r in breakout_samples if r.get("is_shrink_vol") is True]),
            "breakout_expand_vol": _agg_forward([r for r in breakout_samples if r.get("is_expand_vol") is True]),
            "breakout_shrink_limit_up": _agg_forward([r for r in breakout_samples if r.get("is_limit_up") and r.get("is_shrink_vol") is True]),
            "breakout_prev_one_word": _agg_forward([r for r in breakout_samples if r.get("prev_was_one_word")]),
            "breakout_vol_3x": _agg_forward([r for r in breakout_samples if (r.get("yin_vol_ratio") or 0) >= 3.0]),
            "pullback_doji": _agg_forward(doji_samples),
            "variant_vs_close": _agg_forward(variant_samples, key="forward_vs_close"),
            "source_error_count": len(cache.source_errors),
            "factor_conflict_count": len(cache.factor_conflicts),
            "superseded_entry_count": len(sim.get("superseded_entries") or []),
        },
        "breakouts": breakout_samples,
        "pullback_dojis": doji_samples,
        "variants": variant_samples,
        "superseded_entries": sim.get("superseded_entries") or [],
        "superseded_breakouts": sim.get("superseded_breakouts") or [],
        "factor_conflicts": cache.factor_conflicts[:100],
        "suspended": cache.exclusions,
        "source_errors": cache.source_errors[:30],
    }


# ---------------------------------------------------------------------------
# Markdown 渲染
# ---------------------------------------------------------------------------


def render_yin_break_markdown(report: dict[str, Any]) -> str:
    day = report.get("trade_date", "")
    mode = report.get("mode", "post")
    status = report.get("status", "")
    summary = report.get("summary") or {}
    params = report.get("params") or {}
    mode_label = "盘中实时快照" if mode == "live" else "盘后日线扫描"

    lines = [
        f"# 涨停次日放量大阴线突破（{day} · {mode_label}）",
        "",
        f"> 出处：`teacher_notes#1493`（鞠磊 20250506 线下课）｜历史起点：`{report.get('window_start', '—')}`｜状态：`{status}`",
        "> 定位：纯 `[事实]` 形态与状态池追踪，不构成买卖建议，不自动写入关注池或交易计划。",
        "",
    ]
    if status == "source_failed":
        lines.append(f"**[来源失败]** {report.get('error') or '核心行情源不可用。'}")
        return "\n".join(lines)

    price_label = "实时价" if mode == "live" else "收盘价"
    price_field = "price" if mode == "live" else "close"
    breakout_label = "突破大阴线最高价"
    if params.get("first_close_only"):
        breakout_label = "盘中突破大阴线最高价（待收盘确认）" if mode == "live" else "收盘首次突破大阴线最高价"
        lines.append("每根大阴线仅在首次收盘严格站上折算高点时判定。首次站上未满足阳线或涨幅条件，后续不再入选。")
    if mode == "live":
        lines.append("盘中量比按报价时刻的累计成交量计算，形态尚待收盘确认。")
    cap = params.get("max_mv_billion")
    cap_text = f"总市值≤{cap}亿" if cap is not None else "总市值不限"
    if status == "partial":
        lines.append("仅统计已核验样本，覆盖不完整，缺失部分未计算。")
    doji_text = (
        "未计算（盘中累计量能，待收盘）"
        if summary.get("pullback_doji_status") == "not_evaluated_intraday"
        else f"**`{summary.get('pullback_doji_count', 0)}`** 只"
    )
    lines.extend([
        "## 一、口径与当日状态汇总 [事实]",
        "",
        f"- **入池口径**：前日涨停（`{params.get('min_limit_times', 1)}..{params.get('max_limit_times')}`板、剔ST/北交所）∩ 当日真阴实体≥`{params.get('min_body_pct')}%` ∩ 放量≥`{params.get('min_vol_ratio')}x`（同口径换手率优先）∩ {cap_text}；观察窗 `{params.get('watch_days')}` 开放日",
        f"- **当日计数**：{breakout_label} **`{summary.get('breakout_count', 0)}`** 只 ｜ 突破后缩量十字星 {doji_text} ｜ 次日反包变体命中 **`{summary.get('variant_hit_count', 0)}`** / 待盯 `{summary.get('variant_watchlist_count', 0)}` 只 ｜ 今天新增的放量大阴线 **`{summary.get('new_entry_count', 0)}`** 只（一字后大阴 `{summary.get('new_one_word_entry_count', 0)}` 只）｜ 收盘价尚未突破大阴线最高价 `{summary.get('active_pool_count', 0)}` 只",
        "",
    ])

    variants = report.get("variants") or []
    lines.append("## 二、次日反包变体命中（一字板大阴线紧邻次日突破最高价）[事实]")
    lines.append("")
    if not variants:
        lines.append("已核验样本中未发现反包变体。")
    else:
        lines.append("| 代码 | 名称 | 行业 | 大阴日 | 开盘% | 下影% | 形态参考线 | 现价 | 当日涨跌% | 倍量 | 光头阴 | 市值(亿) |")
        lines.append("|---|---|---|---|---:|---:|---:|---:|---:|---:|---|---:|")
        for r in variants:
            lines.append(
                f"| {r['ts_code']} | {r['name']} | {r['industry'] or '—'} | {r['yin_date']} | "
                f"{_fmt_num(r['open_pct_chg'], '%')} | {_fmt_num(r['lower_wick_pct'], '%')} | "
                f"{_fmt_num(r['yin_high_adj'])} | {_fmt_num(r['price'])} | {_fmt_num(r['pct_chg'], '%')} | "
                f"{_fmt_num(r['vol_ratio'], 'x')} | {_fmt_bool(r['is_bald_head'])} | {_fmt_num(r['total_mv_billion'])} |"
            )

    breakouts = report.get("breakouts") or []
    lines.extend(["", f"## 三、{breakout_label} · 股价高于开盘价且涨幅 > {params.get('min_break_pct')}% [事实]", ""])
    if not breakouts:
        lines.append("已核验样本中未发现标准突破。")
    else:
        extra = " 突破日成交额(亿) | 突破日总市值(亿) |" if mode == "post" else ""
        lines.append(f"| 代码 | 名称 | 板型 | 行业 | 大阴日 | 间隔日 | 涨停突破 | 缩量突破 | 量比(vs阴) | 涨跌幅% | {price_label} | 大阴线最高价（复权） | 前一字 | 大阴线日总市值(亿) |{extra}")
        lines.append("|---|---|---|---|---|---:|---|---|---:|---:|---:|---:|---|---:|" + ("---:|---:|" if extra else ""))
        for r in breakouts:
            values = (
                f" {_fmt_num(r.get('breakout_amount_yi'))} | {_fmt_num(r.get('breakout_total_mv_yi'))} |"
                if extra else ""
            )
            lines.append(
                f"| {r['ts_code']} | {r['name']} | {r['board']} | {r['industry'] or '—'} | "
                f"{r['yin_date']} | {r['days_since_yin']} | {_fmt_bool(r['is_limit_up'])} | "
                f"{_fmt_bool(r['is_shrink_vol'])} | {_fmt_num(r['vol_vs_yin'], 'x')} | "
                f"{shape_review.yin_gain(r, params)} | {_fmt_num(r[price_field])} | {_fmt_num(r['yin_high_adj'])} | "
                f"{_fmt_bool(r['prev_was_one_word'])} | {_fmt_num(r['total_mv_billion'])} |{values}"
            )

    lines.extend(shape_review.report_lines(report, breakouts))
    dojis = report.get("pullback_dojis") or []
    if dojis:
        lines.extend(["", "## 四、突破后缩量回踩十字星观察 [事实]", ""])
        lines.append(f"| 代码 | 名称 | 突破日 | 间隔 | {price_label} | 大阴线最高价（复权） | 实体% | 缩量比(vs突破) |")
        lines.append("|---|---|---|---:|---:|---:|---:|---:|")
        for r in dojis:
            lines.append(
                f"| {r['ts_code']} | {r['name']} | {r['breakout_date']} | {r['days_since_breakout']} | "
                f"{_fmt_num(r[price_field])} | {_fmt_num(r['yin_high_adj'])} | "
                f"{_fmt_num(r['body_pct'], '%')} | {_fmt_num(r['vol_vs_break'], 'x')} |"
            )

    new_entries = report.get("new_entries") or []
    if new_entries:
        lines.extend(["", "## 五、今天新增的放量大阴线（含明日反包预警价）[事实]", ""])
        lines.append("| 代码 | 名称 | 行业 | 前连板 | 前一字 | 实体跌幅% | 放量倍数 | 大阴线最高价 | 光头阴 | 市值(亿) |")
        lines.append("|---|---|---|---:|---|---:|---:|---:|---|---:|")
        for r in new_entries:
            lines.append(
                f"| {r['ts_code']} | {r['name']} | {r['industry'] or '—'} | {r['prev_limit_times']} | "
                f"{_fmt_bool(r['prev_was_one_word'], '★一字', '否')} | {_fmt_num(r['body_pct'], '%')} | "
                f"{_fmt_num(r['vol_ratio'], 'x')} | {_fmt_num(r['yin_high'])} | "
                f"{_fmt_bool(r['is_bald_head'])} | {_fmt_num(r['total_mv_billion'])} |"
            )

    pool = report.get("active_pool") or []
    if pool:
        lines.extend([
            "",
            "## 六、收盘价尚未突破大阴线最高价（按与最高价的距离排序，最多 15 只）[事实]",
            "",
            "最高价包含上影线，已按当日复权。盘中超过最高价的股票也会保留到收盘确认。",
            "",
        ])
        lines.append("| 代码 | 名称 | 大阴日 | 已过交易日 | 现价 | 大阴线最高价（复权） | 距突破% | 倍量 | 前一字 | 市值(亿) |")
        lines.append("|---|---|---|---:|---:|---:|---:|---:|---|---:|")
        for r in pool[:15]:
            lines.append(
                f"| {r['ts_code']} | {r['name']} | {r['yin_date']} | {r['age_days']} | "
                f"{_fmt_num(r['latest_price'])} | {_fmt_num(r['yin_high_adj'])} | "
                f"{_fmt_num(r['dist_to_high_pct'], '%')} | {_fmt_num(r['vol_ratio'], 'x')} | "
                f"{_fmt_bool(r['prev_was_one_word'])} | {_fmt_num(r['total_mv_billion'])} |"
            )

    if report.get("suspended"):
        lines.extend(["", "### 观察窗内停牌且无日线的样本"])
        for row in report["suspended"]:
            lines.append(f"- {row['trade_date']} {row['ts_code']}（suspend_d）")
    if report.get("stale_or_missing") or report.get("source_errors"):
        lines.extend(["", "## 七、缺口与隔离项 [事实]", ""])
        for item in report.get("stale_or_missing") or []:
            lines.append(f"- `{item['ts_code']}`: {item['reason']}")
        for err in report.get("source_errors") or []:
            lines.append(f"- {err}")

    return "\n".join(lines)


def render_yin_break_backtest_markdown(result: dict[str, Any]) -> str:
    win = result.get("window") or {}
    s = result.get("summary") or {}
    lines = [
        f"# 涨停次日放量大阴线突破 · 历史回看（{win.get('start_signal_date')} ~ {win.get('end_signal_date')}，共 {win.get('signal_days')} 开放日）",
        "",
        f"> 状态 {result['status']}，缺口 {s['source_error_count']} 项。样本列依次为次日可核验数、完整三日数、信号总数。变体仅以信号日收盘为基准。",
        f"有停牌记录且无日线的样本共 {len(result.get('suspended', []))} 个。",
        *result.get("source_errors", []),
        "",
        "| 分组 | 样本数 | T+1 超收盘 | T+1 冲高≥3% | T+1 高均/中位 | T+1 收均/中位 | 3日超收盘 / 破信号最高 | 3日冲高≥3% | 3日最高均/中位 | 3日最低中位 | 可执行扣费净收均/中 |",
        "|---|---:|---:|---:|---|---|---|---|---|---|---|",
    ]
    if result.get("params", {}).get("first_close_only"):
        lines.insert(2, "标准突破只统计首次收盘站上大阴线折算高点且当日满足阳线与涨幅条件的样本。")
    rows_meta = [
        ("标准突破·全样本", s.get("breakout_all")),
        ("标准突破·涨停突破", s.get("breakout_limit_up")),
        ("标准突破·非涨停", s.get("breakout_non_limit_up")),
        ("标准突破·缩量突破", s.get("breakout_shrink_vol")),
        ("标准突破·放量突破", s.get("breakout_expand_vol")),
        ("标准突破·缩量涨停突破", s.get("breakout_shrink_limit_up")),
        ("标准突破·前一字板大阴", s.get("breakout_prev_one_word")),
        ("标准突破·三倍量以上大阴", s.get("breakout_vol_3x")),
        ("突破后缩量十字星回踩", s.get("pullback_doji")),
        ("次日反包变体(vs当日收盘)", s.get("variant_vs_close")),
    ]
    for label, g in rows_meta:
        if not g or not g.get("count"):
            lines.append(f"| {label} | 0/0/{(g or {}).get('total', 0)} | — | — | — | — | — | — | — | — | — |")
            continue
        t1h = g.get("t1_high_pct") or {}
        t1c = g.get("t1_close_pct") or {}
        h3 = g.get("max_high_3d_pct") or {}
        l3 = g.get("min_low_3d_pct") or {}
        tr = g.get("tradable") or {}
        tr_nc = tr.get("net_close_pct") or {}
        lines.append(
            f"| {label} | {g['count']}/{g['complete_3d']}/{g['total']} | {_fmt_num(g.get('t1_higher_high_rate'), '%', 1)} | "
            f"{_fmt_num(g.get('t1_up3_rate'), '%', 1)} | "
            f"{_fmt_num(t1h.get('mean'), '%')}/{_fmt_num(t1h.get('median'), '%')} | "
            f"{_fmt_num(t1c.get('mean'), '%')}/{_fmt_num(t1c.get('median'), '%')} | "
            f"{_fmt_num(g.get('higher_high_3d_rate'), '%', 1)}/{_fmt_num(g.get('broke_signal_high_3d_rate'), '%', 1)} | "
            f"{_fmt_num(g.get('up3_3d_rate'), '%', 1)} | "
            f"{_fmt_num(h3.get('mean'), '%')}/{_fmt_num(h3.get('median'), '%')} | "
            f"{_fmt_num(l3.get('median'), '%')} | "
            f"{_fmt_num(tr_nc.get('mean'), '%')}/{_fmt_num(tr_nc.get('median'), '%')} |"
        )
    return "\n".join(lines)
