"""鞠磊 20250506 课程三模式统一年度验证入口（只读、可审计、可复现）。

解决审查 S1 / A6 及第三轮严重 1~4：
- 严格参数守卫：`days in 1..260`、`warmup_macd >= 140`、`watch_days in 5..120`、`cost_pct in [0, 10)`，杜绝负下标前视；
- 模式一严格禁止跨非停牌缺失日压缩序列：一旦股票上市后在 `[idx - warmup_macd, idx]` 出现非停牌缺行情/缺因子/缺换手，
  立即隔离计入 `window_incomplete_excluded`，绝不拼凑虚假 MACD 新高；
- 模式二与正式单日扫描 100% 对齐：拉取当日 `get_stock_limit_prices` 传入真实 `up_limit / down_limit` 并校验 `vol > 0`；
- 显式传播 `status`（`complete / partial / source_failed`），输出完整 `open_days`、`day_coverage`、`excluded_days_ledger`、
  `source_errors`、`superseded_entries / superseded_breakouts` 与强化版全量不变量自检。
"""
from __future__ import annotations

import hashlib
import json
import math
import statistics
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from services.course_model_scanner import (
    _quotes_by_code,
    _safe_float,
    _streak,
    resolve_open_dates_ending_at,
)
from services.course_model_yin_break import (
    _forward_qfq_outcomes,
    _MarketDayCache,
    _valid_bar,
    backtest_yin_break,
    simulate_tradable_exit,
)
from utils.course_models import (
    FIRST_WAVE_PARAMS,
    evaluate_20cm_amplitude,
    evaluate_cyq_structure,
    evaluate_first_wave,
    first_wave_history,
    is_20cm_code,
    is_early_seal_time,
    is_one_word_limit_up,
    is_st_or_delisting,
)
from utils.cyq import compute_cyq
from utils.pattern import ma_alignment

REPO_ROOT = Path(__file__).resolve().parents[2]
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_TRACKED_FILES = (
    "scripts/utils/course_models.py",
    "scripts/services/course_model_scanner.py",
    "scripts/services/course_model_yin_break.py",
    "scripts/services/course_model_yin_engine.py",
    "scripts/services/course_model_yin_backtest.py",
    "scripts/services/course_model_backtest.py",
    "scripts/services/course_model_yearly.py",
    "scripts/tools/course_models.py",
)


def _file_sha256(path: Path) -> str | None:
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _collect_code_fingerprints() -> dict[str, Any]:
    try:
        git_sha = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=str(REPO_ROOT), text=True
        ).strip()
        dirty = bool(
            subprocess.check_output(
                ["git", "status", "--porcelain", "--", *_TRACKED_FILES],
                cwd=str(REPO_ROOT),
                text=True,
            ).strip()
        )
    except Exception:
        git_sha = "unknown"
        dirty = True
    return {
        "git_head": git_sha,
        "tracked_files_dirty": dirty,
        "files_sha256": {rel: _file_sha256(REPO_ROOT / rel) for rel in _TRACKED_FILES},
    }


class _CachedFormalProvider:
    """只读内存代理：全部走正式分页与校验接口，避免三模式重复请求同一交易日。"""

    def __init__(self, raw: Any):
        self._raw = raw
        self._daily: dict[str, Any] = {}
        self._lu: dict[str, Any] = {}
        self._basic: dict[str, Any] = {}
        self._adj: dict[str, Any] = {}
        self._susp: dict[str, Any] = {}
        self._limits: dict[str, Any] = {}
        self._cal: dict[str, Any] = {}

    def get_trade_calendar(self, d: str):
        yr = d[:4]
        if yr not in self._cal:
            self._cal[yr] = self._raw.get_trade_calendar(d)
        return self._cal[yr]

    def get_market_daily_quotes(self, d: str):
        if d not in self._daily:
            self._daily[d] = self._raw.get_market_daily_quotes(d)
        return self._daily[d]

    def get_limit_up_list(self, d: str):
        if d not in self._lu:
            self._lu[d] = self._raw.get_limit_up_list(d)
        return self._lu[d]

    def get_daily_basic(self, d: str):
        if d not in self._basic:
            self._basic[d] = self._raw.get_daily_basic(d)
        return self._basic[d]

    def get_adj_factor(self, d: str):
        if d not in self._adj:
            self._adj[d] = self._raw.get_adj_factor(d)
        return self._adj[d]

    def get_suspend_list(self, d: str):
        if d not in self._susp:
            fn = getattr(self._raw, "get_suspend_list", None)
            self._susp[d] = fn(d) if callable(fn) else None
        return self._susp[d]

    def get_stock_limit_prices(self, d: str):
        if d not in self._limits:
            fn = getattr(self._raw, "get_stock_limit_prices", None)
            self._limits[d] = fn(d) if callable(fn) else None
        return self._limits[d]


