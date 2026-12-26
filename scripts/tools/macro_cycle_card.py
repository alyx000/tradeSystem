"""「中美利率与美元周期」只读宏观参照卡 CLI（不写业务库、不推送、不改盘后主任务）。

用法示例：
  scripts/project-python -B scripts/tools/macro_cycle_card.py snapshot
  scripts/project-python -B scripts/tools/macro_cycle_card.py snapshot --save --input-by USER
  scripts/project-python -B scripts/tools/macro_cycle_card.py snapshot --as-of 2026-12-25 --json
  scripts/project-python -B scripts/tools/macro_cycle_card.py show --date 2026-12-25
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys
from typing import Any
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from services.macro_cycle_card import (
    DEFAULT_ARCHIVE_ROOT,
    DEFAULT_DB_PATH,
    analyze_macro_cycle_card,
    archive_macro_cycle_card,
    collect_macro_cycle_inputs,
    load_archived_macro_cycle_card,
    render_macro_cycle_html,
    render_macro_cycle_markdown,
)
from services.macro_cycle_card.analyzer import all_ashare_sector_codes
from services.macro_cycle_card.sources import normalize_iso_date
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
        description=(
            "「中美利率与美元周期」只读宏观参照卡（DXY 周期分位 / 中美国债与同日利差 / "
            "M1-M2 剪刀差与 CPI-PPI / 黄金铜油 / 本地申万 L1 传导对照；不写业务库、不推送）"
        )
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_snap = sub.add_parser("snapshot", help="生成当前或指定历史日的宏观参照卡")
    p_snap.add_argument("--as-of", default=None, help="观察截止日 YYYY-MM-DD（默认上海今日，禁止未来日期）")
    p_snap.add_argument("--lookback-years", type=int, default=6, help="历史回看年数（3..20），默认 6")
    p_snap.add_argument("--db-path", default=str(DEFAULT_DB_PATH), help="只读本地 trade.db 路径")
    p_snap.add_argument("--no-local-db", action="store_true", help="跳过本地 A 股申万 L1 传导对照")
    p_snap.add_argument(
        "--save",
        action="store_true",
        help="原子归档 JSON + Markdown + 离线 HTML 到 data/reports/macro-cycle-card/",
    )
    p_snap.add_argument(
        "--allow-partial",
        action="store_true",
        help="配合 --save 使用：当部分面板缺失（status=partial）时仍允许写入带缺口标记的归档",
    )
    p_snap.add_argument("--input-by", default="", help="写入审计请求者（使用 --save 时必填）")
    p_snap.add_argument("--archive-root", default=str(DEFAULT_ARCHIVE_ROOT), help="归档根目录")
    p_snap.add_argument("--format", choices=("md", "html"), default="md", help="终端输出格式（非 --json 时）")
    p_snap.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    p_show = sub.add_parser("show", help="只读查看本地已归档的宏观参照卡（校验 SHA256）")
    p_show.add_argument("--date", required=True, help="归档截止日 YYYY-MM-DD")
    p_show.add_argument("--archive-root", default=str(DEFAULT_ARCHIVE_ROOT), help="归档根目录")
    p_show.add_argument("--format", choices=("md", "html"), default="md", help="输出格式（非 --json 时）")
    p_show.add_argument("--json", action="store_true", help="以 JSON 格式输出完整信封")

    return parser


def run_snapshot(
    args: argparse.Namespace,
    *,
    collector=collect_macro_cycle_inputs,
    now_date: str | None = None,
) -> int:
    if args.save and not str(args.input_by or "").strip():
        return _emit_error("使用 --save 写入本地归档时必须提供非空 --input-by", as_json=args.json)
    if args.lookback_years < 3 or args.lookback_years > 20:
        return _emit_error("--lookback-years 必须在 3..20 之间", as_json=args.json)

    today_iso = now_date or datetime.now(_SHANGHAI).date().isoformat()
    if args.as_of:
        as_of_iso = normalize_iso_date(args.as_of)
        if not as_of_iso:
            return _emit_error(f"非法 --as-of 日期: {args.as_of!r}", as_json=args.json)
        if as_of_iso > today_iso:
            return _emit_error(f"禁止查询未来日期: {as_of_iso} > {today_iso}", as_json=args.json)
    else:
        as_of_iso = today_iso

    load_dotenv(SCRIPT_DIR / ".env")
    with without_standard_http_proxy():
        inputs = collector(
            as_of_date=as_of_iso,
            today_date=today_iso,
            lookback_years=args.lookback_years,
            db_path=None if args.no_local_db else Path(args.db_path),
            include_local_db=not args.no_local_db,
            sector_codes=all_ashare_sector_codes(),
        )

    report = analyze_macro_cycle_card(inputs, today_date=today_iso)
    status = report["status"]

    receipt: dict[str, Any] | None = None
    save_skipped_reason: str | None = None
    if args.save:
        can_save = status == "ok" or (status == "partial" and args.allow_partial)
        if can_save:
            try:
                receipt = archive_macro_cycle_card(
                    report,
                    input_by=args.input_by,
                    archive_root=Path(args.archive_root),
                )
            except (ValueError, RuntimeError, OSError) as exc:
                return _emit_error(f"归档失败: {exc}", as_json=args.json)
        else:
            save_skipped_reason = (
                f"当前状态为 {status}，未写入正式归档"
                + ("（如需强制落盘可显式加 --allow-partial）" if status == "partial" else "")
            )

    if args.json:
        print(
            json.dumps(
                {
                    "status": status,
                    "report": report,
                    "receipt": receipt,
                    "save_skipped_reason": save_skipped_reason,
                },
                ensure_ascii=False,
                indent=2,
                allow_nan=False,
            )
        )
    else:
        if args.format == "html":
            print(render_macro_cycle_html(report).rstrip())
        else:
            print(render_macro_cycle_markdown(report).rstrip())
            if receipt:
                print(
                    f"\n已归档：`{receipt['json_path']}` / `{receipt['markdown_path']}` / `{receipt['html_path']}`"
                )
        if receipt and args.format == "html":
            print(
                f"[归档] {receipt['json_path']} / {receipt['markdown_path']} / {receipt['html_path']}",
                file=sys.stderr,
            )
        elif save_skipped_reason:
            print(f"[提示] {save_skipped_reason}", file=sys.stderr)
        for err in report.get("errors") or []:
            print(f"[缺口] {err['panel']}: {err['error']}", file=sys.stderr)

    return 0 if status == "ok" else 2


def run_show(args: argparse.Namespace) -> int:
    norm_date = normalize_iso_date(args.date)
    if not norm_date:
        return _emit_error(f"非法 --date 日期: {args.date!r}", as_json=args.json)
    try:
        envelope = load_archived_macro_cycle_card(
            norm_date,
            archive_root=Path(args.archive_root),
        )
    except (ValueError, FileNotFoundError, RuntimeError, OSError, json.JSONDecodeError) as exc:
        return _emit_error(str(exc), as_json=args.json)

    if args.json:
        print(json.dumps(envelope, ensure_ascii=False, indent=2, allow_nan=False))
    elif args.format == "html":
        print(render_macro_cycle_html(envelope["report"]).rstrip())
    else:
        print(render_macro_cycle_markdown(envelope["report"]).rstrip())
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "snapshot":
        return run_snapshot(args)
    if args.command == "show":
        return run_show(args)
    return _emit_error(f"未知子命令: {args.command}", as_json=getattr(args, "json", False))


if __name__ == "__main__":
    raise SystemExit(main())
