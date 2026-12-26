"""鞠磊 0408 放量分歧名单。盘后制备、开盘前封存，竞价槽只读已封存批次。"""

import re
from datetime import datetime
from pathlib import Path

from services.board_break_intraday import store
from services.intraday_events.evidence import digest
from services.intraday_events.limit_down_book import _read, _write
from utils.realtime_quote import SHANGHAI_TZ

SCHEMA = "course-0408-preopen-v1"
DIRECTORY = Path("course-models/0408/auction")
INVALID = (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError)


def require(test, message):
    if not test:
        raise ValueError(message)


def roster_path(root, day):
    return Path(root) / DIRECTORY / "prepared" / day / "selection.json"


def publish(path, doc):
    """只发布完整文件。同一键拒绝覆盖已有内容或损坏的现场。"""
    with store.lock(path.parent, path.name):
        if not path.exists():
            _write(path, doc)
        saved = _read(path, doc["trade_date"])
        require(digest(saved) == digest(doc), "同一批次已封存，内容冲突")
        return saved


def read_packet(root, day, prior):
    packet = _read(roster_path(root, day), day)
    require(
        packet.get("schema") == SCHEMA
        and packet["previous"] == prior
        and packet["status"] in ("partial", "complete"),
        "无有效 0408 事前名单",
    )
    stamp = datetime.fromisoformat(packet["prepared_at"])
    require(
        stamp.tzinfo is not None
        and datetime.fromisoformat(prior + "T15:00:00+08:00")
        <= stamp
        < datetime.fromisoformat(day + "T09:15:00+08:00"),
        "0408 选样不在有效时段",
    )
    members = packet["candidates"]
    require(
        isinstance(members, list)
        and len(members) == len({m["code"] for m in members})
        and all(
            re.fullmatch(r"(?:[03]\d{5}\.SZ|6\d{5}\.SH)", m["code"])
            and isinstance(m["name"], str)
            and m["name"].strip()
            for m in members
        ),
        "0408 名单代码或名称不合规",
    )
    return packet


def merge(root, base, day, prior):
    """只在新建实时名单时合并。旧身份和交集均保留，不把分歧股冒充为昨日涨停。"""
    signed = {k: v for k, v in base.items() if k != "sha256"}
    try:
        packet = read_packet(root, day, prior)
        rows = {r["code"]: dict(r) for r in base["members"]}
        before = len(rows)
        for item in packet["candidates"]:
            code = item["code"]
            member = rows.setdefault(
                code,
                {"code": code, "name": item["name"], "core": False, "previous_limit_up": False, "groups": []},
            )
            require(
                member["name"].replace(" ", "") == item["name"].replace(" ", "")
                and member.get("previous_limit_up") is not True,
                "同一证券名称或昨日涨停身份冲突",
            )
            member["weak_0408"] = True
        signed["members"] = sorted(rows.values(), key=lambda r: r["code"])
        signed["weak_0408"] = {
            "status": packet["status"],
            "sha256": digest(packet),
            "count": len(packet["candidates"]),
            "added": len(rows) - before,
            "prepared_at": packet["prepared_at"],
        }
    except INVALID:
        signed["weak_0408"] = {"status": "source_failed", "count": None, "added": None}
        signed["gaps"] = [*base.get("gaps", []), "0408 名单缺失或校验失败，保留原竞价名单"]
    return dict(signed, sha256=digest(signed))


def next_session(conn, prior):
    from services.intraday_events.evidence import calendar

    row = conn.execute(
        "SELECT min(date) FROM trade_calendar WHERE exchange='SSE' AND date>? AND is_open=1", (prior,)
    ).fetchone()
    require(row and row[0] and calendar(conn, row[0])["previous"] == prior, "严格下一开放日未核验")
    return row[0]


def candidates(snapshot):
    group = snapshot["weak"]
    require(group["status"] in ("complete", "partial") and group["evaluated"] > 0, "前日分歧条件没有可核样本")
    return {
        "previous": snapshot["date"],
        "status": group["status"],
        "candidates": group["hits"],
        "source_sha256": digest(snapshot["sources"]),
        "expected": group["expected"],
        "evaluated": group["evaluated"],
        "unknown": {k: len(v) for k, v in group["unknown"].items()},
    }


def prepare(conn, root, day, actor, *, save, now):
    from services.course_0408 import scan_day
    from services.course_0408_auction_quotes import benchmarks
    from services.intraday_events.evidence import calendar

    cal = calendar(conn, day)
    require(cal["is_open"], "观察日不是开放日")
    prior = cal["previous"]
    cutoff = datetime.fromisoformat(day + "T09:15:00+08:00")
    require(datetime.fromisoformat(prior + "T15:00:00+08:00") <= now() < cutoff, "不在事前准备窗口")
    path = roster_path(root, day)
    if path.exists():
        return read_packet(root, day, prior)
    signal, _ = scan_day(conn, root, prior, auction_context=True)
    bundle = candidates(signal)
    if save and bundle["candidates"]:
        benchmarks(bundle["candidates"], deadline=cutoff)
    stamp = now().astimezone(SHANGHAI_TZ)
    require(stamp < cutoff, "准备超时，拒绝迟到名单")
    packet = dict(bundle, schema=SCHEMA, trade_date=day, input_by=actor, prepared_at=stamp.isoformat())
    return publish(path, packet) if save else packet
