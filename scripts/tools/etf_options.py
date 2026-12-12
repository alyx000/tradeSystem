"""ETF 期权情绪监控 CLI（ATM 隐含波动率 IV / 期限结构 / 25D 偏度 / PCR / 最大痛点）。

用法示例：
  scripts/project-python scripts/tools/etf_options.py snapshot
  scripts/project-python scripts/tools/etf_options.py snapshot --save --input-by USER
  scripts/project-python scripts/tools/etf_options.py snapshot --underlyings 510050,588000 --json
  scripts/project-python scripts/tools/etf_options.py show --date 2026-12-11
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys
from typing import Any
from zoneinfo import ZoneInfo

SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from providers.sina_provider import SinaProvider
from providers.tencent_provider import normalize_trade_date
from services.etf_option_sentiment import (
    DEFAULT_ARCHIVE_ROOT,
    DEFAULT_UNDERLYINGS,
    analyze_option_chain,
    archive_option_snapshot,
    load_archived_option_snapshot,
    render_option_snapshot_markdown,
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
        description="ETF 期权情绪快照（ATM IV / 期限结构 / 25D 偏度 / PCR / 最大痛点；不写业务库、不推送）"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_snap = sub.add_parser("snapshot", help="拉取当前/最近交易日 ETF 期权情绪快照")
    p_snap.add_argument(
        "--underlyings",
        default=",".join(DEFAULT_UNDERLYINGS),
        help="逗号分隔的 ETF 代码，默认 510050.SH,510300.SH,510500.SH,588000.SH",
    )
    p_snap.add_argument("--months", type=int, default=2, help="拉取近几个到期月份（1..4），默认 2")
    p_snap.add_argument("--save", action="store_true", help="原子归档 JSON+MD 到 data/reports/etf-options/")
    p_snap.add_argument("--input-by", default="", help="写入审计请求者（使用 --save 时必填）")
    p_snap.add_argument("--archive-root", default=str(DEFAULT_ARCHIVE_ROOT), help="归档根目录")
    p_snap.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    p_show = sub.add_parser("show", help="只读查看本地已归档的 ETF 期权快照")
    p_show.add_argument("--date", required=True, help="归档日期 YYYY-MM-DD")
    p_show.add_argument("--archive-root", default=str(DEFAULT_ARCHIVE_ROOT), help="归档根目录")
    p_show.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    return parser


def run_snapshot(args: argparse.Namespace, *, provider: SinaProvider | None = None) -> int:
    if args.save and not str(args.input_by or "").strip():
        return _emit_error("使用 --save 写入本地归档时必须提供非空 --input-by", as_json=args.json)
    if args.months < 1 or args.months > 4:
        return _emit_error("--months 必须在 1..4 之间", as_json=args.json)
    underlyings = [u.strip() for u in str(args.underlyings or "").split(",") if u.strip()]
    if not underlyings:
        return _emit_error("--underlyings 不能为空", as_json=args.json)

    sina = provider or SinaProvider({})
    sina.initialize()

    items: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    with without_standard_http_proxy():
        for u in underlyings:
            res = sina.get_etf_option_chain(u, months=args.months)
            if not res.success or not isinstance(res.data, dict):
                errors.append({"underlying": u, "error": res.error or "拉取失败"})
                continue
            try:
                items.append(analyze_option_chain(res.data))
            except (ValueError, RuntimeError) as exc:
                errors.append({"underlying": u, "error": str(exc)})

    as_of_dates = sorted({str(it.get("spot_date") or "") for it in items if it.get("spot_date")})
    as_of_date = as_of_dates[-1] if as_of_dates else datetime.now(_SHANGHAI).date().isoformat()
    status = "ok" if (items and not errors) else ("partial" if items else "source_failed")

    report = {
        "status": status,
        "as_of_date": as_of_date,
        "generated_at": datetime.now(_SHANGHAI).isoformat(),
        "items": items,
        "errors": errors,
    }

    receipt = None
    if args.save and status == "ok":
        try:
            receipt = archive_option_snapshot(
                report,
                input_by=args.input_by,
                archive_root=Path(args.archive_root),
            )
        except (ValueError, RuntimeError, OSError) as exc:
            return _emit_error(f"归档失败: {exc}", as_json=args.json)

    if args.json:
        print(
            json.dumps(
                {"status": status, "report": report, "receipt": receipt},
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(render_option_snapshot_markdown(report).rstrip())
        if receipt:
            print(f"\n已归档：`{receipt['json_path']}` / `{receipt['markdown_path']}`")
        for err in errors:
            print(f"[失败] {err['underlying']}: {err['error']}", file=sys.stderr)

    return 0 if status == "ok" else 2


def run_show(args: argparse.Namespace) -> int:
    try:
        norm_date = normalize_trade_date(args.date)
        assert norm_date is not None
        envelope = load_archived_option_snapshot(
            norm_date,
            archive_root=Path(args.archive_root),
        )
    except (ValueError, FileNotFoundError, RuntimeError, OSError, json.JSONDecodeError) as exc:
        return _emit_error(str(exc), as_json=args.json)

    if args.json:
        print(json.dumps(envelope, ensure_ascii=False, indent=2))
    else:
        print(render_option_snapshot_markdown(envelope["report"]).rstrip())
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "snapshot":
        return run_snapshot(args)
    if args.command == "show":
        return run_show(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
