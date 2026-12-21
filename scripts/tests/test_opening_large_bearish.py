import json
from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
import pytest

from providers.tushare_provider import TushareProvider
from tools import opening_large_bearish as scan


CODE = '002868.SZ'
DAY = '2026-12-09'


def test_select_largest_eligible_body_in_the_window():
    dates = pd.bdate_range(end='2026-12-08', periods=68).strftime('%Y-%m-%d').tolist()
    daily = pd.DataFrame({'ts_code': CODE, 'trade_date': dates, 'open': 10.0, 'close': 10.0, 'vol': 100.0})
    limits = daily[['ts_code', 'trade_date']].assign(up_limit=12.0)
    # 窗口之外有一根更大阴线，窗口内最大和较小阴线都满足前序涨停及放量。
    for index, close in ((7, 8.0), (19, 9.0), (64, 9.4)):
        limits.loc[index - 1, 'up_limit'] = 10.0
        daily.loc[index, ['close', 'vol']] = close, 250.0
    anchors, _ = scan.find_anchors(daily, limits, dates[-63:])
    assert len(anchors) == 1
    assert anchors.iloc[0]['verified']
    assert anchors.iloc[0]['trade_date'] == dates[19]
    assert anchors.iloc[0]['body'] == pytest.approx(0.10)


def test_exactly_five_percent_is_eligible():
    dates = pd.bdate_range(end='2026-12-08', periods=68).strftime('%Y-%m-%d').tolist()
    daily = pd.DataFrame({'ts_code': CODE, 'trade_date': dates, 'open': 1.40, 'close': 1.40, 'vol': 100.0})
    limits = daily[['ts_code', 'trade_date']].assign(up_limit=1.54)
    limits.loc[63, 'up_limit'] = 1.40
    daily.loc[64, ['close', 'vol']] = 1.33, 250.0
    anchors, _ = scan.find_anchors(daily, limits, dates[-63:])
    assert anchors.iloc[0]['body'] == 0.05


def seal_market(tmp_path, run, market='2026-12-18', *, status='partial', **overrides):
    folder = tmp_path / 'tgb-wide-range/runs' / run
    folder.mkdir(parents=True, exist_ok=True)
    receipt = dict(run_date=run, market_date=market, status=status, candidates=0, market_rows=1,
                   calendar_today=int(run == market), calendar_next_day=int(run != '2026-12-18'),
                   verified_at=f'{run}T20:00:00+08:00', history_calendar_complete='true')
    receipt.update(overrides)
    (folder / 'verification.txt').write_text(''.join(f'{k}={v}\n' for k, v in receipt.items()))
    (folder / 'report.md').write_text(status)
    if status != 'source_failed':
        (folder / 'candidates.csv').write_text('code,name\n')
        pd.DataFrame({'ts_code': [CODE], 'trade_date': [market], 'open': 10., 'high': 10.,
                      'close': 10., 'vol': 100., 'adj_factor': 1.}).to_pickle(folder / 'daily.pkl')
        pd.DataFrame({'ts_code': [CODE], 'list_date': ['20190101']}).to_pickle(folder / 'basic.pkl')
        pd.DataFrame({'ts_code': ['000001.SZ'], 'trade_date': [market.replace('-', '')]}).to_pickle(
            folder / 'stock_st.pkl')
    (folder / 'SHA256SUMS').write_text(''.join(
        f'{scan.sha(path.read_bytes())}  {path.name}\n' for path in folder.iterdir() if path.name != 'SHA256SUMS'))
    return folder


def test_sealed_eve_recovery_only_when_previous_market_archive_unusable(tmp_path, monkeypatch):
    monkeypatch.setattr(scan, 'REPORTS', tmp_path)
    monkeypatch.setattr(scan, 'MIN_MARKET_ROWS', 1)
    friday = seal_market(tmp_path, '2026-12-18', status='source_failed')
    seal_market(tmp_path, '2026-12-20')
    daily, _, _, audit = scan.market_archive('2026-12-21', ['2026-12-18'])
    assert daily.trade_date.tolist() == ['2026-12-18']
    assert audit['run_date'] == '2026-12-20' and audit['market_date'] == '2026-12-18'
    assert audit['status'] == 'partial' and not (friday / 'daily.pkl').exists()
    assert 'source_failed' in audit['prior_errors'][0]
    result = dict(market_archive=audit, items=[], universe=1, missing_limit_days=[])
    assert '2026-12-18 行情采用 2026-12-20' in scan.markdown('2026-12-21', result)[1]
    seal_market(tmp_path, '2026-12-18')
    assert scan.market_archive('2026-12-21', ['2026-12-18'])[-1]['run_date'] == '2026-12-18'
    (friday / 'daily.pkl').unlink()
    assert scan.market_archive('2026-12-21', ['2026-12-18'])[-1]['run_date'] == '2026-12-20'
    with pytest.raises(scan.EvidenceError, match='日线覆盖不足'):
        scan.market_archive('2026-12-21', ['2026-12-17', '2026-12-18'])


