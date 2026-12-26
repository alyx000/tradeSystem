"""六组形态复核。preview 和 summary 均离线只读，所有模式均无推送。"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from db.connection import get_readonly_connection
from services.shape_pilot import pilot, report, sources

REPORTS = Path(__file__).resolve().parents[2] / "data/reports"
ROOT = REPORTS / "shape-pilot"


def read_batch(day, scheduled):
    with closing(get_readonly_connection()) as conn:
        conn.execute("BEGIN")
        dates, ordinal = pilot.calendar(conn, day, scheduled)
        if not dates:
            return None
        return dict(sources.collect(REPORTS, dates, conn), ordinal=ordinal)


def arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for name, help_text in (
        ("preview", "只读预览指定开放日的候选和缺口，不调用模型"),
        ("sample", "一次性付费历史联调，每组最多一只，写独立样本"),
        ("scheduled", "仅供上海时间 22:45 原入口调用，按当日归档计费"),
        ("summary", "只读统计试点结果和月度费用"),
        ("render", "对已有回执离线重建本地证据页，无 API 调用"),
        ("feedback", "仅根据用户明确反馈登记正式批次的认可情况"),
    ):
        cmd = sub.add_parser(name, help=help_text, allow_abbrev=False)
        if name in ("sample", "preview", "feedback", "render"):
            cmd.add_argument("--date", type=date.fromisoformat, required=True)
        if name not in ("preview", "summary"):
            cmd.add_argument(
                "--input-by", required=True, choices=["launchd" if name == "scheduled" else "USER"]
            )
        if name == "feedback":
            cmd.add_argument("--kind", choices=list(sources.LABELS), required=True)
            cmd.add_argument("--code", required=True)
            cmd.add_argument("--decision", required=True, choices=list(report.DECISIONS))
        if name == "sample":
            cmd.add_argument(
                "--kind", choices=list(sources.ADDITIONAL), help="单独联调一个新增组，不指定则只取原三组"
            )
    return parser.parse_args(argv)


def execute(args):
    action = args.action
    if action == "summary":
        return report.summary(report.annotated(ROOT), pilot.course_batches(ROOT), pilot.batches_0323(ROOT))
    if action == "feedback":
        report.feedback(ROOT, args.date.isoformat(), args.kind, args.code, args.decision)
        return report.publish(ROOT)
    current = pilot.now()
    scheduled = action == "scheduled"
    day = current.date() if scheduled else args.date
    if scheduled and (not pilot.in_window(current) or day < pilot.START):
        return {"status": "skipped", "reason": "未到试点或不在时窗"}
    if day > current.date() or (day == current.date() and current.hour < 15):
        raise ValueError("非已收盘日")
    batch = read_batch(day.isoformat(), scheduled)
    if not batch:
        return {"status": "skipped", "reason": "非开放日或试点已结束"}
    if action == "render":
        saved = [b for b in pilot.load_batches(ROOT) if b["date"] == batch["date"]]
        if len(saved) != 1:
            raise ValueError("无唯一原回执")
        expected = report.stats(saved, saved[0]["mode"])["completed"]
        overall = report.publish(ROOT, batch)
        return {
            "status": "complete" if overall["charts_updated"] == expected else "partial",
            "date": batch["date"],
            "expected": expected,
            "updated": overall["charts_updated"],
            "local": str(ROOT / "index.html"),
        }
    if action == "preview":
        preview, tasks = pilot.prepare_batch(batch, "preview")
        coverage = sources.coverage(batch, len(tasks) == len(batch["rows"]))
        preview.update(
            ready=len(tasks), status="preview", coverage=coverage, note="只读预览，未调用模型，未写报告"
        )
        return preview
    load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)
    saved = pilot.process(ROOT, batch, action, args.input_by, sample_kind=getattr(args, "kind", None))
    overall = report.publish(ROOT, batch)
    return {
        "date": saved["date"],
        "status": saved["status"],
        "mode": action,
        "sources": saved["sources"],
        "batch": report.stats([saved], action),
        "overall": overall,
        "local": str(ROOT / "index.html"),
    }


def main(argv=None):
    args = arguments(argv)
    try:
        result = execute(args)
    except BlockingIOError:
        result = {"status": "skipped", "reason": "复核已在运行"}
    except pilot.CalendarError as exc:
        result = {"status": "missing_data", "reason": str(exc)}
    except (ValueError, OSError, sqlite3.Error, KeyError, TypeError, AttributeError) as exc:
        result = {
            "status": "source_failed",
            "reason": "日历、归档、执行条件或回执核对失败",
            "category": type(exc).__name__,
        }
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return (
        2
        if result.get("status") in ("source_failed", "partial", "missing_data")
        or result.get("coverage") in ("source_failed", "missing_data")
        else 0
    )


if __name__ == "__main__":
    raise SystemExit(main())
