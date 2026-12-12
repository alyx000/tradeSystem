"""腾讯 3 秒分笔成交只读查询与本地归档 CLI。

用法示例：
  scripts/project-python scripts/tools/stock_ticks.py fetch 600519 300750
  scripts/project-python scripts/tools/stock_ticks.py fetch 600519 --json
  scripts/project-python scripts/tools/stock_ticks.py fetch 600519 --save --input-by USER
  scripts/project-python scripts/tools/stock_ticks.py show 600519 --date 2026-12-11
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml

SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from providers.tencent_provider import TencentProvider, normalize_trade_date
from services.stock_ticks import (
    DEFAULT_ARCHIVE_ROOT,
    archive_stock_ticks,
    load_archived_stock_ticks,
    render_ticks_markdown,
    summarize_ticks,
    validate_summary_params,
)
from utils.network_env import without_standard_http_proxy


def _load_tencent_config() -> dict[str, Any]:
    config_path = SCRIPT_DIR / "config.yaml"
    if not config_path.exists():
        return {}
    try:
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        if isinstance(raw, dict):
            providers = raw.get("providers") or {}
            if isinstance(providers, dict) and isinstance(providers.get("tencent"), dict):
                return dict(providers["tencent"])
    except Exception:
        return {}
    return {}


def _emit_error(message: str, *, as_json: bool) -> int:
    if as_json:
        print(json.dumps({"status": "error", "error": message}, ensure_ascii=False, indent=2))
    else:
        print(f"[失败] {message}", file=sys.stderr)
    return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="腾讯 3 秒分笔成交查询与本地归档（仅最近交易日，不写业务库、不推送）"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_fetch = sub.add_parser("fetch", help="拉取最近一个交易日的分笔成交并汇总")
    p_fetch.add_argument("codes", nargs="+", help="一个或多个沪深股票/ETF代码，如 600519 300750.SZ sh510300")
    p_fetch.add_argument("--date", default=None, help="期望交易日 YYYY-MM-DD（不符则失败，不支持历史回补）")
    p_fetch.add_argument("--large-yuan", type=float, default=1_000_000.0, help="大单阈值（元），默认 1000000")
    p_fetch.add_argument("--small-yuan", type=float, default=200_000.0, help="小单阈值（元），默认 200000")
    p_fetch.add_argument("--top-prices", type=int, default=10, help="分价表展示前 N 档，默认 10")
    p_fetch.add_argument("--top-ticks", type=int, default=10, help="最大单笔展示前 N 笔，默认 10")
    p_fetch.add_argument("--save", action="store_true", help="原子归档 JSON+MD 到 data/reports/stock-ticks/")
    p_fetch.add_argument("--input-by", default="", help="写入审计请求者（使用 --save 时必填）")
    p_fetch.add_argument("--archive-root", default=str(DEFAULT_ARCHIVE_ROOT), help="归档根目录（默认 data/reports/stock-ticks）")
    p_fetch.add_argument("--include-ticks", action="store_true", help="--json 输出中包含全量 ticks 数组")
    p_fetch.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    p_show = sub.add_parser("show", help="只读查看本地已归档的分笔成交")
    p_show.add_argument("code", help="沪深股票/ETF代码")
    p_show.add_argument("--date", required=True, help="已归档交易日 YYYY-MM-DD")
    p_show.add_argument("--large-yuan", type=float, default=1_000_000.0, help="重新按此大单阈值统计（元）")
    p_show.add_argument("--small-yuan", type=float, default=200_000.0, help="重新按此小单阈值统计（元）")
    p_show.add_argument("--top-prices", type=int, default=10, help="分价表展示前 N 档")
    p_show.add_argument("--top-ticks", type=int, default=10, help="最大单笔展示前 N 笔")
    p_show.add_argument("--archive-root", default=str(DEFAULT_ARCHIVE_ROOT), help="归档根目录")
    p_show.add_argument("--include-ticks", action="store_true", help="--json 输出中包含全量 ticks 数组")
    p_show.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    return parser


def run_fetch(args: argparse.Namespace, *, provider: TencentProvider | None = None) -> int:
    # 前置校验所有参数，非法时绝不发起外网请求
    if args.save and not str(args.input_by or "").strip():
        return _emit_error("使用 --save 写入本地归档时必须提供非空 --input-by", as_json=args.json)
    try:
        target_date = normalize_trade_date(args.date)
        validate_summary_params(
            large_amount=args.large_yuan,
            small_amount=args.small_yuan,
            top_prices=args.top_prices,
            top_ticks=args.top_ticks,
        )
    except ValueError as exc:
        return _emit_error(str(exc), as_json=args.json)

    tc = provider or TencentProvider(_load_tencent_config())
    tc.initialize()

    items: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    archive_root = Path(args.archive_root)

    with without_standard_http_proxy():
        for code in args.codes:
            res = tc.get_stock_ticks(code, trade_date=target_date)
            if not res.success or not isinstance(res.data, dict):
                errors.append({"code": code, "error": res.error or "未知错误"})
                continue
            payload = res.data
            try:
                summary = summarize_ticks(
                    payload,
                    large_amount=args.large_yuan,
                    small_amount=args.small_yuan,
                    top_prices=args.top_prices,
                    top_ticks=args.top_ticks,
                )
                receipt = None
                if args.save:
                    receipt = archive_stock_ticks(
                        payload,
                        summary,
                        input_by=args.input_by,
                        archive_root=archive_root,
                    )
            except (ValueError, RuntimeError, OSError) as exc:
                errors.append({"code": code, "error": str(exc)})
                continue

            entry: dict[str, Any] = {
                "summary": summary,
                "receipt": receipt,
            }
            if args.include_ticks:
                entry["ticks"] = payload["ticks"]
            items.append(entry)

    if args.json:
        out = {
            "status": "ok" if not errors else ("partial" if items else "source_failed"),
            "items": items,
            "errors": errors,
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        for idx, item in enumerate(items):
            if idx > 0:
                print("\n---\n")
            print(render_ticks_markdown(item["summary"]).rstrip())
            if item["receipt"]:
                print(f"\n已归档：`{item['receipt']['json_path']}` / `{item['receipt']['markdown_path']}`")
        for err in errors:
            print(f"[失败] {err['code']}: {err['error']}", file=sys.stderr)

    return 0 if not errors else 2


def run_show(args: argparse.Namespace) -> int:
    try:
        validate_summary_params(
            large_amount=args.large_yuan,
            small_amount=args.small_yuan,
            top_prices=args.top_prices,
            top_ticks=args.top_ticks,
        )
        envelope = load_archived_stock_ticks(
            args.code,
            args.date,
            archive_root=Path(args.archive_root),
        )
        payload = envelope["payload"]
        summary = summarize_ticks(
            payload,
            large_amount=args.large_yuan,
            small_amount=args.small_yuan,
            top_prices=args.top_prices,
            top_ticks=args.top_ticks,
        )
    except (ValueError, FileNotFoundError, RuntimeError, OSError, json.JSONDecodeError) as exc:
        return _emit_error(str(exc), as_json=args.json)

    if args.json:
        out: dict[str, Any] = {
            "status": "ok",
            "archived_at": envelope.get("archived_at"),
            "input_by": envelope.get("input_by"),
            "ticks_sha256": envelope.get("ticks_sha256"),
            "summary": summary,
        }
        if args.include_ticks:
            out["ticks"] = payload["ticks"]
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(render_ticks_markdown(summary).rstrip())
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "fetch":
        return run_fetch(args)
    if args.command == "show":
        return run_show(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
