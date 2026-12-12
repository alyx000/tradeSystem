"""用本地十分钟行情回看前夜题材与点名篮子的扩散。"""
import argparse
from contextlib import closing
from datetime import datetime

import fcntl
import json
from pathlib import Path
import sqlite3
import sys

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from db.connection import get_readonly_connection
from services.board_break_intraday.data import TZ, digest
from services.handwritten_review import valid_date
from services.intraday_summary.state import atomic_write_text
from services.theme_intraday_breadth import SCHEMA, SLOTS, _checked, build


def _coverage(result):
    items = {('batch', r['slot']) for r in result['batches']}
    for key, group in result['groups'].items():
        items.add(('group', key, digest(group['members']), digest(group['source'])))
        for p in group.get('series', []):
            items.update((key, p['captured_at'], code) for code in p['pct_chg_by_code'])
            items.update((key, p['captured_at'], 'amount', code) for code in p.get('amount_delta_by_code_yuan', {}))
            items.update((key, p['captured_at'], 'amount-count', i) for i in range(p['amount_valid']))
            for band,r in p.get('board_width',{}).items():
                items.update((key,p['captured_at'],band,'queue',code) for code in r['confirmed_queue'])
                items.update((key,p['captured_at'],band,'at_limit',code) for code in r['at_limit'])
                items.update((key,p['captured_at'],band,'verified',n) for n in range(r['verified']))
            if p['full_amount_delta_yuan'] is not None:
                items.add((key, p['captured_at'], 'full-amount'))
    return items


def save(path, result):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix('.lock').open('a+') as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        if path.exists():
            old = json.loads(path.read_bytes())
            if (old.get('sha256') != digest({k:v for k,v in old.items() if k!='sha256'})
                    or old.get('schema') != SCHEMA or old.get('trade_date') != result['trade_date']):
                raise ValueError('已有同日归档无法核验，已保留原件')
            if result.get('purpose') == 'preopen_members' and old.get('status') in ('complete','partial','empty'):
                return 'already_frozen'
            if not _coverage(old) <= _coverage(result):
                receipt = dict(status='fallback_preserved', input_by=result['input_by'],
                               attempted_status=result['status'], attempted_sha256=digest(result), archived_sha256=old['sha256'],
                               gaps=result['gaps'])
                atomic_write_text(path.with_suffix('.last-attempt.json'), json.dumps(receipt, ensure_ascii=False)+'\n')
                return 'fallback_preserved'
        output = dict(result, sha256=digest(result))
        atomic_write_text(path, json.dumps(output, ensure_ascii=False, allow_nan=False, indent=2)+'\n')
    return 'saved'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date', required=True, type=valid_date)
    parser.add_argument('--input-by', required=True)
    parser.add_argument('--save', action='store_true', help='原子保存每日派生报告')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--freeze', action='store_true', help='留存事前来源及点名股票名单')
    mode.add_argument('--minutes', action='store_true', help='盘后按前夜点名组核对240个闭合分钟')
    mode.add_argument('--live-slot', help='仅汇总刚刚采完的十分钟时槽，如09:32')
    parser.add_argument('--json', action='store_true', help='输出完整样本、时点及收据')
    args = parser.parse_args(argv)
    if not args.input_by.strip():
        parser.error('--input-by 不得为空')
    root = SCRIPTS.parent
    try:
        base = root/'data/reports/theme-intraday-breadth'
        roster_file = base/'rosters'/(args.date+'.json')
        now = datetime.now(TZ)
        if args.freeze and now.date().isoformat() == args.date and now.strftime('%H:%M') < '09:15':
            roster_file = base/'rosters'/'preliminary'/(args.date+'.json')
        slot = None
        path = base/(args.date+'.json')
        if args.live_slot:
            stamp = datetime.fromisoformat(args.date+'T'+args.live_slot+':00+08:00')
            slot = stamp.hour*60 + stamp.minute
            if slot not in SLOTS or not 0 <= (now-stamp).total_seconds() < 600:
                raise ValueError('不是本日刚采完的十分钟槽')
            path = base/'live'/args.date/(args.live_slot.replace(':','')+'.json')
        with closing(get_readonly_connection(root/'data/trade.db')) as conn:
            roster = None
            if roster_file.exists():
                saved = json.loads(roster_file.read_bytes())
                if not _checked(saved) or saved.get('trade_date') != args.date:
                    raise ValueError('冻结名单摘要或日期错误')
                if saved.get('status') in ('empty','complete','partial'):
                    roster = saved
            if args.freeze or roster is None:
                roster = roster or build(conn, root, args.date, args.input_by.strip(), now, freeze=True)
                if 'sha256' not in roster:
                    preparation = 'asof_reconstruction'
                    if args.date == now.date().isoformat() and now.strftime('%H:%M') <= '09:15':
                        preparation = 'preopen' if now.strftime('%H:%M') < '09:15' else 'preopen_freeze'
                    roster.update(purpose='preopen_members', prepared_at=now.isoformat(),
                                  preparation=preparation)
                    if args.save and roster['status'] != 'skipped':
                        save(roster_file, roster)
                        roster = json.loads(roster_file.read_bytes())
                        if not _checked(roster) or roster.get('trade_date') != args.date:
                            raise ValueError('落盘后冻结名单摘要或日期错误')
                    else:
                        roster['sha256'] = digest(roster)
            if args.minutes:
                if not args.save:
                    raise ValueError('分钟采集应显式带 --save')
                if args.date > now.date().isoformat() or (args.date == now.date().isoformat() and now.hour < 15):
                    raise ValueError('分钟重放仅接受已收盘日期')
                if roster['status'] not in ('complete','partial','empty'):
                    print(json.dumps(dict(status=roster['status'],gaps=roster['gaps']),ensure_ascii=False))
                    return 0 if roster['status']=='skipped' else 2
                from services.course_theme_minutes import capture
                from dotenv import load_dotenv
                load_dotenv(SCRIPTS/'.env')
                result = capture(conn,root,args.date,args.input_by.strip(),roster)
                print(json.dumps(result,ensure_ascii=False))
                return 2 if result['status']=='source_failed' else 0
            if args.freeze:
                result = roster
            else:
                valid = roster['status'] in ('empty','complete','partial')
                result = build(conn, root, args.date, args.input_by.strip(), now, roster=roster if valid else None,
                               live_slot=slot)
                if args.save and result['status'] != 'skipped':
                    print(save(path, result), path, file=sys.stderr)
    except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
        print(f'题材盘中扩散来源失败：{exc}', file=sys.stderr)
        return 2
    summary = dict(trade_date=args.date, status=result['status'], batches=len(result['batches']),
                   full_concepts=sum(g['kind']=='previous_session_full_concept' for g in result['groups'].values()),
                   named_samples=sum(g['kind'] in ('prior_named_table','named_core_and_peers') for g in result['groups'].values()),
                   gaps=result['gaps'])
    print(json.dumps(result if args.json else summary, ensure_ascii=False, allow_nan=False))
    return 2 if result['status'] == 'source_failed' else 0


if __name__ == '__main__':
    raise SystemExit(main())
