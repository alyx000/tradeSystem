"""本地筹码分布（CYQ）CLI：前复权日线 + Tushare 换手率本地推演与字符峰图。

用法示例：
  scripts/project-python scripts/tools/chip_distribution.py calc 601579 300750
  scripts/project-python scripts/tools/chip_distribution.py calc 601579 --days 180 --turnover-mode free
  scripts/project-python scripts/tools/chip_distribution.py calc 601579 --save --input-by USER
  scripts/project-python scripts/tools/chip_distribution.py show 601579 --date 2026-12-11
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import math
import os
from pathlib import Path
import sys
from typing import Any
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from providers.tencent_provider import normalize_trade_date
from providers.tushare_provider import TushareProvider
from services.chip_distribution import (
    DEFAULT_ARCHIVE_ROOT,
    archive_stock_cyq,
    calculate_stock_cyq,
    load_archived_stock_cyq,
    render_cyq_markdown,
)
from utils.network_env import without_standard_http_proxy

_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _emit_error(message: str, *, as_json: bool) -> int:
    if as_json:
        print(json.dumps({"status": "error", "error": message}, ensure_ascii=False, indent=2))
    else:
        print(f"[失败] {message}", file=sys.stderr)
    return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="本地筹码分布（CYQ：获利比例 / 成本区间 / 集中度 / 筹码峰；不写业务库、不推送）"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_calc = sub.add_parser("calc", help="计算一只或多只 A 股的前复权本地筹码分布")
    p_calc.add_argument("codes", nargs="+", help="一个或多个 A 股代码，如 601579 300750.SZ")
    p_calc.add_argument("--end-date", default=None, help="截止日期 YYYY-MM-DD（默认今日）")
    p_calc.add_argument("--days", type=int, default=180, help="回看自然日数（30..1500），默认 180")
    p_calc.add_argument(
        "--turnover-mode",
        choices=("free", "total"),
        default="free",
        help="换手率口径：free=自由流通换手率(默认)，total=总流通换手率",
    )
    p_calc.add_argument("--decay", type=float, default=1.0, help="换手衰减系数（默认 1.0，>1 加快历史筹码消散）")
    p_calc.add_argument("--no-histogram", action="store_true", help="只输出对比表，不打印字符筹码峰图")
    p_calc.add_argument("--save", action="store_true", help="原子归档 JSON+MD 到 data/reports/chip-distribution/")
    p_calc.add_argument("--input-by", default="", help="写入审计请求者（使用 --save 时必填）")
    p_calc.add_argument("--archive-root", default=str(DEFAULT_ARCHIVE_ROOT), help="归档根目录")
    p_calc.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    p_show = sub.add_parser("show", help="只读查看本地已归档的筹码分布")
    p_show.add_argument("code", help="股票代码")
    p_show.add_argument("--date", required=True, help="归档日期 YYYY-MM-DD")
    p_show.add_argument("--no-histogram", action="store_true", help="不打印字符筹码峰图")
    p_show.add_argument("--archive-root", default=str(DEFAULT_ARCHIVE_ROOT), help="归档根目录")
    p_show.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    return parser


def run_calc(args: argparse.Namespace, *, provider: Any | None = None) -> int:
    if args.save and not str(args.input_by or "").strip():
        return _emit_error("使用 --save 写入本地归档时必须提供非空 --input-by", as_json=args.json)
    if args.days < 30 or args.days > 1500:
        return _emit_error("--days 必须在 30..1500 之间", as_json=args.json)
    if not math.isfinite(args.decay) or args.decay <= 0 or args.decay > 5.0:
        return _emit_error("--decay 必须在 (0, 5.0] 之间", as_json=args.json)
    try:
        end_iso = (
            normalize_trade_date(args.end_date)
            if args.end_date
            else datetime.now(_SHANGHAI).date().isoformat()
        )
        assert end_iso is not None
    except ValueError as exc:
        return _emit_error(str(exc), as_json=args.json)

    if provider is not None:
        tp = provider
    else:
        load_dotenv(SCRIPT_DIR / ".env")
        token = os.getenv("TUSHARE_TOKEN", "").strip()
        if not token:
            return _emit_error("未配置 TUSHARE_TOKEN，无法拉取日线/复权因子/换手率", as_json=args.json)
        tp = TushareProvider({"token": token})
        if not tp.initialize():
            return _emit_error("TushareProvider 初始化失败", as_json=args.json)

    items: list[dict[str, Any]] = []
    receipts: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    archive_root = Path(args.archive_root)

    with without_standard_http_proxy():
        for code in args.codes:
            try:
                item = calculate_stock_cyq(
                    tp,
                    code,
                    end_date=end_iso,
                    lookback_calendar_days=args.days,
                    turnover_mode=args.turnover_mode,
                    decay=args.decay,
                )
                if args.save:
                    receipts.append(
                        archive_stock_cyq(item, input_by=args.input_by, archive_root=archive_root)
                    )
                items.append(item)
            except (ValueError, RuntimeError, OSError) as exc:
                errors.append({"code": code, "error": str(exc)})

    status = "ok" if (items and not errors) else ("partial" if items else "source_failed")
    if args.json:
        print(
            json.dumps(
                {"status": status, "items": items, "receipts": receipts, "errors": errors},
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        if items:
            print(render_cyq_markdown(items, show_histogram=not args.no_histogram).rstrip())
        for r in receipts:
            print(f"\n已归档：`{r['json_path']}` / `{r['markdown_path']}`")
        for err in errors:
            print(f"[失败] {err['code']}: {err['error']}", file=sys.stderr)

    return 0 if status == "ok" else 2


def run_show(args: argparse.Namespace) -> int:
    try:
        norm_date = normalize_trade_date(args.date)
        assert norm_date is not None
        envelope = load_archived_stock_cyq(
            args.code,
            norm_date,
            archive_root=Path(args.archive_root),
        )
    except (ValueError, FileNotFoundError, RuntimeError, OSError, json.JSONDecodeError) as exc:
        return _emit_error(str(exc), as_json=args.json)

    if args.json:
        print(json.dumps(envelope, ensure_ascii=False, indent=2))
    else:
        print(render_cyq_markdown([envelope["item"]], show_histogram=not args.no_histogram).rstrip())
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "calc":
        return run_calc(args)
    if args.command == "show":
        return run_show(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
