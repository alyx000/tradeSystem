from datetime import datetime
import struct

import pytest

from services import course_auction_ticks as auction
from services import course_board_events as board
from services import theme_intraday_breadth as breadth
from analyzers.tracked_theme_members import _requests,theme_table


def test_auction_direction_large_signed_value_and_exclude_closing():
    pack=lambda minute,price,matched,unmatched,second: struct.pack('<HfIiBB',minute,price,matched,unmatched,0,second)
    body = struct.pack('<H',3)+pack(555,12.5,12,109912,0)+pack(561,12,21,-99022,3)+pack(899,11,1,0,0)
    result = auction.AuctionSeries(None).parseResponse(body)
    assert [(r['time'],r['unmatched_side'],r['unmatched_signed_lots']) for r in result]==[
        ('09:15:00','buy',109912),('09:21:03','sell',-99022)]
    with pytest.raises(ValueError):
        auction.AuctionSeries(None).parseResponse(body[:-1])


@pytest.mark.parametrize('code,price,lots,raw,shares',[('000158.SZ',23.32,156848,'0930 23.32 156848 365769536.00',15684800),
    ('688030.SH',21,15000,'0930 21.00 1499953 31499013.00',1499953)])
def test_crosscheck_same_day_print_preserves_odd_shares(monkeypatch,code,price,lots,raw,shares):
    day='2026-12-04'
    symbol=code[-2:].lower()+code[:6]
    class Reply:
        def raise_for_status(self): pass
        def json(self): return dict(code=0,data={symbol:dict(data=[dict(date='20261204',data=[raw])])})
    monkeypatch.setattr(auction.requests,'get',lambda *a,**k:Reply())
    assert auction.verify_amount(code,day,dict(price=price,lots=lots))['volume_shares']==shares
    with pytest.raises(ValueError):auction.verify_amount(code,'2026-12-03',dict(price=price,lots=lots))
    with pytest.raises(ValueError):auction.verify_amount(code,day,dict(price=price+.1,lots=lots))


def test_auction_process_refuses_historical_realtime(tmp_path):
    from services.course_opening_auction import live_process
    result=live_process('2026-12-04','09:20','USER',root=tmp_path,now=datetime.fromisoformat('2026-12-05T09:20:00+08:00'))
    assert result['status']=='skipped' and not list(tmp_path.iterdir())


def test_dated_board_order_and_rejection_on_same_second_or_wrong_count():
    name='例股'
    ref=dict(name=name,first='09:42:09',last='10:38:27',opens=1,closing_state='U')
    rows=[dict(tm=t,n=name,t=k,i=str(price)) for t,k,price in [(94209,4,14.17),(103821,16,14.04),(103827,4,14.17)]]
    assert [e['event'] for e in board.timeline(rows[::-1],ref,14.17)]==['首次封板','开板','回封']
    for bad in [rows[:2],rows+[rows[1]],[rows[0],dict(rows[1],tm=103827),rows[2]]]:
        with pytest.raises(ValueError): board.timeline(bad,ref,14.17)
    assert board.hhmmss('92501')=='09:25:01'


def test_composite_theme_keeps_named_table_and_respects_explicit_empty():
    body='#### 7）题材分组（核心锚）\n| 题材主线 | 连板 / 涨停核心 | 大成交领涨 |\n| **1. 甲／乙** | 某个股 | 另一例股 |'
    entry=dict(raw='',sections={'次日具体条件':'','固定对象跨日反馈':body})
    assert theme_table(entry)[0]['label']=='甲／乙'
    requests,basis=_requests(entry)
    assert [r['requested'] for r in requests]==['甲','乙'] and basis=='handwritten_theme_table'
    assert _requests(dict(entry,raw='次日跟踪题材：无'))[0]==[]


def test_price_at_limit_and_checked_queue_have_independent_coverage():
    code='300001.SZ'
    m={code:'例股'}
    q={'stocks':{code:dict(price=12.,pre_close=10.,quote_at='09:32:01')}}
    current={code:dict(quote_at='09:32:01',buy_queue_amount_yuan=100,up_limit=12.)}
    r=breadth.board_width(m,q,{code:12.},current)['20']
    assert r['at_limit']==r['confirmed_queue']==[code]
    current[code]['buy_queue_amount_yuan'] = 0
    assert not breadth.board_width(m,q,{code:12.},current)['20']['confirmed_queue']
    r=breadth.board_width(m,q,{code:12.},{})['20']
    assert r['queue_unknown_at_limit']==[code] and not r['confirmed_queue']
    assert breadth.board_width(m,q,{code:11.},{})['20']['verified']==0


