"""交易日盘中未完成或延迟批次的钉钉回执。"""
from collections import Counter
from datetime import datetime
import re

from .data import EvidenceError, TZ
from .push_report import MAX_BODY_BYTES, STAGES, compact_rank_lines, comparison_lines, data_gap_lines
from .push_report import public_verdicts
from .windows import OPEN_STAGES


LABELS = {'partial': '证据不完整', 'source_failed': '取数或前序批次核验失败',
          'skipped': '错过采集窗口', 'complete': '采集与评估已完成'}
SOURCES = {'sina': '新浪', 'tdx': '通达信', 'tushare': 'Tushare', 'eastmoney': '东方财富'}
MODEL_ERRORS = {'network_error':'网络异常', 'auth_failed':'鉴权失败', 'rate_limited':'请求限流',
                'quota_exhausted':'额度不足', 'invalid_request':'请求参数异常', 'model_unavailable':'模型不可用',
                'content_validation_failed':'内容未通过核验', 'insufficient_time':'剩余时间不足',
                'timeout': '超时', 'model_start_failed': '未能启动', 'model_process_failed': '进程失败',
                'invalid_structured_response': '返回结果未通过结构校验', 'model_api_failed': '模型 API 调用失败',
                'evidence_exceeds_model_input_limit': '证据超过反重力输入上限'}


def _source_reason(stock):
    coverage_details, failures = [], []
    for attempt in stock.get('source_attempts', []):
        source = SOURCES.get(attempt['source'].partition(':')[0], '行情源')
        reason = attempt.get('reason') or ''
        coverage = re.search(r'覆盖(\d+/\d+)(?:，(?:首)?缺\d{4}-\d{2}-\d{2} (\d{2}:\d{2}):\d{2})?', reason)
        if coverage:
            detail = '分钟覆盖 ' + coverage[1]
            if coverage[2]:
                detail += '，首缺 ' + coverage[2]
            coverage_details.append(source + detail)
            continue
        elif '权限' in reason:
            detail = '权限不足'
        elif 'ProxyError' in reason:
            detail = '代理请求失败'
        elif source == '新浪' and reason.startswith('新浪分钟：'):
            detail = ' ' + reason.removeprefix('新浪分钟：')
        elif source == '新浪' and 'Timeout' in reason:
            detail = '分钟请求超时'
        else:
            detail = '取数或核验失败'
        failures.append(source + detail)
    return '，'.join(dict.fromkeys(coverage_details + failures)) or stock.get('reason') or '证据未通过核验'


def pending_lines(result):
    return [
        f"{label}　{stock['name']}（{stock['code']}）　{_source_reason(stock)}"
        for label, rows in (
            ('待核', result.get('unverified') or []),
            ('前一交易日尾盘待核', (result.get('parent_validation') or {}).get('unverified', [])),
        )
        for stock in rows
    ]


