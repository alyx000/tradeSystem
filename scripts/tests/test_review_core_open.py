from hashlib import sha256
import json
from pathlib import Path
import pickle
import sqlite3

import pytest

from services import review_core_open as monitor
from services.board_break_intraday.data import digest
from services.course_core_minutes import SCHEMA


DAY, PRIOR, WEEKEND = '2026-11-27', '2026-11-26', '2026-11-28'
CORE, PEER = '002242.SZ', '603321.SH'


def signed(data):
    return dict(data, sha256=digest(data))


def selection():
    return signed(dict(schema='course-intraday-universe-v1', rule_version=monitor.RULE_VERSION,
        status='partial', trade_date=DAY, as_of_date=PRIOR, cutoff_at=DAY+'T09:30:00+08:00',
        source=dict(identity=dict(date=PRIOR, generated_at=PRIOR+'T20:00:00+08:00', identity_sha256='1'*64),
                    handwritten=dict(date=PRIOR, recorded_at=PRIOR+'T23:15:00+08:00'),
                    manual_leaders=dict(date=PRIOR, updated_at=PRIOR+'T15:19:00+00:00')),
        members=[dict(code=CORE, name='示例核心', role='core', roles=['手写L1情绪核心'],
                      source_refs=['identity', 'handwritten']),
                 dict(code=PEER, name='同组其他股票', role='peer', roles=['前夜点名且同手写题材组'],
                      source_refs=['identity', 'handwritten'])],
        gaps=['同题材成员信息不完整']))


def write_archive(root, universe):
    path = root/'course-core-minutes'/(DAY+'.json')
    path.parent.mkdir(exist_ok=True, parents=True)
    result = signed(dict(schema=SCHEMA, trade_date=DAY, universe=universe))
    path.write_text(json.dumps(result))


@pytest.fixture
def source(tmp_path):
    reports = tmp_path/'data/reports'
    write_archive(reports, selection())
    db = reports.parent/'trade.db'
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE trade_calendar(date TEXT PRIMARY KEY, is_open INTEGER, exchange TEXT)')
        conn.executemany('INSERT INTO trade_calendar VALUES(?,?,"SSE")', [(PRIOR,1),(DAY,1),(WEEKEND,0)])
    return reports, db


def batch(reports, slot, *, price=10.2, opening=10.2, quote_time=None, name=None, change=None):
    at = DAY+'T'+slot+':03+08:00'
    when = quote_time or slot+':03'
    raw = dict(code=CORE, name='示例核心', open=opening, pre_close=10.0, price=price, low=min(opening, price), amount=500,
               quote_time=when, quote_date=DAY)
    stock = dict(price=price, amount=500, name='示例核心', quote_at=DAY+'T'+when+'+08:00')
    ctx = dict(trade_date=DAY, previous_date=PRIOR, universe=[CORE, PEER])
    snap = dict(trade_date=DAY, captured_at=at, interval_minutes=10, source='sina',
                stocks={CORE:stock}, raw_rows=[raw], context_sha256=digest(ctx))
    if change:
        change(snap)
    snap['raw_sha256'] = digest(snap['raw_rows'])
    report = dict(schema='intraday-events-v1', trade_date=DAY, input_by='test', status='partial',
                  context=ctx, snapshot=snap, captured_at=at)
    target = reports/'intraday-events'/DAY/(name or slot.replace(':',''))
    target.mkdir(parents=True, exist_ok=True)
    report_bytes = json.dumps(report, ensure_ascii=False).encode()
    (target/'report.json').write_bytes(report_bytes)
    (target/'receipt.json').write_text(json.dumps(dict(batch=target.name, trade_date=DAY,
                                    input_by='test', sha256=sha256(report_bytes).hexdigest())))
    return target


def daily_bar(reports, *, captured=None, sha=None, **fields):
    folder = reports/'volume-buildup'/'runs'/DAY
    target = folder/'cache'/'market.pkl'
    target.parent.mkdir(parents=True, exist_ok=True)
    row = dict(ts_code=CORE, trade_date=DAY, open=10.2, low=10.2, high=10.9, close=10.2, pre_close=10, vol=10)
    row.update(fields)
    raw = pickle.dumps([row])
    target.write_bytes(raw)
    receipt = dict(capability='get_market_daily_quotes', args=[DAY], source='tushare:daily',
                   success=True, fetched_at=captured or DAY+'T21:00:00+08:00')
    manifest = dict(date=DAY, source_sha256={str(target.resolve()): sha or sha256(raw).hexdigest()},
                    source_receipts=[receipt])
    (folder/'report.json').write_text(json.dumps(manifest))


def read(source, date=DAY):
    root, db = source
    return monitor.load(None, db, date, reports_dir=root)


