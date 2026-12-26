"""只用模拟归档、分钟与模型，验证独立于排名的逐股换手限制。"""
from datetime import datetime
import json
import sqlite3

import pytest

from backtest.strategies import board_break
from services.board_break import renderer, scorer, turnover
from services.board_break_intraday import astra_api, data, final_copy, mobile_brief, service, store
from tests.test_board_break_intraday import CODE, DAY, NEXT, run, wired  # noqa: F401
from tests.test_board_break_scorer import _RecordingRegistry, _orch_result


def basic(shares=1000, rate=15, day='2026-11-11'):
    return dict(float_share_wan=shares, turnover_rate=rate, ts_code=CODE, date=day,
                source='daily_basic', status='success')


def archive(day, rows, status='success'):
    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    conn.execute('CREATE TABLE raw_interface_payloads(id, inserted_at, interface_name, biz_date, status, row_count, payload_json)')
    conn.execute('INSERT INTO raw_interface_payloads VALUES(1,1,"daily_basic",?,?,?,?)',
                 (day, status, len(rows), json.dumps(dict(rows=rows))))
    return conn


@pytest.mark.parametrize('rate,state', [(0,'within_limit'), (49.9999,'within_limit'), (50,'within_limit'),
                                       (50.0001,'within_limit'), (54,'within_limit'), (54.0001,'high'), (None,'unverified'), (False,'unverified'),
                                       (-1,'unverified'), ('NaN','unverified'), ('inf','unverified')])
def test_close_exact_boundary_and_no_free_float_substitution(rate,state):
    row = dict(ts_code=CODE, trade_date=DAY.replace('-',''), turnover_rate=rate, turnover_rate_f=78)
    conn = archive(DAY, [row])
    factor = turnover.assess(turnover.load_basic(conn, DAY, [CODE])[CODE])
    assert factor['status'] == state
    if state == 'unverified':
        assert '待核' in turnover.label(factor) and '0.00%' not in turnover.label(factor)
    if state == 'high':
        assert '>54%' in turnover.label(factor)
    assert turnover.load_basic(conn, NEXT, [CODE])[CODE]['status'] == 'missing'


@pytest.mark.parametrize('kind', ['partial','source_failed','duplicate','date','symbol','wrong_count'])
def test_bad_receipt_or_identity_never_passes(kind):
    row = dict(ts_code='600715.SZ' if kind=='symbol' else CODE, trade_date=NEXT if kind=='date' else DAY,
               turnover_rate=10, float_share=100)
    conn = archive(DAY, [row]* (2 if kind=='duplicate' else 1),
                   kind if kind in ('partial','source_failed') else 'success')
    if kind == 'wrong_count':
        conn.execute('UPDATE raw_interface_payloads SET row_count=2')
    item = turnover.load_basic(conn, DAY, [CODE])[CODE]
    assert item['status'] != 'success'
    assert turnover.assess(item)['status'] == 'unverified'


@pytest.mark.parametrize('rate,band,blocked', [
    (25, '正常换手', False), (25.0001, '高换手风险', False),
    (45, '高换手风险', False), (45.0001, '强分歧', False),
    (50.0001, '强分歧', False), (54, '强分歧', False), (54.0001, '极端换手', True),
])
def test_four_bands_preserve_observations_until_strict_limit(rate, band, blocked):
    factor = turnover.assess(basic(rate=rate))
    assert factor['band'] == band and band in turnover.label(factor)
    if band == '强分歧':
        assert '核验承接' in turnover.label(factor)
    result = dict(status='complete', candidates=[dict(code=CODE, turnover=factor)])
    response = dict(candidates=[dict(code=CODE, assessment='观察')])
    assert turnover.selected_codes(result, response) == ([] if blocked else [CODE])


