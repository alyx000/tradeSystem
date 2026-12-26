"""0812 独立观察。冻结断板基准，实时、离线回放和补取回放分别留档。"""

import hashlib
import json
import sqlite3
import tempfile
from contextlib import closing, nullcontext
from datetime import date, timedelta
from pathlib import Path

from db.connection import get_readonly_connection
from services.board_break_intraday import data, store
from services.index_volume_monitor.bar_archive import ENDS
from services.intraday_events.limit_down_book import _read as read_record
from services.intraday_events.limit_down_book import _write as write_record
from services.theme_intraday_breadth import previous_archive
from utils.realtime_quote import shanghai_now

from . import groups, live_indices, market, stocks

REPORTS = Path(__file__).resolve().parents[3] / "data" / "reports"
SCHEMA = "course-0812-v1"
SLOTS = tuple(t.replace(":", "") for t in ENDS)
TICK_SECONDS = 120
SCHEDULED_FROM = "2026-12-14"
ERRORS = stocks.BAD + (sqlite3.Error,)
EVENTS = {
    "first": "首次超过 6%",
    "pullback": "回到 6% 或以下",
    "recross": "再次超过 6%",
}


def recent(part, cutoff):
    start = (market.stamp("2000-01-01", cutoff) - timedelta(minutes=5)).strftime("%H:%M")
    return [
        {"code": row["code"], "name": row["name"], "event": key, "at": hit["at"]}
        for row in part.get("items", [])
        if "path" in row
        for key in EVENTS
        if (hit := row["path"][key]) and start < hit["at"] <= cutoff
    ]


def _started(folder, day, slot):
    item = read_record(folder / "started" / (slot + ".json"), day)
    if not item:
        return None
    end = market.stamp(day, slot[:2] + ":" + slot[2:])
    start = market.observed(day, item["started_at"])
    if (
        item["schema"] != SCHEMA
        or item["slot"] != slot
        or item["input_by"] != "launchd"
        or not 6 <= (start - end).total_seconds() < TICK_SECONDS
    ):
        raise ValueError("自动复核的启动记录无效")
    return item["started_at"]


def _read(folder, day, slot, mode):
    doc = json.loads((folder / "report.json").read_bytes())
    report = doc["report"]
    if (
        report["schema"] != SCHEMA
        or report["date"] != day
        or report["slot"] != slot
        or report["mode"] != mode
        or report["input_by"] not in (("USER", "launchd") if mode == "live" else ("USER",))
        or (report["input_by"] == "launchd" and _started(folder.parent, day, slot) != report["started_at"])
        or doc["sha256"] != data.digest(report)
        or doc["html_sha256"] != hashlib.sha256((folder / "index.html").read_bytes()).hexdigest()
    ):
        raise ValueError("0812 既有报告身份或摘要异常，保留原件")
    return report


def _save(folder, report):
    from .report import render

    digest = data.digest(report)
    target = folder / report["slot"]
    # 手工取数失败仍可重试。定时每槽只取一次，失败也保留正式回执。
    if report["mode"] != "live" or (
        report["input_by"] == "USER"
        and report["stocks"]["status"] == "source_failed"
        and not report["index_events"]
    ):
        target = folder / ("attempts" if report["mode"] == "live" else "runs") / report["slot"] / digest
    if not target.exists():
        page = render(report).encode()
        doc = {
            "report": report,
            "sha256": digest,
            "html_sha256": hashlib.sha256(page).hexdigest(),
        }
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as temp:
            staging = Path(temp) / "result"
            staging.mkdir()
            (staging / "report.json").write_bytes(store.encode(doc))
            (staging / "index.html").write_bytes(page)
            staging.rename(target)
    if _read(target, report["date"], report["slot"], report["mode"]) != report:
        raise ValueError("已有不同报告，未覆盖")
    return str(target / "index.html")


