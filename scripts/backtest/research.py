"""预留的离线因子研究输入边界。无 Qlib、RD-Agent 导入、训练或远端执行。"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from pydantic import field_validator

from .config import Strict
from .data.calendar import stamp

if TYPE_CHECKING:
    from collections.abc import Iterable

    from pandas import DataFrame

    from .data.point_in_time import Market
    from .registry import Signal


FIELDS = (
    "advance_share",
    "amount_yi",
    "prior_pct",
    "above_ma5",
    "index_above_ma5",
    "index_above_ma20",
)


class FactorSpec(Strict):
    """预留给 RD-Agent 的声明式选择。只允许本地已有的历史特征名称。"""

    fields: tuple[str, ...] = FIELDS

    @field_validator("fields")
    @classmethod
    def known(cls, v):
        if not v or len(set(v)) != len(v) or set(v) - set(FIELDS):
            raise ValueError("因子必须来自已知白名单且不能重复")
        return v


class QlibAdapter(Protocol):
    """标签在未来实现中仍需独立按窗口构造，接入方负责显式解决多批次同股。"""

    def prepare_features(
        self, features: DataFrame, *, as_of: datetime
    ) -> DataFrame: ...


class RDAgentAdapter(Protocol):
    def propose(self, *, allowed: tuple[str, ...]) -> FactorSpec: ...


def feature_frame(
    market: Market,
    signals: Iterable[Signal],
    *,
    as_of: datetime,
    spec: FactorSpec | None = None,
) -> DataFrame:
    """按每个信号的首次可知时刻取前一开放日数据。不给下游传递数据库句柄。"""
    import pandas as pd

    spec = spec or FactorSpec()
    now = stamp(as_of)
    if not market.start <= now.date().isoformat() <= market.end:
        raise ValueError("因子研究时刻超出数据窗")
    index = ["datetime", "instrument", "signal_id"]
    records = []
    used = set()
    for s in signals:
        if s.available_at > now or s.status != "complete":
            continue
        if s.key in used or s.day not in market.days:
            raise ValueError("因子样本重复或越界")
        used.add(s.key)
        view = market.asof(s.available_at)
        values = view.features(s.day, s.code)
        records.append(
            [view.when, s.code, s.key, *(values.get(k) for k in spec.fields)]
        )
    frame = pd.DataFrame.from_records(records, columns=[*index, *spec.fields])
    return frame.set_index(index).sort_index().astype("Float64")
