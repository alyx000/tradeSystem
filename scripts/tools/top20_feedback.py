"""手工补采成交额Top20反馈；日常生产随20:00盘后任务。"""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.top20_feedback_report import run_report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--end-date', default=None)
    parser.add_argument('--input-by', required=True)
    args = parser.parse_args()
    receipt = run_report(args.end_date, args.input_by)
    print(json.dumps(receipt, ensure_ascii=False))
    return 0 if receipt['status'] in ('complete', 'skipped') else 2


if __name__ == '__main__':
    raise SystemExit(main())