def test_live_auction_filters_by_time_received_and_reuses_frozen_selection(tmp_path, monkeypatch):
    from services import course_opening_auction as service
    from services.intraday_events.limit_down_book import _read
    day = '2026-12-04'
    code = '000158.SZ'
    class Connection:
        def close(self):
            pass
    monkeypatch.setattr(service, 'get_readonly_connection', Connection)
    monkeypatch.setattr(service.data, 'calendar', lambda conn, d: {'is_open': True})
    roster = dict(members=[dict(code=code)])
    roster['sha256'] = service.data.digest(roster)
    monkeypatch.setattr(service, 'select', lambda *args: roster)
    def load(d, symbols, *, process_only):
        assert symbols == {code} and process_only
        return {code: dict(code=code, trade_date=d, received_at=d+'T09:20:04+08:00',
                           host='source', points=[dict(time=t,virtual_price=12,matched_lots=2,unmatched_signed_lots=-3)
                             for t in ('09:19:59','09:20:01','09:20:08')])}
    now = datetime.fromisoformat(day+'T09:20:01+08:00')
    assert service.live_process(day,'09:20','USER',root=tmp_path,now=now,loader=load)['status'] == 'complete'
    saved = _read(tmp_path/'live'/day/'0920.json',day)
    assert saved['observations'][code]['points'] == [dict(time='09:20:01',virtual_price=12,matched_lots=2,unmatched_signed_lots=-3)]
    assert service.live_process(day,'09:20','USER',root=tmp_path,now=now,loader=None)['status'] == 'complete'


def test_theme_replay_preserves_previously_verified_event_evidence(tmp_path, monkeypatch):
    from services import course_theme_minutes as minutes
    from services.intraday_events.limit_down_book import _read, _write
    day = '2026-12-04'
    root = tmp_path/'data'/'reports'/'theme-intraday-breadth'/'minutes'
    target = root/(day+'.json')
    source = 'a'*64
    example = dict(time=day+' 13:02:00',boards={'10':dict(sealed_by_event_path=['000001.SZ'])})
    old = dict(trade_date=day,roster_sha256=source,groups={'甲':[example]},stocks={},coverage={},
               limits_source_sha256=source,event_source_sha256=source)
    _write(target,old)
    monkeypatch.setattr(minutes,'_local_contexts',lambda *args: ({},[]))
    result = minutes.capture(None,tmp_path,day,'USER',dict(sha256=source,groups={}))
    assert result['status'] == 'fallback_preserved' and _read(target,day) == old
    receipt = _read(target.with_suffix('.last-attempt.json'),day)
    assert receipt['lost_confirmed_points'] == 1 and len(receipt['missing_sources']) == 2


def test_auction_disconnect_failure_preserves_per_stock_results_and_other_nodes(monkeypatch):
    from threading import local
    from unittest.mock import Mock
    from pytdx.errors import TdxConnectionError

    state = local()
    def api_factory(**kwargs):
        client = Mock()
        client.connect.return_value = True
        client.client = state
        client.disconnect.side_effect = TdxConnectionError("disconnect err")
        return client

    monkeypatch.setattr(auction, "TdxHq_API", api_factory)
    monkeypatch.setattr(auction, "_DEFAULT_SERVERS", [("one",1),("two",2)])
    def request(self, market, code, day):
        if code == '600001':
            raise TdxConnectionError("unavailable")
        return [dict(time="09:20:00")]
    monkeypatch.setattr(auction.AuctionSeries, 'request', request)
    day = '2026-12-03'
    results = auction.collect(day,['600001.SH','600002.SH'],process_only=True)
    failed, good = results["600001.SH"], results["600002.SH"]
    assert failed["points"] == [] and len(failed["failed_attempts"]) == 4
    assert good["points"] == [dict(time="09:20:00")] and good['received_at']
    assert good['failed_attempts'][0]['phase'] == 'disconnect'


def test_compound_theme_table_never_creates_broken_names():
    def requests(label):
        body = ('#### 9）题材分组（核心锚）\n| 题材主线 | 连板 / 涨停核心 | 大成交领涨 |\n'
                f'| **1. {label}** | 某个股 | 另一例股 |')
        entry = dict(raw='', sections={'次日具体条件':'', '固定对象跨日反馈':body})
        return [r['requested'] for r in _requests(entry)[0]]
    assert requests('消费（黄酒／旅游／水产）＋其他') == ['消费', '黄酒', '旅游', '水产', '其他']
    assert requests('共封装光学(CPO)／甲') == ['共封装光学(CPO)', '甲']
    assert requests('消费（黄酒/旅游') == ['消费（黄酒/旅游']
    assert requests('消费（主力强/需回看！）') == ['消费（主力强/需回看！）']


