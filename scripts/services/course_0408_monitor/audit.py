"""竞价实采验收。逐槽核对原件、请求与同分钟收到的有效报价，不发起补采。"""

from datetime import datetime, timedelta

from services import course_0408_auction as auction
from services import course_0408_auction_run as runs
from services import course_0408_observe as original
from services.course_0408 import ERRORS, require
from services.intraday_events.evidence import digest, number
from services.intraday_events.limit_down_book import _read

from . import facts


def _at(day, slot):
    return datetime.fromisoformat(day + "T" + slot + ":00+08:00")


def recorded(root, day, packet, now):
    folder = root / "course-opening-auction/live" / day
    codes = {r["code"] for r in packet["candidates"]}
    sha = None
    joint_count = None
    result = {}
    verified = {}
    if now >= _at(day, "09:15"):
        try:
            sel = _read(folder / "selection.json", day)
            require(sel.get("input_by") == "launchd", "非原时钟")
            sha, _ = runs.read_core(root, day, packet, "morning", [])
            members = {r["code"] for r in sel["selection"]["members"]}
            require(sha and codes <= members and sha == sel["selection"]["sha256"], "联合名单不符")
            joint_count = len(members)
        except ERRORS:
            sha = None
    for slot in original.SLOTS:
        start = _at(day, slot)
        item = {"status": "pending", "observed": None}
        result[slot] = item
        if now < start:
            continue
        try:
            doc = _read(folder / (slot.replace(":", "") + ".json"), day)
            if not doc:
                if now >= start + timedelta(minutes=1):
                    item["status"] = "missing_data"
                continue
            require(
                sha
                and doc["schema"] == "auction-process-live-v1"
                and doc["selection_sha256"] == sha
                and doc["slot"] == slot
                and doc["input_by"] == "launchd"
                and doc["status"] in ("complete", "partial", "source_failed")
                and set(doc["observations"]) <= members
                and doc["coverage"] == {"expected": joint_count, "observed": len(doc["observations"])}
                and 1 <= len(doc["attempts"]) <= 2,
                "时槽所属不符",
            )
            accepted = {}
            attempt_times = []
            successes = {}
            for attempt in doc["attempts"]:
                stamp = original._clock(day, attempt["requested_at"])
                requested = set(attempt["codes"])
                gaps = set(attempt["gaps"])
                require(
                    start <= stamp <= now
                    and stamp < start + timedelta(seconds=55)
                    and (
                        not attempt_times
                        or (attempt_times[-1] <= stamp and 12 <= (stamp - start).total_seconds() < 45)
                    )
                    and requested
                    and len(requested) == len(attempt["codes"])
                    and requested == members - successes.keys()
                    and gaps <= requested,
                    "时槽请求不符",
                )
                attempt_times.append(stamp)
                for code in requested - gaps:
                    successes[code] = stamp
            require(successes.keys() == doc["observations"].keys(), "有效报价与请求记录冲突")
            for code in codes & successes.keys():
                point = original._slot(doc["observations"][code], day, slot, now)
                require(successes[code] <= original._clock(day, point["received"]), "报价回执早于请求")
                accepted[code] = point
            if doc["status"] == "source_failed":
                item["status"] = "source_failed"
                continue
            verified[slot] = accepted
            item.update(
                status="complete" if len(accepted) == len(codes) else "partial",
                source_status=doc["status"],
                observed=len(accepted),
                missing=sorted(codes - accepted.keys()),
                requests=[t.isoformat() for t in attempt_times],
                last_received=max((p["received"] for p in accepted.values()), default=None),
                sha256=digest(doc),
            )
        except ERRORS:
            item["status"] = "source_failed"
    acquired = set.intersection(*(set(x) for x in verified.values())) if len(verified) == 4 else None
    return {
        "slots": result,
        "expected": len(codes),
        "all_four": len(acquired) if acquired is not None else None,
        "selection_sha256": sha,
        "joint_count": joint_count,
    }, verified


def details(rows, day):
    """逐股列原四槽和实际成交。分钟冲突只展示两边证据，不选边、补值。"""
    result = []
    for code, row in sorted(rows.items()):
        live = row["live"]
        trade = row.get("trade") or {}
        intraday = row["intraday"]
        minute = row.get("minute") or {}
        prices = {slot: live["slots"].get(slot, {}).get("price") for slot in original.SLOTS}
        prices["09:25"] = trade.get("price")
        conflicts = []
        for slot in ("09:35", "09:40"):
            key = "price_" + slot.replace(":", "")
            prices[slot] = intraday.get(key)
            if slot in intraday.get("conflicts", ()):
                values = [
                    bar["close"]
                    for bar in minute.get("rows", [])
                    if bar["time"] == day + " " + slot + ":00"
                    and minute.get("code") == code
                    and minute.get("trade_date") == day
                    and minute.get("sha256") == digest(minute["rows"])
                ]
                prices[slot] = None
                conflicts.append(
                    {
                        "slot": slot,
                        "original": live.get(key),
                        "minute": values[0] if len(values) == 1 else None,
                    }
                )
        result.append(
            {
                "code": code,
                "name": row["name"],
                "prices": prices,
                "conflicts": conflicts,
                "cross_checked": trade.get("cross_checked"),
            }
        )
    return result


