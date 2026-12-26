"""用已核验的扫描事实撰写和复核钉钉简报。"""
from collections import Counter
from datetime import datetime
import json
import time

from services.board_break import turnover
from .data import TZ, digest
from . import astra_api, astra_duels, copy_check, push_report, status_report


MAX_SECONDS = 120
def _facts(result, delayed):
    candidates = result['candidates']
    codes = {stock['code'] for stock in candidates}
    unverified = result.get('unverified') or []
    verified = (result.get('candidate_coverage') is True and not unverified
                and result.get('candidate_count') == len(candidates) == len(codes))
    pk = result.get('pk') or {}
    rows = pk.get('rows') or []
    ranked = (verified and codes and pk.get('status') == 'complete'
              and len(rows) == len(codes) and {row['code'] for row in rows} == codes)
    selected = set(result.get('selected_codes') or [])
    totals = {
        '数值候选': len(candidates) if verified else None,
        '正式观察': len(selected) if result['status'] == 'complete' else None,
    }
    if candidates and not verified:
        totals['初筛通过'] = len(candidates)
    if result.get('excluded'):
        totals['已核验排除'] = len(result['excluded'])
    if unverified:
        totals['待核'] = len(unverified)
    if ranked and not delayed and type(pk.get('total')) is int:
        totals['PK场次'] = pk['total']
    pk_status = '已完成' if ranked else '无需 PK' if verified and not codes else 'PK 排名未计算'

    evaluation = result.get('evaluation') or {}
    response = (evaluation.get('response') or {}) if evaluation.get('status') == 'complete' else {}
    response = turnover.effective_response(result, response)
    sector = (pk.get('evidence') or {}).get('sector') or {}
    stamp = sector.get('captured_at')
    sector_time = datetime.fromisoformat(stamp).astimezone(TZ).strftime('%H:%M:%S') if stamp and not delayed else None
    omissions = status_report.pending_lines(result)
    for gap in result.get('gaps', []):
        if unverified and gap == f'{len(unverified)}只原始对象证据未完成，候选总数未计算':
            continue
        if gap == 'LLM未完成有效结构化评估':
            if evaluation.get('status') == 'not_run':
                gap = '模型未运行'
            elif evaluation.get('error') in status_report.MODEL_ERRORS:
                gap = '模型评估' + status_report.MODEL_ERRORS[evaluation['error']]
        omissions.append(gap)
    if ranked and len(rows) > 1 and not stamp and not delayed:
        omissions.append(sector.get('reason') or '行业快照未取得')
    if ranked and not delayed:
        omissions.extend(push_report.industry_gaps(sector, rows))
    if not delayed:
        omissions.extend(line.removeprefix('缺口｜') for line in push_report.data_gap_lines(pk))

    ranking = []
    if ranked and not delayed:
        tied = Counter(row['rank'] for row in rows)
        standings = {row['code']: row for row in rows}
        opponents = push_report._opponents(pk)
        industries = sector.get('by_code') or {}
        verdicts = {row['code']: row['assessment'] for row in response.get('candidates', [])}
        for row in rows:
            code, rank = row['code'], row['rank']
            assessment = verdicts.get(code, '观察判断未核验')
            if assessment == '观察':
                assessment = '纳入正式观察' if code in selected else '仅本轮观察'
            ranking.append(dict(
                名次=rank, 并列=tied[rank] > 1, 名称=row['name'], 代码=code,
                胜场=row['wins'], 负场=row['losses'], 观察=assessment,
                排名依据=push_report._rank_basis(row, opponents[code], standings, industries),
            ))

    focus = bool(ranking and response and result.get('analysis_version') == astra_duels.VERSION)
    if focus:
        reasons = {item['code']: item['reason'] for item in response['candidates']}
        for item in ranking:
            item['逐股判断'] = reasons[item['代码']]
            del item['排名依据']

    first_screen = push_report.comparison_lines(result) if not delayed else []
    preview = bool(ranked and not delayed and result.get('comparison_notes'))
    if preview:
        first_screen = list(dict.fromkeys([*first_screen, *result['comparison_notes']]))
        if (result.get('theme_evidence') or {}).get('gaps'):
            omissions.append('前夜题材覆盖未核全')
    if not delayed and result['status'] == 'complete' and not selected:
        explanation = push_report._empty_observation(result, response) if response and candidates else ''
        if explanation:
            first_screen.append(explanation.removeprefix('观察为空｜'))
        elif not candidates:
            first_screen.append('本期无数值候选可供观察')
    comparison = (result.get('opening_comparison') or {}) if not delayed else {}
    missing_compared = len(comparison.get('gaps') or [])
    if comparison.get('status') == 'unavailable':
        omissions.extend(push_report.comparison_lines(result))
    return {
        '日期': result['date'], '时点': result['cutoff'][11:16], '阶段': push_report.STAGES[result['stage']],
        '状态': status_report.LABELS[result['status']], '延迟': delayed, '汇总': totals, 'PK状态': pk_status,
        '环境评估': response.get('environment') if not delayed else None, '行业快照': sector_time,
        '数据缺口': list(dict.fromkeys(omissions)), 'PK名次': ranking, '补充事实': first_screen,
        **({'榜前核验': True} if preview and not focus else {}),
        **({'跨时点缺可比分钟的股票数': missing_compared} if missing_compared else {}),
    }


