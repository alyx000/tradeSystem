"""把同一份已归档的盘中 PK 和观察判断排入钉钉消息。"""
from collections import Counter
from datetime import datetime

from .data import EvidenceError, TZ


# 与现有尾盘扫描的钉钉正文预算一致，按 UTF-8 字节计量。
MAX_BODY_BYTES = 18_000
STAGES = {'tail': '14:50 尾盘', 'open-review': '09:40 开盘十分钟复核'}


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
        return [header + '\n\n本时点候选覆盖完整，数值候选 0 只，无需 PK。']

    response = evaluation.get('response') or {}
    verdicts = {row['code']: row for row in response.get('candidates', [])}
    if (pk.get('status') != 'complete' or len(rows) != count or {r['code'] for r in rows} != codes
            or evaluation['status'] != 'complete' or verdicts.keys() != codes):
        raise EvidenceError('PK 名次或观察判断未覆盖全部数值候选')
    sector = pk.get('evidence', {}).get('sector') or {}
    stamp = sector.get('captured_at')
    if stamp:
        captured = datetime.fromisoformat(stamp).astimezone(TZ)
        sector_line = f"行业快照采于 {captured.strftime('%Y-%m-%d %H:%M:%S')}（北京时间）。"
    elif count == 1:
        sector_line = '仅一只候选，无需行业对比。'
    else:
        sector_line = '行业快照未取得。' + (sector.get('reason') or '')
    header += (f"\n\n数值候选 {count} 只，正式观察 {len(selected)} 只。"
               f"环境判断为{response['environment']}。\n\n{sector_line}")
    rank_counts = Counter(row['rank'] for row in rows)
    pages = []
    page = header
    for row in rows:
        rank = row['rank']
        rank_label = f"{'并列' if rank_counts[rank] > 1 else ''}第{rank}名"
        verdict = verdicts[row['code']]
        assessment = verdict['assessment']
        if assessment == '观察' and row['code'] not in selected and stage == 'open-review':
            assessment = '本次判断为观察，前一交易日未列入正式观察'
        reason = row['reason'].replace('。胜', '。\n\n胜').replace('。负于', '。\n\n负于')
        block = (f"\n\n**{rank_label}　{row['name']}（{row['code']}）**\n\n{reason}。"
                 f"\n\n观察判断：{assessment}。{verdict['reason']}")
        # 为分段页码预留空间，完整保留每只股票的排名和原始判断。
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
