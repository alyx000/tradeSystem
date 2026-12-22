"""鞠磊 2025-05-06 线下课程第二期：涨停次日放量大阴线突破与次日反包的编排、渲染与历史验证。

出处：`teacher_notes#1493`。
- 核心引擎 `simulate_yin_break_window` 按严格 SSE 开放日顺序推进，同时服务单日只读扫描与多月/年度历史回测，
  盘中按实时行情观察，历史以收盘后证据核验。
- 跨日除权全部通过 `adj_factor` 换算到目标日未复权坐标，缺因子严格 fail-closed 隔离。
- 纯 `[事实]` 状态跟踪与 `[判断]` 观察参考，不写 SQLite 业务表/关注池/计划层，不推送。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Callable
from zoneinfo import ZoneInfo

from services.selection_risk import SelectionRisk
from providers.tencent_provider import normalize_trade_date
from services.course_model_backtest import _metric_stats
from services.course_model_reports import (
    _fmt_bool,
    _fmt_num,
    render_yin_break_backtest_markdown,
    render_yin_break_markdown,
)
from services.course_model_yin_backtest import (
    _apply_multiplicative_cost,
    _forward_qfq_outcomes,
    backtest_yin_break,
    simulate_tradable_exit,
)
from services.course_model_scanner import (
    _fmt_iso_date,
    _matches_close,
    _quotes_by_code,
    _streak,
    _valid_list,
    resolve_open_dates_ending_at,
)

# 旧路径也供年度回测、命令行与离线研究导入。
from services.course_model_yin_engine import (
    PULLBACK_DAYS,
    _MarketDayCache,
    _breakout_day_metrics,
    _breakout_path,
    _norm_ts_code,
    _safe_float,
    _valid_bar,
    simulate_yin_break_window,
    validate_yin_params,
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
)
from utils.realtime_quote import quote_is_fresh, shanghai_now

_SHANGHAI = ZoneInfo("Asia/Shanghai")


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
    history_root=None,
    history_actor=None,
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

    from providers.tushare_provider import TushareProvider
    from services.course_yin_history import YinHistory

    history = None
    if type(tushare_provider) is TushareProvider:
        history = YinHistory(tushare_provider.market_window_reader(), day_iso, mode == "live",
                             history_root, history_actor)
    cache = _MarketDayCache(history or tushare_provider)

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
                    "history_audit": history.audit if history else {},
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

    if history:
        cache.source_errors.extend(f"{d} {code} 日线与每日指标收盘冲突" for d, code in history.audit["close_conflicts"])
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
        "source_errors": cache.source_errors,
        "history_audit": history.audit if history else {},
    }