def generate(result, remaining_seconds, delayed=False):
    """将本次核验事实交给 Astra，合格正文直接用于发送。"""
    if not result.get('analysis_version'):
        return _write(result, remaining_seconds, delayed)

    from . import joint, mobile_brief
    start = time.monotonic()
    # 保留正式入口的证据复验，历史批次只使用本地归档，不重新请求定稿。
    pages, receipt = mobile_brief.generate(result, remaining_seconds, delayed)
    if (result['analysis_version'] != joint.VERSION or result['mode'] != 'live' or delayed
            or receipt['status'] == 'facts_only'):
        return pages, receipt
    written, audit = _write(result, remaining_seconds - (time.monotonic() - start), delayed)
    if written:
        # 数字和否决原因由已复验的证据直接排版，不依赖自由文案逐个转述。
        lines = [f"{row['name']}（{row['code']}） · {turnover.label(row['turnover'])}"
                 for row in result['candidates'] if row.get('turnover')]
        if lines:
            written[-1] += '\n\n**换手率**  \n' + '  \n'.join(lines)
        if len(written[-1].encode()) <= push_report.MAX_BODY_BYTES:
            return written, dict(audit, source='astra', version=joint.VERSION, body_sha256=digest(written))
        audit.update(status='fallback', reason='turnover_overflow')
    if pages:
        return pages, dict(receipt, status='fallback', reason=audit['reason'], drafting=audit,
                           requests=audit['requests'])
    return None, audit


def _brief(facts):
    if any('逐股判断' in row for row in facts['PK名次']):
        brief = {k: v for k, v in facts.items() if k not in ('PK状态', '延迟', '阶段')}
        if facts['状态'] == status_report.LABELS['complete']:
            del brief['状态']
        brief['PK名次'] = [{k: v for k, v in row.items() if k not in ('胜场', '负场')}
                         for row in facts['PK名次']]
        return brief
    # 只提供一场有判别力的对局。复验仍使用完整依据，不能用模型文本反推事实。
    rows = [dict(row, 排名依据=copy_check.compact_basis(row['排名依据'])) for row in facts['PK名次']]
    return dict(facts, PK名次=rows)


def _write(result, remaining_seconds, delayed):
    facts = _facts(result, delayed)
    audit = dict(provider=astra_api.PROVIDER, model=astra_api.MODEL, reasoning_effort=astra_api.REASONING_EFFORT,
                 status='fallback', requests=0, evidence_sha256=digest(facts))
    budget = min(MAX_SECONDS, int(remaining_seconds) - 3)
    if budget < 5:
        return None, dict(audit, reason='insufficient_time')
    guidance = (
        '根据核验结果自由写一条精简的钉钉正文，手机上能快速看出结论和各股差异。'
        '突出逐股判断，保留每股的名次、并列关系、名称、完整代码、观察结论和判断短句，省去逐场战报、流程和重复标题，能合并的共性结论只说一次。'
        '汇总、环境、行业快照时间、补充事实和缺口只交代一次，保留关键措辞、对象、原因与数字。'
        '空值是未核实。不推测，不给交易建议。直接输出正文。'
    )
    if facts['PK名次'] and '逐股判断' not in facts['PK名次'][0]:
        guidance += '旧批次保留胜负场数和一条对手依据。'
    prompt = guidance + '\n\n' + json.dumps(_brief(facts), ensure_ascii=False)
    if len(prompt.encode()) > 48_000:
        return None, dict(audit, reason='input_too_large')
    try:
        audit['requests'] = 1
        body = astra_api.generate(prompt, timeout=budget)
        rendered = copy_check.check(dict(status='SUCCESS', response=body), facts, push_report.MAX_BODY_BYTES)
    except astra_api.AstraError as exc:
        return None, dict(audit, reason=exc.reason)
    except (ValueError, TypeError, RecursionError) as exc:
        # 回执只保留固定分类，不记录未通过校验的正文或异常原文。
        issue = {
            '正文含未核验的数字或名次': 'unverified_number_or_rank',
            '观察分类数量与逐股结论不符': 'assessment_count_mismatch',
            '数量与扫描结果不符': 'summary_count_mismatch',
            '环境评估缺失或不符': 'environment_mismatch',
            'PK 名次或并列关系不符': 'rank_mismatch',
            '逐股排名依据遗漏或不符': 'rank_basis_mismatch',
            '逐股观察结论遗漏或不符': 'assessment_mismatch',
            '开盘对照或观察名单说明未在榜前保留': 'first_screen_mismatch',
            '缺口的对象、指标或原因缺失': 'gap_mismatch',
        }.get(str(exc), 'other')
        return None, dict(audit, reason='invalid_response', validation_issue=issue)
    return rendered, dict(audit, status='complete', body_sha256=digest(rendered))
