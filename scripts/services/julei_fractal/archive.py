"""正式日档为唯一统计来源。手工预览不落日档、不写信号库。"""

import re
from datetime import date

from backtest.config import parse_json
from backtest.data.calendar import local, stamp
from services.board_break_intraday.data import digest, number

from . import STAGES, VERSION


def verified(raw, day, leg, when, breakout):
    doc = validate(raw, day, leg)
    if (
        when.date().isoformat() != day
        or stamp(doc["created_at"]) > when
        or doc["status"] == "source_failed"
        or doc["breakout"] != breakout
    ):
        raise ValueError("分型归档未核实、跨日或突破日与分组错位")
    return doc


def validate(raw, day, leg):
    doc = parse_json(raw)
    sha = doc.pop("sha256")
    if (
        sha != digest(doc)
        or doc["version"] != VERSION
        or doc["date"] != day
        or doc["stage"] != STAGES[leg]
        or doc["input_by"] != "launchd"
        or not local(day, "22:45") <= stamp(doc["created_at"]) < local(day, "23:20")
    ):
        raise ValueError("分型日档身份、时间或摘要不符")
    doc["sha256"] = sha
    if (
        doc["status"] == "source_failed"
        and doc["count"] is None
        and doc["rows"] is None
    ):
        return doc
    rows = doc["rows"]
    if (
        doc["status"] not in ("partial", "complete")
        or bool(doc["gaps"]) != (doc["status"] == "partial")
        or not isinstance(rows, list)
        or len({r["code"] for r in rows}) != len(rows)
        or len(rows) != doc["count"]
        or not 0 <= len(rows) <= doc["universe"] - doc["unknown"]
        or not date.fromisoformat(doc["breakout"]) < date.fromisoformat(day)
    ):
        raise ValueError("分型日档状态或人数不符")
    for r in rows:
        if (
            not re.fullmatch(r"(?:00|30)\d{4}\.SZ|(?:60|68)\d{4}\.SH", r["code"])
            or not r["name"].strip()
            or r["breakout"] != doc["breakout"]
            or not r["themes"]
            or not all(
                t in doc["board"]["active"]
                and 1 <= t["rank"] <= 10
                and t["count"] >= 10
                for t in r["themes"]
            )
            or r["streak"] < 5
            or min(r["vs5"], r["vs13"]) <= 1
            or not 0 < r["vol_ratio"] < 1
            or not 0 < r["vs_break"] < 1
            or number(r["base_close"], positive=True) <= 0
            or len(r["pivots"]) != 5
            or sorted(set(r["pivots"])) != r["pivots"]
            or r["pivots"][-1] >= r["breakout"]
        ):
            raise ValueError("分型日档候选条件异常")
    return doc
