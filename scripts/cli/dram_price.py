"""CLI：CFM DRAM 公开报价只读监控。"""
from __future__ import annotations

import argparse
import json
import sys

from services.dram_price import load_latest, run


def register_subparser(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("dram-price", help="CFM DRAM 公开报价与综合指数监控")
    commands = parser.add_subparsers(dest="dram_price_command")
    run_parser = commands.add_parser("run", help="抓取公开报价、比较可信基线并生成报告")
    mode = run_parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只抓取和预览，不写文件、不推送")
    mode.add_argument("--push", action="store_true", help="仅在变化、部分失败或来源失败时推送钉钉")
    run_parser.add_argument("--json", action="store_true", help="输出 JSON 收据")
    show_parser = commands.add_parser("show", help="查看最近一次完整可信快照")
    show_parser.add_argument("--json", action="store_true", help="输出 JSON 快照")


def handle_command(config: dict, args: argparse.Namespace) -> int:
    del config
    command = getattr(args, "dram_price_command", None)
    if command == "run":
        outcome = run(dry_run=bool(args.dry_run), push=bool(args.push))
        if args.json:
            print(json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(f"[dram-price] status={outcome.status} event={outcome.event} changes={len(outcome.changes)} push={outcome.push_status}")
            if outcome.report_path:
                print(f"报告: {outcome.report_path}")
            if outcome.chart_path:
                print(f"趋势图: {outcome.chart_path}")
            for error in outcome.snapshot.get("errors") or []:
                print(f"- {error}", file=sys.stderr)
        return outcome.exit_code
    if command == "show":
        snapshot = load_latest()
        if snapshot is None:
            print("尚无完整可信 DRAM 价格快照。", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(snapshot, ensure_ascii=False, indent=2))
        else:
            source = snapshot.get("source") or {}
            index = snapshot.get("dram_index") or {}
            print(f"[dram-price] status=complete source_updated_at={source.get('source_updated_at')} quotes={snapshot.get('quote_count')} dram_index={index.get('value')}")
        return 0
    print("用法: python3 scripts/main.py dram-price run [--dry-run|--push] [--json] | show [--json]", file=sys.stderr)
    return 2
