"""
本地筹码分布（CYQ）纯函数推演引擎。

算法依据：
- 输入必须为按 `trade_date` 升序排列的**前复权**日线序列（`trade_date`、`high`、`low`、`close`、`turnover_rate`），
  换手率单位为百分数（如 2.5 表示 2.5%）。
- 初始筹码播种为首日全部流通盘（避免从 0 起步在低换手窗口下把期初存量持仓抹零）。
- 后续每日按 `t = clamp(turnover_rate / 100 * decay, 0, 1)` 衰减旧筹码，
  当日筹码按三角分布（峰值位于 `(high + low + close) / 3`，一字板及窄幅按线性比例分摊至相邻两网格点）叠加。
- 获利比例按连续累积分布线性插值计算，消除一字板/窄幅日半格离散跳变。
- 全 `[事实]` 算术统计，零外部网络依赖，绝不输出买卖建议。
"""
from __future__ import annotations

from datetime import date as dt_date
import math
import re
from typing import Any

import numpy as np


def _norm_bar_date(raw: Any) -> str:
    text = str(raw or "").strip()
    if re.fullmatch(r"[0-9]{8}", text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    elif not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        raise ValueError(f"bars 中存在非法 trade_date 格式: {raw!r}")
    dt_date.fromisoformat(text)
    return text


def _place_point_weight(grid: np.ndarray, target: float) -> np.ndarray:
    """将单价筹码按线性权重分摊到相邻两个网格点，避免离散网格半格跳变。"""
    w = np.zeros_like(grid, dtype=float)
    idx = int(np.searchsorted(grid, target))
    if idx <= 0:
        w[0] = 1.0
        return w
    if idx >= len(grid):
        w[-1] = 1.0
        return w
    left_p = float(grid[idx - 1])
    right_p = float(grid[idx])
    span = right_p - left_p
    if span <= 1e-12:
        w[idx] = 1.0
        return w
    frac_right = (target - left_p) / span
    w[idx - 1] = 1.0 - frac_right
    w[idx] = frac_right
    return w


def _triangular_weights(grid: np.ndarray, low: float, high: float, avg: float) -> np.ndarray:
    """当日筹码在价格网格上的三角分布权重（面积归一）。"""
    w = np.zeros_like(grid, dtype=float)
    if not (math.isfinite(low) and math.isfinite(high) and math.isfinite(avg)) or high < low:
        return w
    if high - low < 1e-9:
        return _place_point_weight(grid, low)
    avg = min(max(avg, low), high)
    left = (grid >= low) & (grid <= avg)
    right = (grid > avg) & (grid <= high)
    if avg - low > 1e-9:
        w[left] = (grid[left] - low) / (avg - low)
    else:
        w[left] = 1.0
    if high - avg > 1e-9:
        w[right] = (high - grid[right]) / (high - avg)
    else:
        w[right] = 1.0
    total = float(w.sum())
    if total > 0:
        return w / total
    return _place_point_weight(grid, avg)


def compute_cyq(
    bars: list[dict[str, Any]],
    *,
    grid_size: int = 300,
    decay: float = 1.0,
    histogram_bins: int = 24,
) -> dict[str, Any]:
    """基于前复权日线 + 换手率计算本地筹码分布（CYQ）。"""
    if not isinstance(grid_size, int) or isinstance(grid_size, bool) or grid_size < 50 or grid_size > 2000:
        raise ValueError("grid_size 必须为 50..2000 之间的整数")
    if not math.isfinite(decay) or decay <= 0 or decay > 5.0:
        raise ValueError("decay 必须为 (0, 5.0] 之间的有限正数")
    if not isinstance(histogram_bins, int) or isinstance(histogram_bins, bool) or histogram_bins < 5 or histogram_bins > 100:
        raise ValueError("histogram_bins 必须为 5..100 之间的整数")

    valid_rows: list[dict[str, Any]] = []
    skipped_days = 0
    for row in bars or []:
        tdate = _norm_bar_date(row.get("trade_date"))
        try:
            high = float(row["high"])
            low = float(row["low"])
            close = float(row["close"])
            turn = float(row["turnover_rate"])
        except (KeyError, TypeError, ValueError):
            skipped_days += 1
            continue
        if not all(math.isfinite(v) for v in (high, low, close, turn)):
            skipped_days += 1
            continue
        if high <= 0 or low <= 0 or close <= 0 or high < low or not (low <= close <= high) or turn < 0:
            skipped_days += 1
            continue
        valid_rows.append({
            "trade_date": tdate,
            "high": high,
            "low": low,
            "close": close,
            "turnover_rate": turn,
        })

    if not valid_rows:
        raise ValueError("有效前复权行情行数为 0（检查是否缺少换手率或全停牌）")

    # 强制按规范化 ISO 日期升序并按日去重（保留最后一条）
    dedup: dict[str, dict[str, Any]] = {}
    for r in sorted(valid_rows, key=lambda x: x["trade_date"]):
        dedup[r["trade_date"]] = r
    ordered = [dedup[k] for k in sorted(dedup)]

    lo = min(r["low"] for r in ordered)
    hi = max(r["high"] for r in ordered)
    pad = (hi - lo) * 0.02 or max(lo * 0.02, 0.01)
    grid = np.linspace(lo - pad, hi + pad, grid_size)

    chips: np.ndarray | None = None
    cum_turnover_pct = 0.0
    for r in ordered:
        cum_turnover_pct += r["turnover_rate"]
        t = min(max(r["turnover_rate"] / 100.0 * decay, 0.0), 1.0)
        avg = (r["high"] + r["low"] + r["close"]) / 3.0
        w = _triangular_weights(grid, r["low"], r["high"], avg)
        if float(w.sum()) <= 0:
            continue
        if chips is None:
            chips = w.copy()
            continue
        chips = chips * (1.0 - t) + w * t

    if chips is None or float(chips.sum()) <= 0:
        raise RuntimeError("无法构建有效筹码分布")

    chips = chips / float(chips.sum())
    latest = ordered[-1]
    price = latest["close"]
    cum = np.cumsum(chips)
    # 连续 CDF（左端取半个质心避免离散台阶偏置）
    cum_centered = cum - 0.5 * chips

    def _price_at(q: float) -> float:
        return float(np.interp(q, cum, grid))

    p05, p15, p50, p85, p95 = (_price_at(q) for q in (0.05, 0.15, 0.50, 0.85, 0.95))
    profit_ratio = float(np.clip(np.interp(price, grid, cum_centered), 0.0, 1.0))
    locked_ratio = max(0.0, 1.0 - profit_ratio)
    avg_cost = float((grid * chips).sum())
    peak_i = int(np.argmax(chips))
    peak_price = float(grid[peak_i])

    conc_90 = float((p95 - p05) / (p95 + p05)) if (p95 + p05) > 0 else None
    conc_70 = float((p85 - p15) / (p85 + p15)) if (p85 + p15) > 0 else None

    edges = np.linspace(lo, hi if hi > lo else lo + 0.01, histogram_bins + 1)
    bins_out: list[dict[str, Any]] = []
    for i in range(histogram_bins):
        b_lo = float(edges[i])
        b_hi = float(edges[i + 1])
        if i == histogram_bins - 1:
            mask = (grid >= b_lo) & (grid <= b_hi + pad)
        elif i == 0:
            mask = (grid >= lo - pad) & (grid < b_hi)
        else:
            mask = (grid >= b_lo) & (grid < b_hi)
        weight = float(chips[mask].sum())
        mid = (b_lo + b_hi) / 2.0
        bins_out.append({
            "low": round(b_lo, 4),
            "high": round(b_hi, 4),
            "mid": round(mid, 4),
            "weight_pct": round(weight * 100.0, 2),
            "is_profit": mid <= price,
        })

    return {
        "as_of_date": latest["trade_date"],
        "start_date": ordered[0]["trade_date"],
        "valid_days": len(ordered),
        "skipped_days": skipped_days,
        "decay": decay,
        "cumulative_turnover_pct": round(cum_turnover_pct, 2),
        "window_turnover_warning": cum_turnover_pct < 100.0,
        "price": round(price, 4),
        "profit_ratio_pct": round(profit_ratio * 100.0, 2),
        "locked_ratio_pct": round(locked_ratio * 100.0, 2),
        "avg_cost": round(avg_cost, 4),
        "median_cost": round(p50, 4),
        "cost_diff_pct": round((price - avg_cost) / avg_cost * 100.0, 2) if avg_cost > 0 else None,
        "cost_90_low": round(p05, 4),
        "cost_90_high": round(p95, 4),
        "concentration_90_pct": round(conc_90 * 100.0, 2) if conc_90 is not None else None,
        "cost_70_low": round(p15, 4),
        "cost_70_high": round(p85, 4),
        "concentration_70_pct": round(conc_70 * 100.0, 2) if conc_70 is not None else None,
        "peak_price": round(peak_price, 4),
        "peak_diff_pct": round((price - peak_price) / peak_price * 100.0, 2) if peak_price > 0 else None,
        "histogram": bins_out,
    }
