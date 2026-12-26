"""课程归档的只读格式。按各版回执核对，不加载盘中任务或调用模型。"""

import hashlib
import re
from datetime import timedelta

from services.index_volume_monitor.bar_archive import ENDS
from services.shape_pilot import review

from ..config import parse_json
from ..data.calendar import local, stamp
from ..strategies.scanners import require
from .store import VALID, fingerprint

COURSE_ACTORS = ("codex_automation", "launchd")
LADDER_SCHEMA = "course-0811-v1"
PLATFORM_SCHEMA = "course-0823-v3-astra"
INTRADAY_SCHEMA = "course-0812-v1"
PLAN_VERSION = "0408-monitor-v1"
MODES = {
    "weak": "弱转强",
    "volume": "5/13 均量线",
    "mainline": "主线强度",
    "string": "串阳首阴",
}
OPINION_VERSION = "0408-astra-v1"
OPINION_STAGES = {"morning": ("weak",), "close": ("volume", "mainline", "string")}
PLAN_SLOTS = tuple(
    f"{h:02}:{m:02}"
    for h in (9, 10, 11, 13, 14)
    for m in range(2, 60, 10)
    if (h != 9 or m >= 42) and (h != 11 or m <= 22)
)
FIVE_MINUTES = tuple(t.replace(":", "") for t in ENDS)
EVENTS = {
    "first": "首次超过 6%",
    "pullback": "回到 6% 或以下",
    "recross": "再次超过 6%",
}


def _file(path):
    require(path.resolve() == path, "课程凭据路径异常")
    return path.read_bytes()


def _report(path, day, slot, schema, actors, *, page=False):
    envelope = parse_json(_file(path))
    report = envelope["report"]
    digest = fingerprint(report)
    require(
        envelope["sha256"] == digest
        and report["date"] == day
        and report["slot"] == slot
        and report["schema"] == schema
        and report["input_by"] in actors,
        "课程批次日期、身份或摘要不符",
    )
    if page:
        html = _file(path.with_name("index.html"))
        require(
            hashlib.sha256(html).hexdigest() == envelope["html_sha256"],
            "课程页面摘要不符",
        )
    return report, digest


def _signed(path, day):
    item = parse_json(_file(path))
    signature = item.pop("sha256")
    require(
        item["trade_date"] == day and fingerprint(item) == signature,
        "课程来源日期或摘要不符",
    )
    return item


def read_ladder(root, day, slot):
    actors = COURSE_ACTORS if slot == "2015" else ("launchd",)
    report, digest = _report(
        root / day / (slot + ".json"), day, slot, LADDER_SCHEMA, actors
    )
    require(report["live"] is True and report["status"] in VALID)
    if slot == "2015":
        for group in report["seeds"]:
            require(
                group["date"] == day
                and len(group["top"]) == 5
                and len({s["code"] for s in group["top"]}) == 5
            )
    return report, digest


def _approved(record):
    """仅核对 0823-shape-v1 已封存的复核资格，不重新作形态判断。"""
    answer = record["review"]
    signal = record["signals"][-1]
    return (
        answer["status"] == "complete"
        and answer["model"] == review.MODEL
        and answer["version"] == "0823-shape-v1"
        and answer["verdict"] == "成立"
        and answer["reason"] == "长期区间内多轮独立试压且下沿相对稳定"
        and answer["peak_date"] == signal["peak_date"]
        and answer["window"] == signal["window"]
        and re.fullmatch("[a-f0-9]{64}", answer["input_sha256"]) is not None
        and type(answer["count"]) is int
        and signal["window"] < answer["count"] <= max(250, signal["window"]) + 1
        and answer["start"] < signal["peak_date"] < signal["retest_date"]
        and type(answer["touch"]) is int
        and 20 - signal["age"] <= answer["touch"] < 0
        and signal["retest_date"] <= answer["touch_date"] < answer["end"]
    )


def read_platform(root, day):
    report, digest = _report(
        root / day / "2015.json", day, "2015", PLATFORM_SCHEMA, COURSE_ACTORS
    )
    require(report["live"] is True and report["status"] in VALID)
    expected = [r for r in report["records"] if r.get("signals") and _approved(r)]
    require(
        report["hits"] == expected and all(r["review"]["end"] == day for r in expected),
        "0823 复核名单与初筛不符",
    )
    return report, digest


def read_six(folder, day):
    report, digest = _report(
        folder / "report.json", day, "all", "course-0323-v1", ("launchd",), page=True
    )
    require(report["live"] is True and report["days"][0]["date"] == day)
    return report, digest


def read_plan(root, day, prior):
    folder = root / "course-models/0408/monitor/prepared" / day
    plan = _signed(folder / "selection.json", day)
    made = stamp(plan["prepared_at"])
    end = local(day, "09:15")
    require(
        plan["version"] == PLAN_VERSION
        and plan["signal"]["date"] == prior
        and plan["signal"]["status"] in VALID
        and local(prior, "15:00") <= made < end,
        "0408 名单身份或准备时点不符",
    )
    link = folder / "auction-link.json"
    if link.exists() or link.is_symlink():
        binding = _signed(link, day)
        require(
            binding["version"] == PLAN_VERSION
            and plan["auction_sha256"] is None
            and binding["selection_sha256"] == fingerprint(plan)
            and made <= stamp(binding["linked_at"]) < end,
            "0408 盘前关联凭证无效",
        )
        plan = dict(
            plan,
            auction_sha256=binding["auction_sha256"],
            link_sha256=fingerprint(binding),
        )
    return plan


def read_slot(path, day, parent):
    item = _signed(path, day)
    slot = item["slot"]
    require(slot in PLAN_SLOTS and slot.replace(":", "") == path.stem)
    start = local(day, slot)
    require(
        item["version"] == PLAN_VERSION
        and item["input_by"] == "launchd"
        and item["selection_sha256"] == parent
        and start <= stamp(item["observed_at"]) < start + timedelta(minutes=8)
    )
    return item


def started(path, day, slot):
    proof = _signed(path, day)
    cutoff = slot[:2] + ":" + slot[2:]
    start = stamp(proof["started_at"])
    require(
        proof["schema"] == INTRADAY_SCHEMA
        and proof["slot"] == slot
        and proof["input_by"] == "launchd"
        and 6 <= (start - local(day, cutoff)).total_seconds() < 120,
        "0812 定时启动凭据无效",
    )
    return proof["started_at"]


def read_intraday(folder, day, slot):
    report, _ = _report(
        folder / "report.json", day, slot, INTRADAY_SCHEMA, ("launchd",), page=True
    )
    start = started(folder.parent / "started" / (slot + ".json"), day, slot)
    require(
        report["mode"] == "live"
        and report["cutoff"] == slot[:2] + ":" + slot[2:]
        and report["started_at"] == start
        and stamp(start) <= stamp(report["finished_at"]),
        "0812 报告与启动凭据不符",
    )
    return report


def recent(part, cutoff):
    start = (local("2000-01-01", cutoff) - timedelta(minutes=5)).strftime("%H:%M")
    return [
        {"code": r["code"], "name": r["name"], "event": event, "at": hit["at"]}
        for r in part.get("items", [])
        if "path" in r
        for event in EVENTS
        if (hit := r["path"][event]) and start < hit["at"] <= cutoff
    ]
