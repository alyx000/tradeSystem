"""手动离线个人交易看板。只读现有本机数据，不访问账本。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from services.trade_dashboard import report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--date", required=True, help="复核日 YYYY-MM-DD，按上海时间")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data", help="可信本机项目的 data 目录")
    parser.add_argument("--input-by", required=True, help="实际请求人")
    parser.add_argument("--code", action="append", default=[], help="形态观察代码，含交易所后缀，可重复")
    parser.add_argument("--json", action="store_true", help="只输出本机 JSON，不写 HTML")
    parser.add_argument("--offline", action="store_true", default=True, help="固定离线，不能开启账本或联网")
    args = parser.parse_args(argv)
    try:
        data = report.build(args.data_dir.expanduser().absolute(), args.date,
                            requester=args.input_by, codes=args.code)
        if args.json:
            print(json.dumps(data, ensure_ascii=False, allow_nan=False))
        else:
            print(data["fact"], data["status"], report.write(data))
    except (ValueError, TypeError, ArithmeticError, OSError, sqlite3.Error) as exc:
        # 不透传数据库错误、私有路径或计划原文。
        error = dict(status="source_failed", message="核对日期、代码、请求人、日历和同日盘后归档",
                     error_type=type(exc).__name__)
        print(json.dumps(error, ensure_ascii=False))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
