"""固定行业归属的不确定性须贯穿板块入选、连续窗口和去重。"""
from itertools import combinations
from statistics import median

from services.intraday_events.analytics import RULES, metrics
from services.intraday_events.alerts import format_alert
from services.intraday_events.sector_coverage import membership_cases, select_sectors


def selected(known, optional, market, last):
    cases = membership_cases(known, optional, RULES)
    row = dict(sector='样本', metrics=metrics(known), membership_cases=cases, unmapped_count=len(optional))
    return select_sectors(dict(active=[], sectors=[row]), market, {'样本'}, last)


def test_one_missing_member_cannot_rearm_an_already_active_opposite_alert():
    marginal = [1.2] * 6 + [-1] * 2
    strong = [1.2] * 8
    alerts, state = selected(marginal, [-1], -.3, {})
    assert not alerts and set(state['sector:样本:up']['cases']) == {'excluded'}
    alerts, state = selected(strong, [-1], -.3, state)
    assert not alerts  # 剔除缺失股的分支上一窗已逆市，不能以另一分支的首次逆市重报。
    _, state = selected([0] * 8, [0], -.3, state)
    alerts, _ = selected(strong, [-1], -.3, state)
    assert len(alerts) == 1 and alerts[0]['unmapped_count'] == 1 and alerts[0]['count'] == 8
    assert not selected(strong, [None], -.3, {})[0]
    assert not selected(strong[:7], [1.2], -.3, {})[0]


def test_each_single_member_history_can_prove_widening_in_its_own_second_window():
    a = [.9] * 4 + [1.9] * 4
    b = [v + .4 for v in a]
    first, state = selected(a, [.4], .4, {})
    second, state = selected(b, [.8], .4, state)
    assert not first and [r['reason'] for r in second] == ['连续两窗分化扩大']
    assert not selected([v + .4 for v in b], [1.2], .4, state)[0]


def test_both_assignments_can_qualify_with_different_reasons():
    _, state = selected([.65] * 8, [.35], .5, {})
    rows, _ = selected([.7] * 4 + [1.1] * 4, [3], -.05, state)
    assert len(rows) == 1
    assert rows[0]['membership_reasons'] == {'included': '逆市', 'excluded': '连续两窗分化扩大'}
    title, content = format_alert('2026-12-04T09:52:00+08:00',
                                  dict(anchors=[], sectors=rows, market_median_pct=-.05))
    assert '样本走强' in title and '排除待核股时连续两窗分化扩大，计入时逆市' in content


def test_multiple_unknowns_require_proof_for_intermediate_subsets_and_missing_quotes():
    # 两端各有 70% 同向，单独计入两只回落股时只剩 7/12。
    mixed = [1.3] * 7 + [-1] * 3
    extra = [-1] * 2 + [1.3] * 5
    assert not selected(mixed, extra, -.4, {})[0]
    assert not selected([1.3] * 10, [1.3, None], -.4, {})[0]
    assert selected([1.3] * 10, [-1, .5], -.4, {})[0]


def test_partial_alerts_hold_for_every_fixed_assignment_throughout_the_day():
    windows = [([-.9] * 8, [-.8, -1], .4), ([0] * 8, [0, 0], 0),
               ([1.1] * 5 + [.7] * 3, [.4, .9], .4),
               ([v + .85 for v in [1.1] * 5 + [.7] * 3], [1.25, 1.75], .4),
               ([.9] * 6 + [-.2] * 2, [-1, 2], -.2),
               ([1.4] * 8, [None, -1], -.3), ([1.2] * 8, [1, 2], -.2)]
    subsets = [ids for size in range(3) for ids in combinations(range(2), size)]
    states = {ids: {} for ids in subsets}
    partial = {}
    seen = set()
    for known, extra, market in windows:
        rows, partial = selected(known, extra, market, partial)
        for ids in subsets:
            observed = known + [extra[i] for i in ids]
            active = []
            if None not in observed:
                for sign, direction in [(1, 'up'), (-1, 'down')]:
                    if sign * median(observed) >= .6 and sum(sign * v > 0 for v in observed) / len(observed) >= .7:
                        active.append('sector:样本:' + direction)
            sector = dict(sector='样本', metrics=metrics(observed)) if active else None
            exact, states[ids] = select_sectors(dict(active=active, sectors=[sector] if active else []),
                                                 market, {'样本'}, states[ids])
            assert {r['reason'] for r in rows} <= {r['reason'] for r in exact}
        seen.update(row['reason'] for row in rows)
    assert seen == {'逆市', '连续两窗分化扩大'}
