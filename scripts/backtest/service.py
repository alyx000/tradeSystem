"""从统一信号历史库读取名单的离线服务。CLI 和 HTTP 不接收代码、执行器或发送目标。"""

from __future__ import annotations

import re
from collections import Counter
from typing import Literal

from pydantic import model_validator

from .config import Request
from .data.point_in_time import Market
from .execution.actions import Action
from .execution.portfolio import simulate
from .metrics.performance import evaluate
from .metrics.study import label, summarize
from .optimization.grid import Grid, optimize
from .registry import Playback, strategy
from .reports import archive
from .reports.coverage import describe, outcome_coverage
from .signals import playback


class Job(Request):
    operation: Literal["run", "optimize"] = "run"
    grid: Grid | None = None
    actions: tuple[Action, ...] = ()

    @model_validator(mode="before")
    @classmethod
    def engine_default(cls, obj):
        if (
            isinstance(obj, dict)
            and obj.get("operation") == "optimize"
            and "engine" not in obj
        ):
            return {**obj, "engine": "rqalpha"}
        return obj

    @model_validator(mode="after")
    def validate_job(self):
        if self.operation == "run" and self.grid is not None:
            raise ValueError("网格配置仅用于 optimize")
        if self.engine != "rqalpha" and (self.actions or self.operation == "optimize"):
            raise ValueError("组合权益及双引擎网格需要 rqalpha")
        if len(self.actions) > 1000:
            raise ValueError("单次权益事件过多")
        if self.operation == "optimize" and self.grid is None:
            object.__setattr__(self, "grid", Grid())
        return self


def actor_name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[\w@][\w.@-]{0,63}", value):
        raise ValueError("请显式指定真实请求者 input_by")
    return value


def _replay(market, job):
    book = Playback()
    for candidate_set in playback.load(market, job.strategies).values():
        book.extend(candidate_set)
    book.signals.sort(key=lambda s: (s.available_at, s.strategy, s.batch, s.code))
    if len({s.key for s in book.signals}) != len(book.signals):
        raise ValueError("跨批次信号身份重复")
    return book


def inspect(source, job):
    with Market(source, job.start, job.end) as market:
        book = _replay(market, job)
        coverage = describe(market, book, job)
        return {
            **coverage,
            "input_sha256": market.fingerprint(),
            "batches_detail": book.batches,
        }


def _metadata(job, actor, code, market, book):
    p = job.params
    is_trade = job.engine == "rqalpha"
    return {
        "actor": actor,
        "signal_source": market.signal_source,
        "operation": job.operation,
        "engine": job.engine,
        "code": code,
        "frameworks": archive.frameworks(),
        "interval": [job.start, job.end],
        "seed": job.seed,
        "params": p.model_dump(mode="json"),
        "strategy_versions": {
            name: {
                "adapter": strategy(name).version,
                "signal": sorted(
                    {s.version for s in book.signals if s.strategy == name}
                ),
                "scan_rules": sorted(
                    {
                        b["rules"]
                        for b in book.batches
                        if b["strategy"] == name and b.get("rules")
                    }
                ),
                "pk_rules": sorted(
                    {
                        b["rank_version"]
                        for b in book.batches
                        if b["strategy"] == name and b.get("rank_version")
                    }
                ),
                "mechanical_rules": sorted(
                    {
                        s.mechanical_version
                        for s in book.signals
                        if s.strategy == name and s.mechanical_version
                    }
                ),
            }
            for name in job.strategies
        },
        "execution": (
            {
                "model": "rqalpha-local-v1",
                "entry": p.entry,
                "initial_cash": p.initial_cash,
                "allocation": p.allocation,
                "weight": p.weight if p.allocation == "fixed" else None,
                "hold": p.hold,
                "max_exposure": p.max_exposure,
                "stop_loss": p.stop_loss,
                "exit": "09:32..09:42",
                "basis": "unadjusted_vwap",
                "stop": "close_then_next_window",
                "settlement": "T+1",
                "st_filter": "known_previous_0915",
                "commission_bps": p.commission_bps,
                "minimum_fee": p.minimum_fee,
                "transfer_bps": 0.1,
                "sell_stamp_bps": {"2023-01-01": 10, "2023-08-28": 5},
                "participation": p.participation,
                "slippage_bps": p.slippage_bps,
                "actions_sha256": archive.sha(
                    archive.encoded(job.model_dump(mode="json")["actions"])
                ),
            }
            if is_trade
            else {"model": "independent_signal_no_execution"}
        ),
        "sources": sorted(
            {
                key.split("/")[0]
                if not key.startswith("sqlite:")
                else ":".join(key.split(":")[:2])
                for key in market.inputs
            }
        ),
        "evidence": "inputs.json",
        "input_sha256": market.fingerprint(),
        "local_only": True,
    }


