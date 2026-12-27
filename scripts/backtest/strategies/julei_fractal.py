"""仅导入当日定时封存名单。二阴与首阴独立计分，不投影反馈字段。"""

from services.julei_fractal import FOLDER, STAGES, VERSION
from services.julei_fractal.archive import verified

from ..data.calendar import stamp
from .post_sources import Archive, Item
from .scanners import recorded, require


def read(m, day, stage):
    leg = next(k for k, v in STAGES.items() if v == stage)
    path = m.base / FOLDER / day / stage / "report.json"
    if not path.is_file():
        return None
    raw, when = recorded(m, path, day, after="22:45")
    doc = verified(raw, day, leg, when, m.shift(day, -leg))
    made = stamp(doc["created_at"])
    items = []
    for i, r in enumerate(doc["rows"]):
        q = m.daily(day, r["code"])
        require(
            q and q.factor and abs(q.close * q.factor - r["base_close"]) < 1e-7,
            "分型信号收盘不符",
        )
        reason = f"{r['streak']} 连阳突破后第 {leg} 根缩量阴线"
        items.append(Item(r["code"], r["name"], reason, f"rows/{i}"))
    return path, Archive(
        "archived_screen",
        VERSION,
        doc["status"],
        when,
        items,
        dict(
            source_at=made.isoformat(),
            source_gaps=doc["gaps"],
            selection_risk=doc["risk"],
            unknown_count=doc["unknown"],
        ),
    )


def entries():
    for leg, stage in STAGES.items():
        title = "低位分型 · 二阴" if leg == 2 else "低位分型 · 首阴"
        yield stage, title, FOLDER, (stage,), read
