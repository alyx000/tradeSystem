"""秒级封开板事件。异动接口无日期，须逐股与带交易日的独立封板资料对照。"""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import os
import re

import requests

from providers.tushare_transport import TushareMirrorClient
from services.board_break_intraday import data
from services.intraday_events.limit_down_book import _read


def hhmmss(value):
    text = str(value)
    if not re.fullmatch(r'\d{5,6}', text):
        raise ValueError('事件时刻格式不符')
    stamp = datetime.strptime(text.zfill(6), '%H%M%S').time()
    hh = stamp.isoformat()
    if not ('09:25:00' <= hh < '09:26:00' or '09:30:00' <= hh <= '11:30:00' or '13:00:00' <= hh <= '15:00:00'):
        raise ValueError('事件时刻不在交易时段')
    return hh


def fetch_feed(kind):
    response = requests.get('https://push2ex.eastmoney.com/getAllStockChanges',
        params=dict(type=kind, pageindex=0, pagesize=5000, ut='7eea3edcaed734bea9cbfc24409ed989',
                    dpt='wzchanges'), timeout=8)
    response.raise_for_status()
    body = response.json()
    block = body['data']
    rows = block['allstock']
    if body.get('rc') != 0 or not isinstance(rows, list) or len(rows) != block['tc'] or len(rows) >= 5000:
        raise ValueError('盘口异动分页不完整')
    return rows


def download_feed(day, actor):
    out = dict(trade_date=day, input_by=actor, source='eastmoney:getAllStockChanges',
               acquired_at=datetime.now(data.TZ).isoformat(), payload_date=None, feeds={}, gaps=[])
    for kind in (4, 16):
        try:
            out['feeds'][str(kind)] = fetch_feed(kind)
        except (ValueError, TypeError, KeyError, requests.RequestException) as exc:
            out['gaps'].append(f'异动类型{kind}取数失败：{type(exc).__name__}')
    return out


def dated_lists(day):
    out, gaps = {}, []
    if not os.environ.get('TUSHARE_TOKEN'):
        return {}, ['带日期日榜缺少账户配置']
    client = TushareMirrorClient(os.environ['TUSHARE_TOKEN'], timeout=10)
    for typ in ('U','Z'):
        try:
            df = client.query('limit_list_d', trade_date=day.replace('-',''), limit_type=typ,
                fields='trade_date,ts_code,name,limit,first_time,last_time,open_times')
            group = {}
            for row in df.to_dict('records'):
                if row['trade_date'] != day.replace('-','') or row['limit'] != typ:
                    raise ValueError('逐股日期或封板类型不符')
                code = row['ts_code']
                if code in group or code in out:
                    raise ValueError('证券重复')
                try:
                    n = data.number(row['open_times'])
                    if n < 0 or not n.is_integer():
                        raise ValueError('开板次数无效')
                    group[code] = dict(name=row['name'], closing_state=typ, first=hhmmss(row['first_time']),
                                       last=hhmmss(row['last_time']) if typ == 'U' else None, opens=int(n))
                except (ValueError,TypeError,KeyError) as exc:
                    gaps.append(f'{code} 日榜字段缺口：{exc}')
            out.update(group)
        except (ValueError, TypeError, KeyError, RuntimeError, requests.RequestException) as exc:
            gaps.append(f'带日期{typ}日榜缺口：{type(exc).__name__}')
    return out, gaps


def timeline(rows, ref, ceiling):
    """同秒状态或重复记录不强排；金额字段不作委托队列。"""
    events = []
    prices = {}
    for r in rows:
        kind = int(r['t'])
        tick = hhmmss(r['tm'])
        if r['n'] != ref['name'] or kind not in (4,16):
            raise ValueError('异动身份不一致')
        price = data.number(r['i'].split(',')[0], positive=True)
        if kind == 4 and price != ceiling:
            raise ValueError('封板价与当日限价冲突')
        events.append((tick,kind))
        prices[tick] = price
    events.sort()
    if len(set(t for t,_ in events)) != len(events):
        raise ValueError('同秒多条，先后待核')
    seals = [t for t,k in events if k==4]
    opens = [t for t,k in events if k==16]
    if (not seals or seals[0] != ref['first'] or len(opens) != ref['opens']
            or (ref['last'] is not None and seals[-1] != ref['last'])
            or (events[-1][1] == 4) != (ref['closing_state'] == 'U')
            or any(k != (4 if i%2==0 else 16) for i,(_,k) in enumerate(events))):
        raise ValueError('首末封、开板次数或事件顺序未能逐项吻合')
    return [dict(time=t, feed_price=prices[t], event=('首次封板' if i==0 else '回封') if k==4 else '开板') for i,(t,k) in enumerate(events)]


