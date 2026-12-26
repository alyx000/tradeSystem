"""在六项正式批次封存后，独立核对当日复核。历史查询不进入此请求路径。"""

import hashlib
import json
import os
from contextlib import closing
from datetime import datetime

from db.connection import get_readonly_connection
from services.shape_pilot import pilot
from services.shape_pilot import report as pilot_report
from services.shape_pilot.sources import require

from . import astra, monitor, review_inputs, review_report, service, sources
from .weekly_sources import BAD_INPUT

MAX_SECONDS = 600


def enabled():
    return not any(
        os.getenv(k, "").strip().lower() in ("1", "true", "yes", "on")
        for k in ("SHAPE_PILOT_DISABLED", "COURSE_0323_ASTRA_DISABLED")
    )


def _dir(root, day):
    return root / "shape-pilot" / "0323" / "close" / day


def _page(root, day, doc, *, restore=False):
    """只从完整回执恢复未发布的页面，不覆盖无法确认来源的文件。"""
    page = monitor._official(root, day) / "astra/index.html"
    raw = page.read_bytes() if page.exists() else None
    if raw is not None and hashlib.sha256(raw).hexdigest() == doc["html_sha256"]:
        return page
    require(restore and (raw is None or raw == review_report.render({"date": day})))
    body = review_report.render(doc)
    require(hashlib.sha256(body).hexdigest() == doc["html_sha256"])
    review_report.publish(page, body)
    require(page.read_bytes() == body)
    return page


def _prior_rows(root, batch, cache):
    """按原批验签一次。原始证据失效不释放已产生的费用。"""
    day = batch["date"]
    if day not in cache:
        cache[day] = {}
        original, sha = monitor._sealed(monitor._official(root, day) / "all", day, "all")
        require(batch["source_sha256"] == sha)
        _page(root, day, batch)
        cache[day] = {r["code"]: r for r in original["review_preview"]["rows"] if r["kind"] == "monthly"}
    return cache[day]


def _reuse_monthly(root, tasks, old, day):
    """按完成月、证券和证据摘要复用。请求已有预占但未核准也不能再次付费。"""
    charged = {}
    for batch in old:
        if batch["date"] >= day:
            continue
        for item in batch["rows"]:
            if item["kind"] == "monthly" and "hold" in item:
                key = item["anchor"][:7], item["code"]
                require(key not in charged)
                charged[key] = batch, item
    pending, cache = [], {}
    for task in tasks:
        row = task[0]
        prior = charged.get((row["anchor"][:7], row["code"])) if row["kind"] == "monthly" else None
        if not prior:
            pending.append(task)
            continue
        batch, source = prior
        row.update(prior_date=batch["date"])
        if any(row[k] != source[k] for k in ("anchor", "input_sha256", "evidence_sha256")):
            row.update(reason="本完成月证据有变化，保留原回执，待核")
        elif source["status"] != "complete":
            row.update(reason="本完成月已请求但意见未核准，不重复计费")
        else:
            try:
                original = _prior_rows(root, batch, cache)[row["code"]]
                require(all(original[k] == row[k] for k in ("anchor", "input_sha256", "evidence_sha256")))
                checked = astra.checked(
                    row, json.dumps({k: source[k] for k in ("verdict", "reason", "witness")}), task[3]
                )
                require(checked["witness_dates"] == source["witness_dates"])
            except BAD_INPUT:
                row.update(reason="原完成月初筛、页面或模型证据待核，不重复计费")
                continue
            row["reuse"] = dict(
                date=batch["date"],
                sha256=pilot.checksum(batch),
                **{k: source[k] for k in ("verdict", "reason", "witness", "witness_dates")},
            )
            row["reason"] = "沿用本完成月已核准意见"
    return pending


def counts(record):
    rows = record["rows"]
    fees = pilot.budget([record], record["run_day"][:7])
    return {
        "attempted": sum("hold" in r for r in rows),
        "reviewed": sum(r["status"] == "complete" for r in rows),
        "reused": sum("reuse" in r for r in rows),
        "metered_usd": fees["metered"] / 1e6,
        "reserved_usd": fees["reserved"] / 1e6,
    }


