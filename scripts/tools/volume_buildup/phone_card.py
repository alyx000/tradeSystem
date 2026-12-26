"""Compact DingTalk copy derived from a sealed final report."""
import hashlib
import math
import re
from datetime import date
from pathlib import Path

from . import final_cohorts
from . import final_comparison
from . import phone_wording
from . import phone_tracking
from .enrich import read, sha
from tools.volume_buildup_recent import encode

LEGACY_FORMAT = 'volume-highlights-2026-12-09'
FORMAT = 'volume-highlights-antigravity-2026-12-09'
ANTIGRAVITY_FROM = '2026-12-10'
HISTORY_FROM = '2026-12-11'
HISTORY_LIMIT = 3
TRACKING_FROM = '2026-12-11'
TRACKING_FORMAT = 'volume-tracking-2026-12-13'


def historical_samples(recent, limit=HISTORY_LIMIT):
    samples = []
    for row in recent['rows']:
        if row['current_stages'] or row['current_status'] != '仅历史命中；今日不满足':
            continue
        last_date = row['last_date']
        events = [event for event in row['events'] if event['occurrence_date'] == last_date]
        if last_date >= recent['date'] or last_date not in recent['verified_dates'] or not events:
            raise ValueError('历史命中日期未核验')
        event = max(events, key=lambda event: event['volume_ratio'])
        ratio, stage = event['volume_ratio'], event['stage']
        if not math.isfinite(ratio) or ratio <= 0 or stage not in ('A', 'B'):
            raise ValueError('历史命中形态或堆量倍数无效')
        sample = dict(code=row['code'], name=' '.join(row['name'].split()), occurrence_date=last_date,
                      stage=stage, volume_ratio=ratio)
        if stage == 'B':
            sample['structure_status'] = next((item['status'] for item in row['B_structures']
                                               if item['start_date'] == event['start_date']
                                               and item['limit_date'] == event['limit_date']), '待核验')
        samples.append(sample)
    counts = recent['counts']
    expected = counts['historical_only_observed'] - counts['current_unknown_observed']
    if len(samples) != expected or len({sample['code'] for sample in samples}) != len(samples):
        raise ValueError('仅历史命中名单与核验数量不一致')
    samples.sort(key=lambda sample: (-date.fromisoformat(sample['occurrence_date']).toordinal(),
                                     -sample['volume_ratio'], sample['code']))
    return samples[:limit]


def history_line(sample):
    structure = {'结构已失效': ' · 结构失效', '待核验': ' · 结构待核'}.get(sample.get('structure_status'), '')
    return (f"- {sample['name']} {sample['code'][:6]} · {sample['occurrence_date'][5:]} "
            f"{sample['stage']} · {sample['volume_ratio']:.2f} 倍{structure}")


