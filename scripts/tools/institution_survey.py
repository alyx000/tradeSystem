"""机构扎堆调研监控 CLI（个股扎堆榜 + 申万二级行业升温 + 单票逐机构明细）。

用法示例：
  scripts/project-python scripts/tools/institution_survey.py scan --days 7
  scripts/project-python scripts/tools/institution_survey.py scan --days 7 --save --input-by USER
  scripts/project-python scripts/tools/institution_survey.py detail 300750 --days 90
  scripts/project-python scripts/tools/institution_survey.py show --date 2026-12-12 --days 7
"""
from __future__ import annotations

import argparse
from datetime import date as dt_date, datetime, timedelta
import json
import os
from pathlib import Path
import sys
from typing import Any
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from providers.eastmoney_provider import EastmoneyProvider
from providers.tencent_provider import normalize_trade_date
from providers.tushare_provider import TushareProvider
from services.institution_survey import (
    DEFAULT_ARCHIVE_ROOT,
    analyze_institution_surveys,
    archive_survey_scan,
    load_archived_survey_scan,
    render_survey_detail_markdown,
    render_survey_scan_markdown,
)
from utils.network_env import without_standard_http_proxy

_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _emit_error(message: str, *, as_json: bool) -> int:
    if as_json:
        print(json.dumps({"status": "error", "error": message}, ensure_ascii=False, indent=2))
    else:
        print(f"[失败] {message}", file=sys.stderr)
    return 2


def _load_sw_l2_sector_map() -> dict[str, str]:
    """只读加载个股 -> 申万二级行业名映射；Tushare 不可用时安全降级为空字典。"""
    load_dotenv(SCRIPT_DIR / ".env")
    token = os.getenv("TUSHARE_TOKEN", "").strip()
    if not token:
        return {}
    try:
        tp = TushareProvider({"token": token})
        if not tp.initialize():
            return {}
        res = tp.get_stock_sw_industry_map()
        if not res.success or not isinstance(res.data, dict):
            return {}
        return {
            ts_code: str(info.get("sw_l2") or "").strip()
            for ts_code, info in res.data.items()
            if isinstance(info, dict) and str(info.get("sw_l2") or "").strip()
        }
    except Exception:
        return {}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="机构扎堆调研监控与个股逐机构明细（东财数据中心；不写业务库、不推送）"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="扫描近 N 天全市场机构扎堆调研（含前 N 天环比）")
    p_scan.add_argument("--days", type=int, default=7, help="观察窗口自然日数（1..90），默认 7")
    p_scan.add_argument("--end-date", default=None, help="窗口截止公告日 YYYY-MM-DD（默认今日）")
    p_scan.add_argument("--include-briefings", action="store_true", help="包含业绩说明会/路演（默认过滤）")
    p_scan.add_argument("--top-stocks", type=int, default=20, help="个股扎堆榜条数，默认 20")
    p_scan.add_argument("--top-sectors", type=int, default=15, help="行业扎堆榜条数，默认 15")
    p_scan.add_argument("--limit", type=int, default=3000, help="东财拉取上限，默认 3000")
    p_scan.add_argument("--no-sector-map", action="store_true", help="跳过申万二级行业映射（更快）")
    p_scan.add_argument("--save", action="store_true", help="原子归档到 data/reports/institution-survey/")
    p_scan.add_argument("--input-by", default="", help="写入审计请求者（使用 --save 时必填）")
    p_scan.add_argument("--archive-root", default=str(DEFAULT_ARCHIVE_ROOT), help="归档根目录")
    p_scan.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    p_detail = sub.add_parser("detail", help="查看单只股票近期逐机构调研明细")
    p_detail.add_argument("code", help="6 位股票代码或 ts_code，如 300750 / 601579.SH")
    p_detail.add_argument("--days", type=int, default=90, help="回看自然日数，默认 90")
    p_detail.add_argument("--end-date", default=None, help="截止公告日 YYYY-MM-DD（默认今日）")
    p_detail.add_argument("--limit", type=int, default=1000, help="最多拉取逐机构行数，默认 1000")
    p_detail.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    p_show = sub.add_parser("show", help="只读查看本地已归档的机构调研扫描")
    p_show.add_argument("--date", required=True, help="归档截止日 YYYY-MM-DD")
    p_show.add_argument("--days", type=int, default=7, help="归档窗口天数，默认 7")
    p_show.add_argument("--archive-root", default=str(DEFAULT_ARCHIVE_ROOT), help="归档根目录")
    p_show.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    return parser


