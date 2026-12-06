"""Compact DingTalk copy derived from a sealed final report."""
import hashlib
import math
import re
from pathlib import Path

from . import final_cohorts
from . import final_comparison
from .enrich import read, sha
from tools.volume_buildup_recent import encode

FORMAT = 'volume-highlights-2026-12-06'


def render(recent, data):
    counts = recent['counts']
    changes = data['changes']
    candidates = data['persistence']['candidates']
    day = recent['date']
    title = f"### 堆量观察 · {int(day[5:7])}月{int(day[8:])}日"
    new_a = len(changes['stages']['A']['new'])
    new_note = f"（新增 {new_a}）" if changes['previous_date'] and new_a else ''
    totals = f"持续堆量 **{counts['current_A']} 只**{new_note}　涨停后缩量 **{counts['current_B']} 只**"
    paragraphs = [title, totals]
    featured, ties, notes = {}, [], []

    def highlight(leaders, fact, tie_text):
        if len(leaders) == 1:
            stock = leaders[0]
            heading = f"**{stock['name']}** {stock['code'][:6]} · {stock.get('industry') or '行业待核'}"
            featured.setdefault(stock['code'], [heading]).append(fact)
        else:
            ties.append(tie_text)

    complete = [p for p in candidates if p['status'] == 'complete']
    ranked = [p for p in complete if p.get('industry') != '未分类' and p.get('relative5') is not None]
    if ranked:
        best = max(p['relative5'] for p in ranked)
        leaders = [p for p in ranked if p['relative5'] == best]
        if not math.isfinite(best) or best <= 0:
            raise ValueError('板块相对量能无效')
        fact = f"可比候选中5日相对放量最高，为板块中位数的 **{best:.2f} 倍**"
        if len(leaders) == 1:
            p = leaders[0]
            if p['valid_n'] < p['members']:
                fact += f"（板内第 {p['rank5']}，{p['valid_n']}/{p['members']} 只可比）"
            else:
                fact += f"（板内 {p['rank5']}/{p['valid_n']}）"
        highlight(leaders, fact + '。', f"可比候选中 {len(leaders)} 只5日相对放量并列最高，均为各板块中位数的 {best:.2f} 倍。")
    if complete:
        longest = max(p['streaks']['2']['days'] for p in complete)
        if longest:
            leaders = [p for p in complete if p['streaks']['2']['days'] == longest]
            capped = any(p['streaks']['2']['at_least'] for p in leaders)
            days = ('至少 ' if capped else '') + str(longest)
            scope = '可核样本中' if len(complete) < len(candidates) else ''
            fact = f"{scope}放量持续最久，连续 **{days} 天** 达到此前20日均量的2倍。"
            tie = (f"有 {len(leaders)} 只过去 {longest} 天每天量达2倍，更早起点待核。"
                   if capped else f"{scope}有 {len(leaders)} 只持续放量并列最久，连续 {days} 天达到此前20日均量的2倍。")
            highlight(leaders, fact, tie)

    events = [event for row in recent['rows'] if 'B' in row['current_stages']
              for event in row['events'] if event['stage'] == 'B' and event['occurrence_date'] == day]
    if len(events) != counts['current_B']:
        raise ValueError('涨停回调事件与当日数量不符')
    if events:
        last_limit = max(e['limit_date'] for e in events)
        latest = [e for e in events if e['limit_date'] == last_limit]
        if len(latest) == 1:
            e = latest[0]
            fact = (f"{last_limit[5:]} 涨停，回调 {e['pullback_bars']} 根，"
                    f"均量缩至堆量及涨停期的 **{e['post_mean_ratio']:.0%}**。")
        else:
            fact = ''
        highlight(latest, fact, f"涨停后缩量组有 {len(latest)} 只同在最近的 {last_limit[5:]} 涨停。")

    paragraphs.extend('  \n'.join(block) for block in featured.values())
    paragraphs.extend(ties)
    history = counts['historical_only_observed'] - counts['current_unknown_observed']
    if history:
        notes.append(f"近5日另有 {history} 只仅在此前命中")
    if counts['current_unknown_observed']:
        notes.append(f"历史命中中 {counts['current_unknown_observed']} 只今日待核")
    if counts['pending_limit_down']:
        notes.append(f"跌停资格待核 {counts['pending_limit_down']} 只")
    if changes['A_to_B']:
        notes.append(f"A 转 B {len(changes['A_to_B'])} 只")
    if not changes['previous_date']:
        notes.append('上期变化待核')
    else:
        unknown = {code for group in changes['stages'].values() for key in ('entry_unknown', 'exit_unknown')
                   for code in group[key]}
        if unknown:
            notes.append(f"名单变化待核 {len(unknown)} 只")
    structures = [s['status'] for row in recent['rows'] for s in row['B_structures']]
    broken = structures.count('结构已失效')
    uncertain = len(structures) - broken - structures.count('未跌破原结构低点')
    if broken:
        notes.append(f"旧回调结构失效 {broken} 个")
    if uncertain:
        notes.append(f"旧回调结构待核 {uncertain} 个")
    if len(ranked) < len(candidates):
        notes.append(f"5日板内可比 {len(ranked)}/{len(candidates)} 只")
    if len(complete) < len(candidates):
        notes.append(f"持续性可核 {len(complete)}/{len(candidates)} 只")
    if notes:
        paragraphs.append('，'.join(notes) + '。')
    if data['status'] == 'partial':
        c = data['market_coverage']
        coverage = f"部分覆盖 · 行情 {c['target_covered']}/{c['eligible_universe']}"
        if len(recent['verified_dates']) < 5:
            coverage += f"，形态 {len(recent['verified_dates'])}/5 日"
        paragraphs.append(coverage + '。')
    return '\n\n'.join(paragraphs) + '\n', list(featured)


