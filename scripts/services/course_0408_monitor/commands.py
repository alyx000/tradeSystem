"""编排核验、记录与匿名复核。只使用本地事实，计费失败不改变市场记录。"""

from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from services.course_0408 import ERRORS, require
from services.course_0408_auction import next_session, publish
from services.intraday_events.evidence import digest
from services.intraday_events.limit_down_book import _read
from services.shape_pilot import pilot, review
from services.shape_pilot import report as pilot_report

from . import (
    DIRECTORY,
    MODES,
    VERSION,
    audit,
    billing,
    facts,
    history,
    observe,
    sessions,
)


def _counts(plan):
    return {k: len(plan["models"][k]) for k in MODES}


def _fail(exc):
    return {"status": "source_failed", "error": type(exc).__name__}


def _save_history(conn, root, day, actor, now, history_doc):
    path = root / DIRECTORY / "replay" / day / (digest(history_doc) + ".json")
    if not path.exists():
        data = {
            "version": VERSION,
            "trade_date": day,
            "input_by": actor,
            "archived_at": now().isoformat(),
            "report": history_doc,
        }
        publish(path, data)
    saved = _read(path, day)
    require(saved["version"] == VERSION and digest(saved["report"]) == path.stem, "回放封存不符")
    result = {"path": str(path)}
    if history_doc["days"] == 20 and history_doc.get("aggregate"):
        try:
            following = next_session(conn, day)
            if now() < datetime.fromisoformat(following + "T09:15:00+08:00"):
                result["gates"] = sessions.freeze(root, day, history_doc, following, actor, now)["gates"]
        except ERRORS as exc:
            result["thresholds"] = _fail(exc)
    return result


def replay(conn, root, args, now, day, current=None):
    data = history.build(conn, root, day, args.days or 20, now, current=current)
    result = {k: data[k] for k in ("status", "days", "observed")}
    if data["aggregate"]:
        result["feedback"] = {
            k: {
                "eligible": v["horizons"]["1"]["known"],
                "total": v["horizons"]["1"]["total"],
                "observed": v["groups"].get("condition", {}).get("yes"),
            }
            for k, v in data["aggregate"].items()
        }
    if args.save:
        saved = _save_history(conn, root, day, args.input_by, now, data)
        result.update(saved)
        if saved.get("thresholds") and result["status"] == "complete":
            result["status"] = "partial"
    return result


def _receipt(batch):
    return {
        "status": batch["status"],
        "model": batch.get("model"),
        "reason": batch.get("reason"),
        "reviews": {
            r["kind"]: {
                "total": r["total"],
                "eligible": r["eligible"],
                "selected": r["selected"],
                "completed": len(r["opinions"]),
                "status": r["status"],
                "source_status": r["source_status"],
                "reason": r["reason"],
                "micro_usd": (r.get("usage") or {}).get("micro_usd"),
                "hold": r.get("hold") if not r.get("usage") else None,
            }
            for r in batch["rows"]
        },
    }


def _review(root, args, day, stage, plan=None, prior=None, weak=None):
    if not args.astra:
        return {"status": "not_run", "reason": "未启用本次复核"}
    try:
        ledger = root / "shape-pilot"
        load_dotenv(Path(__file__).resolve().parents[2] / ".env", override=False)
        batch = billing.process(ledger, day, stage, args.input_by, plan, prior, weak)
        result = _receipt(batch)
        if batch["status"] != "skipped":
            try:
                pilot_report.publish(ledger)
            except ERRORS as exc:
                result["budget_page"] = _fail(exc)
        return result
    except (*ERRORS, RuntimeError) as exc:
        return _fail(exc)


def sample(conn, root, args, now, day, previous):
    require(day < now().date().isoformat(), "仅已结束的历史样本")
    plan, bars = facts.signal(conn, root, day)
    prior, _ = facts.signal(conn, root, previous)
    weak, _ = observe.auction_rows(root, day, {"signal": prior}, now, replay=True, today=bars)
    if not args.save:
        rows, tasks = billing.preview("sample", plan, prior, weak)
        return {
            "status": "preview",
            "request_count": len(tasks),
            "upper_micro_usd": sum(review.reserve(t[2]) for t in tasks),
            "reviews": [
                {k: r.get(k) for k in ("kind", "total", "eligible", "selected", "input_sha256")} for r in rows
            ],
        }
    result = _review(root, args, day, "sample", plan, prior, weak)
    return {"status": result["status"], "astra": result}


