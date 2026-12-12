"""按前夜点名篮子的同一分钟收盘价量重放扩散，保留个股、收盘封板与回放证据。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from statistics import median

from services.board_break_intraday import data, store
from services.course_core_minutes import (ClosedMarketSource, _check_minutes, _check_window,
                                         _local_contexts, _read as read_core)
from services.intraday_events.limit_down_book import _read, _write
from services.theme_intraday_breadth import board_width
from utils.network_env import without_standard_http_proxy


def event_evidence(groups):
    return {(group, point['time'], band, code)
            for group, points in groups.items() for point in points
            for band, width in point['boards'].items() for code in width.get('sealed_by_event_path', [])}


def capture(conn, root, day, actor, roster):
    base = root/'data/reports'
    target = base/'theme-intraday-breadth/minutes'/(day+'.json')
    sample = {k:g['members'] for k,g in roster['groups'].items()
              if g['kind'] in ('prior_named_table','named_core_and_peers')}
    codes = {c for members in sample.values() for c in members}
    with store.lock(target.parent,day), without_standard_http_proxy():
        old = _read(target,day)
        if old and old['roster_sha256'] != roster['sha256']:
            raise ValueError('分钟归档与冻结名单摘要冲突')
        core = read_core(base/'course-core-minutes'/(day+'.json'), day) or {}
        contexts, _ = _local_contexts(conn, day, codes, base/'board-break-intraday')
        limits = _read(base/'limit-up-orderbook/references'/(day+'.json'),day)
        events = _read(base/'course-board-events'/(day+'.json'),day)
        stocks, gaps = dict(old.get('stocks',{})), {}
        source_gaps = []
        if codes and not limits.get('ceilings'):
            source_gaps.append('当日涨停参考价缺失')
        if codes and not events.get('stocks'):
            source_gaps.append('当日封板路径归档缺失')
        expected_stamps = data.expected_minutes(day,'15:00')
        def one(code):
            reference = contexts[code].get('reference')
            if not reference:
                return code, None, '缺当日参考昨收或收盘价'
            try:
                block = (core.get('stocks',{}).get(code) or {}).get('minutes')
                if not block and code.endswith('.BJ'):
                    from providers.sina_provider import SinaProvider
                    raw = SinaProvider({}).get_stock_minutes(code,day)
                    if raw.success and raw.data:
                        try:
                            validated = data.normalize_minutes(raw.data,code,day,'15:00')
                        except data.EvidenceError as exc:
                            if not hasattr(exc,'partial_rows'):
                                raise
                            validated = exc.partial_rows
                        rows = validated['rows']
                        if rows and rows[-1]['time']==expected_stamps[-1]:
                            _check_window(rows,reference)
                            block=dict(validated,source=raw.source,raw_sha256=data.digest(raw.data),
                                       requested_at=datetime.now(data.TZ).isoformat())
                            return code,dict(reference=reference,bars=block),None
                if not block:
                    market = ClosedMarketSource()
                    block = market.minutes(code,day,'15:00','history',verify_rows=lambda r:_check_window(r,reference))
                _check_minutes(block,code,day)
                _check_window(block['rows'],reference)
                return code, dict(reference=reference, bars=block), None
            except (ValueError,KeyError,RuntimeError,OSError,TypeError) as exc:
                return code,None,str(exc)[:300]
        with ThreadPoolExecutor(max_workers=4) as pool:
            for c,record,error in pool.map(one,sorted(c for c in codes if len(stocks.get(c,{}).get('bars',{}).get('rows',[])) < 240)):
                if record:
                    previous = {r['time']:r for r in stocks.get(c,{}).get('bars',{}).get('rows',[])}
                    updated = {r['time']:r for r in record['bars']['rows']}
                    if all(updated.get(t)==r for t,r in previous.items()):
                        stocks[c]=record
                else:
                    gaps[c]=error
        for c,record in stocks.items():
            if len(record['bars']['rows']) < 240:
                gaps[c] = '未取得的闭合分钟：'+','.join(t[11:16] for t in record['bars']['missing'])
        stock_times = {c:{r['time']:r for r in item['bars']['rows']} for c,item in stocks.items()}
        series = {}
        for group,members in sample.items():
            points = []
            for stamp in expected_stamps:
                snapshot,amounts,changes = {},[],[]
                for c in members.keys() & stocks.keys():
                    rec = stocks[c]
                    row = stock_times[c].get(stamp)
                    if row is None:
                        continue
                    ref = rec['reference']['pre_close']
                    snapshot[c] = dict(price=row['close'],pre_close=ref,quote_at=stamp)
                    changes.append(100*(row['close']/ref-1))
                    amounts.append(row['amount'])
                bands = board_width(members,dict(stocks=snapshot),limits.get('ceilings',{}),{})
                minute = stamp[11:]
                for band in bands.values():
                    band.pop('confirmed_queue')
                    band.pop('queue_unknown_at_limit')
                    confirmed = []
                    unknown = []
                    for c in band['at_limit']:
                        entry = events.get('stocks',{}).get(c,{})
                        path = entry.get('events',[]) if entry.get('date_checked_path') else []
                        if not path:
                            unknown.append(c)
                        states = [e['event'] for e in path if e['time'] <= minute]
                        if states and states[-1] in ('首次封板','回封'):
                            confirmed.append(c)
                    band['sealed_by_event_path']=confirmed
                    band['event_path_unverified_at_limit']=unknown
                sources = sorted({stocks[c]['bars']['source'] for c in snapshot})
                comparable = not (minute == '09:31:00' and len(sources)>1)
                points.append(dict(time=stamp,expected=len(members),observed=len(snapshot),
                    up=sum(v>0 for v in changes) if changes else None,
                    median_pct=round(median(changes),3) if changes else None,
                    observed_amount_cny=round(sum(amounts),2) if amounts and comparable else None,
                    sources=sources,amount_complete=comparable and len(snapshot)==len(members),boards=bands))
            series[group]=points
        coverage=dict(groups=len(sample),expected=len(codes),complete_minutes=sum(len(x)==240 for x in stock_times.values()),
                      observed_stocks=len(stocks), bars=sum(len(x) for x in stock_times.values()))
        status = 'complete' if stocks else ('source_failed' if codes else 'empty')
        if stocks and (gaps or source_gaps or len(stocks) != len(codes)):
            status = 'partial'
        result=dict(schema='course-theme-minutes-v1',trade_date=day,input_by=actor,roster_sha256=roster['sha256'],
                    acquired_at=datetime.now(data.TZ).isoformat(),status=status,
                    coverage=coverage,stocks=stocks,groups=series,gaps=gaps,source_gaps=source_gaps,
                    event_source_sha256=data.digest(events) if events else None,
                    limits_source_sha256=data.digest(limits) if limits else None)
        lost_sources = [k for k in ('limits_source_sha256','event_source_sha256') if old.get(k) and not result[k]]
        lost_events = event_evidence(old.get('groups',{})) - event_evidence(series)
        if lost_sources or lost_events:
            receipt = dict(trade_date=day,input_by=actor,status='fallback_preserved',
                           attempted_at=result['acquired_at'],archived_sha256=data.digest(old),
                           missing_sources=lost_sources, lost_confirmed_points=len(lost_events),gaps=source_gaps)
            _write(target.with_suffix('.last-attempt.json'), receipt)
            return dict(status=receipt['status'],coverage=old['coverage'],gaps=source_gaps,path=str(target))
        _write(target,result)
        return dict(status=result['status'],coverage=coverage,gaps=gaps,path=str(target))
