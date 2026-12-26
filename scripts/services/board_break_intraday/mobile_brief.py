"""以原始批次核对模型判断，数字、名单与行业归属不经模型转写。"""
from collections import Counter
from datetime import datetime
import time

from services.board_break import turnover
from . import astra_duels, brief_evidence, data, joint, pk, pk_evidence, push_report, status_report


def verify(result):
    """发送前重新验证闭合分钟、全部对局、并列和观察交集，失败不放行排名。"""
    ranking = result['pk']
    evidence = pk_evidence.build_evidence(result)
    if 'sector' in ranking['evidence']:
        evidence['sector'] = ranking['evidence']['sector']
    if data.digest(evidence) != ranking['evidence_sha256'] or evidence != ranking['evidence']:
        raise data.EvidenceError('盘中证据与排名不一致')
    expected = astra_duels.POLICIES.get(result.get('analysis_version'))
    if expected and len(evidence['candidates']) > 1:
        if ranking['policy'] != expected:
            raise data.EvidenceError('PK 规则与分析版本不符')
        checked = pk.verify_model(ranking)
    else:
        checked = pk.run(evidence)
    if checked['status'] != 'complete' or any(data.digest(checked[k]) != data.digest(ranking[k])
            for k in ('rows','matches','total','policy','rules_sha256')):
        raise data.EvidenceError('盘中逐场结果或名次未通过复验')
    audit = result['evaluation']
    if audit.get('facts_sha256') != joint.facts_digest(result):
        raise data.EvidenceError('核验事实与本批不一致')
    if audit['status'] != 'complete':
        if (result['selected_codes'] or result['status'] != 'partial'
                or 'LLM未完成有效结构化评估' not in result['gaps']):
            raise data.EvidenceError('未完成评估不能发布正式观察')
        return None
    payload = result['model_input']
    response = joint.validate(audit['response'], result)
    if (data.digest(brief_evidence.project(result)) != audit['projection_sha256']
            or data.digest(audit['projection']) != audit['projection_sha256']):
        raise data.EvidenceError('模型证据摘要不一致')
    if (any(result[k] != payload[k] for k in ('stage','date','mode','cutoff','context','rules','candidates'))
            or data.digest(response) != audit['response_sha256']
            or data.digest(payload) != audit['evidence_sha256']):
        raise data.EvidenceError('评估未绑定本批证据')
    selected = turnover.selected_codes(result, response)
    if selected != result['selected_codes'] or result['status']=='complete' and result['gaps']:
        raise data.EvidenceError('观察名单或缺口不一致')
    return turnover.effective_response(result, response)


def _industry(sector, rows):
    if not sector.get('captured_at'):
        return ['无同行对比' if len(rows)==1 else '行业待核｜'+(sector.get('reason') or '缺同窗快照')]
    stamp = datetime.fromisoformat(sector['captured_at']).astimezone(data.TZ)
    info = sector['by_code']
    valid = [(v['median_pct'],v['up_pct'],v['industry'],c)
             for c,v in info.items() if v.get('status')=='complete']
    lines = [f"行业 {stamp:%H:%M:%S} · {sector['basis']}，剔除本股"]
    if valid:
        lo, hi = min(valid), max(valid)
        def label(item):
            median, up, industry, code = item
            return f'{industry} {median:+.2f}%（上涨占{up:.1f}%）'
        lines.append('同行中位涨幅对比｜'+label(hi)+'、'+label(lo)
                     if hi[0] != lo[0] else '同行中位数｜'+label(hi))
    lines.extend('缺口｜' + gap for gap in push_report.industry_gaps(sector, rows))
    return lines


def _opening_moves(result, cards):
    # 只比较两期同源、重叠分钟完全一致的样本。名次没动也展示最值得复核的变化。
    comp = result.get('opening_comparison') or {}
    if (result['stage'] != 'open-review' or comp.get('status') != 'complete'
            or comp.get('changes') or comp.get('gaps') or not comp.get('ranks')):
        return []
    changes = []
    for code, card in cards.items():
        start = card['path'].get('09:35')
        end = card['pct_chg']
        if start is None or start == end:
            continue
        changes.append((start < 0 < end or end < 0 < start, abs(end-start),
                        f"{card['name']} {start:+.2f}%→{end:+.2f}%"))
    return ['较昨收｜'+'、'.join(v[-1] for v in sorted(changes, reverse=True)[:2])] if changes else []