def _guard(folder, report):
    """已归档先前时点的公共分钟发生修订时，仅展示差异，不发出该股票的本槽新事件。"""
    items = {x["code"]: x for x in report["stocks"].get("items", []) if "path" in x}
    blocked, revised_indices = set(), set()
    indices = report["market"].get("indices", {})
    first_seen = {}
    for slot in SLOTS:
        if slot >= report["slot"]:
            break
        if not (folder / slot).exists():
            continue
        try:
            old = _read(folder / slot, report["date"], slot, "live")
            for code, previous in old.get("market", {}).get("indices", {}).items():
                if code not in indices:
                    continue
                if live_indices.revised(previous, indices[code]):
                    revised_indices.add(code)
                elif old["origins"] == report["origins"] and previous.get("bars"):
                    times = first_seen.setdefault(code, {})
                    for t, b in previous["bars"].items():
                        times[t] = min(times.get(t, b["captured_at"]), b["captured_at"])
            if old["stocks"].get("status") == "source_failed" and not old["index_events"]:
                # 空失败回执没有可交接的股票或指数事件，不能把缺档当成已确认的昨收。
                continue
            if old["origins"] != report["origins"]:
                raise ValueError
            for x in old["stocks"].get("items", []):
                code = x["code"]
                if "path" in x and code in items:
                    p = x["path"]
                    current = items[code]
                    if (
                        p["pre_close"] != current["path"]["pre_close"]
                        or p.get("opening_auction") != current["path"].get("opening_auction")
                        or data.digest(current["bars"][: p["minutes"]]) != p["window_sha256"]
                    ):
                        blocked.add(code)
        except ERRORS:
            return [], [], ["先前时点归档异常或收盘基准变更，暂停本槽新事件"]
    events = [e for e in recent(report["stocks"], report["cutoff"]) if e["code"] not in blocked]
    issues = [c + " 公共分钟、竞价或昨收有修订，暂停本槽新事件" for c in sorted(blocked)]
    issues.extend(c + " 指数昨收或五分钟行情有修订，暂停本槽新事件" for c in sorted(revised_indices))
    for code in first_seen.keys() - revised_indices:
        market.restore_timing(report["date"], indices[code], first_seen[code])
    index_events = market.fresh_events(report["market"], report["cutoff"])
    if revised_indices:
        index_events = [event for event in index_events if event["code"] not in revised_indices]
    return events, index_events, issues


def _failed(reason):
    return {"status": "source_failed", "gaps": [reason]}


def _history(root, day, origins):
    """只复用本课同日完整的历史补取分钟。按原件摘要校验，规则及指标均重新计算。"""
    folders = root / "course-models" / "0812" / "history" / day / "runs" / "1500"
    supplements, issues = {}, []
    for folder in sorted(folders.glob("?" * 64)):
        try:
            report = _read(folder, day, "1500", "history")
            if folder.name != data.digest(report) or report["origins"] != origins:
                raise ValueError
            validated = {}
            for item in report["stocks"].get("items", []):
                p = item.get("path", {})
                if p.get("origin") != "history":
                    continue
                bars = item["bars"]
                if item["code"] in validated or len(bars) != 240 or data.digest(bars) != p["window_sha256"]:
                    raise ValueError
                ref = {"pre_close": p["pre_close"], "close": bars[-1]["close"]}
                block = {
                    "rows": bars,
                    "status": "complete",
                    "source": p["source"],
                    "volume_unit": "share",
                    "amount_unit": "CNY",
                    "requested_at": p["requested_at"],
                    "raw_sha256": p["raw_sha256"],
                }
                validated[item["code"]] = ("history", ref, block)
            for code, record in validated.items():
                supplements.setdefault(code, []).append(record)
        except ERRORS:
            issues.append("0812 补取批次 " + folder.name[:10] + " 归档或基准摘要异常")
    return supplements, issues