def test_actual_positions_and_equality_are_limited_to_samples(source):
    reports, _ = source
    for slot, price in [('09:32',10.8), ('09:42',10.2), ('09:52',10.1), ('10:02',10.2)]:
        batch(reports, slot, price=price)
    result = read(source)
    assert result['status'] == 'partial' and len(result['rows']) == 1
    row, = result['rows']
    assert row['gain_pct'] == pytest.approx(2)
    assert (row['above'],row['equal'],row['below'],row['valid']) == (1,2,1,4)
    html, gaps = monitor.render(result, DAY)
    assert '10.20（+2.00%）' in html
    assert '09:52:03' in html and '10:02:03 回到或高于开盘价' in html and '>4/24<' in html
    assert '同组其他股票' not in html and gaps


def test_complete_equal_quotes_and_weekend_mapping(source):
    reports, _ = source
    daily_bar(reports)
    for slot in monitor.SLOTS:
        batch(reports, f'{slot//60:02d}:{slot%60:02d}')
    result = read(source, WEEKEND)
    assert result['fact_date'] == DAY and result['status'] == 'complete'
    assert result['rows'][0]['equal'] == 24
    html, gaps = monitor.render(result, WEEKEND)
    assert not gaps and DAY in html and '全天守住 1 只' in html and '各采样最新价均在开盘价或以上' in html
    assert monitor.render(result, DAY)[1]


@pytest.mark.parametrize('change', [
    lambda snap: snap.update(source='unknown'),
    lambda snap: snap['raw_rows'].append(dict(snap['raw_rows'][0])),
    lambda snap: snap['raw_rows'][0].update(open=0),
    lambda snap: snap['raw_rows'][0].update(pre_close=None),
    lambda snap: snap['stocks'][CORE].update(name='另一家公司'),
    lambda snap: snap['stocks'][CORE].update(price=999),
])
def test_invalid_quotes_are_unknown_not_below(source,change):
    batch(source[0], '10:02', change=change)
    row, = read(source)['rows']
    assert row['below'] is None and row['gain_pct'] is None and row['valid'] == 0


def test_duplicate_slots_and_stale_quotes_are_not_counted(source):
    root, _ = source
    batch(root,'10:02')
    batch(root,'10:02',name='duplicate')
    batch(root,'10:12',quote_time='10:10:32')
    batch(root,'10:22',quote_time='10:22:04')
    batch(root,'10:32',price=10.1)
    result = read(source)
    row, = result['rows']
    assert row['valid'] == row['below'] == 1 and any('同槽重复' in gap for gap in result['gaps'])


def test_conflicting_open_or_prior_close_invalidates_only_this_stock(source):
    root, _ = source
    batch(root,'10:02')
    batch(root,'10:12',opening=10.21)
    row, = read(source)['rows']
    assert row['valid'] == 0 and '冲突' in row['gap'] and row['gain_pct'] is None


@pytest.mark.parametrize('bad', ['hash','prior','future','duplicate','promoted_peer'])
def test_bad_frozen_population_fails_without_reconstruction(source, monkeypatch, bad):
    u = selection()
    u.pop('sha256')
    if bad == 'prior':
        u['as_of_date'] = DAY
    elif bad == 'future':
        u['source']['handwritten']['recorded_at'] = DAY+'T09:30:01+08:00'
    elif bad == 'duplicate':
        u['members'].append(u['members'][0])
    elif bad == 'promoted_peer':
        u['members'][1]['role'] = 'core'
    u = signed(u)
    if bad == 'hash':
        u['sha256'] = 'wrong'
    write_archive(source[0], u)
    monkeypatch.setattr(monitor,'build_universe',lambda *a, **kw: pytest.fail('损坏不能重建'))
    assert read(source)['status'] == 'source_failed'


def test_old_archive_reconstructs_from_explicit_archive_root(source, monkeypatch):
    root, _ = source
    (root/'course-core-minutes'/(DAY+'.json')).unlink()
    def from_previous(conn, day, *, archive_root):
        assert Path(archive_root) == root.parent/'handwritten-review' and day == DAY
        return selection()
    monkeypatch.setattr(monitor,'build_universe',from_previous)
    batch(root,'10:12',opening=9.8)
    result = read(source)
    assert '重建' in result['origin'] and '低开' in monitor.render(result,DAY)[0]


def test_wrong_calendar_exchange_and_receipt_hash(source):
    root, db = source
    target = batch(root,'10:02')
    (target/'report.json').write_text('changed')
    assert read(source)['rows'][0]['valid'] == 0
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE trade_calendar SET exchange='SZSE' WHERE date=?", (PRIOR,))
    assert read(source)['status'] == 'source_failed'


