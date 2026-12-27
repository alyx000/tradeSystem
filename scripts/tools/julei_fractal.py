"""独立盘后入口。手工只读，禁止历史补发。"""

import argparse
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "scripts"))

from services.julei_fractal import job
from utils.realtime_quote import shanghai_now


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--date", required=True, type=date.fromisoformat)
    parser.add_argument("--input-by", required=True, choices=["USER", "launchd"])
    parser.add_argument("--source-root", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--no-push", action="store_true")
    mode.add_argument("--push", action="store_true")
    args = parser.parse_args(argv)
    if args.push != (args.input_by == "launchd") or (args.push and args.source_root):
        parser.error("手工仅允许 USER --no-push，定时任务禁止自选数据源")
    day = args.date.isoformat()
    if args.date > shanghai_now().date():
        parser.error("不能提前扫描")
    try:
        if args.push:
            result = job.scheduled_run(ROOT, day)
        else:
            result = job.run((args.source_root or ROOT).resolve(), day)
    except Exception as exc:
        message = str(exc) if isinstance(exc, job.Gap) else type(exc).__name__
        print(f"分型监控未完成 · {message}", file=sys.stderr)
        return 3
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    if any(
        g["status"] in ("failed", "source_failed")
        or g.get("delivery") not in (None, "silent", "sent", "duplicate")
        for g in result.get("groups", {}).values()
    ):
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
