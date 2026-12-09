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
