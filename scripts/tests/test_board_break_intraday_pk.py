"""板块、量价承接、两阶段走势与缺源不补排名的逐场回归。"""
from copy import deepcopy
from itertools import combinations
import json

import pytest

from services.board_break_intraday import astra_api, pk


def candidate(i):
    return dict(code=f'{600000 + i}.SH', name=f'样本{i}', height=i + 2, pct_chg=i,
                above_vwap_amount_pct=95-i, upbar_amount_pct=65-i,
                trend_window_pct=2-i/10, trend_from_high_pct=-i/10, last_5m_pct=1-i/10)


def evidence(n=2, stage='tail'):
    return dict(stage=stage, date='2026-11-27', cutoff='14:50' if stage == 'tail' else '09:40',
                candidates=[candidate(i) for i in range(n)])


@pytest.mark.parametrize('defect', ['late', 'other_cutoff', 'missing', 'wrong_pair'])
def test_astra_ranking_rejects_wrong_batch_or_invalid_ranks(monkeypatch, defect):
    now = [0]
    previous = []

    def rank(prompt, *, timeout, schema, audit):
        assert 'matches' in schema['required'] and timeout == 60
        facts = json.loads(prompt.split('输入证据：', 1)[1])
        assert '600000.SH' not in prompt and '样本0' not in prompt
        response = dict(evidence_sha256=facts['evidence_sha256'], matches=[dict(id=1, winner=2, basis='走势')])
        if not previous:
            previous.append(response)
        elif defect == 'late':
            now[0] += timeout
        elif defect == 'other_cutoff':
            response = previous[0]
        elif defect == 'missing':
            response['matches'].pop()
        elif defect == 'wrong_pair':
            response['matches'][0]['winner'] = 3
        return json.dumps(response)

    monkeypatch.setattr(astra_api, 'generate', rank)
    valid = pk.run_model(evidence(), clock=lambda: now[0])
    assert valid['status'] == 'complete' and [r['rank'] for r in valid['rows']] == [1, 2]
    rejected = pk.run_model(evidence(stage='open-review'), clock=lambda: now[0])
    assert rejected['status'] == 'incomplete' and rejected['rows'] == []
    assert not rejected['matches'] and rejected['ranking_model']['status'] == 'failed'
    assert rejected['ranking_model']['error'] == ('timeout' if defect == 'late' else 'invalid_structured_response')


def industry(name, median, breadth):
    return dict(status='complete', industry=name, peer_count=10, median_pct=median, up_pct=breadth,
                median_lower=median, median_upper=median, up_pct_lower=breadth, up_pct_upper=breadth)


def sectors(e, a, b, status='complete'):
    e['sector'] = dict(status=status, captured_at='2026-11-27T14:46:36+08:00',
                       by_code={c['code']: s for c, s in zip(e['candidates'], (a, b))})


def test_five_minute_pk_uses_two_minute_trend_instead_of_five_minute_field():
    e = evidence(stage='open-review-5m')
    e['cutoff'] = '09:35'
    left, right = e['candidates']
    for row in e['candidates']:
        row.update(above_vwap_amount_pct=50, upbar_amount_pct=50, trend_window_pct=1, trend_from_high_pct=-1)
    left.update(last_2m_pct=1, last_5m_pct=-5)
    right.update(last_2m_pct=-1, last_5m_pct=5)
    ranked = pk.run(e)
    assert ranked['status'] == 'complete' and ranked['policy'] == pk.POLICY_FIVE_MINUTES
    match, = ranked['matches']
    assert match['winner'] == left['code']
    assert match['trend']['metrics'][-1]['label'] == '最后2分钟变动'


