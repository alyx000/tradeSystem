"""CLI 和 API 共用的实验参数。没有注册生产策略、调度或推送选项。"""

from __future__ import annotations

import json
import math
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .registry import shortlist, strategy

INCOMPLETE = frozenset({"invalid", "source_failed", "missing_data"})


def _unique(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError("实验配置键不能重复")
        obj[k] = v
    return obj


def _finite(raw):
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("实验数值必须有限")
    return value


def parse_json(data):
    return json.loads(
        data, object_pairs_hook=_unique, parse_float=_finite, parse_constant=_finite
    )


class Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class Params(Strict):
    initial_cash: float = Field(1_000_000, ge=100, le=1e11, strict=True)
    allocation: Literal["equal", "fixed"] = "equal"
    weight: float = Field(0.1, gt=0, le=1, strict=True)
    max_exposure: float = Field(0.8, gt=0, le=1, strict=True)
    stages: tuple[str, ...] = ()
    entry: Literal["next-window", "minute"] = "next-window"
    cohort: Literal[
        "pk", "mechanical", "all", "ranked", "observed", "not-observed", "rejected"
    ] = "pk"
    top_k: int = Field(3, ge=1, le=500, strict=True)
    hold: Literal[1, 2, 3, 5] = 2
    stop_loss: float | None = Field(None, gt=0, lt=1, strict=True)
    commission_bps: float = Field(3, ge=0, le=100, strict=True)
    minimum_fee: float = Field(5, ge=0, le=1000, strict=True)
    slippage_bps: float = Field(5, ge=0, le=1000, strict=True)
    participation: float = Field(0.01, gt=0, le=1, strict=True)
    min_amount_yi: float | None = Field(None, ge=0, strict=True)
    index_ma: Literal[0, 5, 20] = 0
    min_sector_pct: float | None = Field(None, ge=-100, le=100, strict=True)
    include_partial: bool = Field(False, strict=True)

    @field_validator("hold", "index_ma", mode="before")
    @classmethod
    def integer(cls, v):
        if type(v) is not int:
            raise ValueError("必须为整数")
        return v

    def select(self, signals):
        slots = [s for s in signals if not self.stages or s.stage in self.stages]
        pool = shortlist(
            slots, self.cohort, self.top_k, include_partial=self.include_partial
        )
        selected = []
        missing = []
        for s in pool:
            if (
                (self.min_amount_yi is not None and s.amount_yi is None)
                or (
                    self.index_ma
                    and getattr(s, f"index_above_ma{self.index_ma}") is None
                )
                or (
                    self.min_sector_pct is not None
                    and (s.sector_pct is None or s.sector_status != "complete")
                )
            ):
                missing.append(s.key)
                continue
            if self.min_amount_yi is not None and s.amount_yi < self.min_amount_yi:
                continue
            if self.index_ma and not getattr(s, f"index_above_ma{self.index_ma}"):
                continue
            if self.min_sector_pct is not None and s.sector_pct < self.min_sector_pct:
                continue
            selected.append(s)
        return selected, missing


class Request(Strict):
    start: str
    end: str
    strategies: tuple[str, ...] = ("board-break",)
    engine: Literal["vectorbt", "rqalpha"] = "vectorbt"
    seed: int = Field(1212, ge=0, le=2**32 - 1, strict=True)
    params: Params = Params()

    @model_validator(mode="before")
    @classmethod
    def defaults(cls, obj):
        if (
            isinstance(obj, dict)
            and isinstance(obj.get("strategies"), (list, tuple))
            and any(name != "board-break" for name in obj["strategies"])
        ):
            params = obj.get("params", {})
            if isinstance(params, dict):
                return {**obj, "params": {"cohort": "all", **params}}
        return obj

    @model_validator(mode="after")
    def valid(self):
        if (
            not self.strategies
            or len(set(self.strategies)) != len(self.strategies)
            or len(set(self.params.stages)) != len(self.params.stages)
        ):
            raise ValueError("策略或时槽为空或重复")
        stages = {s for name in self.strategies for s in strategy(name).stages}
        if not set(self.params.stages) <= stages:
            raise ValueError("时槽不属于所选策略")
        if self.strategies != ("board-break",):
            if self.params.cohort != "all":
                raise ValueError(
                    "含盘后策略的实验使用全候选 all，不套用断板 PK 或 AI 分组"
                )
            if self.engine == "rqalpha" and self.params.entry != "next-window":
                raise ValueError("盘后信号仅支持次日窗口成交")
        a, b = map(date.fromisoformat, (self.start, self.end))
        if (
            a.isoformat() != self.start
            or b.isoformat() != self.end
            or a.year < 1900
            or a > b
            or (b - a).days > 3660
        ):
            raise ValueError("日期必须是有效有序的 YYYY-MM-DD")
        if self.engine == "rqalpha" and self.start < "2023-01-01":
            raise ValueError("交易制度仅覆盖 2023 年起")
        return self