def _summary(job, metrics, study, coverage, extra):
    p = job.params
    status = coverage["status"]
    if metrics.get("status") == "invalid":
        status = "invalid"
    elif status == "complete" and (
        metrics.get("status") == "partial" or coverage["missing_filters"]
    ):
        status = "partial"
    if status == "complete" and not study["selected"]["count"]:
        status = "empty"
    selected = study["selected"]["metrics"]["t1"]
    return {
        "operation": job.operation,
        "engine": job.engine,
        "strategies": list(job.strategies),
        "title": "、".join(strategy(n).title for n in job.strategies),
        "start": job.start,
        "end": job.end,
        "status": status,
        "coverage": coverage["status"],
        "signal_source": coverage["signal_source"],
        "execution_status": metrics.get("status"),
        "cohort": p.cohort,
        "top_k": p.top_k,
        "hold": p.hold if job.engine == "rqalpha" else None,
        "entry": p.entry if job.engine == "rqalpha" else None,
        "signals": coverage["verified_signals"],
        "selected": study["selected"]["count"],
        "signal_t1": selected["mean"],
        "t1_n": selected["n"],
        "t1_days": selected["days"],
        "trades": metrics.get("trades"),
        "orders": metrics.get("orders"),
        "total_return": metrics.get("total_return"),
        "max_drawdown": metrics.get("max_drawdown"),
        "final_equity": metrics.get("final_equity"),
        "fees": metrics.get("fees"),
        "trials": len(extra["trials"]) if extra else None,
        "stable": len(extra["stable_regions"]) if extra else None,
        "score_contract": extra["score_contract"] if extra else None,
        "scored_folds": sum(
            1
            for w in extra["folds"]
            if (w["chosen_oos"] or {}).get("eligible_return") is not None
        )
        if extra
        else None,
    }


def execute(source, output, job, actor):
    actor = actor_name(actor)
    code = archive.code_identity()
    required = {"pyarrow", "vectorbt", "scipy"} | (
        {"rqalpha"} if job.engine == "rqalpha" else set()
    )
    installed = archive.frameworks()
    missing = sorted(k for k in required if not installed[k])
    if missing:
        raise ValueError(
            "缺少独立回测依赖 " + "、".join(missing) + "。参见 docs/backtest/README.md"
        )
    with Market(source, job.start, job.end) as market:
        book = _replay(market, job)
        selected, incomplete = job.params.select(book.signals)
        labels = label(market, book.signals)
        study = summarize(book.signals, labels, job.seed, selected=selected)
        study["selected"]["signal_ids"] = [s.key for s in selected]
        portfolio = None
        metrics = {
            "kind": "signal",
            "status": None,
            "total_return": None,
            "warnings": [
                "研究按独立信号计算，无资金分配、成交和成本。组合指标不适用。"
            ],
        }
        if job.engine == "rqalpha":
            portfolio = simulate(market, book.signals, job.params, actions=job.actions)
            metrics = {"kind": "portfolio", **evaluate(market, portfolio, job.params)}
        extra = (
            optimize(
                market,
                book.signals,
                labels,
                job.params,
                job.grid,
                actions=job.actions,
                strategies=job.strategies,
                slots=describe(market, book, job)["by_slot"],
            )
            if job.grid
            else None
        )
        coverage = describe(market, book, job)
        coverage.update(
            outcomes=outcome_coverage(market, book.signals, labels),
            missing_filters=incomplete,
            execution_gaps=portfolio.gaps if portfolio else {},
            pending_orders=portfolio.pending if portfolio else [],
            order_reasons=dict(
                Counter(o["reason"] for o in portfolio.orders if o["reason"])
            )
            if portfolio
            else {},
        )
        documents = {
            "config": job.model_dump(mode="json"),
            "metrics": metrics,
            "study": study,
            "data_coverage": coverage,
            "batches": book.batches,
            "inputs": {"inputs": market.inputs, "gaps": market.gaps},
        }
        if extra:
            documents["optimization"] = extra
        tables = {
            "signals": [s.record() for s in book.signals],
            "labels": labels,
            "population": book.population,
            "matches": book.matches,
            **{
                k: getattr(portfolio, k, [])
                for k in ("orders", "trades", "equity", "positions", "rights")
            },
        }
        metadata = _metadata(job, actor, code, market, book)
        summary = _summary(job, metrics, study, coverage, extra)
    return archive.publish(output, documents, tables, metadata, summary)