def _collect(conn, root, day, cal, cutoff, live, fetch, now, deadline):
    lead, prior = cal["history"][-2:]
    origins = {}
    inputs = {}
    for source_day in (lead, prior):
        try:
            raw, source = previous_archive(conn, source_day, market.stamp(day, "09:15"))
            if raw["date"] != source_day:
                raise ValueError
            inputs[source_day] = raw
            origins[source_day] = source
        except ERRORS:
            continue
    today = None
    if not live:
        try:
            today, origins[day] = data.archive(conn, day)
        except ERRORS:
            pass
    try:
        selection = stocks.select(inputs[lead], inputs[prior])
        cached = None
        if today and not live:
            cached, issues = _history(root, day, origins)
            selection["gaps"].extend(issues)
        part = stocks.monitor(
            selection,
            root,
            day,
            cutoff,
            today,
            live=live,
            fetch=fetch,
            cached=cached,
            deadline=deadline,
        )
    except ERRORS as exc:
        part = _failed("连板基线、断板日或参考行情缺失（" + type(exc).__name__ + "）")
    try:
        codes = {x["code"] for x in part.get("items", [])}
        indices = market.inspect(
            root,
            day,
            prior,
            cutoff,
            inputs.get(prior, {}),
            today,
            codes,
            now if live else None,
            shanghai_now,
        )
    except ERRORS:
        indices = _failed("指数或题材输入异常")
    # 盘中重新识别的点名组合只能作为当前时点的附注，绝不写进 snapshots 或事件证据。
    if live and cutoff not in indices.get("snapshots", {}):
        try:
            indices["supplemental_groups"] = groups.observe(conn, root, day, prior, cutoff)
        except ERRORS:
            pass  # 保留原有题材缺口。没有符合条件的补核材料时不改变其他运行结果。
        else:
            indices["gaps"] = [
                cutoff + " 盘前题材名单未冻结，盘中补核仅供对照"
                if reason == cutoff + " 事前题材时点缺失或校验失败"
                else reason
                for reason in indices["gaps"]
            ]
    indices["event_groups"] = market.event_groups(root, day, prior, part.get("items", []))
    for code, group in indices["event_groups"].items():
        if group["status"] != "complete":
            issue = "不可核验" if group["status"] == "missing_data" else "仅部分覆盖"
            indices["gaps"].append(f"{code} {group['at']} 再破前的事前题材快照{issue}")
            if indices["status"] == "complete":
                indices["status"] = "partial"
    return {
        "lead": lead,
        "prior": prior,
        "origins": origins,
        "stocks": part,
        "market": indices,
    }


def status(day, *, root=REPORTS, db_path=None):
    """只核对已到时的正式盘中回执。手工原件、未到期和漏采分列。"""
    now = shanghai_now()
    if date.fromisoformat(day).isoformat() != day or day > now.date().isoformat():
        raise ValueError("仅可查看今天或历史日期")
    try:
        with closing(get_readonly_connection(db_path)) as conn:
            if not data.calendar(conn, day)["is_open"]:
                return {"status": "market_closed", "date": day}
    except ERRORS:
        return dict(_failed("只读事实库或 SSE 日历不可用"), date=day)
    location = root / "course-models" / "0812" / "live" / day
    if day < SCHEDULED_FROM and not location.exists():
        return {"status": "not_scheduled", "date": day, "scheduled_from": SCHEDULED_FROM}
    totals = {"date": day, "expected": 0, "scheduled": 0, "latest": None}
    groups = {
        key: []
        for key in (
            "complete",
            "partial",
            "source_failed",
            "manual",
            "pending",
            "interrupted",
            "invalid",
            "missing",
        )
    }
    for slot in SLOTS:
        end = market.stamp(day, slot[:2] + ":" + slot[2:])
        if end > now:
            break
        totals["expected"] += 1
        folder = location / slot
        try:
            if not folder.exists():
                started = _started(location, day, slot)
                if now < end + timedelta(seconds=data.LIVE_COLLECTION_GRACE_SECONDS):
                    groups["pending"].append(slot)
                else:
                    groups["interrupted" if started else "missing"].append(slot)
                continue
            report = _read(folder, day, slot, "live")
            if report["input_by"] == "USER":
                groups["manual"].append(slot)
                continue
            if report["status"] not in ("complete", "partial", "source_failed"):
                raise ValueError
            groups[report["status"]].append(slot)
            totals["scheduled"] += 1
            totals["latest"] = str(folder / "index.html")
        except ERRORS:
            groups["invalid"].append(slot)
    if any(groups[k] for k in ("partial", "source_failed", "manual", "interrupted", "invalid", "missing")):
        state = "partial"
    elif groups["pending"] or not totals["expected"]:
        state = "pending"
    else:
        state = "complete"
    return dict(totals, **groups, status=state)


