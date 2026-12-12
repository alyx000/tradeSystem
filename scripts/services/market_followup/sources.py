"""只读同日盘面证据，写入限本地报告。"""

import csv
import json
import re
from datetime import datetime
from itertools import pairwise
from pathlib import Path

from services.board_break_intraday.data import TZ, digest
from services.intraday_summary.state import atomic_write_text

ROOT = Path(__file__).resolve().parents[3] / "data/reports"


def seal(path, body, actor):
    if not actor.strip():
        raise ValueError("缺少请求者")
    data = dict(body, input_by=actor, generated_at=datetime.now(TZ).isoformat())
    data["sha256"] = digest(data)
    atomic_write_text(
        path, json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2)
    )


def read(path, day):
    data = json.loads(path.read_text(encoding="utf-8"))
    sha = data.pop("sha256")
    if data.get("trade_date", data.get("date")) != day or digest(data) != sha:
        raise ValueError("日期或摘要不符")
    return data


def daily(root, day, gaps):
    result = {}
    for key in (
        "course-opening-auction",
        "course-core-minutes",
        "course-board-events",
        "theme-intraday-breadth",
        "domestic-index-futures",
    ):
        try:
            row = read(root / key / f"{day}.json", day)
            if row["schema"] != key + "-v1" or row["status"] not in (
                "complete",
                "partial",
                "ok",
            ):
                raise ValueError("来源不可用")
            result[key] = row
            if row["status"] == "partial":
                gaps.append(key + " partial")
        except (OSError, KeyError, TypeError, ValueError, AttributeError):
            gaps.append(key + " 缺失或校验失败")
    return result


def events(source):
    for code, item in source.get("stocks", {}).items():
        path = item.get("events") or []
        if (
            item.get("date_checked_path") is True
            and path
            and path[0]["event"] == "首次封板"
            and all(re.fullmatch(r"\d\d:\d\d:\d\d", x["time"]) for x in path)
            and all(a["time"] <= b["time"] for a, b in pairwise(path))
        ):
            yield code, item


def sample(data, previous, gaps):
    universe = data.get("course-core-minutes", {}).get("universe", {})
    cores = {}
    if universe.get("as_of_date") == previous:
        cores = {
            r["code"]: r["name"] for r in universe["members"] if r["role"] == "core"
        }
    if not cores:
        gaps.append("事前核心名单缺失")
    pool = dict(cores)
    groups = data.get("theme-intraday-breadth", {})
    members = set()
    if groups.get("previous_date") == previous:
        for group in groups["groups"].values():
            members.update(group["members"])
    for code, row in sorted(
        events(data.get("course-board-events", {})),
        key=lambda pair: pair[1]["events"][0]["time"],
    ):
        if code in members and len(row["events"]) > 1:
            pool[code] = row["name"]
    pool = {c: name for c, name in pool.items() if re.fullmatch(r"\d{6}\.(SH|SZ)", c)}
    return dict(list(pool.items())[:15]), len(pool)


def volume_rows(root, day):
    path = root / "volume-buildup/runs" / day / "candidates.csv"
    with path.open(encoding="utf-8-sig") as f:
        return [
            r
            for r in csv.DictReader(f)
            if r["end_date"] == day and re.fullmatch(r"\d{6}\.(SH|SZ)", r["code"])
        ]