@pytest.mark.parametrize('stage', ['tail', 'open-review'])
def test_full_round_robin_retains_all_and_ignores_reference_prices(stage):
    e = evidence(14, stage)
    e['candidates'].reverse()
    result = pk.run(e)
    by_code = {c['code']: c for c in e['candidates']}
    assert result['status'] == 'complete' and result['total'] == len(result['matches']) == 91
    assert {(m['a'], m['b']) for m in result['matches']} == set(combinations(sorted(by_code), 2))
    assert [r['wins'] for r in result['rows']] == list(reversed(range(14)))
    assert result['rows'][0]['code'] == candidate(0)['code']
    assert all(m['method'] == 'intraday' and m['decision'] == 'corroborated' for m in result['matches'])
    assert all(('开盘10分钟' if stage == 'open-review' else '尾盘30分钟') in m['reason'] for m in result['matches'])
    for c in e['candidates']:
        c.update(height=99, pct_chg=8000-c['pct_chg'], pre_close=10**6, open_pct=-99,
                 from_open_pct=10**8, high_pct=888, amount_yuan=10**10)
    changed = pk.run(e)
    assert changed['matches'] == result['matches'] and changed['rows'] == result['rows']


def test_sector_precedes_contrary_support_and_trend_with_observed_time():
    e = evidence()
    sectors(e, industry('甲行业', -1, 40), industry('乙行业', 2, 70), status='partial')
    m, = pk.run(e)['matches']
    assert m['method'] == 'sector' and m['winner'] == candidate(1)['code']
    assert m['trend']['direction'] == m['support']['direction'] == candidate(0)['code']
    assert '14:46:36' in m['reason'] and '乙行业' in m['reason'] and '量价承接' in m['reason']


@pytest.mark.parametrize('case', ['same_industry', 'conflict', 'equal_median', 'equal_breadth',
                                  'overlap', 'missing_bounds', 'missing_industry', 'bad_snapshot'])
def test_sector_needs_two_strictly_stronger_indicators(case):
    e = evidence()
    a, b = industry('甲', -1, 40), industry('乙', 2, 70)
    sectors(e, a, b)
    if case == 'same_industry':
        b['industry'] = '甲'
    if case == 'conflict':
        b.update(up_pct=30, up_pct_lower=30, up_pct_upper=30)
    if case == 'equal_median':
        a.update(median_pct=2, median_lower=2, median_upper=2)
    if case == 'equal_breadth':
        a.update(up_pct=70, up_pct_lower=70, up_pct_upper=70)
    if case == 'overlap':
        b.update(status='bounded', median_lower=-2)
    if case == 'missing_bounds':
        a.update(status='bounded', median_upper=None)
    if case == 'missing_industry':
        a.update(status='unavailable', reason='行业缺证')
    if case == 'bad_snapshot':
        e['sector']['status'] = 'unavailable'
    m, = pk.run(e)['matches']
    assert m['method'] == 'intraday' and m['winner'] == candidate(0)['code']


def test_partial_sector_can_be_decisive_on_provable_bounds():
    e = evidence()
    a, b = industry('甲', -1, 40), industry('乙', 2, 70)
    a.update(status='bounded', median_lower=None, median_upper=0, up_pct_lower=10, up_pct_upper=50)
    b.update(status='bounded', median_lower=1, median_upper=None, up_pct_lower=60, up_pct_upper=90)
    sectors(e, a, b, status='partial')
    m, = pk.run(e)['matches']
    assert m['method'] == 'sector' and m['winner'] == candidate(1)['code'] and '未计算' in m['reason']


def test_competing_groups_favor_only_unanimous_group_then_recent_trend():
    e = evidence()
    a, b = e['candidates']
    b.update(trend_window_pct=3, trend_from_high_pct=0, last_5m_pct=3)
    # 高点留存持平：走势向B、承接全向A。
    m, = pk.run(e)['matches']
    assert m['decision'] == 'unanimous_support' and m['winner'] == a['code']
    a['trend_from_high_pct'] = -0.5
    m, = pk.run(e)['matches']
    assert m['decision'] == 'trend_precedence' and m['winner'] == b['code']
    a['upbar_amount_pct'] = b['upbar_amount_pct']
    m, = pk.run(e)['matches']
    assert m['decision'] == 'unanimous_trend' and m['winner'] == b['code']


