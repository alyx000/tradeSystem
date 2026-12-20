import hashlib
import json
from unittest.mock import Mock

import pandas as pd
import pytest

from ingest.coverage import _payload_status
from providers.base import DataResult
from providers.tushare_provider import TushareProvider
from services.volume_concentration.collector import load_top20


def test_daily_basic_integrity_checks_real_contents():
    day = '2026-12-18'
    rows = [dict(ts_code=f"{i:06}.{ex}", trade_date="20261218", close=12)
            for ex,n in [("SZ",2904),("SH",2314),("BJ",360)] for i in range(n)]
    data = dict(biz_date=day, interface_name='daily_basic', provider='tushare:daily_basic',
                rows=rows+[rows[0]], summary=dict(row_count=len(rows)+1))
    raw = json.dumps(data)
    assert _payload_status((day, 'post_core', 'daily_basic', 'success', len(rows)+1, data['provider'],
                            raw, hashlib.sha256(raw.encode()).hexdigest())) is None


def test_duplicate_top20_cannot_survive_cache_or_refetch(monkeypatch):
    bad = [dict(code='000158.SZ')]*2
    monkeypatch.setattr('services.volume_concentration.collector.queries.get_daily_market',
                        lambda *_: dict(top_volume_stocks=bad))
    reg = Mock()
    reg.call.return_value = DataResult(data=bad, source='test')
    assert not load_top20(None, reg, '2026-12-18', 2)
    reg.call.assert_called_once()


@pytest.mark.parametrize('api', ['get_daily_basic','get_market_daily_quotes','get_top_volume_stocks','get_market_breadth','get_market_daily_changes'])
def test_missing_bj_tail_even_on_consistent_second_batch(api):
    tp = TushareProvider({})
    tp.pro = Mock(_timeout=30)
    day = '20261218'
    rows = [dict(ts_code=f'{i:06d}.SZ', trade_date=day, close=1, amount=i, pct_chg=1) for i in range(5415)]
    page = rows + rows[:585]
    tp.pro.daily.side_effect = tp.pro.query.side_effect = lambda *a, offset=0, limit=6000, **k: pd.DataFrame(page[offset:offset+limit])
    names = [dict(ts_code=x['ts_code'], list_date='20250101') for x in rows]
    names.append(dict(ts_code='920999.BJ',list_date='20261218'))
    tp.get_stock_universe_as_of = Mock(return_value=DataResult(data=names,source='stock_basic'))
    tp.get_suspend_list = Mock(return_value=DataResult(data=[],source='tushare:suspend_d'))
    assert not getattr(tp, api)(day).success


def test_verified_exchange_members_and_suspensions():
    from time import monotonic
    day = '20261218'
    tp = TushareProvider({})
    codes = {f'{i:06}.{ex}' for ex,n in [('SZ',2904),('SH',2314),('BJ',360)] for i in range(n)}
    names = [dict(ts_code=c) for c in codes]
    tp.get_stock_universe_as_of = Mock(return_value=DataResult(names, 'stock_basic'))
    halt = dict(ts_code='000001.BJ', trade_date=day, suspend_type='S', suspend_timing=None)
    tp._query_records = Mock(return_value=[halt])
    deadline = monotonic()+5
    tp._check_market_members(day, codes - {'000001.BJ'}, deadline)
    tp.get_stock_universe_as_of.assert_called_once_with(day, exact_day=True, deadline=deadline)
    with pytest.raises(ValueError, match='多出1'):
        tp._check_market_members(day, codes, deadline)
    with pytest.raises(ValueError, match='BJ缺1'):
        tp._check_market_members(day, codes - {'000001.BJ','000002.BJ'}, deadline)
    with pytest.raises(ValueError, match='覆盖不足'):
        tp._check_market_members(day, {c for c in codes if not c.endswith('BJ') or int(c[:6])<197}, deadline)


def test_health_distinguishes_halts_from_missing_quotes():
    from ingest.coverage import _market_gap
    evidence = dict(daily_basic={'a'}, adj_factor={'a','b'}, regulatory_suspend={'b'})
    assert not _market_gap(evidence)
    evidence['adj_factor'].add('missing')
    assert _market_gap(evidence)
