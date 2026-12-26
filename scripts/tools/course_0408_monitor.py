"""鞠磊 0408 事前筛选、盘中跟踪、盘后核对、免费回放与受限匿名复核。仅本地记录。"""

import argparse
import json
import sys
from contextlib import closing
from datetime import date
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from db.connection import get_readonly_connection
from services.course_0408 import ERRORS, REPORTS
from services.course_0408_monitor import commands, dashboard, facts
from utils.realtime_quote import shanghai_now as now


def options(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "stage", choices=("prepare", "intraday", "close", "replay", "sample", "summary", "audit")
    )
    parser.add_argument(
        "--date", type=date.fromisoformat, help="上海开放日。prepare 指观察日，replay 指区间末日"
    )
    parser.add_argument("--days", type=int, help="仅 replay 可用，默认 20 个已结束的开放日")
    parser.add_argument("--slot", choices=facts.SLOTS[1:], help="原实采时点，自 09:42 开始")
    parser.add_argument("--save", action="store_true", help="封存本地回执")
    parser.add_argument("--input-by", choices=("USER", "launchd"))
    parser.add_argument("--astra", action="store_true", help="付费匿名复核。一次历史联调或原定时入口")
    parser.add_argument("--no-push", action="store_true", help="始终不外发报告或提醒")
    args = parser.parse_args(argv)
    if args.stage == "summary":
        if any([args.save, args.input_by, args.astra, args.slot, args.date, args.days is not None]):
            parser.error("summary 仅离线只读")
        return args
    if not args.date or args.save != bool(args.input_by):
        parser.error("请指定日期。归档须同时提供 --save --input-by")
    if args.stage == "audit" and args.save:
        parser.error("竞价验收只读，不补采")
    if args.days is not None and (args.stage != "replay" or not 1 <= args.days <= 20):
        parser.error("仅回放支持 1 至 20 个开放日")
    if bool(args.slot) != (args.stage == "intraday"):
        parser.error("仅盘中跟踪须指定对应 --slot")
    if args.save and (
        (args.stage == "intraday" and args.input_by != "launchd")
        or (args.stage in ("replay", "sample") and args.input_by != "USER")
    ):
        parser.error("归档身份与阶段不符")
    if args.stage == "sample" and args.save != args.astra:
        parser.error("联调默认只读。仅明确 --astra --save --input-by USER 时调用模型")
    if args.astra and not (
        args.save
        and (
            args.stage == "sample"
            or (args.input_by == "launchd" and (args.stage == "close" or args.slot == "09:42"))
        )
    ):
        parser.error("匿名复核只在独立联调、原 09:42 或盘后任务启用")
    return args


def main(argv=None):
    args = options(argv)
    try:
        if args.stage == "summary":
            result = dashboard.summary(REPORTS, now)
        else:
            with closing(get_readonly_connection()) as conn:
                conn.execute("BEGIN")
                result = commands.run(conn, REPORTS, args, now)
            if args.save and result["status"] != "skipped":
                try:
                    result["local"] = str(dashboard.publish(REPORTS, now))
                except (*ERRORS, RuntimeError) as exc:
                    result["display"] = {"status": "source_failed", "error": type(exc).__name__}
                    if result["status"] == "complete":
                        result["status"] = "partial"
    except (*ERRORS, RuntimeError) as exc:
        result = {
            "stage": args.stage,
            "status": "source_failed",
            "error": type(exc).__name__,
            "reason": "未能核验日历、时窗或封存记录，请查同日来源",
        }
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 0 if result["status"] in ("complete", "skipped", "preview", "pending") else 2


if __name__ == "__main__":
    raise SystemExit(main())