def run(day, slot="1500", *, live=False, fetch=False, actor=None, root=REPORTS, db_path=None):
    now = shanghai_now()
    if (
        slot not in SLOTS
        or actor not in (None, "USER", "launchd")
        or actor == "launchd"
        and not live
        or date.fromisoformat(day).isoformat() != day
        or live
        and fetch
        or not live
        and day >= now.date().isoformat()
    ):
        raise ValueError("仅历史日可回放，盘中不可补取历史行情")
    cutoff = slot[:2] + ":" + slot[2:]
    end = market.stamp(day, cutoff)
    deadline = end + timedelta(seconds=data.LIVE_COLLECTION_GRACE_SECONDS)
    start_limit = end + timedelta(seconds=TICK_SECONDS) if actor == "launchd" else deadline
    if live and not end + timedelta(seconds=6) <= now < start_limit:
        return {"status": "outside_window", "date": day, "slot": slot}
    mode = "live" if live else "history" if fetch else "replay"
    folder = root / "course-models" / "0812" / mode / day
    try:
        conn = get_readonly_connection(db_path)
    except sqlite3.Error:
        return _failed("只读事实库不可用")
    with closing(conn):
        conn.execute("BEGIN")
        try:
            cal = data.calendar(conn, day)
        except ERRORS:
            return _failed("SSE 日历缺失或不完整")
        if not cal["is_open"]:
            return {"status": "market_closed", "date": day}
        with store.lock(folder, day) if actor else nullcontext():
            if live and actor and (folder / slot).exists():
                r = _read(folder / slot, day, slot, mode)
                return dict(
                    r,
                    path=str(folder / slot / "index.html"),
                    reused=True,
                    new_events=[],
                    index_events=[],
                )
            if live and actor and _started(folder, day, slot):
                # 日锁已释放，先前取数被中断。不可把该时点当成未取过。
                return {"date": day, "slot": slot, "status": "interrupted"}
            if actor == "launchd":
                marker = {
                    "schema": SCHEMA,
                    "trade_date": day,
                    "slot": slot,
                    "input_by": actor,
                    "started_at": now.isoformat(),
                }
                write_record(folder / "started" / (slot + ".json"), marker)
            payload = _collect(conn, root, day, cal, cutoff, live, fetch, now, deadline)
            report = dict(
                payload,
                schema=SCHEMA,
                date=day,
                mode=mode,
                slot=slot,
                cutoff=cutoff,
                input_by=actor,
                new_events=[],
                index_events=[],
            )
            issues = []
            if live:
                report["started_at"] = now.isoformat()
                report["new_events"], report["index_events"], issues = _guard(folder, report)
                finished = shanghai_now()
                report["finished_at"] = finished.isoformat()
                if finished >= deadline:
                    issues.append("采集超时，仅保留观察")
                    report["new_events"] = []
                    report["index_events"] = []
            report["gaps"] = report["stocks"]["gaps"] + report["market"]["gaps"] + issues
            status = {report[k]["status"] for k in ("stocks", "market")}
            report["status"] = status.pop() if len(status) == 1 and not issues else "partial"
            if actor:
                report["path"] = _save(folder, report)
            return report
