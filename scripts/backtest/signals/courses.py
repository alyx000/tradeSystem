"""回测目录外的课程正式名单、分钟观察和独立复核。只读原服务封存的证据。"""

from datetime import datetime, timedelta

from services.board_break_intraday.data import LIVE_COLLECTION_GRACE_SECONDS
from services.shape_pilot import pilot, review, sources

from ..config import parse_json
from ..data.calendar import TZ, local, stamp
from ..data.sources import INVALID
from ..registry import MONITOR_0408
from ..strategies.scanners import require
from . import course_archives as receipts
from . import store
from .course_archives import MODES, PLAN_VERSION
from .supplements import item

START = "2026-12-14"


def packet(
    day,
    name,
    title,
    stage,
    rule,
    origin="supplement",
    *,
    state="unarchived",
    rows=None,
    reason=None,
    **extra,
):
    count = len(rows) if state in store.VALID else None
    if state == "partial" and not reason:
        reason = "部分覆盖，只列已核记录"
    if state == "unarchived":
        reason = "无正式批次"
    if state == "source_failed" and not reason:
        reason = "来源、时点或回执校验失败"
    result = dict(
        day=day,
        strategy=name,
        title=title,
        stage=stage,
        rule=rule,
        origin=origin,
        batch=f"{name}-{day}-{stage}",
        state=state,
        n=count,
        rows=rows or [],
        reason=reason,
        **extra,
    )
    store.validate(result)
    return result


def checked(path, day, asof, earliest):
    if not path.exists():
        raise FileNotFoundError
    require(path.resolve() == path and path.is_file())
    at = datetime.fromtimestamp(path.stat().st_mtime, TZ)
    require(at.date().isoformat() == day and earliest <= at <= asof)
    return at


def _slot(day, slot):
    return local(day, slot[:2] + ":" + slot[2:])


def platform(m, day, asof, slot):
    base = m.base / "course-models/0823/scheduled"
    path = base / day / (slot + ".json")
    close = slot == "2015"
    key = (
        day,
        "course-0823",
        "0823 · 平台首破" if close else "0823 · 次日跟踪 " + slot,
        slot,
        receipts.PLATFORM_SCHEMA,
        "supplement" if close else "monitor",
    )
    if not path.is_file():
        return packet(*key)
    at = checked(path, day, asof, _slot(day, slot))
    ref = m.relative(path)
    envelope = parse_json(path.read_bytes())
    data = envelope["report"]
    require(
        data["date"] == day
        and data["live"] is True
        and data["slot"] == slot
        and data["input_by"] in receipts.COURSE_ACTORS
        and data["schema"] == receipts.PLATFORM_SCHEMA
        and envelope["sha256"] == store.fingerprint(data)
        and _slot(day, slot) <= stamp(data["collected_at"]) <= at
        and data["status"] in store.VALID
    )
    rows = []
    if close:
        _, sha = receipts.read_platform(base, day)
        require(sha == envelope["sha256"])
        accepted = {r["code"] for r in data["hits"]}
        for r in data["records"]:
            if not r.get("signals"):
                continue
            v = r["review"]
            rows.append(
                item(
                    r,
                    at,
                    ref + "#" + r["code"],
                    "平台首破数值初筛",
                    review_status=v["status"],
                    ai=v.get("verdict") if v["status"] == "complete" else None,
                    model=v.get("model"),
                    observed=r["code"] in accepted
                    if v["status"] == "complete"
                    and v.get("verdict") in ("成立", "不成立")
                    else None,
                )
            )
    else:
        prior = m.shift(day, -1)
        parent_at = checked(
            base / prior / "2015.json", prior, asof, local(prior, "20:15")
        )
        parent, sha = receipts.read_platform(base, prior)
        require(local(prior, "20:15") <= stamp(parent["collected_at"]) <= parent_at)
        members = {r["code"] for r in parent["hits"]}
        require(
            prior == data["previous"]
            and data["parent_sha256"] == sha
            and len(members) == data["expected"]
            and data["evaluated"] == len(data["items"])
            and (data["status"] != "complete" or len(members) == data["evaluated"])
        )
        for r in data["items"]:
            require(
                r["code"] in members
                and _slot(day, slot) <= stamp(r["fetched_at"]) <= at
            )
            rows.append(
                item(r, at, ref + "#" + r["code"], "上一开放日复核通过项的次日跟踪")
            )
    return packet(
        *key,
        state=data["status"],
        rows=rows,
        source_at=data["collected_at"],
        source_sha256=envelope["sha256"],
    )


