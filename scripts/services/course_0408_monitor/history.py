"""历史同口径的前瞻检验。逐日实际触发记录另由实采档核算。"""

from services.course_0408 import ERRORS, require
from services.intraday_events.evidence import calendar, digest

from . import DIRECTORY, MODES, facts, observe, statistics


def _coverage(matrix):
    result = {}
    for mode, rows in matrix.items():
        counts = {
            "expected": len(rows),
            "confirmed": sum(r["condition"] is True for r in rows),
            "known": sum(r["condition"] is not None for r in rows),
        }
        if mode != "mainline":
            for name in ("theme", "industry", "broad"):
                links = [r[name] for r in rows if r.get(name)]
                counts[name] = {
                    "matched": len(links),
                    "known": sum(r["sync"] is not None for r in links),
                    "core": sum(r["core_sync"] is not None for r in links),
                    "synchronous": sum(r["sync"] is True for r in links),
                }
        result[mode] = counts
    return result


def _on_file(root, day, prior):
    from . import sessions

    prepared = facts.read_plan(root, day, prior)
    plan = prepared["signal"]
    obj = sessions.read_slot(root / DIRECTORY / "live" / day / "0942.json", day, digest(prepared))
    if not obj:
        return plan, observe.unavailable(plan), {"status": "missing_data"}, "missing_live"
    return plan, obj["matrix"], dict(obj["proof"], slot_sha256=digest(obj)), "live"


def build(conn, root, day, days, now, *, current=None):
    dates = calendar(conn, day)
    stamp = now()
    require(
        dates["is_open"]
        and 1 <= days <= 20
        and (day < stamp.date().isoformat() or (stamp.date().isoformat() == day and stamp.hour >= 15)),
        "仅允许已收盘的开放日，区间为 1 至 20 日",
    )
    seq = [*dates["history"][-days:], day]
    samples = []
    for d in seq:
        try:
            plan, quotes = current if current and d == day else facts.signal(conn, root, d)
            require(plan["date"] == d, "原信号日期错误")
            samples.append((plan, quotes))
        except ERRORS:
            samples.append((None, {}))
    sessions = []
    events = []
    for i, d in enumerate(seq[1:]):
        plan, _ = samples[i]
        item = {"day": d, "signal_day": seq[i], "status": "source_failed"}
        sessions.append(item)
        try:
            next_slices = [(seq[j], samples[j][1]) for j in range(i + 1, min(i + 6, len(seq)))]
            if (root / DIRECTORY / "prepared" / d / "selection.json").exists() or (
                root / DIRECTORY / "live" / d
            ).exists():
                plan, matrix, proof, source = _on_file(root, d, seq[i])
            else:
                if not plan:
                    item["reason"] = "信号日未核，未借前日"
                    continue
                matrix, proof, _ = observe.window(
                    root, {"signal": plan}, d, "09:42", now, replay=True, today=next_slices[0][1]
                )
                source = "replay"
            item["source"] = source
            rows = statistics.measure(plan, matrix, next_slices, proof=proof)
            for row in rows:
                row["source"] = source
            checks = _coverage(matrix)
            full = all(checks[k]["known"] == checks[k]["expected"] for k in MODES)
            ok = (
                full
                and source != "missing_live"
                and plan["status"] == "complete"
                and all(r["outcomes"]["1"]["status"] == "complete" for r in rows)
            )
            item.update(
                proof=proof,
                signal_sha256=digest(plan),
                coverage=checks,
                signal_coverage=plan.get("coverage"),
                status="complete" if ok else "partial",
            )
            events.extend(rows)
        except ERRORS as exc:
            item.update(reason="该日核验失败", error=type(exc).__name__)
    active = sum("coverage" in s for s in sessions)
    return {
        "status": "source_failed"
        if not active
        else "partial"
        if any(s["status"] != "complete" for s in sessions)
        else "complete",
        "observed": active,
        "days": days,
        "sessions": sessions,
        "events": events,
        "aggregate": statistics.aggregate(events) if active else None,
        "by_source": {
            source: statistics.aggregate([e for e in events if e["source"] == source])
            for source in sorted({e["source"] for e in events})
        },
    }
