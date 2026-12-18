"""涨停次日放量大阴线的历史回测、前复权反馈与可执行退出模拟。"""
from __future__ import annotations

import math
from decimal import Decimal
from typing import Any

from services.course_model_backtest import _metric_stats
from services.course_model_scanner import resolve_open_dates_ending_at
from services.course_model_yin_engine import (
    PULLBACK_DAYS,
    _MarketDayCache,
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
    DEFAULT_YIN_WATCH_DAYS,
)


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
