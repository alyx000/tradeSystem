"""本机只读筛选；候选出现次数、股票数和同股模型数分别统计。"""

import json
from contextlib import closing
from datetime import date

from services.emotion_leader.history import normalize_code

from ..execution.rules import lot
from . import store


def search(output, day=None, code=None, strategy=None, overlap=False, limit=30):
    if limit < 1 or limit > 500:
        raise ValueError("查询条数需在 1 到 500 之间")
    conditions = []
    params = []
    if day is not None:
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError("日期格式无效")
        conditions.append("s.day=?")
        params.append(day)
    if strategy is not None:
        conditions.append("s.strategy=?")
        params.append(strategy)
    if overlap:
        conditions.append("s.origin in ('archive','supplement')")
    coverage = " and ".join(conditions) or "1"
    with closing(store.connect(output)) as db:
        db.execute("BEGIN")
        info = store.totals(db)
        states = dict(
            db.execute(
                f"select state,count(*) from current_batches s where {coverage} group by state",
                params,
            )
        )
        if code is not None:
            key = normalize_code(code)
            lot(key)
            conditions.append("s.code=?")
            params.append(key)
        if overlap:
            conditions.append("o.models>=2")
        where = " and ".join(conditions) or "1"
        part = f""" from current_signals s left join overlap o on s.day=o.day and s.code=o.code where {where}"""
        counts = db.execute(
            "select count(*) as signals,count(distinct s.code) as stocks " + part,
            params,
        ).fetchone()
        rows = db.execute(
            "select s.*,o.models as overlap_models "
            + part
            + " order by s.day desc,s.available_at desc,s.strategy,s.stage,s.code limit ?",
            [*params, limit],
        )

        items = []
        for row in rows:
            item = dict(row)
            for col in ("context", "detail", "feedback"):
                if item[col]:
                    item[col] = json.loads(item[col])
            items.append(item)
        status = store.coverage(states)
        if status not in store.VALID:
            counts = {"signals": None, "stocks": None}
        return dict(
            coverage_status=status,
            local_only=True,
            library=info,
            batch_states=states,
            **dict(counts),
            items=items,
        )
