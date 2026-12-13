"""Astra 看匿名盘中证据逐场判胜。复核只重放裁决，不用旧胜负覆盖模型。"""
from itertools import combinations
import json
from math import isfinite

from . import astra_api, data
from .windows import WINDOWS

VERSION = 'astra-duels-v2'
POLICY = 'intraday-astra-duels-v1'
BATCH_SIZE = 36
RULES = dict(judge='结合个股量价、均价承接与剔除自身的行业强弱逐场判断，缺失不补零，行业不优先。',
             rank='全场完成后按总胜场、同胜组内胜场降序，仍同则并列。')
METRICS = {
    '走势': {'trend_window_pct': '窗口涨幅', 'trend_from_high_pct': '距窗口高点',
           'recent': '末段涨幅', 'from_open_pct': '相对开盘', 'pct_chg': '较昨收'},
    '承接': {'above_vwap_amount_pct': '均价上方分钟额占比', 'upbar_amount_pct': '上涨分钟额占比',
           'cutoff_vs_vwap_pct': '截止相对均价'},
}
PROMPT = (
    '逐场判断断板候选截至当时谁更强。' + RULES['judge'] +
    '综合分时路径、末段量能变化、回撤修复、均价承接与行业背景，不能单凭绝对成交额或涨幅。'
    '成交额对照为[每段分钟数,前段元,末段元,倍数]。行业按快照，区间重叠不视为领先。'
    'pairs每项为[场号,甲编号,乙编号]。按场号id直接给出胜者编号winner及最关键的优势类别basis。'
    '所选类别须至少有一个双方可比指标胜者更高，行业限不同行业。缺项仅比较其余有效证据，'
    '确实无法判断填winner为0及依据不足。每场恰一次，回传原evidence_sha256。\n输入证据：'
)


def _schema(checksum):
    fields = dict(id={'type': 'integer'}, winner={'type': 'integer'},
                  basis={'type': 'string', 'enum': [*METRICS, '行业', '依据不足']})
    match = dict(type='object', properties=fields, required=list(fields), additionalProperties=False)
    props = dict(evidence_sha256={'type': 'string', 'enum': [checksum]}, matches=dict(type='array', items=match))
    return dict(type='object', properties=props, required=list(props), additionalProperties=False)


def _card(idx, card, sector, window):
    peer = sector.get('by_code', {}).get(card['code']) or {}
    usable = (sector.get('status') in ('complete', 'partial') and sector.get('captured_at')
              and peer.get('status') in ('complete', 'bounded'))
    group = {key: peer.get(key) for key in ('industry', 'status', 'peer_count', 'missing_count', 'reason')}
    if usable:
        group['中位涨幅'] = [peer.get('median_lower'), peer.get('median_upper')]
        group['上涨占比'] = [peer.get('up_pct_lower'), peer.get('up_pct_upper')]
    metrics = {kind: {label: card.get(window.recent_key if key == 'recent' else key)
                      for key, label in fields.items()} for kind, fields in METRICS.items()}
    return dict(id=idx, **metrics, 行业=group, 路径较昨收=card.get('path'), 成交额元=card.get('amount_yuan'),
                成交额对照=card.get('volume_windows'), 承接缺口=(card.get('support_evidence') or {}).get('gap'))


def _packets(evidence, codes):
    cards = {c['code']: c for c in evidence['candidates']}
    window = WINDOWS[evidence['stage']]
    sector = evidence.get('sector') or {}
    views = {i: _card(i, cards[code], sector, window) for i, code in codes.items()}
    pairs = [[n, a, b] for n, (a, b) in enumerate(combinations(codes, 2), 1)]
    checksum = data.digest(evidence)
    for start in range(0, len(pairs), BATCH_SIZE):
        group = pairs[start:start+BATCH_SIZE]
        ids = sorted({i for _, a, b in group for i in (a, b)})
        packet = dict(source_sha256=checksum, cutoff=evidence['cutoff'], 窗口=window.trend_label,
                      末段分钟=window.recent_minutes, 单位='涨跌和占比均为百分数',
                      剔己行业快照=sector.get('captured_at'), 行业口径=sector.get('basis'),
                      行业缺口=sector.get('reason'), cards=[views[i] for i in ids], pairs=group)
        packet['evidence_sha256'] = data.digest(packet)
        prompt = PROMPT + json.dumps(packet, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))
        yield packet, prompt


def _advantages(winner, loser, basis):
    if basis == '行业':
        a, b = winner[basis], loser[basis]
        if not a.get('industry') or not b.get('industry') or a['industry'] == b['industry']:
            return []
        metrics = [(key, a[key][0], b[key][1]) for key in ('中位涨幅', '上涨占比') if key in a and key in b]
    elif basis in METRICS:
        metrics = [(key, val, loser[basis][key]) for key, val in winner[basis].items()]
    else:
        return []
    return [(key, x, y) for key, x, y in metrics
            if all(type(v) in (int, float) and isfinite(v) for v in (x, y)) and x > y]


