"""0408 与原六组共用本机限额、锁、费用协议。独立保存证据及复核结果。"""

import os

from services.course_0408 import require
from services.shape_pilot import pilot, review

from . import astra

CAPS = {"weak": 8, "volume": 8, "mainline": 10, "string": 8}


def enabled():
    return not any(
        os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")
        for name in ("SHAPE_PILOT_DISABLED", "COURSE_0408_ASTRA_DISABLED")
    )


def _window(stage, stamp):
    if stage == "sample":
        return True
    if stage == "close":
        return pilot.in_window(stamp)
    return stage == "morning" and "0942" <= stamp.strftime("%H%M") < "0950"


def preview(stage, plan, prior, weak):
    rows = []
    tasks = []
    for kind in pilot.COURSE_STAGES[stage]:
        src = prior if kind == "weak" else plan
        row, prompt, witness = astra.prepare(
            src, kind, weak, replay=stage == "sample", cap=1 if stage == "sample" else CAPS[kind]
        )
        coverage = src.get("coverage", {}).get(kind, {})
        row.update(signal_date=src["date"], source_status=coverage.get("status", "missing_data"))
        if not row["total"] and row["source_status"] != "complete":
            row.update(status="missing_data", reason="初筛覆盖不全，未确认空名单")
        rows.append(row)
        if prompt:
            tasks.append((row, row, prompt, witness))
    return rows, tasks


def process(root, day, stage, actor, plan, prior, weak):
    if not enabled():
        return {"status": "skipped", "reason": "复核开关已暂停", "rows": []}
    with pilot.locked(root):
        started = pilot.now()
        run_day = started.date().isoformat()
        require(stage in pilot.COURSE_STAGES and _window(stage, started), "复核阶段或时窗不符")
        if stage == "sample":
            require(actor == "USER" and day < run_day, "样本只允许本人指定的历史日")
        else:
            require(actor == "launchd" and run_day == day, "正式批次限当日原入口")
        require(
            (stage == "morning" or plan["date"] == day) and (stage == "close" or prior["date"] < day),
            "事实日不符",
        )
        rows, tasks = preview(stage, plan, prior, weak)
        identity = pilot.checksum(rows)
        saved = pilot.course_batches(root)
        for receipt in saved:
            if receipt["mode"] == stage and (stage == "sample" or receipt["date"] == day):
                require(
                    receipt["date"] == day and receipt["identity"] == identity,
                    "样本已做过或复核对象有变，保留原件",
                )
                return receipt
        if stage == "sample":
            require(len(tasks) == len(pilot.COURSE_STAGES[stage]), "各模式需至少一个证据完整的联调样本")
        batch = {
            "model": review.MODEL,
            "version": pilot.COURSE_VERSION,
            "mode": stage,
            "date": day,
            "input_by": actor,
            "started_at": started.isoformat(),
            "run_day": run_day,
            "status": "partial",
            "rows": rows,
            "identity": identity,
        }
        path = root / "0408" / stage / day / "report.json"
        pilot.charge_locked(
            path,
            batch,
            tasks,
            root,
            seconds=60 if stage == "morning" else 240,
            allowed=lambda stamp: enabled() and _window(stage, stamp),
            parser=astra.checked,
        )
        complete = all(
            (not r["total"] and r["source_status"] == "complete") or r["status"] == "complete" for r in rows
        )
        batch.update(status="complete" if complete else "partial", finished_at=pilot.now().isoformat())
        pilot.save(path, batch)
        return batch