def test_adjacent_open_days_read_one_archive_with_both_calendar_flags(tmp_path, monkeypatch):
    monkeypatch.setattr(scan, 'REPORTS', tmp_path)
    monkeypatch.setattr(scan, 'MIN_MARKET_ROWS', 1)
    seal_market(tmp_path, '2026-12-17', market='2026-12-17')
    audit = scan.market_archive('2026-12-18', ['2026-12-17'])[-1]
    assert audit['run_date'] == audit['market_date'] == '2026-12-17'
    assert not audit['prior_errors']


@pytest.mark.parametrize('edits,broken', [
    ({'market': '2026-12-17'}, None), ({'verified_at': '2026-12-21T10:00:00+08:00'}, None),
    ({'calendar_today': 1}, None), ({'calendar_next_day': 0}, None),
    ({'market_rows': 2}, None), ({'history_calendar_complete': 'false'}, None),
    ({}, 'daily.pkl'), ({}, 'basic.pkl'), ({}, 'stock_st.pkl'), ({}, 'verification.txt'),
])
def test_reject_unverified_or_wrong_market_and_never_look_ahead(tmp_path, monkeypatch, edits, broken):
    monkeypatch.setattr(scan, 'REPORTS', tmp_path)
    monkeypatch.setattr(scan, 'MIN_MARKET_ROWS', 1)
    seal_market(tmp_path, '2026-12-17', market='2026-12-17')
    seal_market(tmp_path, '2026-12-21')
    folder = seal_market(tmp_path, '2026-12-20', **edits)
    if broken:
        (folder / broken).write_bytes(b'changed')
    with pytest.raises(scan.EvidenceError, match='2026-12-18'):
        scan.market_archive('2026-12-21', ['2026-12-18'])


def test_missing_calendar_day_is_not_silently_skipped():
    calendar = pd.date_range(end=DAY, periods=110)
    schedule = {'dates': {day.strftime('%Y-%m-%d'): int(day.weekday() < 5) for day in calendar}}
    del schedule['dates']['2026-11-15']
    with pytest.raises(scan.EvidenceError, match='交易日历不连续'):
        scan.lookback_dates(schedule, DAY)


def test_unavailable_mirror_does_not_remove_the_minute_fallback(monkeypatch):
    monkeypatch.setattr(TushareProvider, 'initialize', lambda self: False)
    source = scan.MarketSource(require_primary=False)
    with pytest.raises(scan.EvidenceError, match='Tushare初始化失败'):
        scan.MarketSource()
    rows = [{'ts_code': CODE, 'trade_time': f'{DAY} 09:{minute}:00',
             'open': 5.81, 'high': 5.81, 'low': 5.81, 'close': 5.81,
             'vol': 100, 'amount': 581} for minute in range(31, 41)]
    source.sina = SimpleNamespace(get_stock_minutes=lambda *_: SimpleNamespace(
        success=True, source='sina:fixture', data=rows, note=None))
    result = source.minutes(CODE, DAY, '09:40', 'historical')
    assert result['source'] == 'sina:fixture'
    assert result['attempts'][0]['source'] == 'tushare:stk_mins'


@pytest.mark.parametrize('minute,close,volume,status', [
    ('09:40', 5.81, 100, 'hit'),
    ('09:40', 5.80, 100, 'below'),
    ('09:40', 5.81, 0, 'no_trade'),
    ('09:41', 5.81, 100, 'minute_missing'),
])
def test_only_the_exact_traded_cutoff_can_trigger(monkeypatch, minute, close, volume, status):
    read_minutes = Mock(return_value={
        'source': 'fixture:1min',
        'rows': [{'time': f'{DAY} {minute}:00', 'close': close, 'vol': volume}],
    })
    monkeypatch.setattr(scan.MINUTE_SOURCES, 'source', SimpleNamespace(minutes=read_minutes), raising=False)
    result = scan.collect_minute(DAY, {'code': CODE, 'upper': 5.80}, 'historical')
    assert result['status'] == status
    read_minutes.assert_called_once_with(CODE, DAY, '09:40', 'historical',
                                         keep_partial=True, realtime_diagnostic=True)


@pytest.mark.parametrize('delivered,expected', [(True, 'sent'), (False, 'unconfirmed')])
def test_delivery_persists_result_and_deduplicates(monkeypatch, tmp_path, delivered, expected):
    monkeypatch.setattr(scan, 'DESTINATION', tmp_path)
    pusher = Mock()
    pusher.initialize.return_value = True
    pusher.send_markdown.return_value = delivered
    monkeypatch.setattr(scan, 'DingTalkPusher', Mock(return_value=pusher))
    for _ in range(2):
        assert scan.send(DAY, 'test', {}, '标题', '正文') == int(not delivered)
    pusher.send_markdown.assert_called_once_with('标题', '正文')
    report = (tmp_path / DAY / 'report.md').read_bytes()
    receipt = json.loads((tmp_path / DAY / 'delivery.json').read_bytes())
    assert receipt['sha256'] == scan.sha(report)
    assert receipt['status'] == expected
