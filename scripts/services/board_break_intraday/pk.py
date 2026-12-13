"""盘中断板候选的可复算循环赛：板块优先，再比较同窗口量价承接与走势。"""
from itertools import combinations
import json
from math import isfinite
import time

from services.board_break.pk import rank_matches
from . import astra_api
from .data import digest
from .windows import WINDOWS


POLICY = 'intraday-sector-support-trend-v2'
POLICY_FIVE_MINUTES = 'intraday-sector-support-trend-5m-v1'
SUPPORT = (
    ('above_vwap_amount_pct', '均价线上方分钟成交额占比'),
    ('upbar_amount_pct', '上涨分钟成交额占比'),
)
TREND_FIELDS = ('trend_window_pct', 'trend_from_high_pct', 'last_5m_pct')
RULES = {
    'sector': '不同行业剔除本股，两项保守区间均严格同向分离时优先；中位收益与上涨占比均按板块快照时点。',
    'support': '成交额占比刻画分时承接。连续竞价自09:32计量，剔除可能含开盘竞价的首根量额。',
    'trend': '尾盘取末30分钟、开盘取最初10分钟；比较窗口走势、距窗口高点的留存及最后5分钟变化。',
    'group': '每组用全部指标逐项比高低，领先项比落后项多者占优，相同项不投票；有缺项即该组不可比较。',
    'intraday': '两组同向则采用共同方向。仅一组有方向则采用该组。反向时优先全项一致的一组；'
                '同样一致或均有分歧时采用截至时点的走势组，同时展示承接反证。',
    'rank': '全体数值候选循环赛。总胜场、完整同胜场组内交手胜场依次定名次，仍同则并列。',
    'reference': '相对昨收涨跌幅仅展示，原连板高度及代码不参与对局。',
}
RULES_FIVE_MINUTES = {
    **RULES,
    'trend': '用09:31至09:35五根闭合分钟比较开盘以来走势、距窗口高点的留存及09:33至09:35的变化。',
}
RANKING_SCHEMA = {
    'type': 'object',
    'properties': {
        'evidence_sha256': {'type': 'string'},
        'ranks': {'type': 'array', 'items': {
            'type': 'object', 'properties': {'id': {'type': 'integer'}, 'rank': {'type': 'integer'}},
            'required': ['id', 'rank'], 'additionalProperties': False,
        }},
    },
    'required': ['evidence_sha256', 'ranks'], 'additionalProperties': False,
}


def _number(value):
    return type(value) in (int, float) and isfinite(value)


def _pct(value):
    return f'{value:+.4f}%' if _number(value) else '未计算'


def _compared_group(a, b, items):
    metrics = [dict(key=key, label=label, a=a.get(key), b=b.get(key)) for key, label in items]
    result = dict(status='unavailable', direction=None, counts=None, unanimous=False, metrics=metrics)
    if any(not _number(m['a']) or not _number(m['b']) for m in metrics):
        return result
    count_a = sum(m['a'] > m['b'] for m in metrics)
    count_b = sum(m['b'] > m['a'] for m in metrics)
    result.update(status='complete', counts=[count_a, count_b, len(metrics) - count_a - count_b],
                  unanimous=max(count_a, count_b) == len(metrics))
    if count_a != count_b:
        result['direction'] = a['code'] if count_a > count_b else b['code']
    return result


def _group_reason(label, group, a, b):
    metrics = group['metrics']
    if group['status'] != 'complete':
        missing = [m['label'] for m in metrics if not (_number(m['a']) and _number(m['b']))]
        return f'{label}未能完整比较（{"、".join(missing)}缺值）'
    left, right, same = group['counts']
    direction = group['direction']
    winner_name = a['name'] if direction == a['code'] else b['name']
    outcome = f'{winner_name}占优' if direction else '未分高下'
    votes = f'{a["name"]}{left}项、{b["name"]}{right}项'
    if same:
        votes += f'、相同{same}项'
    # 用一项同方向的原值说明组内判断；逐项原值另存该场。
    example = next((m for m in metrics if m['a'] != m['b'] and
                    (not direction or (m['a'] > m['b']) == (direction == a['code']))), metrics[0])
    return (f'{label}{outcome}（{votes}；{example["label"]} '
            f'{a["name"]}{_pct(example["a"])}、{b["name"]}{_pct(example["b"])}）')


def _higher(lower, upper):
    return _number(lower) and _number(upper) and lower > upper


def _clearly_stronger(a, b):
    return (_higher(a.get('median_lower'), b.get('median_upper'))
            and _higher(a.get('up_pct_lower'), b.get('up_pct_upper')))


def _sector_value(info, metric, lower, upper):
    if info['status'] == 'complete':
        return _pct(info.get(metric))
    return f'[{_pct(info.get(lower))}, {_pct(info.get(upper))}]'


def _sector_reason(info):
    median = _sector_value(info, 'median_pct', 'median_lower', 'median_upper')
    breadth = _sector_value(info, 'up_pct', 'up_pct_lower', 'up_pct_upper')
    return f'{info["industry"]}中位{median}、上涨占比{breadth}'


