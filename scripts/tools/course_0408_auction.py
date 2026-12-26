"""0408 弱转强竞价。只保存本地证据，预览不联网、不落盘，不发送。"""

import argparse
import json
import sys
from contextlib import closing
from datetime import date
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from db.connection import get_readonly_connection
from services import course_0408_auction as seeds
from services import course_0408_auction_report as report
from services import course_0408_auction_run as runner
from services.course_0408 import ERRORS, REPORTS
from services.intraday_events.evidence import calendar
from utils.network_env import without_standard_http_proxy
from utils.realtime_quote import shanghai_now


def _emit(batches, stage, args):
    obj = report.summary(batches, stage)
    obj["stage"] = stage
    if args.save:
        obj["path"] = str(report.save(REPORTS, batches, stage, args.input_by))
    return obj


def execute(conn, args):
    day = args.date.isoformat()
    if not calendar(conn, day)["is_open"]:
        return {"status": "skipped", "date": day, "reason": "SSE 非开放日"}

    def prepare(target):
        pack = seeds.prepare(conn, REPORTS, target, args.input_by, save=args.save, now=shanghai_now)
        return _emit([pack], "prepare", args)

    if args.stage == "prepare":
        return prepare(day)
    if args.stage == "replay":
        batches = runner.replay(conn, REPORTS, day, args.days, args.input_by, args.save, shanghai_now)
        return _emit(batches, args.stage, args)
    if args.stage == "morning":
        batches = runner.current_day(conn, REPORTS, day, args.stage, args.input_by, args.save, shanghai_now)
        return _emit(batches, args.stage, args)
    stamp = shanghai_now()
    seeds.require(day == stamp.date().isoformat() and stamp.hour >= 15, "盘后入口只允许当日收盘后")
    # 两项相互隔离。上一批损坏时也要给下一开放日准备名单。
    try:
        nxt = prepare(seeds.next_session(conn, day))
    except ERRORS as exc:
        nxt = {"status": "source_failed", "error_type": type(exc).__name__}
    try:
        batches = runner.current_day(conn, REPORTS, day, "close", args.input_by, args.save, shanghai_now)
        result = _emit(batches, "close", args)
    except ERRORS as exc:
        result = {"stage": "close", "status": "source_failed", "date": day, "error_type": type(exc).__name__}
    result["next"] = nxt
    if nxt["status"] != "complete" and result["status"] == "complete":
        result["status"] = "partial"
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "stage",
        choices=["prepare", "morning", "close", "replay"],
        help="事前准备、早盘复核、盘后核对并准备下一日、历史回放",
    )
    parser.add_argument("--date", type=date.fromisoformat, required=True, help="观察日，回放时指区间末日")
    parser.add_argument("--days", type=int, default=1, help="回放 1 至 20 个开放日")
    parser.add_argument("--input-by", choices=["USER", "launchd"])
    parser.add_argument("--save", action="store_true", help="采集缺少的证据并在本地归档")
    parser.add_argument("--no-push", action="store_true", help="该入口始终不推送")
    args = parser.parse_args(argv)
    if args.save != bool(args.input_by) or (args.stage == "replay" and args.input_by == "launchd"):
        parser.error("手动归档须同时指定 --save --input-by USER，回放不得使用定时身份")
    if not 1 <= args.days <= 20 or (args.stage != "replay" and args.days != 1):
        parser.error("仅回放支持多日，最多 20 个开放日")
    try:
        with closing(get_readonly_connection()) as conn, without_standard_http_proxy():
            result = execute(conn, args)
    except (*ERRORS, RuntimeError) as exc:
        result = {
            "stage": args.stage,
            "status": "source_failed",
            "date": args.date.isoformat(),
            "error_type": type(exc).__name__,
            "reason": "检查开放日、采集时窗和归档完整性",
        }
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 0 if result["status"] in ("complete", "skipped") else 2


if __name__ == "__main__":
    raise SystemExit(main())