@pytest.mark.parametrize('high,outcome', [(9.8, 'no_touch'), (10, 'touch_only'), (10.1, None), (9.3, None)])
def test_board_local_recheck_preserves_original_and_checks_high(tmp_path, monkeypatch, high, outcome):
    day, code = '2026-12-11', '000001.SZ'
    quote = dict(name='甲', price=9.2, high_so_far=9.5, up_limit=10, quote_at=day+'T14:52:00+08:00')
    book = dict(batches=[dict(rows={code:quote})])
    old = dict(schema='course-board-events-v1', verification_version=2, trade_date=day, post='original',
               gaps=[], dated_rows={}, raw_feed=dict(trade_date=day, feeds={'4':[], '16':[]}),
               stocks={code:dict(name='甲', events=None, dated_summary=None, gap='未知')})
    monkeypatch.setattr(board.data, 'archive', lambda *_: ({}, 'original'))
    monkeypatch.setattr(board.data, 'limit_rows', lambda *_: [])
    monkeypatch.setattr(board, '_read', lambda p, d: dict(ceilings={code:10}) if 'references' in p.parts else book)
    def bars(root, date, codes, local_only):
        assert local_only and date == day and codes == {code}
        return {code:dict(high=high, sha256='sha')}
    monkeypatch.setattr(board, '_bars', bars)
    result = board.recheck_local(None, tmp_path, day, 'USER', old)
    row = result['stocks'][code]
    assert row['events'] is None and old['stocks'][code]['gap'] == '未知'
    assert row.get('no_touch', False) == (outcome == 'no_touch')
    assert row.get('touch_only', False) == (outcome == 'touch_only')
    assert result == board.recheck_local(None, tmp_path, day, 'USER', result)
    with pytest.raises(ValueError):
        board.recheck_local(None, tmp_path, day, 'USER', dict(old, post='changed'))


def test_board_seconds_or_count_conflict_never_becomes_event():
    ref = dict(name='甲', first='10:00:01', last='10:00:01', opens=1)
    rows = {'000001.SZ':dict(name='甲', events=None, dated_summary=ref)}
    feed = dict(feeds={'4':[dict(c='000001', m=0, n='甲', t=4, tm=100002)]})
    board._supplement(None, '2026-12-11', rows, {}, {}, set(), feed)
    assert rows['000001.SZ']['comparison']['differences'] == ['first', 'last', 'opens']
    assert rows['000001.SZ']['events'] is None
    rows['000001.SZ'].pop('comparison')
    feed['feeds']['4'][0]['m'] = 1
    board._supplement(None, '2026-12-11', rows, {}, {}, set(), feed)
    assert 'comparison' not in rows['000001.SZ']


def test_board_cache_not_ready_limits_daily_to_requested_day(tmp_path, monkeypatch):
    from types import SimpleNamespace
    calls = []
    def query(self, name, **kw):
        calls.append((name, kw['trade_date']))
        return SimpleNamespace(to_dict=lambda _: [
            dict(ts_code=code, trade_date=d, open=1, high=2, low=1, close=2, vol=50)
            for code, d in [('A', '20261211'), ('B', '20261210'), ('C', '20261211'), ('C', '20261211')]])
    monkeypatch.setenv('TUSHARE_TOKEN', 'test')
    monkeypatch.setattr(board.TushareMirrorClient, 'query', query)
    assert not board._bars(tmp_path,'2026-12-11',set('ABC'),True)
    assert set(board._bars(tmp_path,'2026-12-11',set('ABC'),False)) == {'A'}
    assert calls == [('daily','20261211')]


@pytest.mark.parametrize('new_high,conflict', [(9.8, False), (9.9, True)])
def test_board_refresh_never_discards_rechecked_evidence(tmp_path, monkeypatch, new_high, conflict):
    from types import SimpleNamespace
    from tools import course_board_events as cli
    day = '2025-12-11'
    base = tmp_path/'data/reports/course-board-events'
    path = base/(day+'.json')
    old = dict(trade_date=day, verification_version=2, coverage={}, local_recheck=dict(input_by='USER'),
               stocks={'A':dict(no_touch=True, daily_high=9.8, up_limit=10)})
    cli._write(path, old)
    monkeypatch.setattr(cli, 'SCRIPTS', tmp_path/'scripts')
    monkeypatch.setattr(cli, 'get_readonly_connection', lambda *_: SimpleNamespace(close=lambda:None))
    monkeypatch.setattr(cli.data, 'calendar', lambda *_: dict(is_open=True, dates={day:True}))
    monkeypatch.setattr(cli, 'download_feed', lambda *_: dict(feeds={'4':[], '16':[]}))
    new = dict(old, status='complete', gaps=[], stocks={'A':dict(no_touch=True, daily_high=new_high, up_limit=10)})
    new.pop('local_recheck')
    monkeypatch.setattr(cli, 'build', lambda *_: new)
    cli.run(SimpleNamespace(input_by='USER', date=day, live_slot=None))
    assert cli._read(path, day) == (old if conflict else new)
    if conflict:
        assert cli._read(next((base/'attempts'/day).glob('*.json')),day) == new
    else:
        assert cli._read(base/'revisions'/day/(cli.data.digest(old)+'.json'),day) == old