def _verified(root, day, sha, *, restore=False):
    batch = pilot.read_0323(_dir(root, day))
    require(batch["source_sha256"] == sha)
    cache = {}
    for r in batch["rows"]:
        if "reuse" in r:
            link = r["reuse"]
            require(
                r["kind"] == "monthly"
                and datetime.fromisoformat(link["date"]).date().isoformat() == link["date"] < day
            )
            prior = pilot.read_0323(_dir(root, link["date"]))
            require(link["sha256"] == pilot.checksum(prior))
            original = _prior_rows(root, prior, cache)[r["code"]]
            require(all(original[k] == r[k] for k in ("anchor", "input_sha256", "evidence_sha256")))
            require(
                any(
                    x["status"] == "complete"
                    and all(
                        x[k] == r[k] for k in ("code", "kind", "anchor", "input_sha256", "evidence_sha256")
                    )
                    and all(x[k] == link[k] for k in ("verdict", "reason", "witness", "witness_dates"))
                    for x in prior["rows"]
                )
            )
    result = dict(batch, **counts(batch))
    if "html_sha256" in result:
        result["path"] = str(_page(root, day, result, restore=restore))
    return result


def status(root, day, sha):
    path = _dir(root, day)
    if not path.exists():
        return {"status": "not_run"}
    try:
        doc = _verified(root, day, sha)
        if "html_sha256" not in doc:
            return dict(doc, path=None, reason="复核中或上次执行中断，费用预占保留")
        return doc
    except BAD_INPUT:
        return {"status": "source_failed", "reason": "初筛或复核回执未通过身份、费用及摘要校验"}


def _process(root, day, source, sha, requested):
    ledger = root / "shape-pilot"
    with pilot.locked(ledger):
        folder = _dir(root, day)
        if folder.exists():
            return _verified(root, day, sha, restore=True)
        start = pilot.now()
        require(start.date().isoformat() == day and pilot.in_window(start))
        require(
            sources.stamp(day, "2245")
            <= datetime.fromisoformat(source["started_at"])
            <= datetime.fromisoformat(source["collected_at"])
            <= start
        )
        if source["review_preview"].get("status") == "source_failed":
            plan, tasks = review_inputs.unavailable(), []
        else:
            plan, tasks = review_inputs.preview(source)
        require(plan == source["review_preview"])
        ready = requested and enabled()
        result = dict(
            plan,
            version=pilot.COURSE_0323_VERSION,
            mode="close",
            date=day,
            run_day=day,
            status="partial",
            source_sha256=sha,
            started_at=start.isoformat(),
            input_by="launchd",
        )
        path = folder / "report.json"
        if plan.get("status") == "source_failed":
            result["status"] = "partial"
        elif ready:
            pending = _reuse_monthly(root, tasks, pilot.batches_0323(ledger), day)
            pilot.charge_locked(
                path,
                result,
                pending,
                ledger,
                seconds=MAX_SECONDS,
                allowed=lambda t: enabled() and pilot.in_window(t),
                parser=astra.checked,
            )
            all_done = all(r["status"] == "complete" or "reuse" in r for r in result["rows"])
            available = all(
                g["status"] != "missing_data" and g["source_status"] == "complete"
                for g in result["groups"].values()
                if g["status"] != "preview"
            )
            result["status"] = "complete" if all_done and available else "partial"
        else:
            result["status"] = "skipped"
            for row, *_ in tasks:
                row["reason"] = "复核已暂停"
        result.update(finished_at=pilot.now().isoformat(), **counts(result))
        body = review_report.render(result)
        result["html_sha256"] = hashlib.sha256(body).hexdigest()
        pilot.save(path, result)
        return _verified(root, day, sha, restore=True)


def _refresh(root, doc):
    """锁外刷新共享费用视图。派生页面故障不回滚已确认的调用。"""
    if not doc.get("attempted"):
        return
    try:
        pilot_report.publish(root / "shape-pilot")
    except Exception:  # noqa: BLE001 - 独立派生页，不泄漏外部错误正文。
        doc["budget_page"] = "source_failed"
    try:
        from services.course_0408_monitor import dashboard

        if (root / dashboard.DIRECTORY / "index.html").is_file():
            dashboard.publish(root, pilot.now)
    except Exception:  # noqa: BLE001
        doc["course_0408_page"] = "source_failed"


def execute(day, *, astra, root=service.REPORTS, db_path=None):
    now = pilot.now()
    if day != now.date().isoformat() or not pilot.in_window(now):
        return {"status": "outside_window"}
    with closing(get_readonly_connection(db_path)) as conn:
        if not service.open_days(conn, day, 1):
            return {"status": "market_closed"}
    source, sha = monitor._sealed(monitor._official(root, day) / "all", day, "all")
    try:
        doc = _process(root, day, source, sha, astra)
    except Exception:  # 先释放计费锁，派生页面故障不得掩盖已经发生的费用或原始异常。
        try:
            _refresh(root, counts(pilot.read_0323(_dir(root, day))))
        except BAD_INPUT:
            pass
        raise
    _refresh(root, doc)
    return doc