def ladder_source(m, day, asof):
    base = m.base / "course-models/0811/scheduled"
    path = base / day / "2015.json"
    at = checked(path, day, asof, local(day, "20:15"))
    doc, sha = receipts.read_ladder(base, day, "2015")
    require(
        doc["input_by"] in receipts.COURSE_ACTORS
        and doc["previous"] == m.shift(day, -1)
        and local(day, "20:15")
        <= stamp(doc["started_at"])
        <= stamp(doc["collected_at"])
        <= at
        and doc["status"] in store.VALID
    )
    return doc, sha, at, m.relative(path)


def ladder(m, day, asof):
    doc, sha, at, ref = ladder_source(m, day, asof)
    one = []
    for r in doc["ladder"]["hits"]:
        if r["broken"] is False and r["already_crossed"] is False:
            one.append(
                item(
                    r,
                    at,
                    ref + "#ladder/" + r["code"],
                    f"三阳梯量后{r['yin']}阴，未破位且未越线",
                )
            )
    waves = {}
    for w in doc["waves"]:
        if w.get("restart") is True:
            waves.setdefault(
                w["code"],
                item(w, at, ref + "#waves/" + w["code"], "回踩后放量重上 MA5"),
            )
    result = []
    for stage, title, picks in (
        ("ladder", "梯量缩量观察", one),
        ("wave", "二波重上 MA5", list(waves.values())),
    ):
        state = doc["status"]
        if stage == "ladder" and doc["ladder"]["status"] not in store.VALID:
            state = "source_failed"
        result.append(
            packet(
                day,
                "course-0811",
                "0811 · " + title,
                stage,
                doc["schema"],
                state=state,
                rows=picks,
                source_at=doc["collected_at"],
                source_sha256=sha,
            )
        )
    return result


SIX = {
    "ranking": "成交额前百",
    "wave": "MA4 二波",
    "weekly": "周线双突破",
    "monthly": "完成月再启动",
    "earnings": "低位业绩拐点",
}


def six(m, day, asof):
    path = m.base / "course-models/0323/scheduled" / day / "all/report.json"
    result = []
    status = "unarchived"
    doc = None
    try:
        at = checked(path, day, asof, local(day, "22:45"))
        raw, sha = receipts.read_six(path.parent, day)
        require(
            local(day, "22:45")
            <= stamp(raw["started_at"])
            <= stamp(raw["collected_at"])
            <= at
        )
        doc = raw
    except INVALID:
        if path.exists():
            status = "source_failed"
    for key, title in SIX.items():
        origin = "monitor" if key == "ranking" else "supplement"
        if doc is None:
            result.append(
                packet(
                    day,
                    "course-0323",
                    "0323 · " + title,
                    key,
                    None,
                    origin,
                    state=status,
                )
            )
            continue
        tape = doc["days"][0]
        try:
            part = tape[key] if key in ("ranking", "wave") else doc[key]
            state = part["status"]
            origin = "monitor" if key == "ranking" else "supplement"
            selected = []
            if (
                state in store.VALID
                and doc["summary"]["ranking_count" if key == "ranking" else key] is None
            ):
                state = "missing_data"
            if state in store.VALID:
                if key == "ranking":
                    selected = part["stocks"]
                elif key == "wave":
                    selected = [
                        part["items"][c]
                        for c in part["changes"]["amount_above"]["hits"]
                    ]
                    require(all(r["amount_above"] is True for r in selected))
                elif key == "weekly":
                    if part["phase"] != "final":
                        title += "（周内观察）"
                        origin = "monitor"
                    selected = [
                        r
                        for r in part["stocks"]
                        if r["code"] in part["summary"]["double"]
                    ]
                else:
                    selected = part["hits"]
                count = doc["summary"]["ranking_count" if key == "ranking" else key]
                if count is None:
                    require(not selected)
                    state = "missing_data"
                else:
                    require(len(selected) == count)
            elif state != "missing_data":
                state = "source_failed"
            rows = [
                item(
                    r,
                    at,
                    m.relative(path) + "#" + key + "/" + r["code"],
                    title,
                    rank=r["rank"] if key == "ranking" else None,
                )
                for r in selected
                if r.get("name")
            ]
            if len(rows) != len(selected):
                state = "partial"
            result.append(
                packet(
                    day,
                    "course-0323",
                    "0323 · " + title,
                    key,
                    doc["schema"],
                    origin,
                    rows=rows,
                    state=state,
                    source_sha256=sha,
                    source_at=doc["collected_at"],
                    first_hour_yi=doc["summary"].get("hour_yi"),
                    first_hour_status=tape.get("hour", {}).get("status"),
                )
            )
        except INVALID:
            result.append(
                packet(
                    day,
                    "course-0323",
                    "0323 · " + title,
                    key,
                    None,
                    origin,
                    state="source_failed",
                )
            )
    return result