def _summarize_tradable_group(rows: list[dict[str, Any]]) -> dict[str, Any]:
    trads = [r["tradable"] for r in rows if isinstance(r.get("tradable"), dict)]
    exited = [
        t for t in trads
        if t["status"] in ("filled_and_exited", "exited_after_block") and t.get("net_close_pct_raw") is not None
    ]
    nc = [t["net_close_pct_raw"] for t in exited]
    nh = [t["exitable_max_high_pct_raw"] for t in exited if t.get("exitable_max_high_pct_raw") is not None]
    th = [t["target_day_net_high_pct"] for t in exited if t.get("target_day_net_high_pct") is not None]
    wl = [t["holding_worst_low_pct"] for t in exited if t.get("holding_worst_low_pct") is not None]
    pos_cnt = sum(1 for t in exited if t.get("net_close_positive") is True)
    up3_cnt = sum(1 for t in exited if t.get("exitable_high_up3") is True)
    n = len(exited)
    return {
        "total_signals": len(rows),
        "filled_and_exited": n,
        "entry_blocked": sum(1 for t in trads if t["status"] == "entry_blocked"),
        "entry_uncertain": sum(1 for t in trads if t.get("entry_uncertain")),
        "missing_or_suspended_entry": sum(1 for t in trads if t["status"] in ("missing_entry", "entry_suspended", "invalid_entry")),
        "exit_blocked": sum(1 for t in trads if t.get("exit_blocked")),
        "exit_path_incomplete": sum(1 for t in trads if t["status"] == "exit_path_incomplete"),
        "exit_blocked_unresolved": sum(1 for t in trads if t["status"] == "exit_blocked_unresolved"),
        "net_pos_close_rate": round(pos_cnt / n * 100.0, 1) if n else None,
        "exitable_high_up3_rate": round(up3_cnt / len(nh) * 100.0, 1) if nh else None,
        "net_close_mean": round(sum(nc) / n, 2) if n else None,
        "net_close_median": round(statistics.median(nc), 2) if n else None,
        "exitable_high_mean": round(sum(nh) / len(nh), 2) if nh else None,
        "exitable_high_median": round(statistics.median(nh), 2) if nh else None,
        "target_day_high_median": round(statistics.median(th), 2) if th else None,
        "holding_worst_low_median": round(statistics.median(wl), 2) if wl else None,
    }


def _check_tradable_invariants(
    all_rows: list[dict[str, Any]],
    *,
    has_valid_sources: bool,
) -> dict[str, Any]:
    """核验可执行状态机全量不变量：非空来源、无 T+4 丢失、无缺日静默顺延、已退出样本恒有 exitable_max_high >= net_close。"""
    high_below_close = 0
    missing_exitable_high = 0
    t4_dropped = 0
    unmarked_gap_roll = 0

    for r in all_rows:
        fwd = r.get("forward") or r.get("forward_vs_close") or {}
        if 4 in (fwd.get("covered_days") or []) and "t4" not in fwd:
            t4_dropped += 1
        t = r.get("tradable") or {}
        if t.get("status") in ("filled_and_exited", "exited_after_block"):
            nh = t.get("exitable_max_high_pct_raw")
            nc = t.get("net_close_pct_raw")
            if nh is None:
                missing_exitable_high += 1
            elif nc is not None and nh < nc - 1e-9:
                high_below_close += 1
            exit_day = str(t.get("exit_day") or "")
            if exit_day.startswith("t") and exit_day[1:].isdigit():
                exit_h = int(exit_day[1:])
                missing_days = set(fwd.get("missing_days") or [])
                if any(m <= exit_h for m in missing_days):
                    unmarked_gap_roll += 1

    all_ok = (
        has_valid_sources
        and len(all_rows) > 0
        and t4_dropped == 0
        and missing_exitable_high == 0
        and high_below_close == 0
        and unmarked_gap_roll == 0
    )
    return {
        "has_valid_sources": has_valid_sources,
        "checked_records": len(all_rows),
        "t4_dropped_violations": t4_dropped,
        "missing_exitable_high_violations": missing_exitable_high,
        "exitable_high_below_close_violations": high_below_close,
        "unmarked_gap_roll_violations": unmarked_gap_roll,
        "all_passed": all_ok,
    }