@pytest.mark.parametrize('rate,band,blocked', [(35,'高换手风险',False), (53.2,'强分歧',False), (54.2,'极端换手',True)])
def test_after_close_duplicate_branches_share_rule_and_keep_score(rate,band,blocked):
    result = _orch_result()
    result['candidates'].append(dict(result['candidates'][0], code='000001', branch='rebreak'))
    conn = archive(result['date'], [dict(ts_code=code, trade_date=result['date'], turnover_rate=rate)
                                    for code in ['600002.SH','000001.SZ']])
    cards = scorer.build_fact_cards(conn, _RecordingRegistry(), result)
    scored = scorer.score_all(cards)
    assert all(c['turnover']['band'] == band for c in scored)
    assert scored[0]['total'] == scored[1]['total']
    assert renderer.render_daily(result, scored, None).count(f'{rate:.2f}%') == 2
    summary = renderer.render_push(result, scored, None)
    assert summary.count(band) == 2 and ('不纳入正式观察' in summary) == blocked
    ranked = renderer.render_push(result, scored, dict(status='ok', ranks={'000001':1, '600002':4}))
    top, others = ranked.split('其他候选换手风险')
    assert '600002' not in top and '600002' in others and '000001' not in others


@pytest.mark.parametrize('shares,selected', [(4.6, [CODE]), (4.59999, [CODE]), (4.25, []), (None, [])])
def test_tail_even_if_model_says_observe(wired, tmp_path, monkeypatch, shares, selected):
    monkeypatch.setattr(turnover, 'load_basic', lambda conn, day, codes: {CODE:basic(shares, 88)})
    result = run(wired,tmp_path)
    assert result['status'] == 'complete' and result['selected_codes'] == selected
    assert result['pk']['rows'][0]['rank'] == 1 and result['candidate_count'] == 1
    assert result['evaluation']['response']['candidates'][0]['assessment'] == '观察'
    factor = result['candidates'][0]['turnover']
    assert '断板日收盘' not in factor['rates']
    if selected:
        assert 50 <= factor['rates']['盘中估算'] < 54 and '强分歧' in service.render(result)
    else:
        assert '不纳入正式观察' in service.render(result)


@pytest.mark.parametrize('stage', ['open-review-5m','open-review'])
@pytest.mark.parametrize('rate,selected', [(51, [CODE]), (54, [CODE]), (54.0001, [])])
def test_open_rechecks_break_close_after_cutoff(wired, tmp_path, monkeypatch, stage, rate, selected):
    tail = run(wired,tmp_path)
    path = store.save(tmp_path, tail, service.render(tail))
    def load(conn, day, codes):
        assert day == DAY
        return {CODE:basic(rate=rate, day=day)}
    monkeypatch.setattr(turnover, 'load_basic', load)
    review = run(wired,tmp_path,stage,NEXT,batch=path)
    assert review['parent']['selected_codes'] == [CODE] and review['selected_codes'] == selected
    assert review['pk']['rows'][0]['rank'] == 1
    assert ('强分歧' if selected else '极端换手') in service.render(review)


def test_mixed_sample_isolated_and_minute_unit_mismatch():
    from tests.test_board_break_intraday_pk_evidence import batch
    minute = batch()['candidates'][0]['minute']
    minute['rows'][0]['vol'] *= 100
    suspect = turnover.assess(basic(), minute=minute)
    assert suspect['status'] == 'unverified'
    result = dict(status='complete', candidates=[
        dict(code='a', turnover=turnover.assess(basic(rate=55))),
        dict(code='b', turnover=turnover.assess(basic(rate=54))),
        dict(code='c', turnover=suspect)])
    response = dict(candidates=[dict(code=code, assessment='观察') for code in 'abc'])
    assert turnover.selected_codes(result, response) == ['b']


