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
    assert anchors.iloc[0]['limit_lag'] == 1
    assert anchors.iloc[0]['volume_ratio'] == 2.5


def test_missing_larger_yin_evidence_cannot_fall_back_to_smaller_anchor():
    dates = pd.bdate_range(end='2026-12-08', periods=68).strftime('%Y-%m-%d').tolist()
    daily = pd.DataFrame({'ts_code': CODE, 'trade_date': dates, 'open': 10., 'close': 10., 'vol': 100.})
    limits = daily[['ts_code', 'trade_date']].assign(up_limit=12.)
    limits.loc[20, 'up_limit'] = limits.loc[40, 'up_limit'] = 10.
    daily.loc[21, ['close', 'vol']] = 9.1, 200.
    daily.loc[42, ['close', 'vol']] = 9., 200.
    anchors, _ = scan.find_anchors(daily, limits, dates[-63:])
    assert anchors.iloc[0]['limit_lag'] == 2
    daily.loc[39, 'vol'] = 0  # 量能基准缺口不能降低五日均量
    anchors, _ = scan.find_anchors(daily, limits, dates[-63:])
    assert anchors.iloc[0]['trade_date'] == dates[42] and not anchors.iloc[0]['verified']


def test_exactly_five_percent_is_eligible():
    dates = pd.bdate_range(end='2026-12-08', periods=68).strftime('%Y-%m-%d').tolist()
    daily = pd.DataFrame({'ts_code': CODE, 'trade_date': dates, 'open': 1.40, 'close': 1.40, 'vol': 100.0})
    limits = daily[['ts_code', 'trade_date']].assign(up_limit=1.54)
    limits.loc[63, 'up_limit'] = 1.40
    daily.loc[64, ['close', 'vol']] = 1.33, 250.0
    anchors, _ = scan.find_anchors(daily, limits, dates[-63:])
    assert anchors.iloc[0]['body'] == 0.05


def test_pre_listing_and_proven_suspension_are_not_missing_quotes():
    dates = pd.bdate_range(end='2026-12-08', periods=68).strftime('%Y-%m-%d').tolist()
    daily = pd.DataFrame({'ts_code': CODE, 'trade_date': dates, 'open': 10., 'close': 10., 'vol': 100.})
    limits = daily[['ts_code', 'trade_date']].assign(up_limit=12.)
    daily.loc[45, ['close', 'vol']] = 9.2, 200.
    gap = daily.drop(44)
    anchors, _ = scan.find_anchors(gap, limits, dates[-63:])
    assert not anchors.iloc[0]['verified']
    anchors, _ = scan.find_anchors(gap, limits, dates[-63:], suspended={(CODE, dates[44])})
    assert anchors.empty
    anchors, _ = scan.find_anchors(daily.iloc[44:], limits, dates[-63:], listings={CODE: dates[44]})
    assert anchors.empty
    limits.loc[43, 'up_limit'] = 10.
    anchors, _ = scan.find_anchors(gap, limits, dates[-63:], suspended={(CODE, dates[44])})
    assert anchors.iloc[0]['verified'] and anchors.iloc[0]['limit_lag'] == 2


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


