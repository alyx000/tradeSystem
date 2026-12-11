"""09:25 集合竞价终态盘前速览 CLI（落本地 Markdown/JSON，显式 --push 推精简钉钉）。"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys

from dotenv import load_dotenv

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from services.opening_auction_brief.collector import TZ
from services.opening_auction_brief.service import run
from utils.network_env import without_standard_http_proxy


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", default=datetime.now(TZ).date().isoformat(), help="交易日 YYYY-MM-DD（默认今日）")
    parser.add_argument("--input-by", required=True, help="请求者标识（USER / launchd）")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--push", action="store_true", help="落盘并推送精简钉钉（仅当日实盘有效）")
    mode_group.add_argument("--no-push", action="store_true", help="仅落盘不推送（默认）")
    mode_group.add_argument("--dry-run", action="store_true", help="仅终端预览，不落盘不推送")
    parser.add_argument("--wait-ready", action="store_true", help="终态未就绪时每10秒重试至 09:27:30")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出结果摘要")
    args = parser.parse_args(argv)

    if not args.input_by.strip():
        parser.error("--input-by 不得为空")

    load_dotenv(SCRIPTS / ".env")
    from main import load_config, setup_providers

    with without_standard_http_proxy():
        registry = setup_providers(load_config())
        ht = registry.get_provider("hithink")
        if ht is not None:
            ht.initialize()
        result = run(
            registry,
            date=args.date,
            input_by=args.input_by.strip(),
            push=args.push,
            dry_run=args.dry_run,
            wait_ready=args.wait_ready,
        )

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if args.dry_run and result.get("compact_markdown"):
            print(result["compact_markdown"])
        else:
            print(json.dumps(result, ensure_ascii=False))

    if result["status"] == "source_failed":
        return 2
    if args.push and result.get("delivery") in ("unconfirmed", "unconfigured"):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