def _validate(packet, answer, codes):
    if (not isinstance(answer, dict) or set(answer) != {'evidence_sha256', 'matches'}
            or answer['evidence_sha256'] != packet['evidence_sha256']
            or not isinstance(answer['matches'], list) or len(answer['matches']) != len(packet['pairs'])):
        raise ValueError('批次或场数不符')
    views = {row['id']: row for row in packet['cards']}
    left = {i: (a, b) for i, a, b in packet['pairs']}
    results = []
    for row in answer['matches']:
        if (not isinstance(row, dict) or set(row) != {'id', 'winner', 'basis'} or type(row['id']) is not int
                or row['id'] not in left or type(row['winner']) is not int or row['winner'] not in left[row['id']]):
            raise ValueError('场号、对手或胜者无效')
        idx, winner, basis = row['id'], row['winner'], row['basis']
        a, b = left.pop(idx)
        loser = b if winner == a else a
        leads = _advantages(views[winner], views[loser], basis)
        if not leads:
            raise ValueError('胜者依据无可核实优势')
        label = '行业保守边界' if basis == '行业' else basis
        detail = '、'.join(f'{key} {x:.4f}% 对 {y:.4f}%' for key, x, y in leads)
        results.append(dict(id=idx, a=codes[a], b=codes[b], winner=codes[winner], state='valid',
                            method='astra', decision=basis, reason=f'{label}占优（胜方对负方）{detail}'))
    return sorted(results, key=lambda m: m['id'])


def _identity():
    return dict(provider=astra_api.PROVIDER, model=astra_api.MODEL, reasoning_effort=astra_api.REASONING_EFFORT)


def _initial(evidence):
    n = len(evidence['candidates'])
    return dict(policy=POLICY, rules=RULES, rules_sha256=data.digest(RULES), total=n*(n-1)//2,
                rows=[], matches=[], status='incomplete', reason='', evidence=evidence,
                evidence_sha256=data.digest(evidence))


def judge(evidence, rank_rows, budget, clock):
    deadline = clock() + budget
    result = _initial(evidence)
    cards = {c['code']: c for c in evidence['candidates']}
    if len(cards) != len(evidence['candidates']) or evidence.get('stage') not in WINDOWS:
        result['reason'] = '候选代码重复或未知盘中阶段'
        return result
    codes = dict(enumerate(sorted(cards), 1))
    audit = dict(**_identity(), status='failed', batches=[])
    result['ranking_model'] = audit
    try:
        for packet, prompt in _packets(evidence, codes):
            remaining = int(deadline - clock())
            if remaining < 1:
                raise astra_api.AstraError('timeout')
            checksum = packet['evidence_sha256']
            batch = dict(evidence_sha256=checksum, prompt_sha256=data.digest(prompt), request={})
            audit['batches'].append(batch)
            raw = astra_api.generate(prompt, timeout=remaining, schema=_schema(checksum), audit=batch['request'])
            if clock() >= deadline:
                raise astra_api.AstraError('timeout')
            answer = json.loads(raw)
            result['matches'].extend(_validate(packet, answer, codes))
            batch.update(response=answer, response_sha256=data.digest(answer))
    except astra_api.AstraError as exc:
        audit['error'] = exc.reason
        result['reason'] = 'Astra 逐场判断超时' if exc.reason == 'timeout' else 'Astra 逐场请求失败'
        return result
    except (ValueError, TypeError, RecursionError, OverflowError):
        audit['error'] = 'invalid_structured_response'
        result['reason'] = 'Astra 对局未通过批次、覆盖、胜者或依据核验'
        return result
    audit.update(status='complete')
    result.update(status='complete', rows=rank_rows(cards, result['matches']), reason='Astra 全场裁决已核验')
    return result


def verify(ranking, rank_rows):
    try:
        evidence, audit = ranking['evidence'], ranking['ranking_model']
        result = _initial(evidence)
        cards = {c['code']: c for c in evidence['candidates']}
        codes = dict(enumerate(sorted(cards), 1))
        if (len(codes) < 2 or len(codes) != len(evidence['candidates']) or ranking['status'] != 'complete'
                or audit['status'] != 'complete' or any(audit[k] != v for k, v in _identity().items())
                or ranking['rules'] != RULES or ranking['policy'] != POLICY):
            raise ValueError
        for (packet, prompt), batch in zip(_packets(evidence, codes), audit['batches'], strict=True):
            if (batch['evidence_sha256'] != packet['evidence_sha256'] or batch['prompt_sha256'] != data.digest(prompt)
                    or batch['response_sha256'] != data.digest(batch['response'])):
                raise ValueError
            result['matches'].extend(_validate(packet, batch['response'], codes))
        result.update(status='complete', rows=rank_rows(cards, result['matches']))
        return result
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError) as exc:
        raise data.EvidenceError('Astra 对局回执复验失败') from exc
