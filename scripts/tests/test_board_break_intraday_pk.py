"""板块、量价承接、两阶段走势与缺源不补排名的逐场回归。"""
from copy import deepcopy
from itertools import combinations
import json

import pytest

from services.board_break_intraday import pk


def candidate(i):
    return dict(code=f'{600000 + i}.SH', name=f'样本{i}', height=i + 2, pct_chg=i,
                above_vwap_amount_pct=95-i, upbar_amount_pct=65-i,
                trend_window_pct=2-i/10, trend_from_high_pct=-i/10, last_5m_pct=1-i/10)


def evidence(n=2, stage='tail'):
    return dict(stage=stage, date='2026-11-27', cutoff='14:50' if stage == 'tail' else '09:40',
                candidates=[candidate(i) for i in range(n)])


@pytest.mark.parametrize('defect', ['late', 'other_cutoff', 'missing', 'wrong_tie'])
def test_astra_ranking_rejects_wrong_batch_or_invalid_ranks(monkeypatch, defect):
    now = [0]
    previous = []

    def rank(prompt, *, timeout, schema):
        assert schema == pk.RANKING_SCHEMA and timeout == 60
        facts = json.loads(prompt.split('输入证据：', 1)[1])
        assert '600000.SH' not in prompt and '样本0' not in prompt
        response = dict(evidence_sha256=facts['evidence_sha256'], ranks=[dict(id=2, rank=2), dict(id=1, rank=1)])
        if not previous:
            previous.append(response)
        elif defect == 'late':
            now[0] += timeout
        elif defect == 'other_cutoff':
            response = previous[0]
        elif defect == 'missing':
            response['ranks'].pop()
        elif defect == 'wrong_tie':
            response['ranks'][0]['rank'] = 1
        return json.dumps(response)

    monkeypatch.setattr(pk.astra_api, 'generate', rank)
    valid = pk.run_model(evidence(), clock=lambda: now[0])
    assert valid['status'] == 'complete' and [r['rank'] for r in valid['rows']] == [1, 2]
    rejected = pk.run_model(evidence(stage='open-review'), clock=lambda: now[0])
    assert rejected['status'] == 'incomplete' and rejected['rows'] == []
    assert len(rejected['matches']) == 1 and rejected['ranking_model']['status'] == 'failed'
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


@pytest.mark.parametrize('defect', [None, 'broken_tie', 'duplicate', 'bool', 'hash', 'timeout'])
def test_astra_rank_requires_complete_identities_and_competition_ranks(monkeypatch, defect):
    e = evidence(4)
    a, b, c, d = [row['code'] for row in e['candidates']]
    # 甲乙丙互有胜负并且都输给丁，产生 1、2、2、2 的竞赛名次。
    outcomes = {(a, b): a, (a, c): c, (b, c): b, (a, d): d, (b, d): d, (c, d): d}

    def match(i, left, right, *_):
        pair = (left['code'], right['code'])
        return dict(id=i, a=pair[0], b=pair[1], state='valid', winner=outcomes[pair], reason='核验证据')

    def generate(prompt, *, timeout, schema):
        facts = json.loads(prompt.split('输入证据：', 1)[1])
        assert 0 < timeout <= 60 and a not in prompt and schema['additionalProperties'] is False
        assert facts['scores'] == [[1, 1, 1], [2, 1, 1], [3, 1, 1], [4, 3, 0]]
        ranks = [dict(id=i, rank=1 if i == 4 else 2) for i in (4, 3, 2, 1)]
        answer = dict(evidence_sha256=facts['evidence_sha256'], ranks=ranks)
        if defect == 'broken_tie':
            ranks[2]['rank'] = 3
        elif defect == 'duplicate':
            ranks[2]['id'] = 3
        elif defect == 'bool':
            ranks[0]['rank'] = True
        elif defect == 'hash':
            answer['evidence_sha256'] = 'wrong'
        elif defect == 'timeout':
            raise pk.astra_api.AstraError('timeout')
        return json.dumps(answer)

    monkeypatch.setattr(pk, '_match', match)
    monkeypatch.setattr(pk.astra_api, 'generate', generate)
    result = pk.run_model(e)
    assert len(result['matches']) == result['total'] == 6
    assert result['ranking_model']['model'] == 'gpt-6.3-astra'
    if defect is None:
        assert result['status'] == result['ranking_model']['status'] == 'complete'
        assert [row['rank'] for row in result['rows']] == [1, 2, 2, 2]
    else:
        assert result['status'] == 'incomplete' and result['rows'] == []
        assert result['ranking_model']['status'] == 'failed'
