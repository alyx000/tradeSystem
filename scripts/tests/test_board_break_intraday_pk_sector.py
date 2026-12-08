"""盘中板块 PK 的时间、行情、冻结成分、缺口及同股剔除口径。"""
import hashlib
import json

import pytest

from services.board_break_intraday import pk_sector as sector
from services.board_break_intraday.data import digest


DAY = '2026-11-27'
PREV = '2026-11-26'
CODES = ['600001.SH', '600002.SH', '600003.SH', '600004.SH', '600005.SH']


def evidence(stage='tail'):
    return dict(stage=stage, date=DAY, previous_trade_day=PREV,
                cutoff=DAY + 'T' + {'tail': '14:50', 'open-review-5m': '09:35', 'open-review': '09:40'}[stage] + ':00+08:00',
                candidates=[dict(code=CODES[0]), dict(code=CODES[3])])


def report(root, hour='14:46:36', *, mutate=None, legacy=False):
    captured = DAY + 'T' + hour + '+08:00'
    mapping = dict(zip(CODES, ['化工', '化工', '化工', '出版', '出版']))
    raw_map = {c: {'sw_l2': v} for c, v in mapping.items()}
    catalog = [dict(ts_code=c, name='样本'+c[:6]) for c in CODES]
    context = dict(trade_date=DAY, previous_date=PREV, frozen_at=DAY+'T09:30:00+08:00',
                   universe=CODES[:], industry_map=mapping, sources={
                       'industry': dict(mapping=raw_map, source='tushare:index_member_all', sha256=digest(raw_map)),
                       'universe': dict(rows=catalog, source='tushare:stock_basic', sha256=digest(catalog))})
    raw, stocks = [], {}
    for code, price, first in zip(CODES, [110, 99, 103, 101, 100], [109, 98, 100, 102, 102]):
        change = price - 100
        raw.append(dict(code=code, quote_date=DAY, quote_time=hour, price=price,
                        open=first, pre_close=100, pct_chg=change))
        stocks[code] = dict(price=price, quote_at=captured, pct_chg=change)
    snap = dict(trade_date=DAY, captured_at=captured, source='sina', interval_minutes=10,
                expected=len(CODES), valid=len(stocks), stocks=stocks, raw_rows=raw)
    r = dict(schema='intraday-events-v1', status='partial', trade_date=DAY, input_by='USER',
             captured_at=captured, context=context, snapshot=snap)
    if mutate:
        mutate(r)
    snap.update(raw_sha256=digest(raw), context_sha256=digest(context))
    folder = root / DAY / hour.replace(':', '')
    folder.mkdir(parents=True)
    path = folder / 'report.json'
    content = json.dumps(r, sort_keys=True, indent=2).encode()
    path.write_bytes(content)
    receipt = dict(batch=folder.name, trade_date=DAY, input_by='USER', sha256=hashlib.sha256(content).hexdigest())
    if not legacy:
        receipt['captured_at'] = captured
    (folder/'receipt.json').write_text(json.dumps(receipt))
    return path


def test_latest_past_snapshot_bound_to_actual_capture_and_excludes_self(tmp_path):
    report(tmp_path, '14:40:00')
    archive = report(tmp_path, legacy=True)
    report(tmp_path, '14:54:00')
    r = sector.load_sector(evidence(), root=tmp_path)
    assert r['status'] == 'complete' and r['path'] == str(archive)
    assert r['archive_status'] == 'partial' and r['valid'] == r['expected'] == 5
    assert r['captured_at'] == DAY+'T14:46:36+08:00'
    a, b = (r['by_code'][CODES[i]] for i in (0, 3))
    assert a['peer_count'] == 2 and a['median_pct'] == pytest.approx(1) and a['up_pct'] == 50
    assert b['median_lower'] == b['median_upper'] == b['up_pct'] == 0


@pytest.mark.parametrize('stage,after_cutoff', [('open-review-5m', '09:35:01'), ('open-review', '09:40:01')])
def test_open_is_since_today_open_and_no_later_than_cutoff(tmp_path, stage, after_cutoff):
    path = report(tmp_path, '09:32:05')
    future = report(tmp_path, after_cutoff)
    r = sector.load_sector(evidence(stage), root=tmp_path)
    a, b = (r['by_code'][CODES[i]] for i in (0, 3))
    assert r['path'] == str(path) and r['basis'] == '同日开盘至板块快照'
    assert a['up_pct'] == 100 and a['median_pct'] == pytest.approx((100/98+3)/2)
    assert b['median_pct'] == pytest.approx((100/102-1)*100)
    assert sector.load_sector(evidence(stage), root=tmp_path, report_path=future)['status'] == 'unavailable'


