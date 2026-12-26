"""从分开封存的事实和计费回执生成本机页面。不读取或发送任何账户明细。"""

from datetime import date, datetime

from services.board_break_intraday import store
from services.course_0408 import ERRORS, require
from services.intraday_events.evidence import digest
from services.intraday_events.limit_down_book import _read
from services.shape_pilot import pilot, review
from tools.tgb_wide_range_archive import atomic_write

from . import (
    DIRECTORY,
    VERSION,
    audit,
    billing,
    commands,
    comparison,
    facts,
    observe,
    sessions,
)
from .display import render


def _latest(root, stage):
    if stage == "prepared":
        paths = sorted((root / stage).glob("*/selection.json"))
    else:
        paths = sorted((root / stage).glob("*/*.json"), key=lambda p: (p.parent.name, p.stat().st_mtime_ns))
    if not paths:
        return None
    path = paths[-1]
    day = path.parent.name
    obj = _read(path, day)
    require(date.fromisoformat(day).isoformat() == day and obj["version"] == VERSION, "来源版本不符")
    if stage == "prepared":
        return facts.read_plan(root.parents[2], day, obj["signal"]["date"])
    if stage in ("replay", "close"):
        require(digest(obj["report"] if stage == "replay" else obj) == path.stem, "核对报告摘要不符")
    return obj


def _opinions(reviews, day, draft):
    batch = next((b for b in reviews if b["mode"] == "morning" and b["date"] == day), None)
    if not batch:
        return {}
    require(pilot.checksum(draft) == batch["identity"], "早盘匿名输入与原件不符")
    row = batch["rows"][0]
    require(
        row["items"] == draft[0]["items"] and row.get("input_sha256") == draft[0].get("input_sha256"),
        "复核编号或输入校验失败",
    )
    replies = {it["id"]: it["verdict"] for it in row["opinions"]}
    return {it["code"]: replies.get(it["id"], "未核") for it in row["items"]}


def _attach_morning(root, view, now):
    first = view["slots"].get("09:42")
    if not first or not (sha := first["proof"]["auction"].get("sha256")):
        return
    day = first["trade_date"]
    plan = facts.read_plan(root, day, first["signal_day"])
    rows, proof = observe.auction_rows(root, day, plan, now)
    require(proof.get("sha256") == sha and digest(plan) == first["selection_sha256"], "早盘原件不符")
    rules = {r["code"]: r for r in first["matrix"]["weak"]}
    later = view["slots"].get("09:52")
    stamp = now()
    prices = {
        r["code"]: r.get("price")
        for r in (later["matrix"]["weak"] if later else [])
        if r.get("quote_at")
        and datetime.fromisoformat(day + "T09:52:00+08:00") <= datetime.fromisoformat(r["quote_at"]) <= stamp
    }
    view["auction_detail"] = audit.details(rows, day)
    audit.attach_ticks(root, day, view["auction_detail"], stamp)
    for item in view["auction_detail"]:
        rule = rules.get(item["code"], {})
        item.update(
            condition=rule.get("condition"), price_0942=rule.get("price"), price_0952=prices.get(item["code"])
        )
    eligible = observe.reviewable_weak(rows, first["proof"].get("selection_risk", {}))
    draft, _ = billing.preview("morning", None, plan["signal"], eligible)
    answers = _opinions(view["reviews"], day, draft)
    for item in view["auction_detail"]:
        if item["code"] not in eligible:
            item["verdict"] = "风险剔除"
        else:
            item["verdict"] = answers.get(item["code"], "未送审" if answers else "未核")


