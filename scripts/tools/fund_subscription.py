#!/usr/bin/env python3
"""Standalone audited CLI for public fund issuance source archives."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.fund_subscription.collector import ROOT, archive_evidence, collect


def main(argv=None):
    parser = argparse.ArgumentParser(description='公募新基金募集数据来源采集，不计算市场净认购总额')
    commands = parser.add_subparsers(dest='command', required=True)
    daily = commands.add_parser('collect', help='抓取完整来源列表并记录变化；失败保留旧快照')
    daily.add_argument('--input-by', required=True)
    evidence = commands.add_parser('archive-evidence', help='归档已发现的官方公告或统计报告，不自动核实数值')
    evidence.add_argument('--url', required=True)
    evidence.add_argument('--title', required=True)
    evidence.add_argument('--input-by', required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == 'collect':
            result = collect(args.input_by)
        else:
            result = archive_evidence(args.url, args.title, args.input_by)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2 if result.get('collection_status') == 'source_failed' else 0
    except Exception as exc:
        print(json.dumps({'status': 'source_failed', 'error': str(exc)}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
