"""按同日交易状态复核重点股逐次封板与开板，现有盘口槽留存来源，盘后逐股校验。"""
import argparse
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sys

from dotenv import load_dotenv

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(SCRIPTS))
from db.connection import get_readonly_connection
from services.board_break_intraday import data, store
from services.course_board_events import build, download_feed, recheck_local
from services.handwritten_review import valid_date
from services.intraday_events.limit_down_book import _read, _write
from services.theme_intraday_breadth import SLOTS
from utils.network_env import without_standard_http_proxy


def run(args):
    root = SCRIPTS.parent
    base = root/'data/reports/course-board-events'
    clock = datetime.now(data.TZ)
    today = clock.date().isoformat()
    day = args.date
    with closing(get_readonly_connection(root/'data/trade.db')) as conn, without_standard_http_proxy():
        cal = data.calendar(conn, day)
        if not cal['is_open'] or day > today:
            return dict(status='skipped', reason='休市或未来日期')
        latest = max(d for d,v in data.calendar(conn,today)['dates'].items() if v and d <= today)
        if args.live_slot:
            slot = datetime.fromisoformat(day+'T'+args.live_slot+':00+08:00')
            if slot.hour*60+slot.minute not in SLOTS or not 0 <= (clock-slot).total_seconds() < 600:
                return dict(status='skipped', reason='非当前时槽')
            path = base/'live'/day/(args.live_slot.replace(':','')+'.json')
            with store.lock(base, str(path)):
                old = _read(path, day)
                if old and not old['gaps']:
                    return dict(status='already_sampled')
                item = download_feed(day,args.input_by)
                if old and not old['feeds'].keys() <= item['feeds'].keys():
                    return dict(status='fallback_preserved', gaps=item['gaps'])
                item['status'] = 'partial' if item['gaps'] else 'sampled'
                _write(path,item)
                return dict(status=item['status'], rows={k:len(v) for k,v in item['feeds'].items()})
        if day == today and clock.hour < 15:
            return dict(status='skipped', reason='尚未收盘')
        path = base/(day+'.json')
        with store.lock(base,str(path)):
            old = _read(path,day)
            if getattr(args, 'recheck_local', False):
                result = recheck_local(conn, root, day, args.input_by, old)
                if result != old:
                    _write(base/'revisions'/day/(data.digest(old)+'.json'), old)
                    _write(path, result)
                return {k:result[k] for k in ('status','coverage','gaps')}
            feed = (download_feed(day,args.input_by) if day == latest else dict(trade_date=day, input_by=args.input_by,
                    feeds={}, gaps=['旧日只读取本地同日采样']))
            if set(feed['feeds']) != {'4','16'}:
                candidates = sorted((base/'live'/day).glob('*.json'),reverse=True)
                for file in candidates:
                    sample = _read(file,day)
                    if set(sample['feeds']) == {'4','16'}:
                        feed = sample
                        break
                else:
                    if old.get('raw_feed') and set(old['raw_feed']['feeds']) == {'4','16'}:
                        feed = old['raw_feed']
            result = build(conn,root,day,args.input_by,feed)
            if old and old.get('verification_version') != result['verification_version']:
                _write(base/'revisions'/day/(data.digest(old)+'.json'),old)
            elif old:
                # 不用退化结果覆盖已核实的证券路径。
                for c,r in old['stocks'].items():
                    new = result['stocks'].get(c,{})
                    price_conflict = any(r.get(k) is not None and new.get(k) is not None and r[k] != new[k]
                                         for k in ('daily_high', 'up_limit'))
                    if (price_conflict or r.get('touch_only') and not (new.get('touch_only') or new.get('date_checked_path')) or
                            r.get('no_touch') and not new.get('no_touch') or
                            r.get('events') and new.get('events') != r['events'] or
                            r.get('dated_summary') and not new.get('dated_summary') or
                            r.get('date_checked_path') and not new.get('date_checked_path')):
                        _write(base/'attempts'/day/(clock.strftime('%H%M%S%f')+'.json'),result)
                        return dict(status='fallback_preserved', coverage=old['coverage'])
                if old != result and (old.get('local_recheck') or any(
                        r.get('daily_bar') or r.get('comparison') for r in old['stocks'].values())):
                    _write(base/'revisions'/day/(data.digest(old)+'.json'),old)
            _write(path,result)
            return {k:result[k] for k in ('status','coverage','gaps')}


if __name__ == '__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--date',required=True,type=valid_date)
    cli.add_argument('--input-by',required=True)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument('--live-slot')
    mode.add_argument('--recheck-local', action='store_true', help='仅用本机同日证据复核原档')
    args=cli.parse_args()
    if not args.input_by.strip():
        cli.error('请求者为空')
    load_dotenv(SCRIPTS/'.env')
    result = run(args)
    print(json.dumps(result,ensure_ascii=False))
    raise SystemExit(2 if result['status'] in ('partial','source_failed','fallback_preserved') else 0)