def test_missing_the_only_possible_anchor_prevents_a_complete_zero(monkeypatch, tmp_path):
    dates = pd.bdate_range(end='2026-12-08', periods=70).strftime('%Y-%m-%d').tolist()
    other, ipo = '000001.SZ', '000002.SZ'
    daily = pd.concat([pd.DataFrame({'ts_code': c, 'trade_date': dates, 'open': 10., 'high': 10.,
                                     'close': 10., 'adj_factor': 1., 'vol': 100.}) for c in (CODE, other)])
    limits = daily[['ts_code', 'trade_date']].assign(up_limit=12.)
    limits.loc[(limits.ts_code == CODE) & (limits.trade_date == dates[19]), 'up_limit'] = 10.
    absent = (daily.ts_code == CODE) & (daily.trade_date == dates[20])
    frames = {
        'daily.pkl': daily[~absent],
        'basic.pkl': pd.DataFrame({'ts_code': [CODE, other], 'list_date': ['20190102'] * 2}),
    }
    monkeypatch.setattr(scan, 'MIN_MARKET_ROWS', 1)
    monkeypatch.setattr(scan, 'REPORTS', tmp_path)
    monkeypatch.setattr(scan, 'market_archive', lambda *_: (
        frames['daily.pkl'], frames['basic.pkl'], set(), {'run_date': dates[-1], 'market_date': dates[-1]}))
    monkeypatch.setattr(scan, 'historical_limits', lambda _: (limits, []))
    suspensions = set()
    monkeypatch.setattr(scan, 'historical_suspensions', lambda _: suspensions)
    quotes = [{'code': c, 'name': '测试', 'quote_date': DAY, 'pre_close': 10.} for c in (CODE, other, ipo)]
    snapshot = {
        'snapshot': {'raw_rows': quotes, 'valid': 3, 'stocks': [CODE, other, ipo]},
        'context': {'sources': {
            'industry': {'mapping': {}},
            'universe': {'rows': [{'ts_code': ipo, 'list_date': '20261209'}]},
        }},
    }
    monkeypatch.setattr(scan, 'opening_snapshot', lambda *_: snapshot)
    result = scan.replay(DAY, None, dates, 'historical')
    assert result['status'] == 'partial' and len(result['items']) == 1
    unknown, = result['items']
    assert unknown['code'] == CODE and unknown['status'] == 'anchor_unknown'
    assert unknown['missing_days'] == [dates[20]]
    assert '不能确认无命中' in scan.markdown(DAY, result)[1]
    suspensions.add((CODE, dates[20]))
    result = scan.replay(DAY, None, dates, 'historical')
    assert result['status'] == 'complete' and not result['items']
    frames['daily.pkl'] = daily.copy()
    conflict = scan.replay(DAY, None, dates, 'historical')
    assert conflict['status'] == 'partial'
    assert conflict['items'][0]['conflicting_suspensions'] == [dates[20]]
    frames['daily.pkl'].loc[absent, 'vol'] = 0
    assert scan.replay(DAY, None, dates, 'historical')['status'] == 'complete'
    suspensions.clear()
    frames['daily.pkl'].loc[absent, 'vol'] = float('nan')
    assert scan.replay(DAY, None, dates, 'historical')['status'] == 'partial'


def test_only_archived_same_day_full_suspension_explains_a_gap(monkeypatch, tmp_path):
    monkeypatch.setattr(scan, 'REPORTS', tmp_path)
    folder = tmp_path / 'volume-buildup/runs' / DAY
    folder.mkdir(parents=True)
    path = folder / f'suspensions-{DAY}.pkl'
    row = {'ts_code': CODE, 'code': CODE, 'trade_date': DAY.replace('-', ''), 'suspend_type': 'S', 'suspend_timing': None}
    for edits, valid in [({}, True), ({'suspend_timing': '09:30-10:30'}, False),
                         ({'code': '000001.SZ'}, False), ({'trade_date': '20261208'}, False)]:
        pd.DataFrame([{**row, **edits}]).to_pickle(path)
        report = {'date': DAY, 'source_sha256': {path.name: scan.sha(path.read_bytes())}}
        (folder / 'report.json').write_text(json.dumps(report))
        assert ((CODE, DAY) in scan.historical_suspensions([DAY])) is valid
    path.write_bytes(b'corrupt')
    assert not scan.historical_suspensions([DAY])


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


def test_minute_path_only_counts_traded_closes_and_preserves_partial(monkeypatch):
    rows = [{'time': f'{DAY} 09:{minute}:00', 'close': 10.1 if minute in (32, 38, 39, 40) else 10.,
                 'high': 10.2, 'low': 9.8, 'vol': 100, 'amount': 1000} for minute in range(31, 42)]
    read = Mock(return_value={'source': 'mock', 'rows': rows})
    monkeypatch.setattr(scan.MINUTE_SOURCES, 'source', SimpleNamespace(minutes=read), raising=False)
    def collect():
        return scan.collect_minute(DAY, {'code': CODE, 'upper': 10.}, 'historical')
    hit = collect()
    assert hit['first_above'] == '09:32' and hit['above_count'] == 4 and hit['held_minutes'] == 3
    assert len(hit['minute_path']) == 10
    rows.pop(4)
    partial = collect()
    assert partial['status'] == 'hit' and partial['window_status'] == 'partial'
    assert 'held_minutes' not in partial and 'minute_path' not in partial
    rows[-2]['amount'] = 0
    assert collect()['status'] == 'minute_missing'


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