def run_scan(
    args: argparse.Namespace,
    *,
    provider: EastmoneyProvider | None = None,
    sector_map: dict[str, str] | None = None,
) -> int:
    if args.save and not str(args.input_by or "").strip():
        return _emit_error("使用 --save 写入本地归档时必须提供非空 --input-by", as_json=args.json)
    if args.days < 1 or args.days > 90:
        return _emit_error("--days 必须在 1..90 之间", as_json=args.json)
    if args.top_stocks < 1 or args.top_sectors < 1:
        return _emit_error("--top-stocks 和 --top-sectors 必须为正整数", as_json=args.json)

    try:
        end_iso = (
            normalize_trade_date(args.end_date)
            if args.end_date
            else datetime.now(_SHANGHAI).date().isoformat()
        )
        assert end_iso is not None
    except ValueError as exc:
        return _emit_error(str(exc), as_json=args.json)

    # 拉取 2 * days 自然日用于本期 vs 上期环比
    start_iso = (dt_date.fromisoformat(end_iso) - timedelta(days=2 * args.days - 1)).isoformat()

    em = provider or EastmoneyProvider({})
    em.initialize()

    with without_standard_http_proxy():
        res = em.get_institution_surveys(start_iso, end_iso, detail=False, limit=args.limit)
        if not res.success or not isinstance(res.data, dict):
            return _emit_error(res.error or "拉取机构调研失败", as_json=args.json)
        if sector_map is not None:
            resolved_map = sector_map
        elif args.no_sector_map:
            resolved_map = {}
        else:
            resolved_map = _load_sw_l2_sector_map()

    report = analyze_institution_surveys(
        res.data.get("records") or [],
        end_date=end_iso,
        days=args.days,
        include_briefings=args.include_briefings,
        sector_map=resolved_map,
        top_stocks=args.top_stocks,
        top_sectors=args.top_sectors,
        truncated=bool(res.data.get("truncated")),
    )

    receipt = None
    if args.save:
        try:
            receipt = archive_survey_scan(
                report,
                input_by=args.input_by,
                archive_root=Path(args.archive_root),
            )
        except (ValueError, RuntimeError, OSError) as exc:
            return _emit_error(f"归档失败: {exc}", as_json=args.json)

    if args.json:
        print(json.dumps({"status": "ok", "report": report, "receipt": receipt}, ensure_ascii=False, indent=2))
    else:
        print(render_survey_scan_markdown(report).rstrip())
        if receipt:
            print(f"\n已归档：`{receipt['json_path']}` / `{receipt['markdown_path']}`")
    return 0


def run_detail(args: argparse.Namespace, *, provider: EastmoneyProvider | None = None) -> int:
    if args.days < 1 or args.days > 365:
        return _emit_error("--days 必须在 1..365 之间", as_json=args.json)
    try:
        end_iso = (
            normalize_trade_date(args.end_date)
            if args.end_date
            else datetime.now(_SHANGHAI).date().isoformat()
        )
        assert end_iso is not None
    except ValueError as exc:
        return _emit_error(str(exc), as_json=args.json)
    start_iso = (dt_date.fromisoformat(end_iso) - timedelta(days=args.days - 1)).isoformat()

    em = provider or EastmoneyProvider({})
    em.initialize()
    with without_standard_http_proxy():
        res = em.get_institution_surveys(
            start_iso, end_iso, stock_code=args.code, detail=True, limit=args.limit
        )
    if not res.success or not isinstance(res.data, dict):
        return _emit_error(res.error or "拉取个股机构调研明细失败", as_json=args.json)

    if args.json:
        print(json.dumps({"status": "ok", "data": res.data}, ensure_ascii=False, indent=2))
    else:
        print(render_survey_detail_markdown(res.data).rstrip())
    return 0


def run_show(args: argparse.Namespace) -> int:
    try:
        norm_date = normalize_trade_date(args.date)
        assert norm_date is not None
        envelope = load_archived_survey_scan(
            norm_date,
            days=args.days,
            archive_root=Path(args.archive_root),
        )
    except (ValueError, FileNotFoundError, RuntimeError, OSError, json.JSONDecodeError) as exc:
        return _emit_error(str(exc), as_json=args.json)

    if args.json:
        print(json.dumps(envelope, ensure_ascii=False, indent=2))
    else:
        print(render_survey_scan_markdown(envelope["report"]).rstrip())
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "scan":
        return run_scan(args)
    if args.command == "detail":
        return run_detail(args)
    if args.command == "show":
        return run_show(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