def test_missing_open_and_preauction_quotes_bounded_never_replaced_by_preclose(tmp_path):
    def missing(r):
        rows = r['snapshot']['raw_rows']
        rows[1].pop('open')
        rows[4]['quote_time'] = '09:29:50'
        r['snapshot']['stocks'][CODES[4]]['quote_at'] = DAY+'T09:29:50+08:00'

    report(tmp_path, '09:30:30', mutate=missing)
    r = sector.load_sector(evidence('open-review'), root=tmp_path)
    a, b = (r['by_code'][CODES[i]] for i in (0, 3))
    assert r['status'] == 'partial' and r['valid'] == 3
    assert a['status'] == 'bounded' and a['peer_count'] == 1 and a['missing_count'] == 1
    assert a['up_pct_lower'] == 50 and a['up_pct_upper'] == 100
    assert a['median_lower'] is None and a['median_upper'] is None
    assert b['status'] == 'unavailable'


@pytest.mark.parametrize('mutation', ['context_date', 'frozen_late', 'mapping', 'universe',
                                      'duplicate', 'wrong_count', 'receipt_hash'])
def test_invalid_bound_snapshot_has_no_sector_vote(tmp_path, mutation):
    def corrupt(r):
        ctx, snap = r['context'], r['snapshot']
        if mutation == 'context_date':
            ctx['trade_date'] = PREV
        elif mutation == 'frozen_late':
            ctx['frozen_at'] = DAY+'T14:49:00+08:00'
        elif mutation == 'mapping':
            ctx['industry_map'][CODES[0]] = '别的行业'
        elif mutation == 'universe':
            ctx['universe'].pop()
        elif mutation == 'duplicate':
            snap['raw_rows'].append(snap['raw_rows'][0])
        elif mutation == 'wrong_count':
            snap['valid'] = 1
    archive = report(tmp_path, mutate=corrupt)
    if mutation == 'receipt_hash':
        archive.write_bytes(archive.read_bytes()+b' ')
    r = sector.load_sector(evidence(), root=tmp_path, report_path=archive)
    assert r['status'] == 'unavailable' and not r['by_code'] and r['reason']


def test_older_snapshot_outside_cadence_cannot_decide(tmp_path):
    report(tmp_path, '14:36:59')
    assert sector.load_sector(evidence(), root=tmp_path)['status'] == 'unavailable'


def test_automatic_selection_tracks_rejected_more_recent_archive(tmp_path):
    valid = report(tmp_path, '14:42:00')
    broken = report(tmp_path, '14:45:00')
    broken.write_bytes(broken.read_bytes()+b' ')
    r = sector.load_sector(evidence(), root=tmp_path)
    assert r['path'] == str(valid) and r['captured_at'] == DAY+'T14:42:00+08:00'
    assert r['archive_warnings'] == ['采样报告哈希不符']
    pinned = sector.load_sector(evidence(), root=tmp_path, report_path=broken)
    assert pinned['status'] == 'unavailable' and pinned['by_code'] == {}


def test_unmapped_security_counts_in_both_industry_uncertainty_bounds(tmp_path):
    def unknown(r):
        ctx = r['context']
        c = CODES[2]
        del ctx['industry_map'][c]
        raw = ctx['sources']['industry']['mapping']
        del raw[c]
        ctx['sources']['industry']['sha256'] = digest(raw)
    report(tmp_path, mutate=unknown)
    r = sector.load_sector(evidence(), root=tmp_path)
    for c in (CODES[0], CODES[3]):
        group = r['by_code'][c]
        assert group['status'] == 'bounded' and group['missing_count'] == 1
        assert group['up_pct_lower'] == 0 and group['up_pct_upper'] == 50


@pytest.mark.parametrize('declared,accepted', [([CODES[2]], True), ([], False), ([CODES[1]], False)])
def test_disabled_map_requires_matching_frozen_gap(tmp_path, declared, accepted):
    def disable(r):
        ctx = r['context']
        src = ctx['sources']['industry']
        del src['mapping'][CODES[2]]
        src['sha256'] = digest(src['mapping'])
        ctx.update(industry_map={}, unmapped_codes=declared)
    report(tmp_path, mutate=disable)
    r = sector.load_sector(evidence(), root=tmp_path)
    if accepted:
        assert r['mapped_count'] == 4 and r['unmapped_codes'] == [CODES[2]]
        assert all(v['status'] == 'bounded' and v['missing_count'] == 1 for v in r['by_code'].values())
    else:
        assert r['status'] == 'unavailable'
