"""0323 现有时钟交接、六项本地核对及可回读的监控状态。"""

from contextlib import closing
from datetime import date

from db.connection import get_readonly_connection
from services.volume_record.service import run_lock

from . import long_scan, review_inputs, sources, weekly
from . import service as s
from . import weekly_sources as ws

INTRADAY = ("1030", *s.TAIL)
DAILY = ("hour", "wave", "ranking")


def _official(root, day):
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("日期无效")
    return root / "course-models" / "0323" / "scheduled" / day


def _sealed(path, day, slot):
    report, sha = s._read(path, day, slot, True, actor="launchd")
    if report["days"][0]["date"] != day:
        raise ValueError("非同日正式批次")
    return report, sha


def _slot(folder, day, slot):
    attempts = list((folder / "attempts" / slot).glob("*/report.json"))
    label = "all" if slot == "close" else slot
    path = folder / label
    out = {"status": "not_run", "attempts": len(attempts)}
    try:
        if not path.exists():
            if not attempts:
                return out
            path = max(attempts, key=lambda p: p.stat().st_mtime_ns).parent
        report, sha = _sealed(path, day, label)
        out.update(
            status=report["status"],
            sha256=sha,
            path=str(path / "index.html"),
            collected_at=report["collected_at"],
        )
        if label == "all":
            out["modes"] = report["modes"]
            out["summary"] = report["summary"]
    except ws.BAD_INPUT:
        out.update(status="source_failed", error="回执身份或摘要无效")
    return out


def status(day, *, root=s.REPORTS, db_path=None):
    """严格查指定日，不用最近一次成功冒充今天。"""
    folder = _official(root, day)
    with closing(get_readonly_connection(db_path)) as conn:
        if not s.open_days(conn, day, 1):
            return {"date": day, "status": "market_closed"}
    slots = {slot: _slot(folder, day, slot) for slot in s.SLOTS}
    states = {entry["status"] for entry in slots.values()}
    state = "partial" if len(states) > 1 else states.pop()
    from . import review_run

    return {
        "date": day,
        "slots": slots,
        "status": state,
        "astra": review_run.status(root, day, slots["close"].get("sha256")),
    }


def _comparable(old, new):
    # 财报期、公告日或版本倒退不能解释为出入。同一公告的历史数字变更单独待核。
    if not old or not new or new[0] < old[0]:
        return False
    if new[0] != old[0]:
        return True
    return new[1] >= old[1] and new[2] >= old[2] and (new[1] > old[1] or new[3] == old[3])


def movement(before, after):
    """同一口径逐股比较，双方均能计算的才判出现或退出。"""
    if not all(b and b.get("comparable", True) and b.get("hits") is not None for b in (before, after)):
        return None
    common = set(before["eligible"]) & set(after["eligible"])
    if "versions" in before or "versions" in after:
        first, last = before.get("versions", {}), after.get("versions", {})
        common = {c for c in common if _comparable(first.get(c), last.get(c))}
    if not common:
        return None
    previous, current = ({x["code"] for x in block["hits"]} for block in (before, after))
    return {
        "common": len(common),
        "kept": sorted(previous & current & common),
        "lost": sorted((previous - current) & common),
        "new": sorted((current - previous) & common),
        "unknown": sorted((previous | current) - common),
    }


def _weekly(conn, root, day):
    try:
        weeks, end = ws.calendar(conn, day, 1)
        return weekly._week(conn, root, weeks, end)
    except ws.BAD_INPUT as exc:
        return {
            "date": day,
            "phase": "unavailable",
            **s._failed(f"周线日历或样本资料待核（{type(exc).__name__}）"),
        }


def _long(conn, root, day, prev, *, provider_factory=None, replay=False, previous_refresh=None):
    try:
        snap = None
        if replay:
            path = _official(root, day) / "all"
            if path.exists():
                try:
                    report, _ = _sealed(path, day, "all")
                    snap = report.get("sources", {}).get("refresh")
                except ws.BAD_INPUT:
                    snap = None
                if not snap:
                    snap = {"date": day, "status": "source_failed", "error_type": "missing_data"}
        return long_scan.run(
            conn,
            root,
            day,
            prev,
            provider_factory=provider_factory,
            archived=snap,
            previous_refresh=previous_refresh,
        )
    except long_scan.EXCEPTIONS as exc:
        err = s._failed(f"量价、行情覆盖或本地原档未核全（{type(exc).__name__}）")
        return {**err, "hits": None, "preview_hits": None}, {**err, "hits": None}, {}


