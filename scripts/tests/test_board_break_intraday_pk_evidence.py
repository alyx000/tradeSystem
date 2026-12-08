"""离线核验两个时点、排名输入白名单及交易日口径。"""
from copy import deepcopy

import pytest

from services.board_break_intraday import data, pk_evidence


DAY = '2026-11-30'
PRIOR = '2026-11-27'
CODE = '600100.SH'


def batch(stage='tail'):
    cutoff = {'tail': '14:50', 'open-review-5m': '09:35', 'open-review': '09:40'}[stage]
    times = data.expected_minutes(DAY, cutoff)
    raw = []
    for i, stamp in enumerate(times):
        close = round(10 + i * .001, 3)
        raw.append(dict(trade_time=stamp, ts_code=CODE, open=close, high=close+.01,
                        low=close-.01, close=close, vol=1000, amount=1000 * close))
    minute = data.normalize_minutes(raw, CODE, DAY, cutoff)
    minute.update(source='test:minute', raw_sha256=data.digest(raw))
    stock = dict(code=CODE, name='测试股', height=3, industry='测试业', reference_day=PRIOR, minute=minute,
                 limits=dict(date=DAY, source='test:pre_close', pre_close=10, up_limit=11, down_limit=9))
    result = dict(stage=stage, mode='rehearsal', date=DAY, previous_trade_day=PRIOR,
                  cutoff=f'{DAY}T{cutoff}:00+08:00', candidate_count=1, candidate_coverage=True,
                  unverified=[], candidates=[stock])
    if stage != 'tail':
        result.update(parent=dict(candidate_codes=[CODE], baseline_date='2026-11-26'),
                      close_source=dict(date=PRIOR, source='test:daily', sha256='a' * 64))
        stock['close_check'] = dict(date=PRIOR, close=10.5, limits=dict(up_limit=11.5), resealed=False)
    return result


def test_tail_rebuilds_metrics_and_projects_out_post_close_and_assessment():
    x = batch()
    first = pk_evidence.build_evidence(x)
    row = first['candidates'][0]
    assert first['baseline_date'] == PRIOR
    assert row['bar_count'] == 230 and row['pct_chg'] == pytest.approx(2.29)
    assert list(row['path']) == ['09:40','10:00','11:30','14:00','14:45','14:50']
    assert row['from_high_pct'] < 0 and row['from_low_pct'] > 0
    assert row['last_5m_pct'] == round((10.229 / 10.224 - 1) * 100, 4)
    assert row['first_high_time'] == '14:50' and row['first_low_time'] == '09:31'
    x['candidates'][0].update(price=999, pct_chg=900, close_check={'15:00': 999}, rank=1)
    x['candidates'][0]['minute']['rows'][-1]['after_close_amount'] = 1e10
    x.update(context={'market': {'date': DAY, 'close': 999}, 'handwritten': {'raw': '复盘结论'}},
             evaluation={'response': {'summary': '盘后信息'}}, selected_codes=[CODE], post_pk={CODE: 1})
    assert pk_evidence.build_evidence(x) == first


def test_open_review_uses_ten_bars_current_reference_and_original_baseline_date():
    x = batch('open-review')
    evidence = pk_evidence.build_evidence(x)
    assert evidence['baseline_date'] == '2026-11-26'
    row = evidence['candidates'][0]
    assert row['bar_count'] == 10 and list(row['path']) == ['09:31', '09:35', '09:40']
    assert row['prior_close_check']['close'] == 10.5 and row['pre_close'] == 10
    assert row['pct_chg'] == pytest.approx(.09)
    x['parent'].update(rankings=[dict(code=CODE,rank=2)], selected_codes=[])
    x['parent'].pop('baseline_date')
    x['context'] = dict(as_of=PRIOR, open_days=['2026-11-26', PRIOR])
    assert pk_evidence.build_evidence(x) == evidence