def run_yearly_validation(
    tushare_provider: Any,
    *,
    end_date: str,
    days: int = 240,
    warmup_macd: int = 140,
    watch_days: int = 40,
    cost_pct: float = 0.20,
    verbose: bool = False,
) -> dict[str, Any]:
    """执行统一、可追溯的三模式年度只读验证（共用正式核心引擎与严格可执行状态机）。"""
    if type(days) is not int or not 1 <= days <= 260:
        raise ValueError("days 必须为 1..260 的整数")
    if type(warmup_macd) is not int or not 140 <= warmup_macd <= 400:
        raise ValueError("warmup_macd 必须为 140..400 的整数（防止截断与负下标前视）")
    if type(watch_days) is not int or not 5 <= watch_days <= 120:
        raise ValueError("watch_days 必须为 5..120 的整数")
    if (not isinstance(cost_pct, (int, float)) or isinstance(cost_pct, bool)
            or not math.isfinite(cost_pct) or not 0.0 <= cost_pct < 10.0):
        raise ValueError("cost_pct 必须在 [0, 10) 之间")

    t0 = time.time()
    tail_days = 5
    ctp = _CachedFormalProvider(tushare_provider)
    open_days, _ = resolve_open_dates_ending_at(ctp, end_date, warmup_macd + days + tail_days)
    eval_start_idx = warmup_macd
    eval_end_idx = warmup_macd + days - 1
    lu_start = max(0, eval_start_idx - watch_days - 8)

    # 1) 预加载并记录逐日覆盖与缺失日账本
    day_coverage: list[dict[str, Any]] = []
    excluded_days_ledger: list[dict[str, Any]] = []
    limits_by_day: dict[str, dict[str, dict[str, Any]]] = {}

    for i, d in enumerate(open_days):
        r_d = ctp.get_market_daily_quotes(d)
        r_b = ctp.get_daily_basic(d)
        r_a = ctp.get_adj_factor(d)
        r_lu = ctp.get_limit_up_list(d) if i >= lu_start else None
        r_lim = ctp.get_stock_limit_prices(d) if eval_start_idx <= i <= eval_end_idx else None

        lim_ok: bool | None = None
        if r_lim is not None:
            if r_lim.success and r_lim.data:
                lim_map = _quotes_by_code(r_lim.data, d, kind="limits")
                limits_by_day[d] = lim_map
                lim_ok = bool(lim_map)
            else:
                limits_by_day[d] = {}
                lim_ok = False

        cov = {
            "date": d,
            "daily_ok": bool(r_d and r_d.success and r_d.data),
            "daily_count": len(r_d.data) if (r_d and r_d.success and r_d.data) else 0,
            "basic_ok": bool(r_b and r_b.success and r_b.data),
            "adj_ok": bool(r_a and r_a.success and r_a.data),
            "adj_error": None if (r_a and r_a.success and r_a.data) else (getattr(r_a, "error", None) or "empty"),
            "lu_ok": None if r_lu is None else bool(r_lu.success and isinstance(r_lu.data, dict) and r_lu.data.get("stocks")),
            "limits_ok": lim_ok,
        }
        day_coverage.append(cov)
        if i >= lu_start and (
            not cov["daily_ok"]
            or not cov["basic_ok"]
            or not cov["adj_ok"]
            or cov["lu_ok"] is False
            or cov["limits_ok"] is False
        ):
            excluded_days_ledger.append(cov)
        if verbose and ((i + 1) % 80 == 0 or i == len(open_days) - 1):
            print(f"[yearly-validate] preloaded {i+1}/{len(open_days)} days ({time.time()-t0:.1f}s)", file=sys.stderr, flush=True)

    valid_eval_days = sum(
        1 for c in day_coverage[eval_start_idx : eval_end_idx + 1]
        if c["daily_ok"] and c["basic_ok"] and c["adj_ok"] and c["lu_ok"]
    )

    # 2) 模式三（直接走正式 backtest_yin_break：1..3 板 与 2..3 板全量明细）
    bt3_all = backtest_yin_break(
        ctp, end_date=end_date, days=days, watch_days=watch_days,
        min_limit_times=1, max_limit_times=3, cost_pct=cost_pct,
    )
    bt3_23 = backtest_yin_break(
        ctp, end_date=end_date, days=days, watch_days=watch_days,
        min_limit_times=2, max_limit_times=3, cost_pct=cost_pct,
    )

    mcache = _MarketDayCache(ctp)
    daily_maps: list[dict[str, dict[str, Any]] | None] = []
    adj_maps: list[dict[str, float] | None] = []
    turn_maps: list[dict[str, float] | None] = []
    for d in open_days:
        daily_maps.append(mcache.get_daily_map(d))
        adj_maps.append(mcache.get_adj_factor_map(d))
        turn_maps.append(mcache.get_turnover_map(d))

    # 3) 模式二（20cm 高振幅：与正式单日扫描 100% 一致，强制真实上下限价表 + vol > 0）
    m2_samples: list[dict[str, Any]] = []
    m2_excluded_missing_limits = 0
    m2_excluded_invalid_quote = 0
    m2_evaluated = m2_missing_days = 0
    for idx in range(eval_start_idx, eval_end_idx + 1):
        prev_d = open_days[idx - 1]
        sig_d = open_days[idx]
        prev_lu = mcache.get_limit_up_list(prev_d)
        prev_dm = daily_maps[idx - 1] or {}
        sig_dm = daily_maps[idx] or {}
        sig_afm = adj_maps[idx] or {}
        ceilings = limits_by_day.get(sig_d) or {}
        if prev_lu is None or not prev_dm or not sig_dm or not sig_afm or not ceilings:
            m2_missing_days += 1
            continue
        for item in prev_lu:
            code = str(item.get("code") or item.get("ts_code") or "").strip().upper()
            name = str(item.get("name") or "").strip()
            if not is_20cm_code(code) or is_st_or_delisting(name):
                continue
            pb = prev_dm.get(code)
            if not _valid_bar(pb) or is_one_word_limit_up(pb) is None:
                m2_excluded_invalid_quote += 1
                continue
            if is_one_word_limit_up(pb):
                continue
            sb = sig_dm.get(code)
            af = sig_afm.get(code)
            if not _valid_bar(sb) or not af:
                m2_excluded_invalid_quote += 1
                continue
            lim_row = ceilings.get(code, {})
            up = _safe_float(lim_row.get("up_limit"))
            down = _safe_float(lim_row.get("down_limit"))
            if up is None or not 0 < up < 99999 or down is None or not 0 < down < up:
                m2_excluded_missing_limits += 1
                continue
            quote_with_limits = dict(sb, up_limit=up, down_limit=down)
            ev = evaluate_20cm_amplitude(quote_with_limits, min_amplitude=8.0, max_drop=5.0, exclude_limit_up=True)
            if ev["state"] != "ok":
                m2_excluded_invalid_quote += 1
                continue
            m2_evaluated += 1
            if not ev["passed"]:
                continue
            fwd = _forward_qfq_outcomes(mcache, open_days, code, idx, ev["price"], af, signal_high=ev["high"], board="20cm")
            trad = simulate_tradable_exit(fwd, entry_mode="t0_close", hold_days=1, cost_pct=cost_pct)
            m2_samples.append({
                "signal_date": sig_d,
                "ts_code": code,
                "name": name,
                "sig_pct": ev["pct_chg"],
                "sig_amp": ev["amplitude_pct"],
                "tight_close": ev["tight_close"],
                "up_limit": up,
                "down_limit": down,
                "forward": fwd,
                "tradable": trad,
            })

    # 4) 模式一（MACD+CYQ 涨停：严格不跨非停牌缺口压缩历史序列 + 使用正式 _streak）
    m1_samples: list[dict[str, Any]] = []
    m1_eval = 0
    m1_insuff = 0
    m1_missing_days = 0
    m1_window_incomplete_excluded = 0
    for idx in range(eval_start_idx, eval_end_idx + 1):
        sig_d = open_days[idx]
        lu_list = mcache.get_limit_up_list(sig_d)
        if lu_list is None:
            m1_missing_days += 1
            continue
        dm0 = daily_maps[idx] or {}
        af0_map = adj_maps[idx] or {}
        for item in lu_list:
            code = str(item.get("code") or item.get("ts_code") or "").strip().upper()
            name = str(item.get("name") or "").strip()
            if not code or code.endswith(".BJ") or is_st_or_delisting(name):
                continue
            b0 = dm0.get(code)
            af0 = af0_map.get(code)
            if not _valid_bar(b0) or not af0:
                m1_window_incomplete_excluded += 1
                continue

            # 逐开放日严格对齐装配 [idx - warmup_macd .. idx]，上市后出现任何非停牌缺日/缺因子/缺换手直接隔离，绝不压缩序列（严重 1 修复）
            raw_seq: list[tuple[str, float, float, float, float, float]] = []
            seen_first_bar = False
            window_broken = False
            for j in range(idx - warmup_macd, idx + 1):
                d_j = open_days[j]
                dm_j = daily_maps[j]
                af_j_map = adj_maps[j]
                tr_j_map = turn_maps[j]
                bar_j = dm_j.get(code) if dm_j else None
                if bar_j is None:
                    if not seen_first_bar:
                        # 尚未上市（或上市前空白），合法跳过；但若整日日线本身失败则记破损
                        if dm_j is None:
                            window_broken = True
                            break
                        continue
                    if dm_j is not None and mcache.suspended_without_bar(d_j, code):
                        # 已核实全天停牌，合法不占 K 线
                        continue
                    window_broken = True
                    break
                seen_first_bar = True
                af_j = af_j_map.get(code) if af_j_map else None
                tr_j = tr_j_map.get(code) if tr_j_map else None
                if not _valid_bar(bar_j) or not af_j or not tr_j:
                    window_broken = True
                    break
                raw_seq.append((d_j, float(bar_j["high"]), float(bar_j["low"]), float(bar_j["close"]), af_j, tr_j))

            if window_broken:
                m1_window_incomplete_excluded += 1
                continue

            latest_af = raw_seq[-1][4]
            qfq_bars = []
            closes = []
            for td, hi, lo, cl, af_j, tr_j in raw_seq:
                ratio = af_j / latest_af
                qfq_bars.append({"trade_date": td, "high": hi * ratio, "low": lo * ratio, "close": cl * ratio, "turnover_rate": tr_j})
                closes.append(cl * ratio)

            expected_days = open_days[idx + 1 - first_wave_history():idx + 1]
            macd_info = evaluate_first_wave(qfq_bars, expected_days)
            if macd_info["state"] != "ok":
                m1_insuff += 1
                continue
            m1_eval += 1
            if not macd_info["first_wave"]:
                continue
            ma_info = ma_alignment(closes, windows=(5, 10, 20))
            if ma_info["state"] != "ok" or not ma_info["aligned"]:
                continue
            cyq_raw = compute_cyq(qfq_bars, grid_size=300, decay=1.0)
            cyq_ev = evaluate_cyq_structure(cyq_raw, min_profit_ratio=95.0)
            if cyq_ev["state"] != "ok" or not cyq_ev["passed"]:
                continue

            streak_val = _streak(item)
            board = "20cm" if is_20cm_code(code) else "10cm"
            fwd = _forward_qfq_outcomes(mcache, open_days, code, idx, float(b0["close"]), af0, signal_high=float(b0["high"]), board=board)
            trad = simulate_tradable_exit(fwd, entry_mode="t1_open", hold_days=1, cost_pct=cost_pct)
            m1_samples.append({
                "signal_date": sig_d,
                "ts_code": code,
                "name": name,
                "board": board,
                "limit_times": streak_val,
                "early_seal": is_early_seal_time(item.get("first_time")),
                "window_turnover_warning": cyq_ev.get("window_turnover_warning"),
                "forward": fwd,
                "tradable": trad,
            })

    all_rows_for_check = m1_samples + m2_samples + bt3_all["breakouts"] + bt3_all["pullback_dojis"] + bt3_all["variants"]
    has_valid_sources = valid_eval_days > 0 and bt3_all.get("status") != "source_failed"
    invariants = _check_tradable_invariants(all_rows_for_check, has_valid_sources=has_valid_sources)

    if not has_valid_sources:
        overall_status = "source_failed"
    elif (
        excluded_days_ledger
        or mcache.source_errors
        or bt3_all.get("status") == "partial"
        or bt3_23.get("status") in ("partial", "source_failed")
        or m2_missing_days > 0
        or m1_window_incomplete_excluded > 0
        or m1_insuff > 0
        or m2_excluded_missing_limits > 0
        or m2_excluded_invalid_quote > 0
    ):
        overall_status = "partial"
    else:
        overall_status = "complete"

    params = {
        "end_date": end_date,
        "m1_first_wave": dict(FIRST_WAVE_PARAMS),
        "m3_first_close_only": True,
        "days": days,
        "warmup_macd": warmup_macd,
        "watch_days": watch_days,
        "cost_pct": cost_pct,
        "cost_model": "multiplicative",
    }
    params_sha = hashlib.sha256(json.dumps(params, sort_keys=True).encode("utf-8")).hexdigest()

    return {
        "schema": "course-model-yearly-validation-v4",
        "status": overall_status,
        "generated_at": datetime.now(_SHANGHAI).isoformat(),
        "elapsed_sec": round(time.time() - t0, 1),
        "code_fingerprints": _collect_code_fingerprints(),
        "params": params,
        "params_sha256": params_sha,
        "window": {
            "warmup_start": open_days[0],
            "start": open_days[eval_start_idx],
            "end": open_days[eval_end_idx],
            "tail_end": open_days[-1],
            "days": days,
            "valid_eval_days": valid_eval_days,
            "total_open_days": len(open_days),
        },
        "open_days": open_days,
        "day_coverage": day_coverage,
        "excluded_days_ledger": excluded_days_ledger,
        "invariants": invariants,
        "mcache_factor_conflicts": len(mcache.factor_conflicts),
        "mcache_source_errors_count": len(mcache.source_errors),
        "mcache_source_errors": list(dict.fromkeys(mcache.source_errors))[:200],
        "m1_meta": {
            "evaluated": m1_eval,
            "insufficient": m1_insuff,
            "missing_days": m1_missing_days,
            "window_incomplete_excluded": m1_window_incomplete_excluded,
            "hits": (
                None if not m1_eval and (m1_missing_days or m1_insuff or m1_window_incomplete_excluded or valid_eval_days < days)
                else len(m1_samples)
            ),
        },
        "m2_meta": {
            "excluded_missing_limits": m2_excluded_missing_limits,
            "excluded_invalid_quote": m2_excluded_invalid_quote,
            "evaluated": m2_evaluated,
            "missing_days": m2_missing_days,
            "hits": (None if not m2_evaluated and (
                m2_missing_days or m2_excluded_invalid_quote or m2_excluded_missing_limits
            ) else len(m2_samples)),
        },
        "m1_tradable_summary": _summarize_tradable_group(m1_samples),
        "m2_tradable_summary": {
            "all": _summarize_tradable_group(m2_samples),
            "tight_close": _summarize_tradable_group([r for r in m2_samples if r["tight_close"]]),
            "tight_up": _summarize_tradable_group([r for r in m2_samples if r["tight_close"] and r["sig_pct"] > 0]),
            "chase_gt3": _summarize_tradable_group([r for r in m2_samples if r["sig_pct"] > 3.0]),
        },
        "m3_all_status": bt3_all["status"],
        "m3_all_summary": bt3_all["summary"],
        "m3_all_source_errors": bt3_all.get("source_errors") or [],
        "m3_all_superseded_entries": bt3_all.get("superseded_entries") or [],
        "m3_all_superseded_breakouts": bt3_all.get("superseded_breakouts") or [],
        "m3_all_suspended": bt3_all.get("suspended") or [],
        "m3_23_status": bt3_23["status"],
        "m3_23_summary": bt3_23["summary"],
        "m3_23_source_errors": bt3_23.get("source_errors") or [],
        "m1_samples": m1_samples,
        "m2_samples": m2_samples,
        "m3_breakouts": bt3_all["breakouts"],
        "m3_23_breakouts": bt3_23["breakouts"],
        "m3_dojis": bt3_all["pullback_dojis"],
        "m3_variants": bt3_all["variants"],
        "factor_conflicts_sample": mcache.factor_conflicts[:100],
    }