def test_missing_amount_does_not_turn_into_zero_support_vote():
    e = evidence()
    e['candidates'][0]['upbar_amount_pct'] = None
    m, = pk.run(e)['matches']
    assert m['support']['status'] == 'unavailable' and m['decision'] == 'trend'
    assert '成交额占比缺值' in m['reason']


def test_identical_evidence_or_two_unavailable_groups_do_not_produce_ranks():
    for missing in (False, True):
        e = evidence(3)
        a, b, _ = e['candidates']
        for key in ('above_vwap_amount_pct', 'upbar_amount_pct', *pk.TREND_FIELDS):
            b[key] = None if missing else a[key]
        b['height'] = 10
        b['pct_chg'] = 99
        result = pk.run(e)
        assert result['status'] == 'incomplete' and result['rows'] == []
        assert len(result['matches']) == 3 and result['matches'][0]['winner'] is None
        assert result['matches'][0]['state'] == 'undetermined'


def test_group_votes_tied_then_decided_by_trend():
    e = evidence()
    a, b = e['candidates']
    a['upbar_amount_pct'] = b['upbar_amount_pct'] - 1
    m, = pk.run(e)['matches']
    assert m['support']['counts'] == [1, 1, 0] and m['decision'] == 'trend'


def test_direct_match_breaks_equal_wins_and_three_way_cycle_stays_tied():
    e = evidence(4)
    a,b,c,d = [r['code'] for r in e['candidates']]
    cards = {r['code']:r for r in e['candidates']}
    outcomes = [(a,b,a),(a,c,a),(a,d,d),(b,c,b),(b,d,b),(c,d,c)]
    matches = [dict(a=x, b=y, winner=w, state='valid', reason='双方量价证据') for x,y,w in outcomes]
    rows = pk._rank_rows(cards, matches)
    assert [(r['rank'], r['direct_wins']) for r in rows] == [(1,1),(2,0),(3,1),(4,0)]
    matches = [dict(a=x, b=y, winner=w, state='valid', reason='已核验') for x,y,w in ((a,b,a),(a,c,c),(b,c,b))]
    rows = pk._rank_rows({k:cards[k] for k in (a,b,c)}, matches)
    assert all(r['rank']==1 and '并列' in r['reason'] for r in rows)


def test_empty_single_duplicates_and_timeout_preserve_semantics():
    e = evidence(0)
    assert pk.run(e)['status'] == 'not_needed'
    assert pk.run(evidence(1))['rows'][0]['rank'] == 1
    dup = evidence(2)
    dup['candidates'][1] = deepcopy(dup['candidates'][0])
    assert '重复' in pk.run(dup)['reason']
    clock = iter((0, 0, 3))
    timed = pk.run(evidence(3), clock=lambda: next(clock), budget_seconds=2)
    assert timed['status'] == 'incomplete' and timed['reason'] == 'PK超时'
    assert len(timed['matches']) == 1 and timed['rows'] == []