def gather(root, now):
    base = root / DIRECTORY
    result = {"at": now().isoformat(), "reviews": [], "gaps": [], "slots": {}}
    for stage in ("prepared", "replay", "close"):
        try:
            result[stage] = _latest(base, stage)
        except ERRORS:
            result["gaps"].append(
                {"prepared": "事前名单", "replay": "历史回放", "close": "盘后回验"}[stage] + "原件校验失败"
            )
    prep = result.get("prepared")
    if prep:
        try:
            result["thresholds"] = sessions.read_thresholds(root, prep["trade_date"], prep["signal"]["date"])
        except ERRORS:
            result["gaps"].append("事前提醒标准校验失败")
    try:
        paths = sorted((base / "live").glob("*/[0-9][0-9][0-9][0-9].json"))
        if paths:
            path = paths[-1]
            day = path.parent.name
            doc = _read(path, day)
            require(date.fromisoformat(day).isoformat() == day, "非有效日期")
            parent = facts.read_plan(root, day, doc["signal_day"])
            result["slots"] = sessions.read_slots(root, day, digest(parent))
    except ERRORS:
        result["gaps"].append("盘中槽位校验失败")
    if result["slots"]:
        try:
            result["alert_check"] = sessions.alert_check(result["slots"], as_of=now())
        except ERRORS:
            result["gaps"].append("本地提醒与 09:52 复核记录不符")
    try:
        ledger = root / "shape-pilot"
        course = pilot.course_batches(ledger)
        month = result["at"][:7]
        cost = pilot.budget(pilot.all_charges(ledger), month)
        result["budget"] = dict(
            month=month, **cost, cap=review.MONTHLY_MICRO_USD, course=pilot.budget(course, month)
        )
        result["reviews"] = sorted(course, key=lambda b: b["started_at"], reverse=True)
    except ERRORS:
        result["gaps"].append("计费回执校验失败，费用待核")
    try:
        _attach_morning(root, result, now)
    except ERRORS:
        result["gaps"].append("早盘名单、实采或匿名复核输入未通过交叉核验")
    try:
        result["comparison"] = comparison.compare(root, result.get("replay"), result["reviews"])
    except ERRORS:
        result["gaps"].append("正式复核的后续表现缺证")
    return result


def summary(root, now):
    view = gather(root, now)
    prepared = view.get("prepared")
    slots = list(view["slots"].values())
    replay = view.get("replay")
    result = {
        "status": "partial" if view["gaps"] else "complete",
        "gaps": view["gaps"],
        "budget_micro_usd": view.get("budget"),
        "review_feedback": view.get("comparison"),
        "local": str(root / DIRECTORY / "index.html"),
    }
    if prepared:
        result["prepared"] = {
            "date": prepared["trade_date"],
            "signal": prepared["signal"]["date"],
            "counts": commands._counts(prepared["signal"]),
            "coverage": prepared["signal"].get("coverage", {}),
            "status": prepared["signal"]["status"],
            "linked": bool(prepared["auction_sha256"]),
            "gates": (view.get("thresholds") or {}).get("gates"),
        }
    if slots:
        last = slots[-1]
        result["live"] = {
            "date": last["trade_date"],
            "status": last["status"],
            "slots": list(view["slots"]),
            "first": sum(len(s["first"]) for s in slots),
            "alerts": sum(len(s["alerts"]) for s in slots),
            "coverage": last["coverage"],
            "proof": last["proof"],
            "auction_detail": view.get("auction_detail"),
            "alert_check": view.get("alert_check"),
        }
    if replay:
        result["history"] = {
            "date": replay["trade_date"],
            "observed": replay["report"]["observed"],
            "days": replay["report"]["days"],
            "status": replay["report"]["status"],
        }
    if view.get("close"):
        close = view["close"]
        result["close"] = {
            "date": close["trade_date"],
            "status": close["feedback"]["status"],
            "alert_check": close["feedback"].get("alert_check"),
        }
    result["astra"] = [
        dict(date=b["date"], mode=b["mode"], **commands._receipt(b)) for b in view["reviews"][:3]
    ]
    if not (slots or prepared or replay or result["astra"]):
        result["status"] = "missing_data" if not view["gaps"] else "source_failed"
    elif any(
        s.get("status") != "complete"
        for s in [
            *result["astra"],
            *(result[k] for k in ("prepared", "history", "live", "close") if k in result),
        ]
    ):
        result["status"] = "partial"
    return result


def publish(root, now):
    base = root / DIRECTORY
    with store.lock(base, "index"):
        view = gather(root, now)
        path = base / "index.html"
        atomic_write(path, render(view).encode())
        return path
