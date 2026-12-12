"""按开放日切分的双层参数实验。所有组合展示，选参不访问验证标签。"""

from __future__ import annotations

from collections import defaultdict
from itertools import pairwise, product
from math import prod
from statistics import mean, median
from typing import Any

from pydantic import Field, model_validator
from services.board_break_intraday.data import digest

from ..config import Params, Strict
from ..data.calendar import local
from ..engines.vectorbt_engine import grid_returns
from ..execution.portfolio import simulate
from ..metrics.performance import evaluate
from .scope import Scope, effective, inactive

AXES = {
    "top_k",
    "hold",
    "stop_loss",
    "weight",
    "max_exposure",
    "allocation",
    "min_amount_yi",
    "index_ma",
    "min_sector_pct",
    "slippage_bps",
    "participation",
    "commission_bps",
}
DEFAULT = {
    "top_k": [1, 3, 5],
    "hold": [1, 2, 3, 5],
    "stop_loss": [None, 0.03, 0.05, 0.07],
}


class Grid(Strict):
    axes: dict[str, list[Any]] = Field(
        default_factory=lambda: {k: list(v) for k, v in DEFAULT.items()}
    )
    train_days: int = Field(6, ge=3, le=1500, strict=True)
    test_days: int = Field(3, ge=2, le=1000, strict=True)

    @model_validator(mode="after")
    def valid(self):
        if (
            not self.axes
            or set(self.axes) - AXES
            or not 1 <= prod(len(axis) for axis in self.axes.values()) <= 128
        ):
            raise ValueError("网格轴无效或组合数不在 1–128")
        for key, axis in self.axes.items():
            seen = []
            for v in axis:
                value = getattr(Params.model_validate({key: v}), key)
                if value in seen:
                    raise ValueError("参数轴有重复选项")
                seen.append(value)
        return self

    def variants(self, params):
        keys = sorted(self.axes)
        return [
            Params.model_validate(
                {**params.model_dump(), **dict(zip(keys, v, strict=True))}
            )
            for v in product(*(self.axes[k] for k in keys))
        ]


def purge(signals, days, params):
    """按计划最长持有窗剔除边界信号，停牌等导致实际未退出时另取消该配置评分。"""
    eligible = []
    removed = 0
    for s in signals:
        if s.day not in days:
            continue
        i = days.index(s.day)
        if params.entry == "next-window":
            i = next(
                (
                    j
                    for j in range(i + 1, len(days))
                    if s.available_at <= local(days[j], "09:30")
                ),
                len(days),
            )
        if i + params.hold >= len(days):
            removed += 1
        else:
            eligible.append(s)
    return eligible, removed


def _screen(picks, lookup, p, days):
    buckets = defaultdict(list)
    for s in picks:
        row = lookup[s.key]
        target = p.hold
        # 独立信号以截止价为参照。触发后只拿下一开放日收盘价作研究对照。
        if p.stop_loss:
            for j in range(1, target):
                if row.get(f"t{j}_end") not in days:
                    break
                r = row.get(f"t{j}")
                if r is not None and r <= -p.stop_loss:
                    target = j + 1
                    break
        if row.get(f"t{target}_end") in days and row.get(f"t{target}") is not None:
            buckets[s.day].append(row[f"t{target}"])
    return {date: mean(values) for date, values in buckets.items()}


def _contrast(p):
    return p.model_copy(
        update={"cohort": "ranked" if p.cohort in ("pk", "ranked") else "all"}
    )


def _ineligible(record):
    if record.get("invalid_scope"):
        return record["invalid_scope"]
    if record["status"] != "complete":
        return "evidence_gap"
    if not record["selected"]:
        return "no_signal"
    if record.get("pending"):
        return "pending"
    if not record["trades"]:
        return "no_fill"
    if record["open_positions"]:
        return "open_position"
    return "invalid_nav" if record["total_return"] is None else None