def analyze(feed, refs, sample, ceilings):
    grouped = defaultdict(list)
    for kind, rows in feed['feeds'].items():
        for r in rows:
            if str(r.get('t')) != kind or not re.fullmatch(r'\d{6}',str(r.get('c',''))):
                continue
            suffix = {0:'SZ',1:'SH'}.get(r.get('m'))
            if suffix:
                grouped[r['c']+'.'+suffix].append(r)
    accepted, gaps = {}, {}
    if set(feed['feeds']) == {'4','16'}:
        for c in refs.keys() & grouped.keys() & ceilings.keys():
            try:
                accepted[c] = timeline(grouped[c],refs[c],ceilings[c])
            except (KeyError,ValueError,TypeError) as exc:
                gaps[c] = str(exc)
    # 最新列表未附交易日；先以多只独立证券非竞价首封秒戳锚定整批，再逐股校验。
    anchors = {c:v[0]['time'] for c,v in accepted.items() if v[0]['time'] > '09:30:00'}
    anchored = len(set(anchors.values())) >= 3
    out = {}
    for c in sorted(sample):
        ref = refs.get(c)
        out[c] = dict(name=sample[c], dated_summary=ref, events=accepted.get(c) if anchored else None)
        if out[c]['events'] is None:
            out[c]['gap'] = gaps.get(c) or ('当日逐股日榜无匹配' if not ref else '异动数据未完整核对')
    return out, anchors