def events(m, day, asof, kind):
    """同股同日复核合并展示；保留事件时点、已核槽位和缺口，不并入初筛分母。"""
    root = m.base / "course-models" / kind
    prev = m.shift(day, -1)
    if kind == "0408":
        slots = [x.replace(":", "") for x in receipts.PLAN_SLOTS]
        base = root / "monitor/live" / day
        version = PLAN_VERSION
        title = "四模式盘中首次命中"
    elif kind == "0811":
        slots = receipts.FIVE_MINUTES
        base = root / "scheduled" / day
        version = receipts.LADDER_SCHEMA
        title = "梯量与二波盘中提醒"
    else:
        slots = receipts.FIVE_MINUTES
        base = root / "live" / day
        version = receipts.INTRADAY_SCHEMA
        title = "断板次日盘中事件"
    collected = {}
    states = {}
    parent = None
    for slot in slots:
        path = (
            base / slot / "report.json" if kind == "0812" else base / (slot + ".json")
        )
        try:
            if not path.is_file():
                states[slot] = "unarchived"
                if kind == "0812":
                    marker = base / "started" / (slot + ".json")
                    if marker.exists() or marker.is_symlink():
                        end = _slot(day, slot)
                        observed = checked(marker, day, asof, end)
                        require(stamp(receipts.started(marker, day, slot)) <= observed)
                        states[slot] = (
                            "interrupted"
                            if asof
                            >= end + timedelta(seconds=LIVE_COLLECTION_GRACE_SECONDS)
                            else "pending"
                        )
                continue
            at = checked(path, day, asof, _slot(day, slot))
            if kind == "0812":
                doc = receipts.read_intraday(path.parent, day, slot)
                require(
                    doc["input_by"] == "launchd"
                    and doc["prior"] == prev
                    and _slot(day, slot) <= stamp(doc["finished_at"]) <= at
                )
                events = doc["new_events"]
                valid = receipts.recent(doc["stocks"], doc["cutoff"])
                require(all(e in valid for e in events))
            elif kind == "0811":
                if parent is None:
                    parent = ladder_source(m, prev, asof)[1]
                doc, _ = receipts.read_ladder(base.parent, day, slot)
                require(
                    doc["input_by"] == "launchd"
                    and doc["previous"] == prev
                    and doc["parent_sha256"] == parent
                    and doc["alerts_verified"] is True
                    and _slot(day, slot) <= stamp(doc["collected_at"]) <= at
                )
                events = doc["alerts"]
            else:
                if parent is None:
                    parent = store.fingerprint(receipts.read_plan(m.base, day, prev))
                doc = receipts.read_slot(path, day, parent)
                require(doc["signal_day"] == prev and stamp(doc["observed_at"]) <= at)
                events = doc["first"]
                require(
                    all(
                        e["slot"] == doc["slot"]
                        and any(
                            x["code"] == e["code"] and x["condition"] is True
                            for x in doc["matrix"][e["mode"]]
                        )
                        for e in events
                    )
                )
            require(doc["status"] in store.VALID)
            entries = []
            for e in events:
                if kind == "0408" and e["mode"] == "mainline":
                    continue  # 题材代码不作为股票入库。
                label = (
                    MODES[e["mode"]]
                    if kind == "0408"
                    else (e["label"] if kind == "0811" else receipts.EVENTS[e["event"]])
                )
                ref = m.relative(path)
                row = item(e, at, ref, label, events=[])
                entries.append(
                    (
                        row,
                        {
                            "slot": slot,
                            "time": e.get("at", doc.get("slot")),
                            "label": label,
                            "evidence": ref,
                            "available_at": at.isoformat(),
                        },
                    )
                )
            for row, ev in entries:
                collected.setdefault(row["code"], row)["events"].append(ev)
            states[slot] = doc["status"]
        except INVALID:
            states[slot] = "source_failed"
    valid = sum(v in store.VALID for v in states.values())
    interrupted = sum(v == "interrupted" for v in states.values())
    reason = f"可读 {valid}/{len(slots)} 个时点"
    if interrupted:
        reason += f"，启动后中断 {interrupted} 个"
    state = (
        "complete"
        if set(states.values()) == {"complete"}
        else "partial"
        if valid
        else "source_failed"
        if interrupted or "source_failed" in states.values()
        else "unarchived"
    )
    return packet(
        day,
        "course-" + kind,
        kind + " · " + title,
        "events",
        version,
        "monitor",
        state=state,
        rows=list(collected.values()),
        slots=states,
        reason=reason,
    )


