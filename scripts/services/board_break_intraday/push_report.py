"""把同一份已归档的盘中 PK 和观察判断排入钉钉消息。"""
from collections import Counter, defaultdict
from datetime import datetime

from .data import EvidenceError, TZ


# 与现有尾盘扫描的钉钉正文预算一致，按 UTF-8 字节计量。
MAX_BODY_BYTES = 18_000
STAGES = {'tail': '14:50 尾盘', 'open-review': '09:40 开盘十分钟复核'}
MATCH_REASONS = {
    'sector_dominance': '行业中位涨幅与上涨占比均领先',
    'corroborated': '量价承接与走势均占优',
    'support': '量价承接分出高下',
    'trend': '窗口走势分出高下',
    'unanimous_support': '承接与走势分歧，承接指标全项领先',
    'unanimous_trend': '承接与走势分歧，走势指标全项领先',
    'trend_precedence': '承接与走势分歧，按截止走势判胜',
}


def _rank_basis(row, opponents, standings, industries):
    # 老归档没有当前的逐场裁决字段时，沿用原排名依据。
    if not opponents or any(match.get('decision') not in MATCH_REASONS for _, match in opponents):
        return row['reason'].rstrip('。')

    closest = sorted(opponents, key=lambda pair: (abs(standings[pair[0]]['rank'] - row['rank']), pair[0]))
    reasons = {}
    for other, match in closest:
        winner = match['winner']
        won = winner == row['code']
        if won in reasons:
            continue
        decision = match['decision']
        basis = MATCH_REASONS[decision]
        if decision == 'sector_dominance':
            industry = industries.get(winner, {}).get('industry')
            if industry:
                basis = industry + '中位涨幅与上涨占比均领先'
        action = '胜' if won else '负于'
        reasons[won] = f'{action}{standings[other]["name"]}（{basis}）'
    return '，'.join(reasons[won] for won in (True, False) if won in reasons)


def messages(result):
    stage = result['stage']
    pk = result.get('pk') or {}
    rows = pk.get('rows', [])
    codes = {row['code'] for row in result['candidates']}
    count = result['candidate_count']
    selected = set(result['selected_codes'])
    evaluation = result['evaluation']
    if (stage not in STAGES or not result['candidate_coverage'] or result.get('unverified')
            or count != len(result['candidates']) or count != len(codes) or not selected <= codes):
        raise EvidenceError('盘中候选覆盖未经完整核验')
    header = f"### 断板反包 PK · {result['date']} · {STAGES[stage]}"
    if count == 0:
        if pk.get('status') != 'not_needed' or rows or evaluation['status'] != 'not_needed':
            raise EvidenceError('空候选与 PK 或观察结果不一致')
        return [header + '\n\n**数值候选 0 只 · 正式观察 0 只**\n\n候选覆盖已核验，无需 PK。']

    response = evaluation.get('response') or {}
    verdicts = {row['code']: row for row in response.get('candidates', [])}
    if (pk.get('status') != 'complete' or len(rows) != count or {r['code'] for r in rows} != codes
            or evaluation['status'] != 'complete' or verdicts.keys() != codes):
        raise EvidenceError('PK 名次或观察判断未覆盖全部数值候选')
    sector = pk.get('evidence', {}).get('sector') or {}
    stamp = sector.get('captured_at')
    if stamp:
        captured = datetime.fromisoformat(stamp).astimezone(TZ)
        sector_line = f'申万二级行业快照 {captured:%H:%M:%S}（北京时间）'
    elif count == 1:
        sector_line = '单只候选，无需行业对比。'
    else:
        sector_line = sector.get('reason') or '行业快照未取得。'
    header += (f"\n\n**环境评估「{response['environment']}」 · 数值候选 {count} 只 · 正式观察 {len(selected)} 只**"
               f"\n\n{sector_line}")

    rank_counts = Counter(row['rank'] for row in rows)
    win_counts = Counter(row['wins'] for row in rows)
    standings = {row['code']: row for row in rows}
    opponents = defaultdict(list)
    for match in pk.get('matches', []):
        if match.get('state') == 'valid':
            a, b = match['a'], match['b']
            opponents[a].append((b, match))
            opponents[b].append((a, match))

    pages = []
    page = header
    for row in rows:
        code = row['code']
        rank = row['rank']
        rank_label = f"{'并列' if rank_counts[rank] > 1 else ''}第{rank}名"
        record = f"{row['wins']} 胜 {row['losses']} 负" if count > 1 else '单只入围'
        if win_counts[row['wins']] > 1 and 'direct_wins' in row:
            record += f" · 同胜场组内 {row['direct_wins']} 胜"
        verdict = verdicts[code]
        assessment = verdict['assessment']
        if assessment == '观察' and code in selected:
            assessment = '纳入正式观察'
        elif assessment == '观察' and stage == 'open-review':
            assessment = '仅本轮观察（前一交易日未列入正式观察）'
        reason = _rank_basis(row, opponents[code], standings, sector.get('by_code', {}))
        observation = ' '.join(verdict['reason'].splitlines())
        observation = observation.replace('handwritten.raw', '手写复盘原文').replace('；', '。')
        block = (f"\n\n**{rank_label}　{row['name']}（{code}） · {record}**"
                 f"\n\n- PK｜{reason}。\n- 观察｜{assessment}。{observation}")
        # 每只候选整段分页，为分段页码预留空间。
        if len((page + block).encode()) > MAX_BODY_BYTES - 64:
            if page != header:
                pages.append(page)
            page = header
        if len((page + block).encode()) > MAX_BODY_BYTES - 64:
            raise EvidenceError('单只候选说明超出钉钉正文预算')
        page += block
    pages.append(page)
    if len(pages) == 1:
        return pages
    return [page + f'\n\n第 {i}/{len(pages)} 条' for i, page in enumerate(pages, 1)]
