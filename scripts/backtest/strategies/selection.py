"""仅在首次投影名单时过滤。回读已封存的批次不重新查询风险。"""

from dataclasses import replace

from services.board_break_intraday.data import digest
from services.selection_risk import SelectionRisk

from ..data.calendar import stamp

RULE = "selection-risk-v1"
SCREENS = frozenset(
    {
        "trend-breakout",
        "weekly-dip",
        "course-amp-close",
        "limit-contraction-close",
        "course-yin-pool",
        "course-yin-close",
        "tgb-wide-range",
    }
)


def gate_at(m, day, when):
    """风险证据只来自本次指定的来源根，按原筛选时刻截断，不能用晚间导入时刻。"""
    at = stamp(when)
    if at.date().isoformat() != day:
        raise ValueError("风险筛选时点跨日")
    key = ("selection-risk", day, at)
    if key not in m._cache:
        gate = SelectionRisk(day, at, reports_root=m.base)
        # 只留下时点内的有效依据。索引今天的更新时间、报错和未来公告均不可进入旧批次。
        kpl = gate.audit.get("kaipanla", {})
        info = {
            "rule": RULE,
            "cutoff": at.isoformat(),
            "status": gate.audit["status"],
            "cninfo_status": gate.audit["cninfo_status"],
            "unresolved": gate.audit.get("unresolved"),
            "kaipanla_status": kpl.get("status"),
            "kaipanla_observed_at": kpl.get("observed_at"),
            "kaipanla_snapshot": kpl.get("snapshot_sha256"),
            "sha256": digest(gate.blocked),
        }
        m.track("selection-risk:" + at.isoformat(), digest(info), at, len(gate.blocked))
        m._cache[key] = (gate, info)
    return m._cache[key]


def filter_archive(m, day, archive):
    when = stamp(archive.details.get("source_at") or archive.at)
    if when > archive.at:
        raise ValueError("筛选时点晚于归档")
    gate, info = gate_at(m, day, when)
    excluded = {}
    rows = []
    for row in archive.items:
        if row.selected and gate.excludes(row.code, row.name):
            evidence = gate.audit["excluded"][row.code.split(".")[0]]
            excluded[row.code] = evidence
            row = replace(
                row,
                selected=False,
                reason=f"选股风险过滤（{evidence['reason']}）· {row.reason}",
            )
        rows.append(row)
    return replace(
        archive,
        items=rows,
        version=f"{archive.version}/{RULE}",
        details={**archive.details, "selection_risk": {**info, "excluded": excluded}},
    )