def reviews(m, day, asof):
    path = m.base / "shape-pilot/scheduled" / day / "report.json"
    at = checked(path, day, asof, local(day, "22:45"))
    doc = pilot.read(path)
    require(
        doc["mode"] == "scheduled"
        and doc["run_day"] == doc["date"] == day
        and doc["input_by"] == "launchd"
        and doc["version"] == review.VERSION
        and doc["model"] == review.MODEL
        and local(day, "22:45") <= stamp(doc["started_at"]) <= at
        and pilot.in_window(stamp(doc["started_at"]))
    )
    result = []
    for key, title in sources.LABELS.items():
        group = doc["sources"][sources.group_for(key)]
        state = group["status"]
        picked = [r for r in doc["rows"] if r["kind"] == key]
        if state in store.VALID and (
            doc["status"] != "complete"
            or any(r["status"] != "complete" for r in picked)
        ):
            state = "partial"
        rows = [
            item(
                r,
                at,
                m.relative(path) + "#" + key + "/" + r["code"],
                title,
                model=doc["model"],
                ai=r.get("verdict") if r["status"] == "complete" else None,
                review_status=r["status"],
            )
            for r in picked
        ]
        result.append(
            packet(
                day,
                "shape-pilot",
                "形态复核 · " + title,
                key,
                doc["version"],
                "review",
                state=state,
                rows=rows,
                source_at=at.isoformat(),
            )
        )
    return result


def _prepared_origin(mode, actor="launchd", *, legacy=False):
    # 仅旧库升级核对已验证名单时沿用原身份，sync 仍会校验原件与旧批次一致。
    if actor != "launchd" or (mode in MONITOR_0408 and not legacy):
        return "monitor"
    return "supplement"


def prepared(m, day, asof):
    """使用观察日 09:15 前已冻结的股票名单。保留基准日和人工准备身份。"""
    path = m.base / "course-models/0408/monitor/prepared" / day / "selection.json"
    prior = m.shift(day, -1)
    cutoff = local(day, "09:15")
    if not path.exists():
        raise FileNotFoundError
    plan = receipts.read_plan(m.base, day, prior)
    require(
        path.resolve() == path
        and stamp(plan["prepared_at"])
        <= datetime.fromtimestamp(path.stat().st_mtime, TZ)
        < cutoff
        <= asof
    )
    require(plan["input_by"] in ("USER", "launchd"))
    signal = plan["signal"]
    result = []
    for key in ("weak", "volume", "string"):
        name = "course-0408-" + key
        status = signal["coverage"][key]["status"]
        if key == "volume":
            # 两个独立扫描取并集。只有至少一项完成核验，才可给出已核人数。
            status = store.coverage([status, signal["coverage"]["reexpand"]["status"]])
        rows = [
            item(
                r,
                cutoff,
                m.relative(path) + "#signal/models/" + key + "/" + r["code"],
                MODES[key] + "事前观察名单",
                basis_day=prior,
                prepared_at=plan["prepared_at"],
            )
            for r in signal["models"][key]
            if status in store.VALID
        ]
        if status not in (*store.VALID, "missing_data", "skipped"):
            status = "source_failed"
        result.append(
            packet(
                day,
                name,
                "0408 · " + MODES[key],
                "prepared",
                PLAN_VERSION,
                _prepared_origin(
                    key,
                    plan["input_by"],
                    legacy=(day, name, "prepared") in m.legacy_selection,
                ),
                state=status,
                rows=rows,
                source_at=cutoff.isoformat(),
                basis_day=prior,
                prepared_by=plan["input_by"],
                source_sha256=store.fingerprint(plan),
            )
        )
    return result


