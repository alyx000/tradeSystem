"""每条信号的收盘反馈、等权日序列及按信号日整簇的环境差异。"""

from __future__ import annotations

import math
from statistics import fmean

import numpy as np

from ..data.calendar import local

HORIZONS = (1, 3, 5)
SCOPES = {
    "observed": ("complete", "partial"),
    "strict": ("complete",),
    "partial": ("partial",),
}
MIN_DAYS = 5
MIN_SIGNALS = 20
TREND_PERIODS = (3, 5, 10, 15, 20)
MIN_TREND_DAYS = 3
MIN_TREND_PICKS = 10
SEED = 1212
RESAMPLES = 2000


def feedback(m, s, asof, *, horizons=HORIZONS):
    """保留原价和因子。任一中间开市日缺证，后续不再跳日取价。"""
    prices = {}
    gap = reason = None
    for h in range(max(horizons) + 1):
        d = m.shift(s.day, h)
        if not d:
            break
        bar = m.daily(d, s.code)
        if (
            not bar
            or not bar.factor
            or not local(d, "15:00") <= bar.available <= asof
            or bar.available.date().isoformat() != d
        ):
            gap = d
            reason = "行情、因子或时点未核全"
            if bar is None:
                state = m.status(d, s.code)
                if (
                    state
                    and state.suspended
                    and not state.partial_halt
                    and state.available <= asof
                ):
                    reason = "全天停牌"
            break
        prices[h] = [bar.close, bar.factor]
    ends = {}
    closes = {}
    returns = {}
    states = {}
    for h in horizons:
        key = str(h)
        end = ends[key] = m.shift(s.day, h)
        closes[key] = prices.get(h)
        states[key] = "pending" if not end else "ok" if h in prices else "missing_data"
        value = None
        if states[key] == "ok":
            value = prices[h][0] * (prices[h][1] / prices[0][1]) / prices[0][0] - 1
            if not math.isfinite(value):
                raise ValueError("复权收益非有限值")
            if abs(value) < 1e-12:
                value = 0.0
        returns[key] = value
    return {
        "base": prices.get(0),
        "states": states,
        "returns": returns,
        "ends": ends,
        "closes": closes,
        "gap_day": gap,
        "gap_reason": reason,
    }


def daily(values, pending, benchmark):
    """分母固定为当天入选数。只要缺少一只已到期的收益，整日不计分。"""
    n = len(values)
    known = sum(v is not None for v in values)
    state = (
        "empty"
        if not n
        else "pending"
        if pending
        else "ok"
        if n == known
        else "missing_data"
    )
    valid = state == "ok"
    return {
        "state": state,
        "n": n,
        "missing": n - known if state == "missing_data" else 0,
        "wins": sum(x > 0 for x in values) if valid else None,
        "avg": fmean(values) if valid else None,
        "index": benchmark if valid else None,
    }


def _included(row, scope):
    return row["state"] in SCOPES[scope]


def _values(rows, step, scope):
    return [
        r["horizons"][step]
        for r in rows
        if _included(r, scope) and r["horizons"][step]["state"] == "ok"
    ]


def aggregate(rows, step="1", *, scope="observed"):
    """胜率按人次，复利与回撤按有信号且可核全的日均收益。缺失打断连续性。"""
    picked = _values(rows, step, scope)
    gains = [p["avg"] for p in picked]
    days = len(gains)
    n = sum(p["n"] for p in picked)
    wins = sum(p["wins"] for p in picked)
    matched = [p["avg"] - p["index"] for p in picked if p["index"] is not None]
    pending = excluded = missing = partial = 0
    peak = equity = 1.0
    drawdown = 0.0
    streak = longest = 0
    last = None
    for row in rows:
        if not _included(row, scope):
            streak = None
            continue
        part = row["horizons"][step]
        state = part["state"]
        if state == "pending":
            pending += part["n"]
            continue
        if state == "missing_data":
            excluded += part["n"]
            missing += part["missing"]
            streak = None
            continue
        if state == "empty":
            streak = 0 if row["state"] == "complete" else None
            continue
        last = row["day"]
        partial += row["state"] == "partial"
        r = part["avg"]
        if step == "1":
            equity *= 1 + r
            peak = max(peak, equity)
            drawdown = min(drawdown, equity / peak - 1)
            streak = (streak or 0) + 1 if r < 0 else 0
            longest = max(longest, streak)
    path = days > 0 and step == "1"
    return {
        "n": n,
        "wins": wins,
        "days": days,
        "partial_days": partial,
        "rate": wins / n if n else None,
        "mean": math.fsum(p["avg"] * p["n"] for p in picked) / n if n else None,
        "mean_daily": fmean(gains) if days else None,
        "positive_days": sum(r > 0 for r in gains),
        "last": last,
        "index_days": len(matched),
        "excess": fmean(matched) if matched else None,
        "compounded": equity - 1 if path else None,
        "drawdown": drawdown if path else None,
        "loss_run": streak if path else None,
        "max_loss_run": longest if path else None,
        "pending_n": pending,
        "excluded_n": excluded,
        "missing_n": missing,
    }


