"""活跃持仓盘后深度体检 CLI（仅落本地 Markdown/JSON 归档，不推钉钉）。"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys

from dotenv import load_dotenv

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from services.holdings_checkup.collector import TZ
from services.holdings_checkup.service import run
from utils.network_env import without_standard_http_proxy


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", default=datetime.now(TZ).date().isoformat(), help="交易日 YYYY-MM-DD（默认今日）")
    parser.add_argument("--input-by", required=True, help="请求者标识（USER / launchd）")
    parser.add_argument("--dry-run", action="store_true", help="仅终端预览，不落盘")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    args = parser.parse_args(argv)

    if not args.input_by.strip():
        parser.error("--input-by 不得为空")

    load_dotenv(SCRIPTS / ".env")
    from main import load_config, setup_providers

    with without_standard_http_proxy():
        registry = setup_providers(load_config())
        for name in ("hithink", "tencent"):
            prov = registry.get_provider(name)
            if prov is not None:
                prov.initialize()
        result = run(
            registry,
            date=args.date,
            input_by=args.input_by.strip(),
            dry_run=args.dry_run,
        )

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if args.dry_run and result.get("markdown"):
            print(result["markdown"])
        else:
            print(json.dumps(result, ensure_ascii=False))

    return 2 if result["status"] == "source_failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
