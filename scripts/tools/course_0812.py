"""鞠磊 0812 断板次日和指数共振。盘中复核、回执核验及历史回放，仅本机。"""

import argparse
import json
import signal
import sys
from datetime import date
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.course_0812 import service
from utils.network_env import without_standard_http_proxy
from utils.realtime_quote import shanghai_now


def tick_receipt(result, day, slot):
    """定时日志只列本轮结论及原件，不重复打印全天分钟数据。"""
    stocks = result.get("stocks", {})
    receipt = {
        "date": day,
        "slot": slot,
        "status": result["status"],
        "reused": result.get("reused", False),
        "input_by": result.get("input_by", "launchd"),
        "evaluated": stocks.get("evaluated"),
        "expected": stocks.get("expected"),
        "events": result.get("new_events", []) + result.get("index_events", []),
        "gaps": len(result.get("gaps", [])),
        "path": result.get("path"),
    }
    if "error_type" in result:
        receipt["error_type"] = result["error_type"]
    return "[course-0812] " + json.dumps(receipt, ensure_ascii=False, allow_nan=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--date", type=date.fromisoformat, help="历史事实日，默认只用本地归档")
    choice.add_argument("--live", action="store_true", help="单次观察上海当日已闭合五分钟时点")
    choice.add_argument("--tick", type=date.fromisoformat, help="仅既有盘中时钟，传入唤醒日")
    parser.add_argument("--status", action="store_true", help="只查盘中回执，默认上海今天，可加 --date")
    parser.add_argument(
        "--slot",
        choices=service.SLOTS,
        metavar="HHMM",
        help="09:35 至 15:00，回放默认 1500",
    )
    parser.add_argument("--fetch", action="store_true", help="历史回放时为本地缺档的股票查分钟行情")
    parser.add_argument("--save", action="store_true", help="在 0812 独立目录归档")
    parser.add_argument("--input-by", choices=("USER", "launchd"))
    parser.add_argument("--no-push", action="store_true", help="始终不推送")
    parser.add_argument("--json", action="store_true", help="输出完整核验结果")
    args = parser.parse_args(argv)
    now = shanghai_now()
    if args.status:
        if (
            args.live
            or args.tick
            or args.slot
            or args.save
            or args.input_by
            or args.fetch
            or (args.date and args.date > now.date())
        ):
            parser.error("--status 只查当日或过去日期，不能采集或写入")
        result = service.status((args.date or now.date()).isoformat())
        print(json.dumps(result, ensure_ascii=False, indent=None if args.json else 2))
        return 0 if result["status"] in ("complete", "pending", "market_closed", "not_scheduled") else 2
    if args.tick:
        if not args.slot or args.fetch or not args.save or args.input_by != "launchd" or not args.no_push:
            parser.error("定时须给出唤醒日期、--slot、--save --input-by launchd --no-push，禁止补取历史")
    elif not (args.live or args.date):
        parser.error("请选择 --date、--live 或 --status")
    elif args.save != bool(args.input_by) or args.input_by == "launchd":
        parser.error("本地归档须同时传 --save --input-by USER")
    if args.live and (not args.slot or args.fetch) or args.date and args.date >= now.date():
        parser.error("盘中须指定 --slot，回放仅限过去日期，--fetch 仅用于回放")
    day = (args.tick or args.date or now.date()).isoformat()
    try:
        if args.tick or args.live or args.fetch:
            from dotenv import load_dotenv

            load_dotenv(Path(__file__).resolve().parents[1] / ".env")
        with without_standard_http_proxy():
            r = service.run(
                day,
                args.slot or "1500",
                live=args.live or bool(args.tick),
                fetch=args.fetch,
                actor=args.input_by,
            )
    except BlockingIOError:
        r = {"status": "in_progress"}
    except Exception as exc:  # noqa: BLE001 - 仅回显异常类型，隐藏上游凭据与请求链接。
        r = {"status": "source_failed", "error_type": type(exc).__name__}
    if args.tick and not args.json:
        print(tick_receipt(r, day, args.slot))
    elif args.json or "stocks" not in r:
        print(json.dumps(r, ensure_ascii=False, allow_nan=False))
    else:
        from services.course_0812.report import summary

        print(summary(r))
    return 0 if r["status"] in ("complete", "market_closed", "outside_window") else 2


if __name__ == "__main__":
    # 仅限制独立定时子进程，网络卡住也要在下次每分钟唤醒前交还原时钟。
    if "--tick" in sys.argv and hasattr(signal, "alarm"):
        signal.alarm(50)
    raise SystemExit(main())