def _bars(root, day, codes, local_only):
    from services.review_core_open import _daily_bars
    try:
        return _daily_bars(root/'data/reports', day, datetime.now(data.TZ).date().isoformat(), codes)
    except FileNotFoundError:
        if local_only or not os.environ.get('TUSHARE_TOKEN'):
            return {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    # 20:00 核验可能早于堆量归档。只在缓存尚未落地时补查一份同日日线。
    from providers.base import DataResult
    from services.course_core_minutes import _daily_rows
    try:
        client = TushareMirrorClient(os.environ['TUSHARE_TOKEN'], timeout=10)
        fields = ('open', 'high', 'low', 'close', 'vol')
        frame = client.query('daily', trade_date=day.replace('-', ''),
                             fields='ts_code,trade_date,' + ','.join(fields))
        source = 'tushare:daily'
        rows = _daily_rows(DataResult(frame.to_dict('records'), source), source, day, codes, fields)
        captured = datetime.now(data.TZ).isoformat()
        return {c: dict(row, captured_at=captured, sha256=data.digest(row))
                for c, row in rows.items()
                if row['low'] <= min(row['open'], row['close']) <= max(row['open'], row['close']) <= row['high']}
    except (ValueError, TypeError, KeyError, AttributeError, RuntimeError, requests.RequestException):
        return {}


def _supplement(root, day, results, book, limits, excluded, feed, *, local_only=False):
    grouped = defaultdict(list)
    for kind, rows in feed['feeds'].items():
        for tick in rows:
            grouped[str(tick.get('c'))].append((kind, tick))
    missing = set()
    for c, row in results.items():
        if row.get('events') or row.get('no_touch') or row.get('touch_only'):
            continue
        ref, candidates = row.get('dated_summary'), grouped[c[:6]]
        ticks = [tick for kind, tick in candidates
                 if kind in ('4','16') and str(tick.get('t')) == kind
                 and {0:'SZ',1:'SH'}.get(tick.get('m')) == c[-2:]
                 and tick.get('n') == row['name']]
        if len(ticks) != len(candidates):
            continue
        if ref and ticks and ref.get('name') == row['name']:
            try:
                seals = sorted(hhmmss(t['tm']) for t in ticks if int(t['t']) == 4)
                opens = sum(int(t['t']) == 16 for t in ticks)
                if seals:
                    row['comparison'] = dict(feed_first=seals[0], feed_last=seals[-1], feed_opens=opens,
                        differences=[k for k, v in [('first', seals[0]), ('last', seals[-1]), ('opens', opens)]
                                     if ref[k] is not None and ref[k] != v])
            except (KeyError, TypeError, ValueError):
                pass
        elif not ticks and not ref and c not in excluded and not row.get('archive_first_seal'):
            missing.add(c)
    if not missing:
        return
    bars = _bars(root, day, missing, local_only)
    for c in missing:
        row, bar = results[c], bars.get(c)
        ceiling = limits.get('ceilings', {}).get(c)
        quotes = [b['rows'][c] for b in book['batches'] if c in b['rows']]
        if not bar or not ceiling or not quotes or not row['name']:
            continue
        high = bar['high']
        if high > ceiling or any(
                q.get('name') != row['name'] or q.get('up_limit') != ceiling
                or not str(q.get('quote_at')).startswith(day+'T')
                or not q.get('high_so_far') or not q.get('price')
                or not 0 < q['price'] <= q['high_so_far'] <= high
                or (high < ceiling and (q.get('high_touched') or q.get('at_limit')
                                        or q.get('book_state') == 'buy_queue_at_limit'))
                for q in quotes):
            continue
        row.update(daily_high=high, up_limit=ceiling, daily_source_sha256=bar['sha256'],
                   daily_bar=bar, quote_count=len(quotes))
        if high < ceiling:
            row.update(no_touch=True)
            row.pop('gap', None)
        else:
            row.update(touch_only=True, gap='日线已触价，未核验封板及开板路径')


def _coverage(results, gaps):
    coverage = dict(verified_no_touch=sum(bool(r.get('no_touch')) for r in results.values()),
                    touch_without_verified_path=sum(bool(r.get('touch_only')) for r in results.values()),
                    independently_date_checked_paths=sum(r.get('date_checked_path') is True for r in results.values()),
                    selected=len(results), dated_summaries=sum(bool(r['dated_summary']) for r in results.values()),
                    verified_paths=sum(r['events'] is not None for r in results.values()))
    resolved = coverage['independently_date_checked_paths'] + coverage['verified_no_touch']
    status = 'partial'
    if not coverage['dated_summaries'] and not resolved:
        status = 'source_failed'
    elif resolved == len(results) and not gaps:
        status = 'complete'
    return status, coverage


def recheck_local(conn, root, day, actor, old):
    from copy import deepcopy
    if (old.get('schema') != 'course-board-events-v1' or old.get('verification_version') != 2
            or old.get('trade_date') != day or old['raw_feed']['trade_date'] != day):
        raise ValueError('缺少可复核的同日原档')
    raw, post = data.archive(conn, day)
    base = root/'data/reports/limit-up-orderbook'
    book = _read(base/(day+'.json'), day)
    limits = _read(base/'references'/(day+'.json'), day)
    sample = {c:r['name'] for b in book['batches'] for c,r in b['rows'].items()}
    for batch in book['batches']:
        for c in batch.get('fixed_members', {}):
            sample.setdefault(c, None)
    if old['post'] != post or sample != {c:r['name'] for c,r in old['stocks'].items()} or not limits:
        raise ValueError('原盘后批次、盘口样本或限价依据不符')
    excluded = set(old['dated_rows']) | {r['code'] for r in data.limit_rows(raw, day)}
    excluded.update(r['code'] for r in (raw.get('broken_board_pool') or {}).get('stocks', []))
    result = deepcopy(old)
    _supplement(root, day, result['stocks'], book, limits, excluded, old['raw_feed'], local_only=True)
    result['status'], result['coverage'] = _coverage(result['stocks'], old['gaps'])
    if result != old:
        result['local_recheck'] = dict(input_by=actor, checked_at=datetime.now(data.TZ).isoformat(),
            previous_sha256=data.digest(old), book_sha256=data.digest(book), limits_sha256=data.digest(limits))
    return result


def build(conn, root, day, actor, feed):
    raw, post = data.archive(conn, day)
    book = _read(root/'data/reports/limit-up-orderbook'/(day+'.json'), day)
    limits = _read(root/'data/reports/limit-up-orderbook/references'/(day+'.json'),day)
    sample = {c:r['name'] for b in book.get('batches',[]) for c,r in b['rows'].items()}
    for batch in book.get('batches',[]):
        for code in batch.get('fixed_members',{}):
            sample.setdefault(code,None)
    dated, gaps = dated_lists(day)
    # 已归档日榜独立确认身份、首封和收盘状态；冲突不发布事件。
    sealed = {r['code']:r for r in data.limit_rows(raw, day)}
    broken = raw.get('broken_board_pool') or {}
    opened = {r['code']:r for r in broken.get('stocks',[]) if broken.get('trade_date') == day and broken.get('status') == 'complete'}
    usable = {}
    for c,r in dated.items():
        try:
            if r['closing_state'] == 'U':
                other = sealed[c]
                first, last = hhmmss(other['first_time']), hhmmss(other['last_time'])
                agrees = first == r['first'] and last == r['last']
            else:
                other = opened[c]
                agrees = other['first_seal_time'] == r['first'] and other['break_times'] == r['opens']
            if agrees and other['name'] == r['name']:
                usable[c] = r
        except (KeyError, ValueError, TypeError):
            continue
    results, anchors = analyze(feed, usable, sample, limits.get('ceilings',{}))
    for c,r in results.items():
        if r['dated_summary'] or c not in sealed and c not in opened:
            continue
        source = sealed.get(c) or opened[c]
        try:
            r['archive_first_seal'] = hhmmss(source['first_time']) if c in sealed else source['first_seal_time']
            if c in sealed:
                r['archive_last_seal'] = hhmmss(source['last_time'])
        except (ValueError, KeyError):
            pass
    _supplement(root, day, results, book, limits, set(sealed) | set(opened) | set(dated), feed)
    opened_paths = {c:[e for e in r['events'] if e['event']=='开板'] for c,r in results.items() if r['events']}
    def corroborate(c):
        return c, dated_open_checks(c,day,opened_paths[c],limits['ceilings'][c])
    with ThreadPoolExecutor(max_workers=4) as pool:
        for c,proof in pool.map(corroborate, opened_paths):
            results[c]['open_time_check'] = proof
            results[c]['date_checked_path'] = (proof['status'] == 'not_applicable' or proof['status']=='checked' and
                all(x['exact_price_in_minute'] and x['below_limit_in_minute'] for x in proof['checks']))
    status, coverage = _coverage(results, gaps + feed['gaps'])
    return dict(schema='course-board-events-v1',trade_date=day,input_by=actor,status=status,
                checked_at=datetime.now(data.TZ).isoformat(), coverage=coverage, stocks=results,
                gaps=gaps+feed['gaps'], day_anchors=anchors, post=post, raw_feed=feed, dated_source='tushare:limit_list_d',
                dated_rows=dated, verification_version=2)


def dated_open_checks(code, day, items, ceiling):
    """异动16不带日期；用指定日交易明细核到同证券、分钟及价，秒数仍归属东财。"""
    from pytdx.hq import TdxHq_API
    from providers.tdx_provider import _DEFAULT_SERVERS, patch_tdx_hq_api_setup
    needed = {e['time'][:5] for e in items}
    if not needed:
        return dict(status='not_applicable', checks=[])
    if not re.fullmatch(r'\d{6}\.(SZ|SH)', code):
        return dict(status='unsupported_market',checks=[])
    for host,port in sorted(_DEFAULT_SERVERS,key=lambda n:n[0]!='103.251.85.94')[:3]:
        api = patch_tdx_hq_api_setup(TdxHq_API(raise_exception=True))
        try:
            if not api.connect(host,port,time_out=3):
                continue
            prices = defaultdict(set)
            for page in range(32):
                ticks = api.get_history_transaction_data(int(code.endswith('.SH')),code[:6],500*page,500,
                                                         int(day.replace('-','')))
                if not isinstance(ticks,list):
                    raise ValueError('无日期分笔回包')
                for row in ticks:
                    if row['time'] in needed and row['buyorsell'] in (0,1,2) and row['vol'] > 0:
                        prices[row['time']].add(row['price'])
                if len(ticks)<500 or ticks[0]['time'] < min(needed):
                    break
            checks=[]
            for e in items:
                observed = prices[e['time'][:5]]
                price = e['feed_price']
                checks.append(dict(time=e['time'],feed_price=price, exact_price_in_minute=price in observed,
                                   below_limit_in_minute=any(v<ceiling for v in observed)))
            return dict(status='checked',source='tdx:history_transaction', trade_date=day, code=code,
                        host=host, acquired_at=datetime.now(data.TZ).isoformat(),checks=checks)
        except Exception:
            continue
        finally:
            api.disconnect()
    return dict(status='source_failed',checks=[])