@pytest.mark.parametrize('defect', [None, 'wrong_basis', 'duplicate', 'bool', 'hash', 'timeout'])
def test_astra_rank_requires_complete_identities_and_competition_ranks(monkeypatch, defect):
    e = evidence(4)
    a, b, c, d = [row['code'] for row in e['candidates']]
    # 甲乙丙互有胜负并且都输给丁，产生 1、2、2、2 的竞赛名次。
    outcomes = {(a, b): a, (a, c): c, (b, c): b, (a, d): d, (b, d): d, (c, d): d}

    sectors(e, industry('行业甲', 3, 88), industry('行业乙', 1, 30))
    codes = [a,b,c,d]

    def generate(prompt, *, timeout, schema, audit):
        facts = json.loads(prompt.split('输入证据：', 1)[1])
        assert 0 < timeout <= 60 and a not in prompt and schema['additionalProperties'] is False
        assert 'scores' not in facts and 'wins' not in prompt
        assert len(facts['pairs']) == 5 and [1, 1, 2] not in facts['pairs']
        assert all('行业' not in card for card in facts['cards'])
        assert facts['cards'][0]['承接']['上涨分钟额占比'] == 65
        matches = [dict(id=i, winner=codes.index(outcomes[codes[x-1],codes[y-1]])+1, basis='走势')
                   for i,x,y in facts['pairs']]
        answer = dict(evidence_sha256=facts['evidence_sha256'], matches=matches)
        if defect == 'wrong_basis':
            matches[1]['basis'] = '承接'
        elif defect == 'duplicate':
            matches[2]['id'] = 1
        elif defect == 'bool':
            matches[0]['winner'] = True
        elif defect == 'hash':
            answer['evidence_sha256'] = 'wrong'
        elif defect == 'timeout':
            raise astra_api.AstraError('timeout')
        return json.dumps(answer)

    monkeypatch.setattr(pk, '_match', lambda *_: pytest.fail('不应预判'))
    monkeypatch.setattr(astra_api, 'generate', generate)
    result = pk.run_model(e)
    assert result['total'] == 6
    assert result['ranking_model']['model'] == 'gpt-6.3-astra'
    if defect is None:
        assert result['status'] == result['ranking_model']['status'] == 'complete'
        assert [row['rank'] for row in result['rows']] == [1, 2, 2, 2]
        assert [m['id'] for m in result['matches']] == list(range(1, 7))
        assert [m['method'] for m in result['matches']] == ['sector'] + ['astra'] * 5
        assert pk.verify_model(result)['matches'] == result['matches']
    else:
        assert result['status'] == 'incomplete' and result['rows'] == []
        assert result['ranking_model']['status'] == 'failed'


@pytest.mark.parametrize('stage', ['open-review-5m', 'open-review', 'tail'])
def test_strict_sector_lead_needs_no_model_and_cannot_be_overturned(monkeypatch, stage):
    from services.board_break_intraday import data
    e = evidence(stage=stage)
    sectors(e, industry('甲', 1, 35), industry('乙', 3, 80))
    monkeypatch.setattr(astra_api, 'generate', lambda *a, **kw: pytest.fail('行业已决'))
    result = pk.run_model(e)
    assert result['rows'][0]['name'] == '样本1'
    assert result['matches'][0]['decision'] == 'sector_dominance'
    assert result['ranking_model']['batches'] == []
    assert pk.verify_model(result)['matches'] == result['matches']
    result['matches'][0]['winner'] = e['candidates'][0]['code']
    with pytest.raises(data.EvidenceError):
        pk.verify_model(result)


@pytest.mark.parametrize('case', ['split', 'same', 'overlap', 'missing', 'tie'])
def test_unresolved_sector_only_allows_stock_evidence(monkeypatch, case):
    e = evidence()
    a, b = industry('甲', 1, 35), industry('乙', 3, 80)
    if case == 'split':
        a = industry('甲', 4, 35)
    elif case == 'same':
        b['industry'] = '甲'
    elif case == 'overlap':
        a.update(status='bounded', median_upper=3.1)
    elif case == 'missing':
        a = dict(status='unavailable')
    else:
        b = industry('乙', 1, 80)
    sectors(e, a, b, status='partial')

    def wrong_basis(prompt, *, schema, **kwargs):
        assert '行业' not in schema['properties']['matches']['items']['properties']['basis']['enum']
        return json.dumps(dict(evidence_sha256=schema['properties']['evidence_sha256']['enum'][0],
                               matches=[dict(id=1, winner=2, basis='行业')]))
    monkeypatch.setattr(astra_api, 'generate', wrong_basis)
    result = pk.run_model(e)
    assert result['status'] == 'incomplete' and not result['rows']


