"""先比较剔己行业双指标，只把未分胜负的对局交给 Astra 比个股。"""
from itertools import combinations
import json
from math import isfinite

from . import astra_api, data
from .windows import WINDOWS

VERSION = 'astra-sector-first-v3'
POLICY = 'intraday-sector-first-astra-v1'
LEGACY_VERSION = 'astra-duels-v2'
LEGACY_POLICY = 'intraday-astra-duels-v1'
POLICIES = {VERSION: POLICY, LEGACY_VERSION: LEGACY_POLICY}
BATCH_SIZE = 36
LEGACY_RULES = dict(judge='结合个股量价、均价承接与剔除自身的行业强弱逐场判断，缺失不补零，行业不优先。',
             rank='全场完成后按总胜场、同胜组内胜场降序，仍同则并列。')
RULES = dict(sector='不同行业剔除本股，同行涨幅中位数与上涨占比的下界均严格超过对方上界时直接判胜。',
             judge='行业未分胜负的对局仅按个股走势和量价承接判断，缺失不补零。',
             rank=LEGACY_RULES['rank'])
METRICS = {
    '走势': {'trend_window_pct': '窗口涨幅', 'trend_from_high_pct': '距窗口高点',
           'recent': '末段涨幅', 'from_open_pct': '相对开盘', 'pct_chg': '较昨收'},
    '承接': {'above_vwap_amount_pct': '均价上方分钟额占比', 'upbar_amount_pct': '上涨分钟额占比',
           'cutoff_vs_vwap_pct': '截止相对均价'},
}
LEGACY_PROMPT = (
    '逐场判断断板候选截至当时谁更强。' + LEGACY_RULES['judge'] +
    '综合分时路径、末段量能变化、回撤修复、均价承接与行业背景，不能单凭绝对成交额或涨幅。'
    '成交额对照为[每段分钟数,前段元,末段元,倍数]。行业按快照，区间重叠不视为领先。'
    'pairs每项为[场号,甲编号,乙编号]。按场号id直接给出胜者编号winner及最关键的优势类别basis。'
    '所选类别须至少有一个双方可比指标胜者更高，行业限不同行业。缺项仅比较其余有效证据，'
    '确实无法判断填winner为0及依据不足。每场恰一次，回传原evidence_sha256。\n输入证据：'
)


PROMPT = (
    RULES['judge'] + '综合分时路径、末段量能变化、回撤修复和均价承接，不能单凭绝对成交额或涨幅。'
    '成交额对照为[每段分钟数,前段元,末段元,倍数]。pairs每项为[原场号,甲编号,乙编号]。'
    '按原场号id给出胜者编号winner和最关键的优势类别basis（走势或承接），场号不一定连续。'
    '所选类别须至少有一项双方可比指标胜者更高，无法判断填winner为0及依据不足。'
    '每场恰一次，回传原evidence_sha256。\n输入证据：'
)


def _schema(checksum):
    fields = dict(id={'type': 'integer'}, winner={'type': 'integer'},
                  basis={'type': 'string', 'enum': [*METRICS, '依据不足']})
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


def _split(evidence, codes, compare_sector, legacy=False):
    decided, pairs, reasons = [], [], {}
    cards = {card['code']: card for card in evidence['candidates']}
    for idx, (a, b) in enumerate(combinations(codes, 2), 1):
        if not legacy:
            left, right = codes[a], codes[b]
            winner, reason = compare_sector(evidence.get('sector') or {}, cards[left], cards[right])
            if winner:
                decided.append(dict(id=idx, a=left, b=right, winner=winner, state='valid',
                                    method='sector', decision='sector_dominance', reason=reason))
                continue
            reasons[idx] = reason
        pairs.append([idx, a, b])
    return decided, pairs, reasons


def _packets(evidence, codes, pairs, legacy=False):
    if not pairs:
        return
    cards = {c['code']: c for c in evidence['candidates']}
    window = WINDOWS[evidence['stage']]
    sector = evidence.get('sector') or {}
    views = {i: _card(i, cards[code], sector, window) for i, code in codes.items()}
    if not legacy:
        for view in views.values():
            del view['行业']
    checksum = data.digest(evidence)
    for start in range(0, len(pairs), BATCH_SIZE):
        group = pairs[start:start+BATCH_SIZE]
        ids = sorted({i for _, a, b in group for i in (a, b)})
        packet = dict(source_sha256=checksum, cutoff=evidence['cutoff'], 窗口=window.trend_label,
                      末段分钟=window.recent_minutes, 单位='涨跌和占比均为百分数',
                      cards=[views[i] for i in ids], pairs=group)
        if legacy:
            packet.update(剔己行业快照=sector.get('captured_at'), 行业口径=sector.get('basis'),
                          行业缺口=sector.get('reason'))
        packet['evidence_sha256'] = data.digest(packet)
        prompt = (LEGACY_PROMPT if legacy else PROMPT) + json.dumps(
            packet, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))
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


