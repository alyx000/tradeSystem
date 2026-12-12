"""定向补采有断板样本的历史反馈日线缺口，仅写独立来源回执。"""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))

from db.connection import get_readonly_connection
from services.board_break_intraday import data, feedback_recovery


def _provider():
    from dotenv import load_dotenv
    from providers.tushare_provider import TushareProvider

    load_dotenv(ROOT / 'scripts/.env')
    provider = TushareProvider({})
    if not provider.initialize():
        raise data.EvidenceError('Tushare初始化失败')
    return provider


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date', required=True)
    parser.add_argument('--input-by', required=True)
    args = parser.parse_args()
    try:
        with closing(get_readonly_connection()) as conn:
            receipt = feedback_recovery.recover(conn, args.date, args.input_by, ROOT / 'daily',
                                                ROOT / 'data/reports/board-break-intraday/feedback-recovery', _provider)
    except data.EvidenceError as exc:
        receipt = dict(status='source_failed', error=str(exc))
    except (OSError, ValueError, KeyError, AttributeError, TypeError, sqlite3.Error, yaml.YAMLError):
        receipt = dict(status='source_failed', error='日期、归档文件或输入结构无效')
    print(json.dumps(receipt, ensure_ascii=False))
    return 1 if receipt['status'] == 'source_failed' else 0


if __name__ == '__main__':
    raise SystemExit(main())
