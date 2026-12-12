"""补算每日±5%广度；仅更新对应归档块，复用标准双写，无推送。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.market_strength_history import backfill


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--end-date', required=True)
    parser.add_argument('--days', type=int, default=21, help='默认21开放日，包含20日窗口的前日对照')
    parser.add_argument('--input-by', required=True)
    parser.add_argument('--refetch', action='store_true', help='仅刷新本入口补算块；覆盖降级时保留旧结果')
    args = parser.parse_args()
    from main import load_config, setup_providers
    from utils.network_env import without_standard_http_proxy
    with without_standard_http_proxy():
        registry = setup_providers(load_config())
        registry.initialize_all()
        result = backfill(registry, args.end_date, days=args.days, input_by=args.input_by, refetch=args.refetch)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result['status'] == 'complete' else 2


if __name__ == '__main__':
    raise SystemExit(main())