def messages(result, *, delayed):
    status = result['status']
    if status not in LABELS or (status == 'complete' and not delayed):
        raise EvidenceError('运行状态不适用盘中状态通知')
    compact = result['stage'] in OPEN_STAGES and not delayed
    evaluation = result.get('evaluation') or {}
    pk = result.get('pk') or {}
    candidates = result['candidates']
    unverified = result.get('unverified') or []
    excluded = result.get('excluded') or []
    codes = {stock['code'] for stock in candidates}
    verified = (result['candidate_coverage'] and not unverified
                and len(codes) == len(candidates) == result['candidate_count'])
    rows = pk.get('rows') or []
    ranked = (verified and candidates and pk.get('status') == 'complete'
              and len(rows) == len(codes) and {row['code'] for row in rows} == codes)
    label = LABELS[status]
    if compact and verified and status == 'partial':
        label = '候选已核验 · 正式观察名单未确认'
    elif status == 'partial' and unverified:
        label = '候选证据未核全 · PK 排名未计算'
    header = f"### 断板反包 PK · {result['date']} · {STAGES[result['stage']]}\n\n**{label}**"
    if delayed:
        header += '（延迟通知，已过实时排名推送窗口）'
    counts = []
    if verified:
        counts.append(f'数值候选 {len(candidates)} 只')
    elif candidates:
        counts.append(f'已通过数值初筛 {len(candidates)} 只')
    if excluded:
        counts.append(f'已核验排除 {len(excluded)} 只')
    if unverified:
        counts.append(f'待核 {len(unverified)} 只')
    if not verified:
        counts.append('候选总数未计算')
    response = (evaluation.get('response') or {}) if evaluation.get('status') == 'complete' else {}
    environment = response.get('environment')
    if compact and verified:
        if ranked:
            counts.append('PK 已完成')
        if environment:
            counts.append(f'环境「{environment}」')
    blocks = [' · '.join(counts)]
    blocks.extend(pending_lines(result))
    comparison = comparison_lines(result) if not delayed else []
    blocks.extend(comparison[:1])
    coverage_gap = f'{len(unverified)}只原始对象证据未完成，候选总数未计算'
    for gap in dict.fromkeys(result.get('gaps', [])):
        if unverified and gap == coverage_gap:
            continue
        if gap == 'LLM未完成有效结构化评估' and evaluation.get('status') == 'not_run':
            reason = evaluation.get('reason')
            gap = '模型未运行。'
            if reason and not (unverified and reason == '候选覆盖不完整'):
                gap += reason
        elif gap == 'LLM未完成有效结构化评估' and evaluation.get('error') in MODEL_ERRORS:
            gap = '模型评估' + MODEL_ERRORS[evaluation['error']] + '。'
        if compact and gap == '原尾盘批次未通过完整评估，今早不升级为正式符合':
            gap = '上一交易日尾盘评估证据不全'
            parent = result.get('parent') or {}
            if '手写复盘未更新至严格前一开放日' in parent.get('gaps', []) and parent.get('baseline_date'):
                gap += f"（当时缺 {parent['baseline_date']} 手写复盘）"
        blocks.append(('缺口｜' if compact else '') + gap)
    blocks.extend(comparison[1:])
    if compact and len(excluded) == 1 and excluded[0].get('reason'):
        stock = excluded[0]
        blocks.append(f"排除｜{stock['name']}（{stock['code']}），{stock['reason']}。")

    if ranked:
        if not compact:
            blocks.append('截止时点 PK 已完成。' if delayed else '截止时点 PK 已完成，以下为本批名次。')
    elif verified and not candidates:
        blocks.append('无需 PK。')
    elif not (status == 'partial' and unverified):
        blocks.append('PK 排名未计算。')
    if status != 'complete' and not (compact and verified and status == 'partial'):
        blocks.append('正式观察名单未确认。')
    if not delayed or status != 'complete':
        sector = pk.get('evidence', {}).get('sector') or {}
        stamp = sector.get('captured_at')
        if stamp and compact:
            captured = datetime.fromisoformat(stamp).astimezone(TZ)
            blocks.append(f'申万二级行业快照 {captured:%H:%M:%S}')
        elif stamp:
            blocks.append('行业快照采样时间 ' + stamp)
        elif ranked and len(rows) > 1 and not delayed:
            reason = sector.get('reason')
            blocks.append('行业快照未取得' + ('，' + reason if reason else '。'))
        if ranked and not delayed:
            verdicts = public_verdicts(result, response)
            if compact:
                quotes = {stock['code']: stock.get('pct_chg') for stock in candidates}
                blocks.extend(compact_rank_lines(pk, verdicts, set(result['selected_codes']), environment,
                                                 partial=status == 'partial', quotes=quotes))
            else:
                ranks = Counter(row['rank'] for row in rows)
                for row in rows:
                    label = '并列' if ranks[row['rank']] > 1 else ''
                    blocks.append(f"{label}第{row['rank']}名　{row['name']}（{row['code']}）　{row['reason']}")
                    verdict = verdicts.get(row['code'])
                    if verdict:
                        blocks.append(f"本轮评估为{verdict['assessment']}。{verdict['reason']}")
            blocks.extend(data_gap_lines(pk))
        if candidates and (not ranked or delayed):
            blocks.append('初筛名单和逐股凭据见本地报告。')

    pages = [header]
    for block in blocks:
        # 按字符拆开极长的单股逐场依据，两端正文和页码都留出字节空间。
        for start in range(0, len(block), 2000):
            part = '\n\n' + block[start:start + 2000]
            if len((pages[-1] + part).encode()) > MAX_BODY_BYTES - 64:
                pages.append(header)
            pages[-1] += part
    if len(pages) > 1:
        return [page + f'\n\n第 {i}/{len(pages)} 条' for i, page in enumerate(pages, 1)]
    return pages