def test_high_turnover_bound_to_prompt_delivery_and_replay(wired, monkeypatch, tmp_path):
    monkeypatch.setattr(turnover, 'load_basic', lambda conn, day, codes: {CODE:basic(shares=4)})
    def model(prompt, *, timeout, schema, audit):
        assert '盘中估算' in prompt and '57.5' in prompt and '强分歧' in prompt and '极端换手' in prompt
        return json.dumps(dict(environment='谨慎', summary='仍需确认后续承接力度',
                               candidates=[dict(code=CODE,assessment='观察',reason='前排身份明确，留意均价支撑。',
                                                front_quote='文投控股是短剧前排')],
                               evidence_sha256=schema['properties']['evidence_sha256']['enum'][0]))
    monkeypatch.setattr(astra_api, 'generate', model)
    now = datetime.fromisoformat(DAY+'T14:50:00+08:00')
    result = service.run(None,stage='tail',day=DAY,mode='live',input_by='USER',root=tmp_path,
                         handwritten_root=tmp_path,source_factory=wired[0],now=now)
    assert result['selected_codes'] == [] and result['status'] == 'complete'
    assert final_copy._facts(result,False)['PK名次'][0]['观察'] == '不纳入'
    assert '57.50%' in mobile_brief.generate(result,60,False)[0][0]
    monkeypatch.setattr(final_copy, '_write', lambda *args: (['第1名，未纳入'], dict(status='complete')))
    pages, receipt = final_copy.generate(result,60)
    assert '57.50%' in pages[0] and receipt['body_sha256'] == data.digest(pages)
    start, finish = [datetime.fromisoformat(result['evaluation'][k]) for k in ('started_at','finished_at')]
    assert board_break._model(result,start,finish,None) == {CODE:'观察'}
    result['selected_codes'] = [CODE]
    with pytest.raises(data.EvidenceError):
        mobile_brief.verify(result)
    with pytest.raises(ValueError):
        board_break._model(result,start,finish,None)


@pytest.mark.parametrize('bad', ['deleted', 'band', 'state', 'code', 'date', 'rate', 'source', 'volume'])
def test_recompute_before_accepting_bound_record(wired, tmp_path, bad):
    from services.board_break_intraday import pk_evidence
    result = run(wired, tmp_path)
    row = result['candidates'][0]
    factor = row['turnover']
    if bad == 'deleted':
        del row['turnover']
    elif bad == 'band':
        factor['band'] = '极端换手'
    elif bad == 'state':
        factor['status'] = 'high'
    elif bad == 'rate':
        factor['rates']['盘中估算'] = 51
    elif bad == 'volume':
        factor['basic']['float_share_wan'] = 4
    else:
        key = 'ts_code' if bad == 'code' else bad
        factor['basic'][key] = 'wrong'
    with pytest.raises(data.EvidenceError):
        pk_evidence.build_evidence(result)


@pytest.mark.parametrize('opening,vol,prev,band,expected', [
    (False, 540000, 90, '强分歧', 'within_limit'),
    (True, 540001, 3, '极端换手', 'high'),
    (True, 300000, 52, '强分歧', 'within_limit'),
    (True, 440000, None, '高换手风险', 'unverified'),
    (True, 540001, None, '极端换手', 'high'),
])
def test_minute_boundaries_and_higher_band(opening, vol, prev, band, expected):
    minute = dict(status='complete', volume_unit='share', amount_unit='CNY', expected=1,
                  rows=[dict(vol=vol, amount=vol*10, low=10, high=10)])
    factor = turnover.assess(basic(100, prev), minute=minute, opening=opening)
    assert (factor['band'], factor['status']) == (band, expected)
    if prev is None:
        assert '待核' in turnover.label(factor)


def test_legacy_turnover_replayed_under_original_limit(wired, tmp_path):
    from services.board_break_intraday import pk_evidence, brief_evidence
    result = run(wired, tmp_path)
    result['context']['turnover_policy'] = 'float-turnover-50-v1'
    row = result['candidates'][0]
    row['turnover'] = dict(basic=basic(shares=4.5), limit_pct=50, volume_shares=23000,
                           rates={'盘中估算': 23000/450}, status='high')
    pk_evidence.build_evidence(result)
    assert '超过50%' in turnover.label(row['turnover'])
    assert '强分歧' not in turnover.label(row['turnover'])
    assert turnover.selected_codes(result, result['evaluation']['response']) == []
    assert brief_evidence.project(result)['核验表'][1][-1] == row['turnover']['rates']
    result['context']['turnover_policy'] = turnover.POLICY
    with pytest.raises(data.EvidenceError):
        pk_evidence.build_evidence(result)
