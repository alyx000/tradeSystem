"""把同一份已归档的盘中 PK 和观察判断排入钉钉消息。"""
from collections import Counter, defaultdict
from datetime import datetime

from services.board_break import turnover
from .data import EvidenceError, TZ
from .windows import OPEN_STAGES, WINDOWS


# 与现有尾盘扫描的钉钉正文预算一致，按 UTF-8 字节计量。
MAX_BODY_BYTES = 18_000
STAGES = {stage: window.title for stage, window in WINDOWS.items()}
MATCH_REASONS = {
    'sector_dominance': '行业中位涨幅与上涨占比均领先',
    'corroborated': '量价承接与走势均占优',
    'support': '量价承接分出高下',
    'trend': '窗口走势分出高下',
    'unanimous_support': '承接与走势分歧，承接指标全项领先',
    'unanimous_trend': '承接与走势分歧，走势指标全项领先',
    'trend_precedence': '承接与走势分歧，按截止走势判胜',
}


def _match_basis(match, industries):
    decision = match['decision']
    if match.get('method') == 'astra':
        return decision + '占优'
    basis = MATCH_REASONS[decision]
    if decision == 'sector_dominance':
        industry = industries.get(match['winner'], {}).get('industry')
        if industry:
            basis = industry + '中位涨幅与上涨占比均领先'
    return basis


def _rank_basis(row, opponents, standings, industries):
    # 老归档没有当前的逐场裁决字段时，沿用原排名依据。
    if not opponents or any(match.get('method') != 'astra' and match.get('decision') not in MATCH_REASONS for _, match in opponents):
        return row['reason'].rstrip('。')

    closest = sorted(opponents, key=lambda pair: (abs(standings[pair[0]]['rank'] - row['rank']), pair[0]))
    reasons = {}
    for other, match in closest:
        winner = match['winner']
        won = winner == row['code']
        if won in reasons:
            continue
        basis = _match_basis(match, industries)
        action = '胜' if won else '负于'
        reasons[won] = f'{action}{standings[other]["name"]}（{basis}）'
    return '，'.join(reasons[won] for won in (True, False) if won in reasons)


def _opponents(pk):
    opponents = defaultdict(list)
    for match in pk.get('matches', []):
        if match.get('state') == 'valid':
            a, b = match['a'], match['b']
            opponents[a].append((b, match))
            opponents[b].append((a, match))
    return opponents


def compact_rank_lines(pk, verdicts, selected, environment, *, partial=False, quotes=None):
    rows = pk['rows']
    standings = {row['code']: row for row in rows}
    rank_counts = Counter(row['rank'] for row in rows)
    win_counts = Counter(row['wins'] for row in rows)
    opponents = _opponents(pk)
    industries = ((pk.get('evidence') or {}).get('sector') or {}).get('by_code', {})
    matches = pk.get('matches') or []
    single_match = matches[0] if len(rows) == 2 and len(matches) == 1 else {}
    shared_basis = single_match.get('state') == 'valid' and single_match.get('decision') in MATCH_REASONS
    lines = []
    for row in rows:
        code, rank = row['code'], row['rank']
        rank_label = f"{'并列' if rank_counts[rank] > 1 else ''}第{rank}名"
        record = f"{row['wins']} 胜 {row['losses']} 负" if len(rows) > 1 else '单只入围'
        if win_counts[row['wins']] > 1 and 'direct_wins' in row:
            record += f"，同胜场组内 {row['direct_wins']} 胜"
        parts = [f"**{rank_label}　{row['name']}（{code}）**", record]
        change = (quotes or {}).get(code)
        if change is not None:
            parts.append(f'较昨收 {change:+.2f}%')
        if len(rows) > 1 and not shared_basis:
            basis = _rank_basis(row, opponents[code], standings, industries)
            if basis == row['reason'].rstrip('。') and len(basis) > 90:
                basis = '逐场依据见本地报告'
            parts.append(basis)
        verdict = verdicts.get(code)
        if verdict:
            assessment = verdict['assessment']
            if assessment == '观察':
                assessment = '纳入正式观察' if code in selected else '本轮观察，未列入正式名单'
                if partial:
                    assessment = '本轮观察，正式名单未确认'
            parts.append(assessment)
            reason = ' '.join(verdict['reason'].splitlines()).replace('handwritten.raw', '手写复盘原文')
            reason = reason.split('。', 1)[0].split('；', 1)[0].strip()
            covered_by_environment = environment == '不适合' and (
                reason == '环境否决' or (change is not None and assessment == '不纳入'))
            if reason and not covered_by_environment:
                parts[-1] += f"（{reason[:60]}{'…' if len(reason) > 60 else ''}）"
        lines.append(' · '.join(parts))
    if shared_basis:
        basis = _match_basis(single_match, industries)
        loser = single_match['b'] if single_match['winner'] == single_match['a'] else single_match['a']
        contrary = [label for key, label in (('support', '分时承接'), ('trend', '窗口走势'))
                    if (single_match.get(key) or {}).get('direction') == loser]
        if contrary:
            basis += f"。{standings[loser]['name']}的{'和'.join(contrary)}占优"
        lines.append('PK 依据｜' + basis)
    return lines