def _trend_stats(s, *, full):
    return {
        **{k: s[k] for k in ("days", "n", "wins", "partial_days", "excluded_n")},
        # 在同一处舍入，避免网页与钉钉在恰好半个末位时显示不同。
        "rate_pct": round(s["rate"] * 100, 1) if s["n"] else None,
        "mean_pct": (round(s["mean"] * 100, 2) or 0.0) if s["n"] else None,
        "enough": (full and s["days"] >= MIN_TREND_DAYS and s["n"] >= MIN_TREND_PICKS),
    }


def _trend_direction(before, recent):
    if not (before["enough"] and recent["enough"]):
        return "样本不足"
    rate = recent["rate_pct"] - before["rate_pct"]
    mean = recent["mean_pct"] - before["mean_pct"]
    if min(rate, mean) > 0:
        return "走强"
    if max(rate, mean) < 0:
        return "走弱"
    if rate * mean < 0:
        return "分化"
    return "单项变化" if rate or mean else "持平"


def trend_options(rows, *, scope="observed"):
    """从短到长只按两段的有效样本选周期。缺日、换版、未到期都不前移。"""
    history = rows[:-1]
    periods = [n for n in TREND_PERIODS if 2 * n <= len(history)]
    # 新建报告可能不足六个已到期日。保留已有样本，首段不能判为完整。
    if not periods:
        periods = [TREND_PERIODS[0]]
    windows = {}
    chosen = None

    def segment(items, width):
        return _trend_stats(aggregate(items, scope=scope), full=len(items) == width)

    for n in periods:
        before = segment(history[-2 * n : -n], n)
        recent = segment(history[-n:], n)
        if chosen is None and before["enough"] and recent["enough"]:
            chosen = n
        windows[str(n)] = {
            "before": before,
            "recent": recent,
            "direction": _trend_direction(before, recent),
        }
    summary = aggregate(history, scope=scope)
    return {
        "auto": chosen or periods[-1],
        "windows": windows,
        "loss_run": summary["loss_run"],
        "total": {**_trend_stats(summary, full=True), "last": summary["last"]},
    }


def recent_trend(rows, *, scope="observed", period=None):
    """日报默认用与看板一致的自动周期。指定周期时不自动切换。"""
    options = trend_options(rows, scope=scope)
    size = options["auto"] if period is None else period
    if type(size) is not int or str(size) not in options["windows"]:
        raise ValueError("所选趋势周期不可用")
    return {
        "period": size,
        **options["windows"][str(size)],
        "loss_run": options["loss_run"],
        "total": options["total"],
    }


def compare(group, other):
    """每个信号日只贡献一个等权均值。经验区间不解释为独立检验。"""
    rng = np.random.default_rng(SEED)

    def resample(values):
        return rng.choice(values, size=(RESAMPLES, len(values)), replace=True).mean(
            axis=1
        )

    return np.quantile(resample(group) - resample(other), [0.025, 0.975]).tolist()


def slice_stats(rows, context, axis, bucket, *, scope="observed"):
    # 仅对比同一策略、同一时槽、同一规则和同一覆盖范围内该维度已知的日期。
    matching = []
    rest = []
    for row in rows:
        label = context[row["day"]][axis]
        if label == bucket:
            matching.append(row)
        elif label is not None:
            rest.append(row)
    part = aggregate(matching, scope=scope)
    left = [x["avg"] for x in _values(matching, "1", scope)]
    other = _values(rest, "1", scope)
    right = [x["avg"] for x in other]
    other_n = sum(x["n"] for x in other)
    enough = (
        bucket is not None
        and min(len(left), len(right)) >= MIN_DAYS
        and min(part["n"], other_n) >= MIN_SIGNALS
    )
    known = bucket is not None and bool(left and right)
    # 不把跳开若干天的同标签样本误称为连续失效或真实组合曲线。
    return {
        "bucket": bucket,
        "days": part["days"],
        "n": part["n"],
        "wins": part["wins"],
        "rate": part["rate"],
        "partial_days": part["partial_days"],
        "mean_daily": part["mean_daily"],
        "mean": part["mean"],
        "worst_day": min(left) if left else None,
        "index_days": part["index_days"],
        "excess": part["excess"],
        "other_n": other_n,
        "other_days": len(right),
        "other_mean": fmean(right) if known else None,
        "delta": fmean(left) - fmean(right) if known else None,
        "interval": compare(left, right) if enough else None,
        "enough": enough,
    }