def _boundary(envelope, day, code, conflict, as_of):
    from services.stock_ticks import TENCENT_TICK_SOURCE

    stored = datetime.fromisoformat(envelope["archived_at"])
    if stored > as_of:
        return {"status": "missing_data"}
    data = envelope["payload"]
    clock = datetime.strptime(day + data["snapshot_clock"] + "+0800", "%Y-%m-%d%H%M%S%z")
    require(
        envelope["schema_version"] == "stock-ticks-v1"
        and envelope["source"] == TENCENT_TICK_SOURCE
        and data["trade_date"] == day
        and data["ts_code"] == code
        and data["granularity"] == "level1_3s_bucket"
        and data["snapshot_static"] is True
        and data["complete"] is not False
        and data["missing_seq"] == []
        and data["tick_count"] == len(data["ticks"])
        and data["complete_reason"]
        in ("verified_session_and_after_hours", "session_verified_after_hours_unverified")
        and len(data["snapshot_clock"]) == 6
        and _at(day, "15:00") <= clock <= stored,
        "分笔来源、时点或完整性不符",
    )
    end = _at(day, conflict["slot"])
    times = [(end - timedelta(seconds=3)).strftime("%H:%M:%S"), end.strftime("%H:%M:%S")]
    pair = [t for t in data["ticks"] if t["time"] in times]
    if [r["time"] for r in pair] != times or pair[0]["seq"] + 1 != pair[1]["seq"]:
        return {"status": "missing_data"}
    prices = [number(r["price"], positive=True) for r in pair]
    references = [conflict["minute"], conflict["original"]]
    if None in references:
        return {"status": "missing_data"}
    return {
        "status": "complete",
        "source": envelope["source"],
        "times": times,
        "prices": prices,
        "aligned": all(abs(a - b) < 0.005 for a, b in zip(prices, references, strict=True)),
        "archived_at": envelope["archived_at"],
        "sha256": envelope["ticks_sha256"],
    }


def attach_ticks(root, day, items, as_of):
    """盘后只读分笔档，按时间列示冲突。早盘采集、判断及计费一律不变。"""
    if as_of < _at(day, "15:00"):
        return
    from services.stock_ticks import load_archived_stock_ticks

    for item in items:
        if not item["conflicts"]:
            continue
        try:
            envelope = load_archived_stock_ticks(item["code"], day, archive_root=root / "stock-ticks")
            for conflict in item["conflicts"]:
                conflict["ticks"] = _boundary(envelope, day, item["code"], conflict, as_of)
        except (*ERRORS, RuntimeError) as exc:
            for conflict in item["conflicts"]:
                conflict["ticks"] = {
                    "status": "missing_data" if isinstance(exc, FileNotFoundError) else "source_failed"
                }


def check(root, day, prior, now):
    from . import observe

    stamp = now()
    plan = facts.read_plan(root, day, prior)
    require(datetime.fromisoformat(plan["prepared_at"]) <= stamp, "名单日期未到")
    packet = auction.read_packet(root, day, prior)
    require(
        digest(packet) == plan["auction_sha256"] and facts.check_auction(plan["signal"], packet),
        "事前候选不符",
    )
    result, _ = recorded(root, day, packet, stamp)
    status = "pending" if stamp < _at(day, "09:15") else "partial"
    snapshot = morning = {"status": "pending"}
    detail = None
    if stamp >= _at(day, "09:32"):
        quotes, snapshot = facts.snapshot(root, day, "09:32", stamp)
        snapshot["candidates"] = sum(r["code"] in quotes for r in packet["candidates"]) if quotes else None
    if stamp >= _at(day, "09:42"):
        rows, morning = observe.auction_rows(root, day, plan, now)
        if morning.get("sha256"):
            detail = details(rows, day)
            attach_ticks(root, day, detail, stamp)
        if result["expected"] == result["all_four"] == snapshot.get("candidates") == morning.get(
            "final"
        ) == morning.get("confirmed") and all(
            morning.get("minute", {}).get(k) == result["expected"] for k in ("0935", "0940")
        ):
            status = "complete"
    return dict(
        result,
        status=status,
        snapshot=snapshot,
        morning=morning,
        detail=detail,
        at=stamp.isoformat(),
        signal_day=prior,
    )
