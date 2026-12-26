"""单日扫描与历史回测共用的涨停次日放量大阴线状态机和行情缓存。"""
from __future__ import annotations

import math
from typing import Any

from providers.tencent_provider import normalize_trade_date
from services.course_model_scanner import (
    _fmt_iso_date,
    _matches_close,
    _quotes_by_code,
    _streak,
    _valid_list,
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


def _active_watch_snapshot(watching, today_daily, today_adj, idx):
    """只读末日观察池，按距复权高点的距离、量比排序。"""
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
    return active_watch_snapshot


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
                            "yin_adj_factor": yin_af,
                            "yin_open": entry["yin_open"],
                            "yin_high": entry["yin_high"],
                            "yin_low": entry["yin_low"],
                            "yin_close": entry["yin_close"],
                            "yin_open_adj": round(entry["yin_open"] * adj_ratio, 4),
                            "yin_body_pct": entry["body_pct"],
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
                        "yin_adj_factor": yin_af,
                        "yin_open": entry["yin_open"],
                        "yin_high": entry["yin_high"],
                        "yin_low": entry["yin_low"],
                        "yin_close": entry["yin_close"],
                        "yin_open_adj": round(entry["yin_open"] * adj_ratio, 4),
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
            last_day_snapshot = {
                "new_entries": day_entries,
                "breakouts": day_breakouts,
                "pullback_dojis": day_dojis,
                "variants": day_variants,
                "variant_watchlist": day_variant_watchlist,
                "active_pool": _active_watch_snapshot(watching, today_daily, today_adj, idx),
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
