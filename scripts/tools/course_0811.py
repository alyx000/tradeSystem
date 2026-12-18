"""鞠磊 0811 历史回放和定时盘中观察。只生成本地报告。"""

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import course_0811 as service
from services.course_core_minutes import ClosedMarketSource
from tools.course_models import _init_tushare_provider
from utils.network_env import without_standard_http_proxy
from utils.realtime_quote import shanghai_now


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--date", type=date.fromisoformat, help="历史开放日，默认盘后")
    mode.add_argument("--tick", action="store_true", help="既有盘中任务的上海时点")
    parser.add_argument("--slot", choices=(*service.SLOTS, service.CLOSE))
    parser.add_argument("--input-by", choices=("USER", "launchd"))
    parser.add_argument("--save", action="store_true")
    parser.add_argument("--no-push", action="store_true", help="本工具始终不推送")
    args = parser.parse_args(argv)
    now = shanghai_now()
    if args.tick:
        if args.slot or not args.save or args.input_by != "launchd":
            parser.error("盘中定时仅接受 --tick --save --input-by launchd")
        day = now.date().isoformat()
        slot = now.replace(minute=now.minute // 5 * 5).strftime("%H%M")
        # 闭合分钟刚结束时留六秒给来源发布，过早由既有下一次 tick 接手。
        if slot not in service.SLOTS or not 6 <= now.minute % 5 * 60 + now.second < 120:
            print(json.dumps({"status": "outside_window"}))
            return 0
    else:
        if args.save != bool(args.input_by) or args.input_by == "launchd" or args.date >= now.date():
            parser.error("仅历史日期，归档须同时提供 --save --input-by USER")
        day = args.date.isoformat()
        slot = args.slot or service.CLOSE
    try:
        load_dotenv(Path(__file__).resolve().parents[1] / ".env")
        with without_standard_http_proxy():
            factory = (lambda: ClosedMarketSource().provider) if args.tick else _init_tushare_provider
            result = service.run(day, slot, live=args.tick, actor=args.input_by, provider_factory=factory)
    except BlockingIOError:
        result = {"status": "in_progress"}
    except Exception as exc:  # noqa: BLE001 - 只输出类型，避免凭据和上游链接泄露。
        result = {"status": "source_failed", "error_type": type(exc).__name__}
    print(result.get("markdown") or json.dumps(result, ensure_ascii=False))
    return 2 if result.get("archived_status", result["status"]) in ("partial", "source_failed") else 0


if __name__ == "__main__":
    raise SystemExit(main())