def test_five_minute_review_has_its_own_trend_and_no_later_bars():
    result = batch('open-review-5m')
    card, = pk_evidence.build_evidence(result)['candidates']
    assert card['bar_count'] == 5 and list(card['path']) == ['09:31', '09:33', '09:35']
    assert card['support_evidence']['possible_bars'] == 4
    assert card['trend_evidence']['last2_start'] == DAY + ' 09:33:00'
    assert card['last_2m_pct'] == pytest.approx(0.02)
    assert 'last_5m_pct' not in card
    result['candidates'][0]['minute']['rows'].append(
        dict(result['candidates'][0]['minute']['rows'][-1], time=DAY + ' 09:36:00'))
    with pytest.raises(data.EvidenceError, match='截止时点不符'):
        pk_evidence.build_evidence(result)


def _set_bar(bar, price, volume):
    bar.update(open=price, high=price, low=price, close=price, vol=volume, amount=volume * price)


def test_open_support_uses_only_continuous_amount_and_running_vwap():
    x = batch('open-review')
    bars = x['candidates'][0]['minute']['rows']
    for bar in bars:
        _set_bar(bar, 9.90, 0)
    _set_bar(bars[0], 10, 1_000_000)  # 首分钟可能包括竞价
    _set_bar(bars[1], 10.10, 100)
    _set_bar(bars[2], 10.20, 200)
    _set_bar(bars[3], 9.90, 300)
    _set_bar(bars[-1], 9.90, 100)
    r = pk_evidence.build_evidence(x)['candidates'][0]
    audit = r['support_evidence']
    assert audit['traded_bars'] == 4 and audit['possible_bars'] == 9
    assert audit['volume_shares'] == 700 and audit['amount_yuan'] == 7010
    assert r['above_vwap_amount_pct'] == round(2040 / 7010 * 100, 4)
    assert r['upbar_amount_pct'] == round(3050 / 7010 * 100, 4)
    assert r['trend_window_pct'] == -1 and r['last_5m_pct'] is None
    assert r['trend_from_high_pct'] == round((9.9 / 10.2 - 1) * 100, 4)
    _set_bar(bars[0], 10, 1)
    second = pk_evidence.build_evidence(x)['candidates'][0]
    assert second['support_evidence'] == audit
    assert second['above_vwap_amount_pct'] == r['above_vwap_amount_pct']


def test_tail_trend_uses_thirty_minute_high_and_regular_and_short_return_bases():
    x = batch()
    bars = x['candidates'][0]['minute']['rows']
    for bar in bars:
        _set_bar(bar, 10, 100)
    _set_bar(bars[0], 11.20, 100)
    _set_bar(bars[-31], 10.20, 100)
    _set_bar(bars[-30], 10.80, 100)
    _set_bar(bars[-6], 10.30, 100)
    _set_bar(bars[-1], 10.50, 100)
    _set_bar(bars[-2], 100, 0)
    r = pk_evidence.build_evidence(x)['candidates'][0]
    assert r['trend_evidence']['start'].endswith('14:20:00')
    assert r['trend_evidence']['high_window_start'].endswith('14:21:00')
    assert r['trend_evidence']['high'] == 10.80
    assert r['trend_window_pct'] == round((10.5 / 10.2 - 1) * 100, 4)
    assert r['trend_from_high_pct'] == round((10.5 / 10.8 - 1) * 100, 4)
    assert r['last_5m_pct'] == round((10.5 / 10.3 - 1) * 100, 4)


@pytest.mark.parametrize('problem', ['only_first_minute', 'yuan_unit_error', 'one_sided_zero'])
def test_unusable_volume_amount_never_produces_support_signals(problem):
    x = batch('open-review')
    bars = x['candidates'][0]['minute']['rows']
    if problem == 'only_first_minute':
        for b in bars[1:]:
            _set_bar(b, 10, 0)
    elif problem == 'yuan_unit_error':
        bars[-1]['amount'] *= 1000
    else:
        bars[-1]['amount'] = 0
    r = pk_evidence.build_evidence(x)['candidates'][0]
    assert r['support_evidence']['gap']
    assert r['above_vwap_amount_pct'] is None and r['upbar_amount_pct'] is None
    assert r['cutoff_vs_vwap_pct'] is None


