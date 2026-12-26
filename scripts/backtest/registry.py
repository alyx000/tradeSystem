"""策略只读协议。一个 Signal 只代表一名候选，重算结果单列，不能改写历史名次。"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from .execution.rules import lot

if TYPE_CHECKING:
    from .data.point_in_time import Market


@dataclass(frozen=True, slots=True)
class Signal:
    code: str
    name: str
    strategy: str
    version: str
    day: str
    cutoff: datetime
    available_at: datetime
    stage: str
    price: float
    batch: str
    evidence: str
    reason: str
    rank: int | None = None
    status: str = "complete"
    direction: str = "long"
    origin: str = "live_archive"
    mechanical_rank: int | None = None
    mechanical_version: str | None = None
    height: int | None = None
    industry: str | None = None
    sector_pct: float | None = None
    sector_up_pct: float | None = None
    sector_status: str | None = None
    sector_at: str | None = None
    ai: str | None = None
    observed: bool | None = None
    model: str | None = None
    parent: str | None = None
    amount_yi: float | None = None
    advance_share: float | None = None
    prior_pct: float | None = None
    above_ma5: bool | None = None
    index_above_ma5: bool | None = None
    index_above_ma20: bool | None = None

    def __post_init__(self):
        lot(self.code)
        if (
            self.status not in ("complete", "partial")
            or not self.version
            or not self.evidence
            or not self.reason
            or not self.batch
            or not self.strategy
            or self.direction != "long"
            or not math.isfinite(self.price)
            or self.price <= 0
            or self.cutoff.tzinfo is None
            or self.available_at.tzinfo is None
            or self.cutoff.date().isoformat() != self.day
            or self.cutoff > self.available_at
            or any(
                r is not None and (type(r) is not int or r < 1)
                for r in (self.rank, self.mechanical_rank)
            )
        ):
            raise ValueError("信号身份、时点、证据或名次非法")

    @property
    def key(self):
        return f"{self.strategy}/{self.batch}/{self.code}"

    def record(self):
        return {
            **asdict(self),
            "signal_id": self.key,
            "cutoff": self.cutoff.isoformat(),
            "available_at": self.available_at.isoformat(),
        }


@dataclass
class Playback:
    signals: list[Signal] = field(default_factory=list)
    batches: list[dict] = field(default_factory=list)
    population: list[dict] = field(default_factory=list)
    matches: list[dict] = field(default_factory=list)

    def extend(self, book):
        self.signals.extend(book.signals)
        self.batches.extend(book.batches)
        self.population.extend(book.population)
        self.matches.extend(book.matches)


class Replay(Protocol):
    def __call__(self, market: Market) -> Playback: ...


# 保留原适配器供独立旧档离线复算，标准日更不再生成这些策略的信号。
OFFLINE_REPLAYS = frozenset({"limit-contraction-close"})


@dataclass(frozen=True)
class Strategy:
    name: str
    title: str
    version: str
    stages: tuple[str, ...]
    archive: str
    replay: Replay | None
    history_only: bool = False

    @property
    def standard_scorecard(self) -> bool:
        return (
            not self.history_only
            and self.replay is not None
            and self.name not in OFFLINE_REPLAYS
        )

    def describe(self):
        from .signals.store import FILE

        return {
            "name": self.name,
            "title": self.title,
            "version": self.version,
            "stages": list(self.stages),
            "archive": self.archive,
            "mode": "local_only",
            "signal_source": FILE,
            "standard_scorecard": self.standard_scorecard,
            **({"history_only": True} if self.history_only else {}),
        }


def strategies():
    """标准日更、信号导入和钉钉回执核对共用同一份名单。"""
    return [model for model in catalog() if model.standard_scorecard]


def catalog():
    """当前可选策略，包括离线复算和补充选股。"""
    from .strategies import board_break, post, scanners

    return [
        Strategy(
            "board-break",
            "断板反包",
            board_break.VERSION,
            ("open-review-5m", "open-review", "tail"),
            "board-break-intraday/live",
            board_break.replay,
        ),
        *post.strategies(),
        *scanners.strategies(),
        *(
            Strategy(name, title, "supplement-v1", slots, "signals.sqlite3", None)
            for name, title, slots in (
                ("board-break-close", "断板反包 · 盘后", ("close",)),
                ("new-high", "前复权历史新高", ("close",)),
                ("course-0811", "0811 · 梯量和二波", ("ladder", "wave")),
                ("course-0823", "0823 · 平台首破初筛", ("2015",)),
                (
                    "course-0323",
                    "0323 · 正式盘后选股",
                    ("wave", "weekly", "monthly", "earnings"),
                ),
                ("course-0408-volume", "0408 · 均量线事前名单", ("prepared",)),
                ("course-0408-string", "0408 · 串阳首阴事前名单", ("prepared",)),
            )
        ),
    ]


def strategy(name, *, include_history=True):
    # 旧实验和显式离线研究仍须能解析原策略，回放只读取已封存的补充选股。
    if name == "course-0408-weak":
        if not include_history:
            raise ValueError("0408 弱转强事前名单仅历史研究可用")
        return Strategy(
            name,
            "0408 · 弱转强事前名单（仅历史研究）",
            "supplement-v1",
            ("prepared",),
            "signals.sqlite3",
            None,
            history_only=True,
        )
    for item in catalog():
        if item.name == name:
            return item
    raise ValueError(f"未知策略 {name}")


COHORTS = ("pk", "all", "ranked", "observed", "not-observed", "rejected", "mechanical")


def shortlist(signals, cohort, top_k, *, include_partial=False):
    """以整榜为单位。并列采用生产竞赛名次，分母按实际入选人数。"""
    if cohort not in COHORTS or type(top_k) is not int or top_k < 1:
        raise ValueError("未知分组或 TopK 无效")
    batches = defaultdict(list)
    for s in signals:
        batches[s.strategy, s.batch].append(s)
    selected = []
    for batch in batches.values():
        if len({s.code for s in batch}) != len(batch):
            raise ValueError("候选身份重复")
        if not include_partial and any(s.status != "complete" for s in batch):
            continue
        if cohort in ("pk", "mechanical"):
            attr = "rank" if cohort == "pk" else "mechanical_rank"
            if any(getattr(s, attr) is None for s in batch):
                continue
            selected.extend(s for s in batch if getattr(s, attr) <= top_k)
        elif cohort == "ranked":
            if all(s.rank is not None for s in batch):
                selected.extend(batch)
        elif cohort == "observed":
            selected.extend(
                s for s in batch if s.observed is True and s.status == "complete"
            )
        elif cohort == "not-observed":
            selected.extend(
                s for s in batch if s.observed is False and s.status == "complete"
            )
        elif cohort == "rejected":
            selected.extend(
                s for s in batch if s.ai == "不纳入" and s.status == "complete"
            )
        else:
            selected.extend(batch)
    return selected