def render(recent, data, *, select_wording=None, history=None, tracking=None):
    if history is None:
        history = historical_samples(recent) if recent['date'] >= HISTORY_FROM else []
    choices = {}

    def phrase(slot, *options):
        if select_wording is None:
            return options[0]
        choices[slot] = options
        return f'[[{slot}]]'

    counts = recent['counts']
    changes = data['changes']
    candidates = data['persistence']['candidates']
    day = recent['date']
    title = f"### 堆量观察 · {int(day[5:7])}月{int(day[8:])}日"
    new_a = len(changes['stages']['A']['new'])
    new_note = f"（新增 {new_a}）" if changes['previous_date'] and new_a else ''
    complete = [p for p in candidates if p['status'] == 'complete']
    sustained = sum(p['streaks']['2']['days'] >= 2 for p in complete)
    sustained_total = f"**{sustained} 只**" if complete or not candidates else '**待核**'
    if len(complete) < len(candidates):
        sustained_total += f"（可核 {len(complete)}/{len(candidates)} 只）"
    a_total, b_total = f"**{counts['current_A']} 只**", f"**{counts['current_B']} 只**"
    if tracking is None:
        totals = '  \n'.join([
            phrase('three_days', f'三日成交量递增 {a_total}{new_note}',
                   f'三日成交量递增的候选 {a_total}{new_note}'),
            phrase('two_days', f'其中连续至少 2 日量达此前 20 日均量的 2 倍 {sustained_total}',
                   f'其中连续至少两日放量达 2 倍 {sustained_total}（逐日比此前 20 日均量）'),
            phrase('pullback', f'涨停后缩量 {b_total}', f'已核验涨停后缩量 {b_total}'),
        ])
    else:
        totals = '  \n'.join([
            phrase('three_days', f'三日量增 {a_total}{new_note}', f'三日成交量递增 {a_total}{new_note}'),
            phrase('two_days', f'其中连续至少两日达2倍 {sustained_total}', f'其中连续两天及以上达2倍 {sustained_total}'),
            phrase('pullback', f'涨停后缩量 {b_total}', f'涨停后缩量回调 {b_total}')])
    if 'stage_c' in data:
        totals += '  \n' + final_comparison.stage_c.summary(data['stage_c'])
    paragraphs = [title, totals]
    featured, ties, notes = {}, [], []

    def highlight(leaders, fact, tie_text):
        if len(leaders) == 1:
            stock = leaders[0]
            heading = f"**{stock['name']}** {stock['code'][:6]} · {stock.get('industry') or '行业待核'}"
            featured.setdefault(stock['code'], [heading]).append(fact)
        else:
            ties.append(tie_text)

    ranked = [p for p in complete if p.get('industry') != '未分类' and p.get('relative5') is not None]
    if ranked:
        best = max(p['relative5'] for p in ranked)
        leaders = [p for p in ranked if p['relative5'] == best]
        if not math.isfinite(best) or best <= 0:
            raise ValueError('板块相对量能无效')
        ratio = f'**{best:.2f} 倍**'
        if len(leaders) == 1:
            p = leaders[0]
            if p['valid_n'] < p['members']:
                rank = f"（板内第 {p['rank5']}，{p['valid_n']}/{p['members']} 只可比）"
            else:
                rank = f"（板内 {p['rank5']}/{p['valid_n']}）"
            if tracking is None:
                fact = phrase('peer_leader',
                              f'可比候选中5日相对放量最高，为板块中位数的 {ratio}{rank}。',
                              f'5日量比相对同板块在可比候选中最高，是板块中位数的 {ratio}{rank}。')
            else:
                high = p['streaks']['2']
                duration = ('至少' if high['at_least'] else '') + str(high['days'])
                suffix = f' · 连续{duration}天达2倍' if high['days'] else ' · 今日未达2倍'
                fact = phrase('peer_leader',f'5日量倍数为板块中位数的 {ratio}', f'5日相对放量为板块中位数的 {ratio}')
                fact += '  \n' + rank.strip('（）') + suffix
            highlight(leaders, fact, '')
        else:
            ties.append(f"可比候选中 {len(leaders)} 只5日相对放量并列最高，均为各板块中位数的 {best:.2f} 倍。")
    if complete:
        longest = max(p['streaks']['2']['days'] for p in complete)
        if longest:
            leaders = [p for p in complete if p['streaks']['2']['days'] == longest]
            capped = any(p['streaks']['2']['at_least'] for p in leaders)
            days = ('至少 ' if capped else '') + str(longest)
            scope = '可核样本中' if len(complete) < len(candidates) else ''
            tie = (f"有 {len(leaders)} 只过去 {longest} 天每天量达2倍，更早起点待核。"
                   if capped else f"{scope}有 {len(leaders)} 只持续放量并列最久，连续 {days} 天达到此前20日均量的2倍。")
            if len(leaders) == 1:
                if tracking is None:
                    fact = phrase('streak_leader', f'{scope}连续达 2 倍最久，**{days} 天**。',
                                  f'{scope}维持 2 倍日量时间最长，为 **{days} 天**。')
                else:
                    p = leaders[0]
                    prefix = ''
                    if p['code'] not in featured and p.get('rank5'):
                        prefix = f"板内 {p['rank5']}/{p['valid_n']} · "
                        if p['valid_n']<p['members']:
                            prefix = f"板内第{p['rank5']}（可比{p['valid_n']}/{p['members']}） · "
                    if p['code'] in featured:
                        featured[p['code']][-1] = featured[p['code']][-1].rsplit(' · ',1)[0]
                        featured[p['code']][-1] += ' · ' + phrase('streak_leader',
                            f'达2倍最久 **{days}天**', f'连续达2倍最久 **{days}天**')
                        fact = None
                    else:
                        fact = prefix + phrase('streak_leader',f'连续达2倍最久 **{days}天**',f'达2倍最久 **{days}天**')
                if fact:
                    highlight(leaders, fact, '')
            else:
                ties.append(tie)

    events = [event for row in recent['rows'] if 'B' in row['current_stages']
              for event in row['events'] if event['stage'] == 'B' and event['occurrence_date'] == day]
    if len(events) != counts['current_B']:
        raise ValueError('涨停回调事件与当日数量不符')
    if events:
        last_limit = max(e['limit_date'] for e in events)
        latest = [e for e in events if e['limit_date'] == last_limit]
        if len(latest) == 1:
            e = latest[0]
            pullback_days = e['pullback_bars']
            remaining = f"**{e['post_mean_ratio']:.0%}**"
            fact = phrase('pullback_leader',
                          f'{last_limit[5:]} 涨停，回调 {pullback_days} 根，均量缩至堆量及涨停期的 {remaining}。',
                          f'{last_limit[5:]} 涨停后回调 {pullback_days} 根，均量为堆量及涨停期的 {remaining}。')
        else:
            fact = ''
        highlight(latest, fact, f"涨停后缩量组有 {len(latest)} 只同在最近的 {last_limit[5:]} 涨停。")

    if 'stage_c' in data:
        final_comparison.stage_c.highlight(data['stage_c'], featured)
    if 'peer_five' in data:
        for code, block in featured.items():
            if block[0].endswith(' · C 组'):
                block[0] += ' · ' + data['peer_five']['rows'][code]['industry']
            block.append(final_comparison.peer_five.short(data['peer_five'], code))
    paragraphs.extend('  \n'.join(block) for block in featured.values())
    paragraphs.extend(ties)
    if 'history' in data.get('stage_c', {}):
        paragraphs.append(final_comparison.stage_c.history_card(data['stage_c']))
    history_total = counts['historical_only_observed'] - counts['current_unknown_observed']
    if tracking is not None:
        sections = phone_tracking.sections(tracking)
        if 'stage_c' in data:
            sections = [s.replace('**近5日仅历史命中', '**A/B 近5日仅历史命中') for s in sections]
        paragraphs.extend(sections)
    elif history:
        paragraphs.extend([f'**近 5 日仅历史命中 {history_total} 只**', '\n'.join(map(history_line, history))])
    elif history_total:
        notes.append(f"近5日另有 {history_total} 只仅在此前命中")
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
    if notes:
        paragraphs.append('，'.join(notes) + '。')
    if tracking is not None:
        paragraphs.append('日量对比此前20日均量' + (' · 箭头比上日成交量' if history else ''))
    if data['status'] == 'partial':
        c = data['market_coverage']
        coverage = f"部分覆盖 · 行情 {c['target_covered']}/{c['eligible_universe']}"
        if len(recent['verified_dates']) < 5:
            coverage += f"，形态 {len(recent['verified_dates'])}/5 日"
        paragraphs.append(coverage + '。')
    body = '\n\n'.join(paragraphs) + '\n'
    if select_wording is not None:
        phrases = select_wording(body, choices)
        body = re.sub(r'\[\[([a-z_]+)\]\]', lambda match: phrases[match[1]], body)
    return body, list(featured)