def _validate(packet, answer, codes, reasons):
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
        if idx in reasons and basis not in METRICS:
            raise ValueError('行业未分胜负只能比较个股')
        a, b = left.pop(idx)
        loser = b if winner == a else a
        leads = _advantages(views[winner], views[loser], basis)
        if not leads:
            raise ValueError('胜者依据无可核实优势')
        label = '行业保守边界' if basis == '行业' else basis
        detail = '、'.join(f'{key} {x:.4f}% 对 {y:.4f}%' for key, x, y in leads)
        prefix = reasons[idx] + '。' if idx in reasons else ''
        results.append(dict(id=idx, a=codes[a], b=codes[b], winner=codes[winner], state='valid',
                            method='astra', decision=basis, reason=prefix + f'{label}占优（胜方对负方）{detail}'))
    return sorted(results, key=lambda m: m['id'])


def _identity():
    return dict(provider=astra_api.PROVIDER, model=astra_api.MODEL, reasoning_effort=astra_api.REASONING_EFFORT)


def _initial(evidence, legacy=False):
    n = len(evidence['candidates'])
    policy, rules = (LEGACY_POLICY, LEGACY_RULES) if legacy else (POLICY, RULES)
    return dict(policy=policy, rules=rules, rules_sha256=data.digest(rules), total=n*(n-1)//2,
                rows=[], matches=[], status='incomplete', reason='', evidence=evidence,
                evidence_sha256=data.digest(evidence))


def judge(evidence, rank_rows, compare_sector, budget, clock):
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
        result['matches'], pairs, reasons = _split(evidence, codes, compare_sector)
        for packet, prompt in _packets(evidence, codes, pairs):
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
            result['matches'].extend(_validate(packet, answer, codes, reasons))
            batch.update(response=answer, response_sha256=data.digest(answer))
        result['matches'].sort(key=lambda m: m['id'])
        if clock() >= deadline:
            raise astra_api.AstraError('timeout')
    except astra_api.AstraError as exc:
        audit['error'] = exc.reason
        result['reason'] = 'Astra 逐场判断超时' if exc.reason == 'timeout' else 'Astra 逐场请求失败'
        return result
    except (ValueError, TypeError, RecursionError, OverflowError):
        audit['error'] = 'invalid_structured_response'
        result['reason'] = 'Astra 对局未通过批次、覆盖、胜者或依据核验'
        return result
    audit.update(status='complete')
    result.update(status='complete', rows=rank_rows(cards, result['matches']),
                  reason=f"行业判胜 {result['total']-len(pairs)} 场，Astra 个股判胜 {len(pairs)} 场")
    return result


def verify(ranking, rank_rows, compare_sector):
    try:
        evidence, audit = ranking['evidence'], ranking['ranking_model']
        legacy = ranking['policy'] == LEGACY_POLICY
        result = _initial(evidence, legacy)
        cards = {c['code']: c for c in evidence['candidates']}
        codes = dict(enumerate(sorted(cards), 1))
        if (len(codes) < 2 or len(codes) != len(evidence['candidates']) or ranking['status'] != 'complete'
                or audit['status'] != 'complete' or any(audit[k] != v for k, v in _identity().items())
                or any(ranking[k] != result[k] for k in
                       ('rules', 'policy', 'rules_sha256', 'evidence_sha256', 'total'))):
            raise ValueError
        result['matches'], pairs, reasons = _split(evidence, codes, compare_sector, legacy)
        for (packet, prompt), batch in zip(_packets(evidence, codes, pairs, legacy), audit['batches'], strict=True):
            if (batch['evidence_sha256'] != packet['evidence_sha256'] or batch['prompt_sha256'] != data.digest(prompt)
                    or batch['response_sha256'] != data.digest(batch['response'])):
                raise ValueError
            result['matches'].extend(_validate(packet, batch['response'], codes, reasons))
        result['matches'].sort(key=lambda m: m['id'])
        result.update(status='complete', rows=rank_rows(cards, result['matches']))
        if any(data.digest(result[k]) != data.digest(ranking[k]) for k in ('matches', 'rows')):
            raise ValueError
        return result
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError) as exc:
        raise data.EvidenceError('Astra 对局回执复验失败') from exc