def read(m, asof):
    for day in m.days:
        if day < START:
            continue
        for key, title, fn in (
            ("0811", "梯量与二波", ladder),
            ("0408", "四模式事前观察", prepared),
            ("0323", "六项盘后", six),
            ("shape", "六组形态复核", reviews),
        ):
            try:
                if key == "shape" and not pilot.calendar(m.db, day, True)[0]:
                    continue
                yield from fn(m, day, asof)
            except INVALID as exc:
                state = (
                    "unarchived"
                    if isinstance(exc, FileNotFoundError)
                    else "source_failed"
                )
                if key == "0408":
                    for mode in ("weak", "volume", "string"):
                        yield packet(
                            day,
                            "course-0408-" + mode,
                            "0408 · " + MODES[mode],
                            "prepared",
                            PLAN_VERSION,
                            _prepared_origin(mode),
                            state=state,
                        )
                    continue
                if key in ("0811", "0323"):
                    stages = (
                        {"ladder": "梯量缩量观察", "wave": "二波重上 MA5"}
                        if key == "0811"
                        else SIX
                    )
                    for stage, label in stages.items():
                        yield packet(
                            day,
                            "course-" + key,
                            key + " · " + label,
                            stage,
                            None,
                            "monitor" if stage == "ranking" else "supplement",
                            state=state,
                        )
                    continue
                yield packet(
                    day,
                    "shape-pilot" if key == "shape" else "course-" + key,
                    title,
                    "close",
                    None,
                    "review" if key == "shape" else "supplement",
                    state=state,
                )
        for stage in ("morning", "close"):
            try:
                yield from opinions(m, day, asof, stage)
            except INVALID as exc:
                yield packet(
                    day,
                    "astra-0408",
                    "0408 独立复核",
                    stage,
                    receipts.OPINION_VERSION,
                    "review",
                    state="unarchived"
                    if isinstance(exc, FileNotFoundError)
                    else "source_failed",
                )
        for slot in ("0935", "1400", "2015"):
            try:
                yield platform(m, day, asof, slot)
            except INVALID:
                yield packet(
                    day,
                    "course-0823",
                    "0823 · 平台首破",
                    slot,
                    receipts.PLATFORM_SCHEMA,
                    "supplement" if slot == "2015" else "monitor",
                    state="source_failed",
                )
        for key in ("0408", "0811", "0812"):
            try:
                yield events(m, day, asof, key)
            except INVALID:
                yield packet(
                    day,
                    "course-" + key,
                    key + " 盘中观察",
                    "events",
                    None,
                    "monitor",
                    state="source_failed",
                )


def opinions(m, day, asof, stage):
    """0408 只有股票级复核参与逐股查询；主线意见的对象是题材。"""
    path = m.base / "shape-pilot/0408" / stage / day / "report.json"
    earliest = local(day, "09:42" if stage == "morning" else "22:45")
    at = checked(path, day, asof, earliest)
    data = pilot.read(path)
    start = stamp(data["started_at"])
    require(
        data["version"] == receipts.OPINION_VERSION
        and data["mode"] == stage
        and data["date"] == data["run_day"] == day
        and data["input_by"] == "launchd"
        and data["model"] == review.MODEL
        and earliest <= start <= stamp(data["finished_at"]) <= at
        and (
            start < local(day, "09:50")
            if stage == "morning"
            else pilot.in_window(start)
        )
        and tuple(r["kind"] for r in data["rows"]) == receipts.OPINION_STAGES[stage]
    )
    result = []
    for group in data["rows"]:
        k = group["kind"]
        if k == "mainline":
            continue
        require(group["signal_date"] == (day if stage == "close" else m.shift(day, -1)))
        answers = {a["id"]: a for a in group["opinions"]}
        require(
            len(answers) == len(group["opinions"])
            and len(group["items"]) == group["selected"]
            and set(answers) <= {r["id"] for r in group["items"]}
        )
        rows = []
        for r in group["items"]:
            opinion = answers.get(r["id"])
            rows.append(
                item(
                    r,
                    at,
                    m.relative(path) + "#" + k + "/" + r["code"],
                    "0408 " + MODES[k],
                    model=data["model"],
                    ai=opinion["verdict"] if opinion else None,
                    review_status="complete" if opinion else "unverified",
                )
            )
        full = (
            group["source_status"] == "complete"
            and len(answers) == len(rows) == group["total"]
        )
        state = "complete" if full else "partial" if rows else "missing_data"
        result.append(
            packet(
                day,
                "astra-0408",
                "0408 复核 · " + MODES[k],
                k,
                receipts.OPINION_VERSION,
                "review",
                state=state,
                rows=rows,
                source_at=data["finished_at"],
                universe=group["total"],
            )
        )
    return result