def comparison_lines(result):
    comp = result.get('opening_comparison')
    if not comp:
        return []
    if comp['status'] == 'unavailable':
        return ['09:35 对照未计算。' + comp['reason']]
    ranks = comp['ranks']
    if ranks is None:
        rank_line = '至少一期排名未核全，名次变化未计算。'
    else:
        movers = [r for r in ranks if r['before'] != r['after'] or r.get('before_tied') != r.get('after_tied')]
        def priority(row):
            before, after = row['before'], row['after']
            return (1 not in (before, after), -abs((before or 0) - (after or 0)))
        def position(row, key):
            return ('并列' if row.get(key + '_tied') else '') + str(row[key] or '未入榜')
        labels = [f"{r['name']} {position(r, 'before')}→{position(r, 'after')}"
                  for r in sorted(movers, key=priority)[:3]]
        rank_line = '、'.join(labels) or ('名次持平' if ranks else '两期均无数值候选')
        if len(movers) > len(labels):
            rank_line += f'（共 {len(movers)} 只变化）'
    changes = comp['changes']
    detail = f"同源重叠 {comp['compared']} 根，{len(changes)} 根有变化" if comp['compared'] else '无可比同源分钟'
    if changes:
        first = changes[0]
        labels = dict(open='开', high='高', low='低', close='收', vol='量', amount='额')
        changed = '、'.join(labels[k] for k in labels if k in first['fields'])
        detail += f"（{first['name']} {first['time'][11:16]} {changed}）"
    if comp['gaps']:
        detail += f"，{len(comp['gaps'])} 只缺可比分钟"
    return ['09:35 → 09:40｜' + rank_line, detail]


def _empty_observation(result, response):
    if result['selected_codes']:
        return ''
    candidates = result['candidates']
    notes = (result.get('context') or {}).get('handwritten') or {}
    verdicts = response['candidates']
    prior = (result.get('parent') or {}).get('selected_codes')
    if response['environment'] in ('不适合', '证据不足'):
        reason = f"环境评估为「{response['environment']}」，未通过观察条件。"
    elif any(v['assessment'] == '观察' for v in verdicts):
        reason = '本轮观察对象与尾盘正式观察名单没有交集。'
    elif notes.get('raw') and all(r['name'] not in notes['raw'] for r in candidates):
        reason = f"{notes['date']} 手写复盘未点名这 {len(candidates)} 只，缺前排身份依据。"
    else:
        counts = Counter(v['assessment'] for v in verdicts)
        reason = '本轮逐股判断为' + '、'.join(f'{k} {v} 只' for k, v in counts.items()) + '。'
    if prior is not None:
        names = {r['code']: r['name'] for key in ('candidates', 'excluded', 'unverified') for r in result.get(key, [])}
        reason += ('尾盘仅观察' + names.get(prior[0], prior[0]) + '。' if len(prior) == 1
                   else f'尾盘正式观察 {len(prior)} 只。')
    return '观察为空｜' + reason


def public_verdicts(result, response):
    response = turnover.effective_response(result, response)
    private_notes = (result.get('context') or {}).get('handwritten') or {}
    return {row['code']: dict(assessment=row['assessment'], reason='' if private_notes.get('raw') else row['reason'])
            for row in response.get('candidates', [])}