def _duel(row, opponents, positions):
    if not opponents:
        return '无对手'
    code = row['code']
    # 优先取同胜组，否则展示最接近名次的对局。精确胜负按实际裁决，不从名次推断。
    other, match = min(opponents, key=lambda pair: (
        positions[pair[0]]['wins'] != row['wins'],
        abs(positions[pair[0]]['rank']-row['rank']), pair[0]))
    if match.get('method') == 'astra':
        return ('胜' if match['winner']==code else '负于') + positions[other]['name'] + '（' + match['decision'] + '）'
    reason = {'sector_dominance':'行业', 'corroborated':'承接和走势', 'support':'承接',
              'trend':'走势', 'unanimous_support':'承接全项', 'unanimous_trend':'走势全项',
              'trend_precedence':'截止走势'}[match['decision']]
    return reason + ('胜' if match['winner']==code else '负于') + positions[other]['name']


def render(result, response):
    ranking = result['pk']
    rows = ranking['rows']
    names = {r['code']:r for r in rows}
    info = ranking['evidence'].get('sector') or {}
    cards = {r['code']:r for r in ranking['evidence']['candidates']}
    ties = Counter(row['rank'] for row in rows)
    opponents = push_report._opponents(ranking)
    themes = result.get('theme_evidence') or {}
    verdicts = {v['code']:v for v in (response or {}).get('candidates',[])}
    selected = result['selected_codes']
    factors = {r['code']: r.get('turnover') for r in result['candidates']}
    header = f"### 断板反包 · {result['date']} · {result['cutoff'][11:16]}"
    totals = f"候选 {len(rows)} 只 · 排除 {len(result['excluded'])} 只 · PK {ranking['total']} 场"
    blocks = []
    if response:
        blocks.append(f"**{response['environment']}**｜{response['summary']}")
    if result['status']=='complete':
        watch = '、'.join(names[c]['name'] for c in selected)
        blocks.append(totals + f" · 正式观察 {len(selected)} 只" + ('（'+watch+'）' if watch else ''))
        if not selected and result.get('parent',{}).get('selected_codes')==[]:
            blocks.append('前日尾盘正式观察为空，今早仅复核强弱。')
    else:
        blocks.append(totals + ' · 正式观察待核')
        for gap in result['gaps']:
            if gap == 'LLM未完成有效结构化评估':
                gap = '模型评估' + status_report.MODEL_ERRORS.get(result['evaluation'].get('error'),'未完成')
            blocks.append('缺口｜'+gap)
    blocks.extend(_industry(info, rows))
    blocks.extend(result.get('comparison_notes',[]))
    blocks.extend(_opening_moves(result, cards))
    blocks.extend(push_report.data_gap_lines(ranking))
    blocks.append('题材仅列前夜已核验成员，未列待核，不作涨因。' if themes.get('by_code')
                  else '题材成员未核实，仅列行业。')
    if any(m.get('method')=='sector' for m in ranking['matches']):
        blocks.append('行业胜负看同行中位涨幅和上涨占比，两项均领先才胜。')
    win_counts = Counter(row['wins'] for row in rows)
    for row in rows:
        code = row['code']
        card = cards[code]
        peer = info.get('by_code',{}).get(code) or {}
        industry = peer.get('industry') or card.get('industry') or '行业待核'
        labels = '、'.join([industry, *themes.get('by_code',{}).get(code,[])])
        rank = ('并列' if ties[row['rank']]>1 else '')+f"第{row['rank']}名"
        verdict = verdicts.get(code)
        assessment = verdict['assessment'] if verdict else '待评估'
        if assessment=='观察':
            assessment = '正式观察' if code in selected else '仅本轮观察'
        body = f"**{rank} {row['name']}**（{code}）· {labels} · {assessment}"
        duel = _duel(row, opponents[code], names)
        record = f"{row['wins']}胜{row['losses']}负"
        if win_counts[row['wins']] > 1:
            record += f"，同胜组内{row['direct_wins']}胜"
        body += f"  \n{record}，{duel}。"
        if factors[code]:
            body += '换手率 · ' + turnover.label(factors[code]) + '。'
        if verdict:
            body += verdict['reason']
        blocks.append(body)
    return push_report._paginate_rank_blocks(header, ('\n\n'+b for b in blocks))


def generate(result, remaining, delayed):
    start = time.monotonic()
    audit = dict(status='fallback', requests=0, version=joint.VERSION)
    if delayed or result['pk']['status']!='complete' or not result['candidate_coverage']:
        return None, dict(audit, reason='status_only')
    try:
        response = verify(result)
        pages = render(result,response)
    except data.EvidenceError:
        raise
    except (ValueError,TypeError,KeyError,AttributeError,IndexError,RecursionError) as exc:
        raise data.EvidenceError('盘中文案和批次未通过复验') from exc
    return pages, dict(audit,status='complete' if response else 'facts_only',
                       provider=result['evaluation']['provider'], model=result['evaluation']['model'],
                       reasoning_effort=result['evaluation'].get('reasoning_effort'), source='evaluation',
                       body_sha256=data.digest(pages), elapsed_ms=round((time.monotonic()-start)*1000,2))