def _compare_sector(sector, a, b):
    by_code = sector.get('by_code', {})
    left, right = (by_code.get(card['code']) or {} for card in (a, b))
    stamp = sector.get('captured_at') or ''
    stamp = stamp[11:19] if len(stamp) >= 19 else stamp
    if (sector.get('status') not in ('complete', 'partial') or not stamp
            or not all(s.get('status') in ('complete', 'bounded') and s.get('industry') for s in (left, right))):
        details = list(dict.fromkeys(s.get('reason') for s in (sector, left, right) if s.get('reason')))
        return None, f'{stamp}行业证据不足' + ('：' + '、'.join(details) if details else '')
    if left['industry'] == right['industry']:
        return None, f'{stamp}同属{left["industry"]}，行业层无法区分'
    details = f'{stamp}行业快照（剔除本股）：{_sector_reason(left)}；{_sector_reason(right)}'
    if _clearly_stronger(left, right):
        return a['code'], details + f'。{left["industry"]}两项均领先'
    if _clearly_stronger(right, left):
        return b['code'], details + f'。{right["industry"]}两项均领先'
    return None, details + '。两项未严格同向分离'


def _intraday_winner(support, trend):
    sd, td = support['direction'], trend['direction']
    if sd and td and sd != td:
        if support['unanimous'] != trend['unanimous']:
            group = support if support['unanimous'] else trend
            label = '承接' if group is support else '走势'
            return group['direction'], 'unanimous_' + ('support' if group is support else 'trend'), f'承接与走势相反，仅{label}组全项同向'
        return td, 'trend_precedence', '承接与走势相反，两组一致性相同，按截止走势裁决'
    if sd and td:
        return sd, 'corroborated', '承接与走势同向'
    if sd:
        return sd, 'support', '仅承接组给出方向'
    if td:
        return td, 'trend', '仅走势组给出方向'
    return None, 'undetermined', '承接和走势均无法区分双方'


def _match(idx, a, b, sector, stage):
    winner, sector_reason = _compare_sector(sector, a, b)
    setup = WINDOWS[stage]
    window = setup.trend_label
    metrics = zip((*TREND_FIELDS[:2], setup.recent_key),
                  (window + '区间变动', window + '终值相对高点', f'最后{setup.recent_minutes}分钟变动'))
    support = _compared_group(a, b, SUPPORT)
    trend = _compared_group(a, b, metrics)
    method = 'sector' if winner else 'intraday'
    if winner:
        decision, rule = 'sector_dominance', '按行业双项领先裁决'
        fields = ['sector_median', 'sector_up_pct']
    else:
        winner, decision, rule = _intraday_winner(support, trend)
        fields = [m['key'] for group in (support, trend) if group['status'] == 'complete' for m in group['metrics']]
    reason = '。'.join((sector_reason, rule, _group_reason('量价承接', support, a, b),
                       _group_reason(window + '走势', trend, a, b)))
    return dict(id=idx, a=a['code'], b=b['code'], state='valid' if winner else 'undetermined',
                winner=winner, fields=fields, method=method, decision=decision, reason=reason,
                sector_reason=sector_reason, support=support, trend=trend)


def _rank_rows(cards, matches):
    wins = dict.fromkeys(cards, 0)
    for match in matches:
        wins[match['winner']] += 1
    ranks = rank_matches(list(cards), wins, matches)
    rows = []
    for code in sorted(cards, key=lambda c: (ranks[c], c)):
        opponents = {}
        for match in matches:
            if code in (match['a'], match['b']):
                opponent = match['b'] if match['a'] == code else match['a']
                opponents[opponent] = match
        same_wins = [other for other in opponents if wins[other] == wins[code]]
        direct = sum(opponents[other]['winner'] == code for other in same_wins)
        losses = len(opponents) - wins[code]
        reason = f'共{wins[code]}胜{losses}负'
        if not opponents:
            reason = '该时点仅此一只数值候选，列第1，无对手可比较'
        elif same_wins:
            reason += f'，同胜场组{len(same_wins) + 1}只、组内{direct}胜'
            if list(ranks.values()).count(ranks[code]) > 1:
                reason += '，组内胜场亦相同，并列'
        # 分别列与自己名次最接近的一场胜负；完整对局另行展示。
        beaten = [other for other, match in opponents.items() if match['winner'] == code]
        lost = [other for other, match in opponents.items() if match['winner'] != code]
        for action, group in [('胜', beaten), ('负于', lost)]:
            if group:
                other = min(group, key=lambda c: (abs(ranks[c] - ranks[code]), c))
                reason += f'。{action}{cards[other]["name"]}：{opponents[other]["reason"]}'
        rows.append(dict(code=code, name=cards[code]['name'], rank=ranks[code], wins=wins[code],
                         losses=losses, direct_wins=direct, reason=reason))
    return rows