def industry_gaps(sector, rows):
    if not sector.get('captured_at') or 'by_code' not in sector:
        return []
    gaps = []
    for row in rows:
        peer = sector['by_code'].get(row['code']) or {}
        identity = f"{row['name']}（{row['code']}）"
        if peer.get('status') == 'bounded':
            gaps.append(f"{identity} 同行最多缺{peer['missing_count']}家，按区间比较")
        elif peer.get('status') != 'complete':
            gaps.append(f"{identity} 同行待核，{peer.get('reason') or '快照不足'}")
    return gaps


def data_gap_lines(pk):
    lines = []
    for row in (pk.get('evidence') or {}).get('candidates', []):
        for field, key, label in (
            ('support_evidence', 'gap', '量价承接'),
            ('support_evidence', 'direction_gap', '上涨分钟成交额占比'),
            ('trend_evidence', 'gap', '窗口走势'),
            ('trend_evidence', 'high_gap', '窗口距高点幅度'),
        ):
            reason = (row.get(field) or {}).get(key)
            if reason:
                lines.append(f"缺口｜{row['name']}（{row['code']}） {label}未计算。{reason}")
    return lines


def _paginate_rank_blocks(header, blocks):
    pages = []
    page = header
    for block in blocks:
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
        return ['\n\n'.join([header, '**数值候选 0 只 · 正式观察 0 只**',
                            '候选覆盖已核验，本期无数值候选可供观察，无需 PK。', *comparison_lines(result)])]

    response = evaluation.get('response') or {}
    verdicts = public_verdicts(result, response)
    if (pk.get('status') != 'complete' or len(rows) != count or {r['code'] for r in rows} != codes
            or evaluation['status'] != 'complete' or verdicts.keys() != codes):
        raise EvidenceError('PK 名次或观察判断未覆盖全部数值候选')
    sector = pk.get('evidence', {}).get('sector') or {}
    stamp = sector.get('captured_at')
    if stamp:
        captured = datetime.fromisoformat(stamp).astimezone(TZ)
        sector_line = f'申万二级行业快照 {captured:%H:%M:%S}（北京时间）'
        if 'mapped_count' in sector:
            decided = sum(m.get('method') == 'sector' or m.get('decision') == '行业' for m in pk.get('matches', []))
            sector_line += f" · 已知归属 {sector['mapped_count']}/{sector['expected']} · 行业裁决 {decided}/{pk['total']} 场"
    elif count == 1:
        sector_line = '单只候选，无需行业对比。'
    else:
        sector_line = sector.get('reason') or '行业快照未取得。'
    headline = f"环境评估「{response['environment']}」 · 数值候选 {count} 只 · 正式观察 {len(selected)} 只"
    header += f'\n\n**{headline}**'
    empty_reason = _empty_observation(result, turnover.effective_response(result, response))
    if stage == 'open-review-5m':
        if response['environment'] in ('不适合', '证据不足'):
            empty_reason = ''
        header = '\n\n'.join(filter(None, [header, empty_reason, sector_line]))
        lines = compact_rank_lines(pk, verdicts, selected, response['environment'])
        return _paginate_rank_blocks(header, ('\n\n' + line for line in lines + data_gap_lines(pk)))
    overview = comparison_lines(result)
    header = '\n\n'.join(filter(None, [header, *overview[:1], empty_reason, *overview[1:], sector_line]))

    rank_counts = Counter(row['rank'] for row in rows)
    win_counts = Counter(row['wins'] for row in rows)
    standings = {row['code']: row for row in rows}
    opponents = _opponents(pk)

    blocks = []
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
        elif assessment == '观察' and stage in OPEN_STAGES:
            assessment = '仅本轮观察（前一交易日未列入正式观察）'
        reason = _rank_basis(row, opponents[code], standings, sector.get('by_code', {}))
        observation = ' '.join(verdict['reason'].splitlines())
        observation = observation.replace('handwritten.raw', '手写复盘原文').replace('；', '。')
        blocks.append(f"\n\n**{rank_label}　{row['name']}（{code}） · {record}**"
                      f"\n\n- PK｜{reason}。\n- 观察｜{assessment}。{observation}")
    blocks.extend('\n\n' + line for line in data_gap_lines(pk))
    return _paginate_rank_blocks(header, blocks)
