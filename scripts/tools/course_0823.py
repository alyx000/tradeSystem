"""鞠磊 0823 平台首破历史回放。仅限历史开放日，绝不使用当前成分补档。"""

import argparse
import json
import sys
from datetime import date
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import course_0823
from tools.course_models import _init_sina_provider, _init_tushare_provider
from utils.network_env import without_standard_http_proxy


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--date", type=date.fromisoformat, required=True)
    parser.add_argument("--slot", choices=course_0823.SLOTS, default="2015")
    parser.add_argument("--save", action="store_true")
    parser.add_argument("--input-by", choices=["USER"])
    args = parser.parse_args(argv)
    if args.save != bool(args.input_by):
        parser.error("归档须同时提供 --save --input-by USER")
    try:
        with without_standard_http_proxy():
            tp = _init_tushare_provider()
            cal = course_0823.scanner.load_verified_calendar_map(tp, {args.date.year})
            sp = _init_sina_provider() if args.slot != "2015" else None
            result = course_0823.run(
                tp, sp, args.date.isoformat(), args.slot, cal, live=False, actor=args.input_by
            )
    except FileExistsError:
        result = {"status": "already_archived", "message": "该日时点已有回放，保留原档"}
    except Exception as exc:  # noqa: BLE001 - 对外只输出类型，隔离上游敏感信息。
        result = {"status": "source_failed", "error_type": type(exc).__name__}
    print(result.get("markdown") or json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "complete" else 2


if __name__ == "__main__":
    raise SystemExit(main())