def _segment(market, signals, lookup, params, days, actions, scope):
    cache = {}

    def execute(group, p):
        key = (p, tuple(s.key for s in group))
        if key in cache:
            return cache[key]
        simulation = simulate(market, group, p, days=days, actions=actions)
        stats = evaluate(market, simulation, p)
        exits = [t["day"] for t in simulation.trades if t["side"] == "sell"]
        reason, signal_gaps = scope.check(p, days)
        record = {
            "invalid_scope": reason,
            "signal_gaps": signal_gaps,
            "trade_sha256": digest(
                [
                    [t["day"], t["code"], t["side"], t["qty"], t["price"], t["cost"]]
                    for t in simulation.trades
                ]
            ),
            **{
                k: stats[k]
                for k in (
                    "status",
                    "total_return",
                    "max_drawdown",
                    "fees",
                    "slippage",
                    "turnover",
                    "round_trips",
                    "trades",
                    "open_positions",
                    "pending",
                    "failure_rate",
                    "selected",
                )
            },
            "last_exit": max(exits, default=None),
            "gaps": len(simulation.gaps),
        }
        cache[key] = record
        return record

    executions = []
    research = []
    representatives = {}
    for i, p in enumerate(params):
        canonical = representatives.setdefault(effective(p), i)
        group, removed = purge(signals, days, p)
        selected, _ = p.select(group)
        research.append(_screen(selected, lookup, p, days))
        data = execute(group, p)
        base = execute(group, _contrast(p))
        unavailable = _ineligible(data)
        complete = unavailable is None
        net = data["total_return"] if complete else None
        benchmark = base["total_return"] if _ineligible(base) is None else None
        score = (
            net + 0.5 * data["max_drawdown"]
            if complete and data["round_trips"] >= 2 and canonical == i
            else None
        )
        executions.append(
            {
                "trial": i,
                **data,
                "score": score,
                "equivalent_to": canonical if canonical != i else None,
                "eligible_return": net,
                "ineligible": unavailable,
                "baseline_gap": _ineligible(base),
                "purged": removed,
                "baseline": benchmark,
                "baseline_cohort": _contrast(p).cohort,
                "excess": net - benchmark
                if net is not None and benchmark is not None
                else None,
            }
        )
    returns = grid_returns(research)
    for record, values, value in zip(executions, research, returns, strict=True):
        record.update(signal_days=len(values), signal_return=value)
    return executions


def _select(train):
    usable = [x for x in train if x["score"] is not None]
    if not usable:
        return None
    return max(usable, key=lambda r: (r["score"], -r["fees"], -r["trial"]))["trial"]


def _fold(market, signals, lookup, params, training, validation, actions, scope):
    train = _segment(market, signals, lookup, params, training, actions, scope)
    selected = _select(train)
    out = _segment(market, signals, lookup, params, validation, actions, scope)
    return {
        "train_start": training[0],
        "train_end": training[-1],
        "test_start": validation[0],
        "test_end": validation[-1],
        "training": train,
        "selected": selected,
        "validation": out,
        "chosen_oos": out[selected] if selected is not None else None,
    }


def _aggregate(grid, params, folds):
    trials = []
    by_axis = {}
    unique = {}
    for i, p in enumerate(params):
        representative = unique.setdefault(effective(p), i)
        records = [f["validation"][i] for f in folds]
        valid = [r for r in records if r["eligible_return"] is not None]
        values = [r["eligible_return"] for r in valid]
        paired = [r["excess"] for r in valid if r["excess"] is not None]
        trades = sum(x["round_trips"] for x in valid)
        summary = {
            "trial": i,
            "params": {k: getattr(p, k) for k in sorted(grid.axes)},
            "inactive_axes": sorted(inactive(p) & grid.axes.keys()),
            "equivalent_to": representative if representative != i else None,
            "trade_fingerprints": [r.get("trade_sha256") for r in records],
            "valid_folds": len(valid),
            "paired_folds": len(paired),
            "round_trips": trades,
            "oos_mean": mean(values) if values else None,
            "oos_min": min(values, default=None),
            "oos_max": max(values, default=None),
            "oos_excess": mean(paired) if paired else None,
            "fees": sum(r["fees"] for r in valid) if valid else None,
            "positive_rate": sum(x > 0 for x in values) / len(values)
            if values
            else None,
        }
        trials.append(summary)
    stable = []
    for key, axis in sorted(grid.axes.items()):
        by_axis[key] = []
        for value in axis:
            rows = [x for x in trials if x["params"][key] == value]
            valid = [
                x["oos_mean"]
                for x in rows
                if x["oos_mean"] is not None
                and x["equivalent_to"] is None
                and key not in x["inactive_axes"]
            ]
            by_axis[key].append(
                {
                    "value": value,
                    "n": len(valid),
                    "total": len(rows),
                    "median": median(valid) if valid else None,
                    "low": min(valid, default=None),
                    "high": max(valid, default=None),
                }
            )
        levels = sorted(x for x in axis if type(x) in (int, float))
        for lo, hi in pairwise(levels):
            for a in trials:
                if a["params"][key] != lo:
                    continue
                b = next(x for x in trials if x["params"] == {**a["params"], key: hi})
                if (
                    all(
                        x["equivalent_to"] is None
                        and key not in x["inactive_axes"]
                        and x["valid_folds"] == len(folds) >= 2
                        and x["paired_folds"] == len(folds)
                        and x["round_trips"] >= 10
                        and x["oos_min"] > 0
                        and x["oos_excess"] is not None
                        and x["oos_excess"] >= 0
                        for x in (a, b)
                    )
                    and a["trade_fingerprints"] != b["trade_fingerprints"]
                    and abs(a["oos_mean"] - b["oos_mean"]) <= 0.01
                ):
                    stable.append(
                        {
                            "axis": key,
                            "low": lo,
                            "high": hi,
                            "trials": [a["trial"], b["trial"]],
                        }
                    )
    return trials, by_axis, stable


