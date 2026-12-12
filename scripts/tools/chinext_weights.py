"""采集创业板指历史成分及已披露权重。"""
import argparse
import json
import re
import sqlite3
import sys
from datetime import date, datetime
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services import chinext_weights as cw


def main(argv=None, root=cw.ARCHIVE):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    daily = sub.add_parser("daily", help="交易日盘后采集当前成员和月度权重")
    daily.add_argument("--date", type=date.fromisoformat, required=True)
    disclosure = sub.add_parser("disclosure", help="只核验并归档指定事实日的国证当期成分和已披露权重")
    disclosure.add_argument("--date", type=date.fromisoformat, required=True)
    history = sub.add_parser("backfill", help="逐月补采 Tushare 历史快照")
    history.add_argument("--start-month", required=True)
    history.add_argument("--end-month", required=True)
    history.add_argument("--refresh", action="store_true")
    load = sub.add_parser("import-cni", help="导入从国证指数下载的原始权重表")
    load.add_argument("--file", required=True, type=Path)
    load.add_argument("--source-url", help="原件的实际国证下载地址")
    load.add_argument("--kind", required=True, choices=["monthly", "current"])
    for command in (daily, disclosure, history, load):
        command.add_argument("--input-by", required=True)
    show = sub.add_parser("show", help="按事实日回查，默认最近完整权重")
    show.add_argument("--as-of", required=True, type=date.fromisoformat)
    show.add_argument("--view", choices=["weights", "members", "disclosed"], default="weights")
    show.add_argument("--known-by", type=datetime.fromisoformat, help="仅允许此时点前已取得的版本，须带时区")
    show.add_argument("--code", action="append", default=[], help="裸码或 .SZ，可重复传入")
    args = parser.parse_args(argv)
    try:
        if args.command == "show":
            found = cw.lookup(root, args.as_of, args.view, args.known_by)
            if found is None:
                result = dict(status="no_snapshot", as_of=args.as_of.isoformat(), view=args.view)
            else:
                codes = {c.upper() if "." in c else c + ".SZ" for c in args.code}
                result = dict(found, status="available", as_of=args.as_of.isoformat(), view=args.view)
                if codes:
                    if any(not re.fullmatch(r"30\d{4}\.SZ", code) for code in codes):
                        raise ValueError("创业板股票代码须为六位创业板代码或带 .SZ 后缀")
                    result["members"] = [m for m in found["members"] if m["code"] in codes]
                    result["absent_codes"] = sorted(codes - {m["code"] for m in result["members"]})
        else:
            if not args.input_by.strip():
                raise ValueError("缺少请求者")
            requested = cw.now()
            if args.command == "daily":
                result = cw.daily(root, args.date, args.input_by)
            elif args.command == "disclosure":
                result = cw.disclosure(root, args.date, args.input_by)
            elif args.command == "backfill":
                result = cw.backfill(root, args.start_month, args.end_month, args.input_by, refresh=args.refresh)
                result.update(start_month=args.start_month, end_month=args.end_month)
            else:
                rows = cw.ingest_file(root, args.file.read_bytes(), "cni_" + args.kind, args.input_by, cw.now(),
                                      request_url=args.source_url)
                result = dict(status="archived", acquisition="file_import", request_url=args.source_url, snapshots=[cw.summary(row) for row in rows])
            if result["status"] != "skipped":
                receipt = root / "runs" / (requested.strftime("%Y%m%dT%H%M%S") + "-" + uuid4().hex + ".json")
                result.update(index_code=cw.INDEX, command=args.command, requested_at=requested.isoformat(),
                              input_by=args.input_by.strip(), receipt=str(receipt))
                cw.atomic_text(receipt, cw.json_text(result))
    except cw.SOURCE_ERRORS + (sqlite3.Error,) as exc:
        print("创业板指采集失败，" + cw.failure(exc), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] in ("complete", "archived", "skipped", "available") else 2


if __name__ == "__main__":
    raise SystemExit(main())