def test_individual_duel_after_split_sector_and_replay_without_another_call(monkeypatch):
    from services.board_break_intraday import data
    e = evidence()
    sectors(e, industry('甲', 1, 85), industry('乙', 3, 80))
    e['candidates'][0].update(volume_windows=[5, 100, 200, 2.0], path={'14:50': 0.1})

    def choose(prompt, *, timeout, schema, audit):
        packet = json.loads(prompt.split('输入证据：')[1])
        assert packet['cards'][0]['成交额对照'][-1] == 2
        assert packet['cards'][0]['路径较昨收'] == {'14:50': 0.1}
        assert not {'scores', 'wins', 'ranks'}.intersection(packet)
        return json.dumps(dict(evidence_sha256=packet['evidence_sha256'],
                               matches=[dict(id=1, winner=1, basis='承接')]))

    monkeypatch.setattr(astra_api, 'generate', choose)
    result = pk.run_model(e)
    assert result['rows'][0]['name'] == '样本0'
    monkeypatch.setattr(astra_api, 'generate', lambda *a, **kw: pytest.fail('离线复验不调用模型'))
    saved = json.loads(json.dumps(result, sort_keys=True))
    assert pk.verify_model(saved)['rows'] == result['rows']
    for key in ('prompt_sha256', 'response_sha256', 'evidence_sha256'):
        changed = deepcopy(saved)
        changed['ranking_model']['batches'][0][key] = 'wrong'
        with pytest.raises(data.EvidenceError):
            pk.verify_model(changed)
    saved['ranking_model']['batches'][0]['response']['matches'][0]['winner'] = 2
    with pytest.raises(data.EvidenceError):
        pk.verify_model(saved)


def test_legacy_all_astra_receipt_keeps_original_individual_winner(monkeypatch):
    from services.board_break_intraday import astra_duels, data
    e = evidence()
    sectors(e, industry('甲', 1, 35), industry('乙', 3, 80))
    monkeypatch.setattr(astra_api, 'generate', lambda *a, **kw: pytest.fail('历史禁止重调'))
    # 旧版样例的真实请求摘要，行业双项落后的样本0曾凭承接胜出。
    checksum = 'efe03194df8fa440303cdd7211c5eabe74d4f74c312256c3c4e2d065ed018639'
    answer = dict(evidence_sha256=checksum, matches=[dict(id=1, winner=1, basis='承接')])
    batch = dict(evidence_sha256=checksum, response=answer, response_sha256=data.digest(answer),
                 prompt_sha256='13dcfeb8874fcc9ebb58e850be9c99219b3504d04fe080078c937a5e3a1db696')
    saved = astra_duels._initial(e, legacy=True)
    cards = {c['code']: c for c in e['candidates']}
    a, b = cards
    matches = [dict(id=1, a=a, b=b, winner=a, state='valid', method='astra', decision='承接',
                    reason='承接占优（胜方对负方）均价上方分钟额占比 95.0000% 对 94.0000%、上涨分钟额占比 65.0000% 对 64.0000%')]
    saved.update(status='complete', ranking_model=dict(**astra_duels._identity(), status='complete',
                                                       batches=[batch]),
                 matches=matches, rows=pk._rank_rows(cards, matches))
    assert pk.verify_model(saved)['rows'][0]['code'] == a
    assert pk.run_model(e)['rows'][0]['code'] == b


def test_failed_second_batch_has_no_partial_ranks(monkeypatch):
    def choose(prompt, **kwargs):
        p = json.loads(prompt.split('输入证据：')[1])
        if p['pairs'][0][0] > 1:
            raise astra_api.AstraError('timeout')
        return json.dumps(dict(evidence_sha256=p['evidence_sha256'], matches=[
            dict(id=i, winner=a, basis='承接') for i,a,b in p['pairs']]))
    monkeypatch.setattr(astra_api, 'generate', choose)
    result = pk.run_model(evidence(10))
    assert result['status'] == 'incomplete' and not result['rows']
    assert len(result['matches']) == 36 < result['total'] == 45