def test_stock_support_and_trend_are_independent_of_yesterday_and_absolute_amount_scale():
    x = batch('open-review')
    one = pk_evidence.build_evidence(x)['candidates'][0]
    stock = x['candidates'][0]
    stock['limits']['pre_close'] = 10.8
    for b in stock['minute']['rows']:
        b['amount'] *= 20
        b['vol'] *= 20
    two = pk_evidence.build_evidence(x)['candidates'][0]
    assert one['pct_chg'] != two['pct_chg']
    assert one['amount_yuan'] != two['amount_yuan']
    for key in ('upbar_amount_pct', 'above_vwap_amount_pct', 'cutoff_vs_vwap_pct',
                'trend_window_pct', 'trend_from_high_pct', 'last_5m_pct'):
        assert one[key] == two[key]


def test_unverified_trade_at_interior_high_does_not_award_drawdown():
    x = batch('open-review')
    bar = x['candidates'][0]['minute']['rows'][2]
    bar.update(high=10.8, amount=0)
    r = pk_evidence.build_evidence(x)['candidates'][0]
    assert r['trend_from_high_pct'] is None and r['trend_evidence']['high_gap']
    assert r['trend_window_pct'] is not None and r['last_5m_pct'] is not None


@pytest.mark.parametrize('fault', [
    'cutoff', 'incomplete', 'future_bar', 'duplicate_bar', 'malformed_ohlc', 'other_code', 'no_source',
    'no_hash', 'bad_units', 'wrong_day', 'duplicate_candidate', 'bool_count', 'coverage', 'unverified',
    'outside_parent', 'resealed', 'inconsistent_close', 'wrong_close_day', 'no_close_source',
    'wrong_baseline_day', 'missing_baseline_day',
])
def test_bad_or_cross_stage_proof_never_produces_pk_input(fault):
    x = batch('open-review')
    stock = x['candidates'][0]
    minute = stock['minute']
    bars = minute['rows']
    if fault == 'cutoff':
        x['cutoff'] = DAY+'T14:50:00+08:00'
    elif fault == 'incomplete':
        bars.pop()
    elif fault == 'future_bar':
        bars[-1]['time'] = DAY+' 09:41:00'
    elif fault == 'duplicate_bar':
        bars[-1]['time'] = bars[-2]['time']
    elif fault == 'malformed_ohlc':
        bars[-1]['high'] = 1
    elif fault == 'other_code':
        bars[-1]['code'] = '600000.SH'
    elif fault == 'no_source':
        minute.pop('source')
    elif fault == 'no_hash':
        minute['raw_sha256'] = 'x'
    elif fault == 'bad_units':
        minute['volume_unit'] = 'lot'
    elif fault == 'wrong_day':
        stock['limits']['date'] = PRIOR
    elif fault == 'duplicate_candidate':
        x['candidates'].append(deepcopy(stock))
        x['candidate_count'] = 2
    elif fault == 'bool_count':
        x['candidate_count'] = True
    elif fault == 'coverage':
        x['candidate_coverage'] = False
    elif fault == 'unverified':
        x['unverified'] = [dict(code='600000.SH')]
    elif fault == 'outside_parent':
        x['parent']['candidate_codes'] = []
    elif fault == 'resealed':
        stock['close_check']['resealed'] = True
    elif fault == 'inconsistent_close':
        stock['close_check']['close'] = stock['close_check']['limits']['up_limit']
    elif fault == 'wrong_close_day':
        x['close_source']['date'] = DAY
    elif fault == 'no_close_source':
        x['close_source'].pop('sha256')
    elif fault == 'wrong_baseline_day':
        x['parent']['baseline_date'] = PRIOR
    elif fault == 'missing_baseline_day':
        x['parent'].pop('baseline_date')
    with pytest.raises(data.EvidenceError):
        pk_evidence.build_evidence(x)