@pytest.mark.parametrize('field,value', [('above',2),('valid',24),('opening',10.999),('gain_pct',50)])
def test_render_recomputes_stock_results_before_display(source,field,value):
    batch(source[0],'10:02')
    payload = read(source)
    payload['rows'][0][field] = value
    html, gaps = monitor.render(payload, DAY)
    assert '逐点报价不符' in html and gaps and '<table>' not in html


def test_empty_unverified_source_does_not_claim_zero_high_opens(source):
    unverified=selection()
    unverified.pop('sha256')
    unverified.update(members=[],status='source_failed')
    write_archive(source[0],signed(unverified))
    html,gaps=monitor.render(read(source),DAY)
    assert gaps and '已核高开 0' not in html and '待核' in html


def test_intraday_low_detects_breach_missed_by_sample_prices(source):
    reports, _ = source
    for slot in ('09:32', '09:42'):
        batch(reports, slot, price=10.6, change=lambda s: s['raw_rows'][0].update(low=10.1))
    daily_bar(reports, low=10, close=10.4)
    payload = read(source)
    row, = payload['rows']
    assert row['above'] == row['valid'] == row['low_count'] == 2 and row['first_below'] is None
    assert row['first_breach_by'] == DAY+'T09:32:03+08:00'
    html, _ = monitor.render(payload, DAY)
    assert '盘中跌破后收盘收复 1 只' in html and '最迟 09:32:03 已跌破' in html and '收回开盘价（10.40）' in html


@pytest.mark.parametrize('bad', [0, None, -1, 10.3])
def test_invalid_low_keeps_price_counts(source, bad):
    batch(source[0], '09:32', price=10.1, change=lambda s: s['raw_rows'][0].update(low=bad))
    row, = read(source)['rows']
    assert row['low_count'] == 0 and row['low_gap'] and row['valid'] == row['below'] == 1
    assert row['first_breach_by'] == DAY+'T09:32:03+08:00'


def test_rising_cumulative_lows_discard_low_channel_only(source):
    reports, _ = source
    batch(reports, '09:32', price=10.8, change=lambda s: s['raw_rows'][0].update(low=10.1))
    batch(reports, '09:42', price=10.8, change=lambda s: s['raw_rows'][0].update(low=10.15))
    row, = read(source)['rows']
    assert row['above'] == 2 and row['low_count'] == 0 and row['first_breach_by'] is None
    assert '最低价回升' in row['low_gap']


def test_no_eod_after_24_good_slots_is_still_unknown(source):
    reports, _ = source
    for slot in monitor.SLOTS:
        batch(reports, f'{slot//60:02d}:{slot%60:02d}', price=10.4)
    p = read(source)
    html, gaps = monitor.render(p, DAY)
    assert p['status'] == 'partial' and gaps and '全天待核 1 只' in html and '截至 14:52:03 累计最低 10.20' in html


def test_eod_without_any_intraday_sample_keeps_valid_day_and_unknown_sample_counts(source):
    daily_bar(source[0], low=10.0, close=10.1)
    payload = read(source)
    row, = payload['rows']
    html, gaps = monitor.render(payload, DAY)
    assert row['daily_confirmed'] and row['valid'] == 0 and row['above'] is None and row['first_breach_by'] is None
    assert '跌破且收盘仍低于开盘价 1 只' in html and '日线覆盖 1/1' in html and gaps


@pytest.mark.parametrize('fields', [dict(captured=DAY+'T14:59:59+08:00'),
                                   dict(captured=WEEKEND+'T00:01:00+08:00'), dict(sha='1'*64),
                                   dict(open=10.3), dict(pre_close=9.99), dict(low=10.25),
                                   dict(low=10.18), dict(vol=0), dict(trade_date=PRIOR)])
def test_invalid_eod_receipt_identity_base_and_prices_do_not_erase_intraday(source, fields):
    reports, _ = source
    batch(reports, '09:32', price=10.4, change=lambda s: s['raw_rows'][0].update(low=10.1))
    daily_bar(reports, **fields)
    p = read(source)
    row, = p['rows']
    html, gaps = monitor.render(p, DAY)
    assert not row['daily_confirmed'] and row['above'] == row['valid'] == row['low_count'] == 1
    assert '最迟 09:32:03 已跌破' in html and '全天待核 1 只' in html and any('全天结果待核' in g for g in gaps)


def test_daily_source_later_than_fact_day_allowed_only_by_later_report(source):
    reports, _ = source
    daily_bar(reports, captured=WEEKEND+'T00:01:00+08:00')
    assert not read(source)['rows'][0]['daily_confirmed']
    assert read(source, WEEKEND)['rows'][0]['daily_confirmed']


def test_render_rejects_forged_daily_conclusions(source):
    daily_bar(source[0])
    payload = read(source)
    payload['rows'][0]['daily_confirmed'] = False
    html, gaps = monitor.render(payload, DAY)
    assert gaps and '<table>' not in html