def prepare(conn, root, args, now, day, plan=None):
    doc = facts.prepare(conn, root, day, args.input_by, args.save, now, prior_plan=plan)
    signal = doc["signal"]
    return {
        "status": signal["status"] if doc["auction_sha256"] else "partial",
        "prepared_at": doc["prepared_at"],
        "signal_date": signal["date"],
        "observation_day": day,
        "linked": bool(doc["auction_sha256"]),
        "counts": _counts(signal),
        "selection_sha256": digest(doc),
    }


def intraday(conn, root, args, now, day, previous):
    slot = args.slot
    obj, weak = sessions.track(conn, root, day, slot, args.input_by, args.save, now)
    result = {
        "slot": slot,
        "status": obj["status"],
        "first": len(obj["first"]),
        "alerts": len(obj["alerts"]),
        "observed_at": obj["observed_at"],
        "coverage": obj["coverage"],
        "proof": obj["proof"],
    }
    if args.astra:
        plan = facts.read_plan(root, day, previous)
        if weak is None:
            # 相同槽位只读已有计费回执。严禁以迟到证据重新提交。
            receipt = _existing_review(root, day, "morning")
        else:
            receipt = _review(root, args, day, "morning", prior=plan["signal"], weak=weak)
        result["astra"] = receipt
        if receipt["status"] != "complete":
            result["status"] = "partial"
    return result


def _existing_review(root, day, mode):
    try:
        receipt = next(
            (b for b in pilot.course_batches(root / "shape-pilot") if b["date"] == day and b["mode"] == mode),
            None,
        )
        return _receipt(receipt) if receipt else {"status": "not_run", "reason": "已有封存，不追补"}
    except ERRORS as exc:
        return _fail(exc)


def close(conn, root, args, now, day, prior):
    stamp = now()
    require(day == stamp.date().isoformat() and stamp.hour >= 15, "只核对当日收盘")
    plan, bars = facts.signal(conn, root, day)
    result = {"status": plan["status"], "counts": _counts(plan)}
    try:
        result["next"] = prepare(conn, root, args, now, next_session(conn, day), plan)
    except ERRORS as exc:
        result["next"] = _fail(exc)
    try:
        data = sessions.feedback(root, day, prior, bars)
        if args.save:
            record = {
                "trade_date": day,
                "input_by": args.input_by,
                "version": VERSION,
                "signal_day": prior,
                "source_sha256": digest(plan["sources"]),
                "feedback": data,
            }
            path = root / DIRECTORY / "close" / day / (digest(record) + ".json")
            publish(path, record)
        result["today"] = {
            "status": data["status"],
            "sampled": len(data["sampled"]),
            "missing": data["missing"],
            "first": len(data["first"]),
        }
    except ERRORS as exc:
        result["today"] = _fail(exc)
    if args.astra:
        result["astra"] = (
            _review(root, args, day, "close", plan=plan)
            if pilot.in_window(now())
            else {"status": "skipped", "reason": "付费复核时窗已过，保留免费核对"}
        )
    try:
        result["history"] = replay(conn, root, args, now, day, current=(plan, bars))
    except ERRORS as exc:
        result["history"] = _fail(exc)
    if any(obj.get("status", "complete") != "complete" for obj in result.values() if isinstance(obj, dict)):
        result["status"] = "partial"
    return result


def run(conn, root, args, now):
    day = args.date.isoformat()
    result = {"stage": args.stage, "date": day}
    cal = facts.calendar(conn, day)
    if not cal["is_open"]:
        return dict(result, status="skipped", reason="SSE 非开放日")
    if args.stage == "audit":
        return dict(result, **audit.check(root, day, cal["previous"], now))
    fn = {"prepare": prepare, "replay": replay, "close": close, "sample": sample, "intraday": intraday}[
        args.stage
    ]
    extra = [] if args.stage in ("prepare", "replay") else [cal["previous"]]
    result.update(fn(conn, root, args, now, day, *extra))
    return result