def run(evidence, *, budget_seconds=180, clock=time.monotonic):
    """只读当期证据，由程序完成全候选逐对比较。未裁决的场次不生成名次。"""
    entries = evidence['candidates']
    cards = {c['code']: c for c in entries}
    total = len(entries) * (len(entries) - 1) // 2
    stage = evidence.get('stage')
    policy, rules = (POLICY_FIVE_MINUTES, RULES_FIVE_MINUTES) if stage == 'open-review-5m' else (POLICY, RULES)
    result = dict(policy=policy, rules=rules, rules_sha256=digest(rules), total=total, rows=[], matches=[],
                  status='incomplete', reason='', evidence=evidence, evidence_sha256=digest(evidence))
    if len(cards) != len(entries):
        result['reason'] = '数值候选代码重复'
        return result
    if not cards:
        result.update(status='not_needed', reason='数值候选为0只，无对局')
        return result
    if len(cards) == 1:
        result.update(status='complete', rows=_rank_rows(cards, []), reason='仅一只候选，无需两两比较')
        return result
    if stage not in WINDOWS:
        result['reason'] = '未知盘中阶段'
        return result
    deadline = clock() + budget_seconds
    sector = evidence.get('sector') or {}
    for idx, (a, b) in enumerate(combinations(sorted(cards), 2), 1):
        if clock() >= deadline:
            result['reason'] = 'PK超时'
            return result
        result['matches'].append(_match(idx, cards[a], cards[b], sector, stage))
    unresolved = [m for m in result['matches'] if m['state'] != 'valid']
    if unresolved:
        pair = unresolved[0]
        result['reason'] = (f'{len(unresolved)}场未能裁决，首场为'
                            f'{cards[pair["a"]]["name"]}与{cards[pair["b"]]["name"]}：{pair["reason"]}')
        return result
    result.update(status='complete', rows=_rank_rows(cards, result['matches']),
                  reason='全体数值候选逐对完成比较')
    return result


def run_model(evidence, *, budget_seconds=60, clock=time.monotonic):
    """把已核验的胜场交给 Astra 排名，按原赛制复算后才出榜。"""
    deadline = clock() + budget_seconds
    result = run(evidence, budget_seconds=budget_seconds, clock=clock)
    if result['status'] != 'complete' or len(result['rows']) < 2:
        return result

    rows = sorted(result['rows'], key=lambda row: row['code'])
    facts = [[i, row['wins'], row['direct_wins']] for i, row in enumerate(rows, 1)]
    packet = dict(date=evidence['date'], cutoff=evidence['cutoff'], source_sha256=result['evidence_sha256'],
                  scores=facts)
    checksum = digest(packet)
    expected = {i: row['rank'] for i, row in enumerate(rows, 1)}
    audit = dict(provider=astra_api.PROVIDER, model=astra_api.MODEL, reasoning_effort=astra_api.REASONING_EFFORT,
                 status='failed', evidence_sha256=checksum)
    result.update(rows=[], status='incomplete', ranking_model=audit)
    prompt = (
        '根据已核验的断板反包 PK 胜场给全部匿名候选排名。'
        '每行是[编号,总胜场,同总胜场组内胜场]。先按总胜场降序，再按同组胜场降序。'
        '两项相同则并列，名次等于1加上严格领先的候选数，例如1、2、2、4。'
        '禁止以编号打破并列。只返回 JSON 对象，字段 evidence_sha256 和 ranks，'
        'ranks 的每项恰含整数 id（编号）和 rank（名次）。'
        '仅回传输入中的 evidence_sha256，每个编号恰出现一次。不要输出 Markdown。\n'
        '输入证据：' + json.dumps(dict(packet, evidence_sha256=checksum), ensure_ascii=False, separators=(',', ':'))
    )
    audit['prompt_sha256'] = digest(prompt)
    try:
        timeout = int(deadline - clock())
        if timeout < 1:
            raise astra_api.AstraError('timeout')
        answer = json.loads(astra_api.generate(prompt, timeout=timeout, schema=RANKING_SCHEMA))
        if clock() >= deadline:
            raise astra_api.AstraError('timeout')
        if (not isinstance(answer, dict) or set(answer) != {'evidence_sha256', 'ranks'}
                or answer['evidence_sha256'] != checksum or not isinstance(answer['ranks'], list)
                or len(answer['ranks']) != len(rows) or any(
                    not isinstance(row, dict) or set(row) != {'id', 'rank'}
                    or any(type(value) is not int for value in row.values()) for row in answer['ranks']
                )):
            raise ValueError('排名回包格式不符')
        ranks = {row['id']: row['rank'] for row in answer['ranks']}
        if ranks != expected:
            raise ValueError('排名与已核验胜场不符')
    except astra_api.AstraError as exc:
        audit['error'] = exc.reason
        result['reason'] = 'Astra 排名超时' if exc.reason == 'timeout' else 'Astra 排名请求失败'
        return result
    except (ValueError, TypeError, RecursionError):
        audit['error'] = 'invalid_structured_response'
        result['reason'] = 'Astra 名次未通过身份、胜场与并列核验'
        return result

    ranked = [dict(rows[number - 1], rank=rank) for number, rank in ranks.items()]
    audit.update(status='complete', response_sha256=digest(answer))
    result.update(status='complete', rows=sorted(ranked, key=lambda row: (row['rank'], row['code'])))
    return result