def _preview(part):
    return {"eligible": part.get("preview_eligible", []), "hits": part.get("preview_hits")}


def _parent(root, prev):
    path = _official(root, prev) / "all"
    if not path.exists():
        return {}, None
    try:
        return _sealed(path, prev, "all")
    except ws.BAD_INPUT:
        return {"status": "source_failed"}, None


def _compare(conn, root, days, monthly, fin, live, parent, sha):
    prev = days[-2]
    result = {
        "previous": prev,
        "previous_status": "not_run",
        "monthly": None,
        "preview": None,
        "earnings": None,
    }
    if live:
        result.update(previous_status=parent.get("status", "not_run"), previous_sha256=sha)
        if not sha:
            return result
        old, older = parent["monthly"], parent["earnings"]
    else:
        old, older, metadata = _long(conn, root, prev, days[-3], replay=True)
        result.update(
            previous_status=s._combined([old, older]),
            previous_sha256=s._canonical_json_sha256([old, older, metadata]),
        )
    result["monthly"] = movement(old, monthly)
    result["earnings"] = movement(older, fin)
    if days[-1][:7] == prev[:7]:
        result["preview"] = movement(_preview(old), _preview(monthly))
    return result


def _summarize(tape, w, m, f):
    hour, wave, rank = (tape[k] for k in DAILY)
    h = hour.get("today") or {}
    wsumm = w.get("summary") or {}

    def n(seq):
        return None if seq is None else len(seq)

    amt = (wave.get("changes") or {}).get("amount_above", {})
    return {
        "hour_yi": h.get("amount_yi"),
        "change_pct": hour.get("change_pct"),
        "ranking_count": n(rank.get("stocks")),
        "top10_new": n(rank.get("entered")),
        "wave": n(amt.get("hits")),
        "wave_scope": wave.get("scope"),
        "wave_scanned": (wave.get("original") or {}).get("scanned"),
        "wave_evaluated": wave.get("evaluated"),
        "weekly": n(wsumm.get("double")) if wsumm.get("evaluated") else None,
        "weekly_phase": w.get("phase"),
        "weekly_evaluated": wsumm.get("evaluated"),
        "monthly": n(m.get("hits")),
        "monthly_evaluated": m.get("evaluated"),
        "monthly_end": m.get("through"),
        "preview": n(m.get("preview_hits")),
        "preview_evaluated": m.get("preview_evaluated"),
        "earnings": n(f.get("hits")),
        "earnings_evaluated": f.get("evaluated"),
        "market": m.get("total"),
    }


def _check_ticks(tape, slots):
    morning = slots["1030"]
    if morning.get("path") and morning["status"] in ("complete", "partial"):
        try:
            from pathlib import Path

            report, sha = _sealed(Path(morning["path"]).parent, tape["date"], "1030")
            if sha != morning["sha256"]:
                raise ValueError("首小时回执摘要变更")
            captured = report["days"][0]["hour"]
            after = tape["hour"]
            if any(captured.get(k) != after.get(k) for k in ("today", "previous")):
                tape["hour_at_capture"] = captured
                after["gaps"].append("首小时原档有变化，10:30 实采与盘后重算分列")
                after["status"] = "partial"
        except ws.BAD_INPUT:
            morning["status"] = "source_failed"
    for key, checks in (("hour", ("1030",)), ("wave", s.TAIL)):
        missing = [k for k in checks if slots[k]["status"] != "complete"]
        if missing:
            part = tape[key]
            part["gaps"].append("下列定时采样未核全，收盘复算不计为当时实采 " + "、".join(missing))
            if part["status"] == "complete":
                part["status"] = "partial"
    tape["status"] = s._combined(tape[k] for k in DAILY)