def prepare(run, full_report, input_by, *, preview=False):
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
    c_codes = set()
    if 'stage_c' in data:
        group = data['stage_c']
        if (checked.get('stage_c') != group['counts'] or group['date'] != run.name
                or data['program_sha256']['stage_c.py'] != sha(final_comparison.stage_c.__file__)):
            raise ValueError('C 组数量、日期或程序不符')
        c_codes = set(final_comparison.stage_c.current(group))
    elif run.name >= '2026-12-14':
        raise ValueError('缺少 C 组核验记录')
    if 'peer_five' in data:
        peers = final_comparison.peer_five
        comparison = data['peer_five']
        if (checked.get('peer_five_sha256') != peers.digest(comparison)
                or data['program_sha256']['peer_five.py'] != sha(peers.__file__)
                or comparison['end'] != run.name
                or set(comparison['rows']) != (set(current['A']) | set(current['B']) | c_codes)
                or peers.report(comparison) not in full.read_text()
                or peers.report(comparison) not in detailed_list.read_text()):
            raise ValueError('同板块五日涨幅对照或报告核验不通过')
    elif run.name >= '2026-12-15':
        raise ValueError('缺少同板块五日涨幅对照')
    a_codes = [p['code'] for p in data['persistence']['candidates']]
    if len(a_codes) != len(current['A']) or set(a_codes) != set(current['A']):
        raise ValueError('持续性样本与当日最终 A 组不一致')
    folder = full.parent / 'phone-cards'
    wording = {}
    use_antigravity = not preview and run.name >= ANTIGRAVITY_FROM
    program_path = Path(__file__)
    wording_path = Path(phone_wording.__file__)
    programs = {program_path: program_path.read_bytes()}
    if use_antigravity:
        programs[wording_path] = wording_path.read_bytes()
    tracking = None
    if run.name >= TRACKING_FROM:
        for module in (phone_tracking, phone_tracking.persistence):
            path = Path(module.__file__)
            programs[path] = path.read_bytes()
    program_hashes = {path: hashlib.sha256(contents).hexdigest() for path, contents in programs.items()}

    def choose(template, choices):
        phrases, proof = phone_wording.select(folder, template, choices, allow_template=tracking is not None)
        wording.update(proof)
        return phrases

    show_history = run.name >= HISTORY_FROM
    history = historical_samples(recent) if show_history else []
    if run.name >= TRACKING_FROM:
        tracking = phone_tracking.build(run, recent, data, historical_samples(recent, None))
        history = tracking['samples']
    body, featured = render(recent, data, select_wording=choose if use_antigravity else None,
                            history=history, tracking=tracking)
    if len(featured) > 3 or not set(featured) <= (set(current['A']) | set(current['B']) | c_codes):
        raise ValueError('短卡列出的对象超出当日名单')
    printed = re.findall(r'^\*\*[^\n]*?\*\* (\d{6}) · ', body, flags=re.M)
    if printed != [code[:6] for code in featured]:
        raise ValueError('短卡正文与列出的股票不一致')
    printed_history = [line for line in body.splitlines() if line.startswith('- ')]
    formatter = phone_tracking.line if tracking is not None else history_line
    if printed_history != [formatter(sample) for sample in history]:
        raise ValueError('短卡正文与仅历史命中选录不一致')
    body_bytes = body.encode()
    body_sha = hashlib.sha256(body_bytes).hexdigest()
    presentation = FORMAT if use_antigravity else LEGACY_FORMAT
    if tracking is not None:
        presentation = TRACKING_FORMAT
    record = dict(date=run.name, input_by=input_by, status='passed', format=presentation,
                  collection_status=data['status'], counts=counts, featured_codes=featured,
                  union_checked=len(recent['rows']), evidence_sha256=key, recent_sha256=source.stem,
                  validation_sha256=sha(validation), full_report_sha256=checked['full_report_sha256'],
                  detailed_list_sha256=checked['mobile_sha256'], content_sha256=body_sha,
                  utf8_bytes=len(body_bytes), program_sha256=program_hashes[program_path])
    if show_history:
        record['historical_samples'] = history
    if tracking is not None:
        record['tracking'] = tracking
        record['programs'] = {p.name:v for p,v in program_hashes.items()}
    metadata = {}
    if use_antigravity:
        wording['program_sha256'] = program_hashes[wording_path]
        metadata['wording'] = wording
        record.update(metadata)
    if 'stage_c' in data:
        record['stage_c'] = data['stage_c']['counts']
        record['stage_c_history'] = final_comparison.stage_c.checked_history(group)
        if body.count(final_comparison.stage_c.history_card(group)) != 1:
            raise ValueError('C 组历史跟踪短卡与核验记录不符')
    if 'peer_five' in data:
        record['peer_five_sha256'] = checked['peer_five_sha256']
        record['peer_five_featured'] = {c:comparison['rows'][c] for c in featured}
        if any(peers.short(comparison, c) not in body for c in featured):
            raise ValueError('点名股缺少板块五日涨幅对照')
    proof = encode(record).encode()
    edition = hashlib.sha256(proof).hexdigest()
    card, receipt = folder / (edition + '.md'), folder / (edition + '.validation.json')
    if any(path.read_bytes() != contents for path, contents in programs.items()):
        raise ValueError('短卡生成程序在核验期间发生变化')
    for path, contents in programs.items():
        final_comparison.immutable(folder / 'program' / (program_hashes[path] + '-' + path.name), contents)
    final_comparison.immutable(card, body_bytes)
    final_comparison.immutable(receipt, proof)
    return body, dict(phone_card=str(card), phone_card_validation=str(receipt),
                      phone_card_validation_sha256=edition, presentation_version=presentation, **metadata)