def prepare(run, full_report, input_by):
    run, full = Path(run).resolve(), Path(full_report).resolve()
    if full.parent != run / 'enhanced-v2/final-comparison' or not re.fullmatch(r'[0-9a-f]{64}\.full\.md', full.name):
        raise ValueError('短卡需要本次最终完整报告')
    key = full.name.split('.')[0]
    evidence = full.with_name(key + '.json')
    validation = full.with_name(key + '.validation.json')
    detailed_list = full.with_name(key + '.mobile.md')
    data, checked = read(evidence), read(validation)
    if (checked['status'] != 'passed' or data['status'] not in ('partial', 'complete')
            or checked['date'] != run.name or data['date'] != run.name
            or data['version'] != final_comparison.VERSION or checked['version'] != data['version']
            or sha(evidence) != key or checked['evidence_sha256'] != key
            or sha(full) != checked['full_report_sha256'] or sha(detailed_list) != checked['mobile_sha256']):
        raise ValueError('最终报告、完整名单或摘要校验不通过')
    source = Path(data['recent_evidence'])
    recent, _ = final_cohorts.verified_recent(run, source, {})
    counts = recent['counts']
    if (source.stem != checked['recent_sha256'] or data['selection_version'] != recent['version']
            or counts != checked['counts'] or counts != data['counts']
            or checked['verified_phone_rows'] != len(recent['rows']) or len(recent['rows']) != counts['union_observed']):
        raise ValueError('完整并集与核验记录不一致')
    current = final_cohorts.snapshot(recent)['signals']
    a_codes = [p['code'] for p in data['persistence']['candidates']]
    if len(a_codes) != len(current['A']) or set(a_codes) != set(current['A']):
        raise ValueError('持续性样本与当日最终 A 组不一致')
    body, featured = render(recent, data)
    if len(featured) > 3 or not set(featured) <= (set(current['A']) | set(current['B'])):
        raise ValueError('短卡列出的对象超出当日名单')
    printed = re.findall(r'^\*\*[^\n]*?\*\* (\d{6}) · ', body, flags=re.M)
    if printed != [code[:6] for code in featured]:
        raise ValueError('短卡正文与列出的股票不一致')
    body_bytes = body.encode()
    body_sha = hashlib.sha256(body_bytes).hexdigest()
    record = dict(date=run.name, input_by=input_by, status='passed', format=FORMAT,
                  collection_status=data['status'], counts=counts, featured_codes=featured,
                  union_checked=len(recent['rows']), evidence_sha256=key, recent_sha256=source.stem,
                  validation_sha256=sha(validation), full_report_sha256=checked['full_report_sha256'],
                  detailed_list_sha256=checked['mobile_sha256'], content_sha256=body_sha,
                  utf8_bytes=len(body_bytes), program_sha256=sha(__file__))
    proof = encode(record).encode()
    edition = hashlib.sha256(proof).hexdigest()
    folder = full.parent / 'phone-cards'
    card, receipt = folder / (edition + '.md'), folder / (edition + '.validation.json')
    program = Path(__file__).read_bytes()
    if hashlib.sha256(program).hexdigest() != record['program_sha256']:
        raise ValueError('短卡生成程序在核验期间发生变化')
    final_comparison.immutable(folder / 'program' / (record['program_sha256'] + '-phone_card.py'), program)
    final_comparison.immutable(card, body_bytes)
    final_comparison.immutable(receipt, proof)
    return body, dict(phone_card=str(card), phone_card_validation=str(receipt),
                      phone_card_validation_sha256=edition, presentation_version=FORMAT)