def collect(conn, root, opened, live, actor, provider_factory):
    day = opened[-1]
    try:
        daily, receipts = s._collect(root, conn, opened, 1, "close", live, None, None, scheduled=live)
        tape = daily[0]
    except ws.BAD_INPUT as exc:
        tape = {
            "date": day,
            "previous": opened[-2],
            "status": "source_failed",
            **{k: s._failed(f"本地日档解析失败（{type(exc).__name__}）") for k in DAILY},
        }
        receipts = {}
    slots = {}
    if live:
        slots = {k: _slot(_official(root, day), day, k) for k in INTRADAY}
        _check_ticks(tape, slots)
    w = _weekly(conn, root, day)
    parent, sha = _parent(root, opened[-2]) if live else ({}, None)
    m, f, meta = _long(
        conn,
        root,
        day,
        opened[-2],
        provider_factory=provider_factory,
        replay=not live,
        previous_refresh=parent.get("sources", {}).get("refresh"),
    )
    changes = _compare(conn, root, opened, m, f, live, parent, sha)
    parts = {k: tape[k] for k in DAILY}
    parts.update(weekly=w, monthly=m, earnings=f)
    state = s._combined(parts.values())
    if state == "complete" and changes["previous_status"] == "source_failed":
        state = "partial"
    report = {
        "schema": s.SCHEMA,
        "date": day,
        "slot": "all",
        "input_by": actor,
        "live": live,
        "status": state,
        "days": [tape],
        "slots": slots,
        "daily_receipts": receipts,
        "modes": {k: v["status"] for k, v in parts.items()},
        "weekly": w,
        "monthly": m,
        "earnings": f,
        "sources": meta,
        "monitor": changes,
        "summary": _summarize(tape, w, m, f),
        "parameters": {
            "months": long_scan.r.MONTHS,
            "position_months": long_scan.r.POSITION_MONTHS,
            "low_pct": long_scan.r.LOW_PCT,
            "stable_pp": long_scan.r.STABLE_PP,
        },
    }
    try:
        review_inputs.capture(conn, root, day, tape["wave"], receipts)
        report["review_preview"], _ = review_inputs.preview(report)
    except Exception:  # noqa: BLE001 - 复核准备是附加项，不让异常或上游原文进入六项初筛。
        report["review_preview"] = review_inputs.unavailable()
    return report


def _close(day, *, live, actor, root, db_path, provider_factory=None):
    from .all_report import render

    folder = _official(root, day) if live else root / "course-models" / "0323" / "replay" / day
    with closing(get_readonly_connection(db_path)) as conn:
        conn.execute("BEGIN")
        opened = s.open_days(conn, day, 14)
        if not opened:
            return {"status": "market_closed"}
        with run_lock(folder, dry_run=not actor):
            if live and (folder / "all").exists():
                report, _ = _sealed(folder / "all", day, "all")
                return {**report, "path": str(folder / "all" / "index.html"), "reused": True}
            now = s.shanghai_now()
            result = collect(conn, root, opened, live, actor, provider_factory)
            if live:
                result.update(started_at=now.isoformat(), collected_at=s.shanghai_now().isoformat())
            if actor:
                result["path"] = s._persist(folder, result, render(result))
                if live:
                    from . import review_report

                    page = folder / "astra/index.html"
                    if not page.exists():
                        review_report.publish(page, review_report.render({"date": day}))
            return result


def replay(day, *, actor=None, root=s.REPORTS, db_path=None):
    if (
        actor not in (None, "USER")
        or date.fromisoformat(day).isoformat() != day
        or day >= s.shanghai_now().date().isoformat()
    ):
        raise ValueError("只允许手工回放历史日")
    return _close(day, live=False, actor=actor, root=root, db_path=db_path)


def tick(day, slot, *, quote_fetch=None, provider_factory=None, root=s.REPORTS, db_path=None):
    now = s.shanghai_now()
    if day != now.date().isoformat() or slot not in s.SLOTS:
        return {"status": "outside_window"}
    if slot == "close":
        if now < sources.stamp(day, "2245"):
            return {"status": "outside_window"}
        return _close(
            day, live=True, actor="launchd", root=root, db_path=db_path, provider_factory=provider_factory
        )
    return s.run(day, slot, live=True, actor="launchd", quote_fetch=quote_fetch, root=root, db_path=db_path)