def optimize(market, signals, rows, params, grid, *, slots, strategies, actions=()):
    scope = Scope(strategies, slots, signals)
    signals = [s for s in signals if not params.stages or s.stage in params.stages]
    days = market.days
    if len(days) < grid.train_days + grid.test_days:
        raise ValueError(
            "开放日不足一个完整训练与验证窗，请核对 train_days 和 test_days"
        )
    variants = grid.variants(params)
    lookup = {r["signal_id"]: r for r in rows}
    windows = []
    a, b = grid.train_days, grid.test_days
    for end in range(a, len(days) - b + 1, b):
        windows.append(
            _fold(
                market,
                signals,
                lookup,
                variants,
                days[end - a : end],
                days[end : end + b],
                actions,
                scope,
            )
        )
    fixed = (
        _fold(market, signals, lookup, variants, days[:a], days[a:], actions, scope)
        if len(days) > a + b
        else windows[0]
    )
    trials, sensitivity, stable = _aggregate(grid, variants, windows)
    for record, p in zip(trials, variants, strict=True):
        available, _ = purge(signals, days[a:], p)
        picks, _ = p.select(available)
        regimes = {}
        for name, sample in (
            (
                "breadth_high",
                [
                    s
                    for s in picks
                    if s.advance_share is not None and s.advance_share >= 0.5
                ],
            ),
            (
                "breadth_low",
                [
                    s
                    for s in picks
                    if s.advance_share is not None and s.advance_share < 0.5
                ],
            ),
            (
                "amount_high",
                [s for s in picks if s.amount_yi is not None and s.amount_yi >= 20000],
            ),
            (
                "amount_low",
                [s for s in picks if s.amount_yi is not None and s.amount_yi < 20000],
            ),
        ):
            value = _screen(sample, lookup, p, days[a:])
            regimes[name] = {
                "days": len(value),
                "mean": mean(value.values()) if value else None,
            }
        record["regimes"] = regimes
    effective_trials = sum(t["equivalent_to"] is None for t in trials)
    too_short = sum(
        r["ineligible"] == "window_too_short" for r in windows[0]["validation"]
    )
    return {
        "score_contract": "verified-slots-v2",
        "effective_trials": effective_trials,
        "short_windows": too_short,
        "grid": grid.model_dump(),
        "fixed": fixed,
        "folds": windows,
        "trials": trials,
        "uncovered_tail_days": (len(days) - a) % b,
        "sensitivity": sensitivity,
        "stable_regions": stable,
        "warnings": [
            f"{len(variants)} 次配置检验存在多重比较风险。没有修正显著性，不能按单项最高收益下结论。",
            f"当前入场延迟和持有期下，{too_short} 组连一个滚动验证信号日都留不下。窗口过短单独标记。延长验证窗需要更多连续史料。",
            f"结构去重后有 {effective_trials} 种规则。等权下的固定比例、非排名组的前 K 名和持有一日的收盘止损均无效。等价规则不重复选参，成交完全相同不算稳定。",
            "未跨界的每个信号日、策略及所选时段必须有唯一完整批次，缺档、跳过、部分或排名缺口均不计分。原始模拟值和研究标签仅供排查。",
            "滚动与固定拆分复用部分日期。配置间、持有窗间并不独立。样本外仅指历史留出，未开展前瞻验证。",
            "训练只比较完整退出且至少两笔平仓的净收益加半个有符号最大回撤。并列先费用后序号，无合格配置留空。",
            "每窗重新以初始现金启动，末尾跨界信号整批剔除，未能平仓或缺源的窗口不参与稳定性评分。",
        ],
    }
