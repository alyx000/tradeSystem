"""用晚间 PK 原榜和本地日线生成最近二十个反馈日的对照卡。"""
import argparse
from collections import Counter
from html import escape
from pathlib import Path
import sys

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from services.board_break.rank_feedback import render, study
from services.handwritten_review import valid_date
from services.intraday_summary.state import atomic_write_text


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date', type=valid_date, required=True)
    parser.add_argument('--input-by', required=True)
    parser.add_argument('--save', action='store_true', help='原子写入独立 HTML 回验卡')
    args = parser.parse_args(argv)
    actor = args.input_by.strip()
    if not actor:
        parser.error('请求者不能为空')
    reports = SCRIPTS.parent / 'data/reports'
    result = study(SCRIPTS.parent / 'data/trade.db', reports, args.date)
    print(args.date, '完整可比', result['paired_days'], '/', len(result['points']))
    for g, stats in result['groups'].items():
        print(g, stats)
    print(dict(Counter(row['status'] for row in result['points'])), result.get('leaders'))
    if not result['calendar']:
        print(result.get('gap', '无法核验完整交易日历'), file=sys.stderr)
        return 2
    if args.save:
        path = reports / 'board-break-rank-feedback' / (args.date + '.html')
        css = """*{box-sizing:border-box}body{font:16px/1.65 system-ui,sans-serif;color:#172d3d;background:#f3f5f4;margin:0}
main{max-width:980px;margin:36px auto;padding:clamp(16px,4vw,45px);background:white;border-top:5px solid #1a6763}
h1{font-size:2rem;margin:0}h3{font-size:1.35rem}td,th{padding:9px 11px;text-align:left;border-bottom:1px solid #d9e1df}
th{font-size:.9rem;background:#eef5f1}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
details{margin:20px 0;overflow-x:auto}summary{color:#16534f;cursor:pointer}meter{vertical-align:middle;width:55px;margin-right:5px}
footer{color:#506575;font-size:.85rem}"""
        html = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                f'<title>断板反包次日回验 · {args.date}</title><style>{css}</style><main><h1>断板反包次日回验 · {args.date}</h1>'
                + render(result) + f'<footer>请求者 {escape(actor)} · 定时原榜与盘后事实日归档</footer></main></html>')
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, html)
        print(path)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