def test_live_astra_under_same_delivery_guard_and_historical_opt_in(monkeypatch, tmp_path, capsys):
    from datetime import datetime

    now = datetime.fromisoformat(DAY + "T09:42:00").replace(tzinfo=scan.TZ)
    monkeypatch.setattr(scan, "datetime", SimpleNamespace(now=lambda _: now, fromisoformat=datetime.fromisoformat))
    monkeypatch.setattr(scan, "load_dotenv", lambda *_: None)
    monkeypatch.setattr(scan, "DESTINATION", tmp_path)
    monkeypatch.setattr(scan.sqlite3, "connect", lambda *a, **kw: scan.nullcontext())
    monkeypatch.setattr(scan, "calendar", lambda *_: {"is_open": True})
    monkeypatch.setattr(scan, "lookback_dates", lambda *_: [])
    pusher = Mock()
    monkeypatch.setattr(scan, "DingTalkPusher", Mock(return_value=pusher))

    def replay(day, cutoff, dates, mode):
        return {'mode': mode, 'universe': 5000, 'missing_limit_days': [], 'items': [{
            'code': CODE, 'name': "测试", 'status': "hit", 'opening': 9, 'industry': None, 'anchor': "2026-12-02",
            'limit_lag': 1, 'limit_date': "2026-12-01", 'upper': 10, 'high': 11, 'subsequent_highest_close': 9.9,
            'volume_ratio': 1.2, 'body': 0.1, 'minute': {"close": 10.1}, 'window_status': "complete",
            'first_above': "09:31", 'held_minutes': 10, 'above_count': 10, 'minute_path': [[i, 101, 10] for i in range(1, 11)]
        }]}

    monkeypatch.setattr(scan, "replay", replay)
    request = Mock(return_value=json.dumps({"verdict": "成立", "reason": "越线后有连续成交收在上沿上方", "witness": 1}))
    monkeypatch.setattr(scan.shape_review, "request", request)
    args = ["--date", DAY, "--input-by", "USER"]
    assert scan.main(args) == 0
    request.assert_not_called()
    assert scan.main([*args, "--astra"]) == 0
    assert "历史回放" in capsys.readouterr().out and not list(tmp_path.iterdir())
    pusher.send_markdown.assert_not_called()
    for _ in range(2):
        assert scan.main(["--input-by", "launchd", "--push"]) == 0
    assert request.call_count == 2 and pusher.send_markdown.call_count == 1
    body = (tmp_path / DAY / 'report.md').read_text()
    assert "Astra 成立" in body and "待收盘" not in body and "历史回放" not in body
    assert json.loads((tmp_path / DAY / 'report.json').read_text())["astra"]["confirmed"] == 1
    with pytest.raises(SystemExit):
        scan.main([*args, "--push", "--save"])
    with pytest.raises(SystemExit):
        scan.main(["--input-by", "  ", "--save"])
    original = (tmp_path / DAY / 'report.json').read_bytes()
    assert scan.main([*args, "--save"]) == 0
    record = next((tmp_path / 'replay' / DAY).glob('*/report.json'))
    replay = json.loads(record.read_text())
    assert replay['mode'] == 'historical' and replay['input_by'] == 'USER'
    assert scan.sha(record.with_suffix('.md').read_bytes()) == replay['markdown_sha256']
    assert (tmp_path / DAY / 'report.json').read_bytes() == original
    assert request.call_count == 2 and pusher.send_markdown.call_count == 1


@pytest.mark.parametrize('review', [[], ['--astra']])
def test_minute_or_anchor_gap_returns_partial_even_if_no_api_error(monkeypatch, review):
    monkeypatch.setattr(scan, 'load_dotenv', lambda *_: None)
    monkeypatch.setattr(scan.sqlite3, 'connect', lambda *a, **kw: scan.nullcontext())
    monkeypatch.setattr(scan, 'calendar', lambda *_: {'is_open': True})
    monkeypatch.setattr(scan, 'lookback_dates', lambda *_: [])
    monkeypatch.setattr(scan, 'replay', lambda *_: {
        'mode': 'historical', 'status': 'partial', 'universe': 5000, 'missing_limit_days': [],
        'items': [{'code': CODE, 'status': 'minute_missing'}]})
    assert scan.main(['--input-by', 'USER', '--date', DAY, *review]) == 2
