"""Verified final-list comparisons and phone copy. Historical CLI is preview-only."""
import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
import tempfile
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd
from . import enrich
from . import final_cohorts as cohorts
from . import persistence
from tools import volume_buildup_recent as recent_shapes
from . import volume_focus

from . import stage_c, peer_five

VERSION = 'final-peer-feedback-2026-12-06'


def immutable(path, data):
    """Publish complete bytes once, including when two preparations race."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            tmp = Path(stream.name)
            try:
                stream.write(data)
                stream.flush()
                try:
                    os.link(tmp, path)
                except FileExistsError:
                    pass
            finally:
                tmp.unlink()
    if path.read_bytes() != data:
        raise ValueError('既有附件内容不同 ' + str(path))


def calendar(run, coverage):
    with sqlite3.connect(f'file:{enrich.ROOT}/data/trade.db?mode=ro', uri=True) as db:
        rows = db.execute("""SELECT date,is_open FROM trade_calendar WHERE exchange='SSE'
                             AND date BETWEEN ? AND ? ORDER BY date""",
                          (coverage['start'], run.name)).fetchall()
    expected = pd.date_range(coverage['start'], run.name).strftime('%Y-%m-%d').tolist()
    days = [d for d, flag in rows if flag == 1]
    if ([d for d, _ in rows] != expected or any(flag not in (0, 1) for _, flag in rows)
            or len(days) != coverage['open_days'] or len(days) < 30 or days[-1] != run.name):
        raise ValueError('开放日日历不完整')
    return days


def current_peers(run, recent, base, daily, days, identities, mapping, sources):
    paths = base['source_sha256']
    suspensions = sorted(Path(s) for s in paths if Path(s).parent == run and Path(s).name.startswith('suspensions-'))
    env = run / 'enhanced-v2/sector-source.json'
    for path in [env, run / ('limits-' + run.name + '.pkl'), *suspensions]:
        cohorts.bound(path, paths[str(path)], sources)
    environment = enrich.read(env)
    if environment['date'] != run.name:
        raise ValueError('行业来源日期不符')
    today = cohorts.snapshot(recent)
    candidates = [dict(event) for group in today['signals'].values() for event in group.values()]
    rows, sectors = enrich.peer_comparisons(run, daily, days, identities, mapping, environment,
                                           candidates, candidates, enrich.confirmed_suspensions(suspensions),
                                           unclassified_self_only=True)
    peers = {p['code']: p for p in rows}
    for c in candidates:
        peer = peers[c['code']]
        if c['industry'] != peer['industry']:
            raise ValueError('候选与事实日行业不一致 ' + c['code'])
        c['macd_class'] = peer['macd_class']
    frame = dict(date=run.name, status=recent['status'], peers=rows, sectors=sectors,
                 candidates=candidates, counts={s: len(group) for s, group in today['signals'].items()})
    # Verify exact sector member sets against the complete, date-bound identity list.
    groups = {}
    for code in identities:
        info = mapping.get(code, mapping.get(code.split('.')[0], {})) or {}
        industry = info.get('sw_l2') or '未分类'
        groups.setdefault(industry, set()).add(code)
    for sector in sectors:
        name = sector['industry']
        actual = {p['code'] for p in rows if p['industry'] == name}
        expect_candidates = {c['code'] for c in candidates if c['industry'] == name}
        assert actual == (expect_candidates if name == '未分类' else groups[name])
        assert len(actual) == sector['members']
        assert set(sector['candidate_codes']) == expect_candidates
        display = {code for code in actual if any(peers[code].get(key) is not None and peers[code][key] <= 3
                                                   for key in ('rank_amount', 'rank_20d'))}
        assert set(sector['display_codes']) == display | expect_candidates
    return frame


def verify_volume_coverage(volume, frame, quotes):
    """Check both computed and missing 30-session series directly against the daily matrix."""
    peers = {p['code']: p for p in frame['peers']}
    matrix = quotes.pivot(index='trade_date', columns='ts_code', values='vol').reindex(
        index=volume['days'], columns=list(peers))
    complete = set(matrix.columns[(np.isfinite(matrix) & matrix.gt(0)).all()])
    counts = Counter(peers[c]['industry'] for c in complete)
    member_counts = Counter(p['industry'] for p in peers.values())
    for p in volume['peers']:
        if ((p['status'] == 'complete') != (p['code'] in complete)
                or p['valid_n'] != counts[p['industry']] or p['members'] != member_counts[p['industry']]):
            raise ValueError('板内量能覆盖不符 ' + p['code'])
        if p['code'] in complete and p['industry'] != '未分类':
            if not math.isclose(p['relative5'], p['ratio5']/p['median5'], rel_tol=1e-12):
                raise ValueError('相对板块倍数不符 ' + p['code'])


def change_text(diff, stage):
    g = diff['stages'][stage]
    if not diff['previous_date']:
        return '上期未核验'
    parts = [f"新增 {len(g['new'])}", f"保留 {len(g['retained'])}", f"退出 {len(g['exited'])}"]
    if g['entry_unknown'] or g['exit_unknown']:
        parts.append(f"待比 {len(g['entry_unknown']) + len(g['exit_unknown'])}")
    return '、'.join(parts)


def headline(recent, diff):
    c = recent['counts']
    b = f"B {c['current_B']}"
    if c['current_B'] or diff['stages']['B']['exited'] or diff['stages']['B']['exit_unknown']:
        b += '（' + change_text(diff, 'B') + '）'
    history = c['historical_only_observed'] - c['current_unknown_observed']
    pending = f"，今日待核 {c['current_unknown_observed']}" if c['current_unknown_observed'] else ''
    return (f"A {c['current_A']}（{change_text(diff, 'A')}）｜{b}｜近5日 {c['union_observed']}"
            f"（仅历史 {history}{pending}）")


def mobile(recent, supplement):
    diff = supplement['changes']
    lookup = {p['code']: p for p in supplement['persistence']['candidates']}
    lines = [f"## 堆量观察｜{recent['date'][5:]}", '', headline(recent, diff), '']
    for label, subset in [
            ('今日 A · 持续堆量', [r for r in recent['rows'] if 'A' in r['current_stages']]),
            ('今日 B · 涨停后缩量', [r for r in recent['rows'] if 'B' in r['current_stages']]),
            ('仅历史出现', [r for r in recent['rows'] if not r['current_stages'] and r['current_status'] != '当前待核验']),
            ('今日待核', [r for r in recent['rows'] if not r['current_stages'] and r['current_status'] == '当前待核验'])]:
        if not subset:
            continue
        lines.extend([f'**{label}（{len(subset)}）**', ''])
        for row in sorted(subset, key=lambda x: (x.get('industry') or '未分类', x['code'])):
            stage = 'A' if label.startswith('今日 A') else 'B' if label.startswith('今日 B') else None
            code = row['code']
            event = (next(e for e in row['events'] if e['stage'] == stage and e['occurrence_date'] == recent['date'])
                     if stage else row['events'][-1])
            tag = ''
            if stage:
                group = diff['stages'][stage]
                tag = '新' if code in group['new'] else '续' if code in group['retained'] else '待比'
                if stage == 'A':
                    tag += '·' + cohorts.BRANCHES[event['third_bar']]
                tag += '｜'
            text = f"- {tag}{row['name']} {code.split('.')[0]}｜{row.get('industry') or '未分类'}｜"
            if not stage:
                text += f"{event['stage']} {row['last_date'][5:]} · {event['volume_ratio']:.2f}倍"
            elif stage == 'A':
                p = lookup[code]
                text += f"3根{event['volume_ratio']:.2f}倍"
                if p['status'] == 'complete':
                    text += f" · 5日{p['ratio5']:.2f}倍"
                    text += f"（{p['rank5']}/{p['valid_n']}）" if 'rank5' in p else '（板内待核）'
                    st = p['streaks']['2']
                    text += f" · 连续{'至少' if st['at_least'] else ''}{st['days']}天达2倍"
                else:
                    text += ' · 5日量待核'
            else:
                text += (f"{event['limit_date'][5:]}涨停 · 板前{event['volume_ratio']:.2f}倍"
                         f" · 回调{event['pullback_bars']}根均量{event['post_mean_ratio']:.0%}")
            alerts = [b['status'] for b in row['B_structures'] if b['status'] != '未跌破原结构低点']
            if alerts:
                text += '｜旧B' + '、'.join(dict.fromkeys(alerts))
            lines.append(text)
        lines.append('')
    counts = recent['counts']
    reasons = supplement['B_diagnostics']['reasons']
    bottlenecks = [(label, reasons[key]) for key, label in
                   (('no_prelimit_buildup','涨停前堆量不足'), ('volume_not_shrunk','回调缩量不足'))
                   if reasons.get(key)]
    if not counts['current_B'] and bottlenecks:
        lines.append('B 组底稿｜' + '、'.join(f'{label} {n} 只' for label, n in bottlenecks) + '。')
    coverage = supplement['market_coverage']
    foot = (f"{'部分覆盖' if supplement['status'] == 'partial' else '覆盖已核验'}｜"
            f"形态 {len(recent['verified_dates'])}/5 日，行情 {coverage['target_covered']}/{coverage['eligible_universe']} 只")
    exclusions = supplement.get('market_exclusions', {})
    for key, label in (('target_suspended', '停牌'), ('insufficient_history', '历史不足')):
        if exclusions.get(key):
            foot += f"，{label} {exclusions[key]} 只"
    if counts['pending_limit_down']:
        foot += f"，跌停资格待核 {counts['pending_limit_down']} 只"
    if diff['A_to_B']:
        foot += f"，A转B {len(diff['A_to_B'])} 只"
    lines.extend([foot + '。板内名次按5日量倍数，连续天数按单日量达此前20日均量2倍。', ''])
    if 'stage_c' in supplement:
        lines[2] = 'A/B 组　' + lines[2]
        lines.append(stage_c.report(supplement['stage_c']))
    if 'peer_five' in supplement:
        lines.append(peer_five.report(supplement['peer_five']))
    return '\n'.join(lines)


def formatted(value, unit):
    return '未计算' if value is None else f'{value:+.2f}{unit}'


def full_text(recent, data, base_path, out, evidence_name):
    persistence_rows = data['persistence']['candidates']
    diff = data['changes']
    focus = data['focus']
    coverage = data['market_coverage']
    scope = '部分覆盖' if data['status'] == 'partial' else '覆盖已核验'
    lines = [f"# 堆量观察｜{recent['date']}", '', '**' + headline(recent, diff) + '**', '',
             f"{scope}｜行情 {coverage['target_covered']}/{coverage['eligible_universe']} 只。"
             f"最终 A 组的 5 日量能可计算 {sum(x['status']=='complete' for x in persistence_rows)}/{len(persistence_rows)} 只，"
             f"其中 {sum('rank5' in x for x in persistence_rows)} 只可做板内排名。", '']
    if 'stage_c' in data:
        lines[2] = 'A/B 组　' + lines[2]
        lines[4:4] = [stage_c.summary(data['stage_c']), '']
    if 'peer_five' in data:
        lines.extend([peer_five.report(data['peer_five']), ''])
    if focus['selected']:
        lines += ['**相对板块放量突出**　' + '、'.join(
            f"{x['name']}（{x['relative_volume']:.2f}倍板块中位数）" for x in focus['selected']),
            '', '按3根堆量倍数比较，各板块先取前三，再按相对板块倍数取前五，保留并列。', '']
    ranked = [x for x in persistence_rows if 'relative5' in x]
    if ranked:
        best = max(x['relative5'] for x in ranked)
        leaders = [f"{x['name']}（自身{x['ratio5']:.2f}倍，板内{x['rank5']}/{x['valid_n']}）"
                   for x in ranked if x['relative5'] == best]
        lines += [f"**5 日量能相对板块最高**　{'、'.join(leaders)}，为各自板块中位数的 {best:.2f} 倍。", '']
    comparable = [x for x in persistence_rows if x['status'] == 'complete']
    longest = max((x['streaks']['2']['days'] for x in comparable), default=0)
    if longest:
        names = '、'.join(x['name'] for x in comparable if x['streaks']['2']['days'] == longest)
        lines += [f"**高量维持最久**　{names}，连续{'至少' if longest == 10 else ''}{longest} 个开放日的成交量达到各自此前 20 日均量的 2 倍。", '']
    lines += ['## 今日 A 组量能持续性', '',
              '|股票|申万二级|形态|3根均量倍数|5日均量倍数|5日板内名次（有效/全体）|相对板块中位|连续日量≥2倍|连续增量|',
              '|---|---|---|---:|---:|---|---:|---:|---:|']
    branches = {e['code']: cohorts.BRANCHES[e['third_bar']] for e in data['peers']['candidates'] if e['stage']=='A'}
    for x in sorted(persistence_rows, key=lambda x: (x['industry'], x.get('rank5', math.inf), x['code'])):
        cells = [x['name'] + ' ' + x['code'], x['industry'], branches[x['code']], f"{x['ratio3']:.2f}"]
        if x['status'] == 'complete':
            rank = f"{x['rank5']}（{x['valid_n']}/{x['members']}）" if 'rank5' in x else '行业未核验'
            st = x['streaks']['2']
            cells.extend([f"{x['ratio5']:.2f}", rank, f"{x['relative5']:.2f}倍" if 'relative5' in x else '未计算',
                          f"{'≥' if st['at_least'] else ''}{st['days']}天", f"{'≥' if x['increases_at_least'] else ''}{x['increases']}次"])
        else:
            peer_coverage = '行业未核验' if x['industry']=='未分类' else f"有效{x['valid_n']}/全体{x['members']}"
            cells.extend(['未计算', peer_coverage, '未计算', '未计算', '未计算'])
        lines.append('|' + '|'.join(cells) + '|')
    if not persistence_rows:
        lines.append('已核验样本中今日 A 组无命中。')
    lines += ['', '5 日均量与之前 20 个开放日均量比较，连续天数按每日量与各自此前 20 日均量比较。'
              '固定 30 个开放日，缺日或无效量单列未计算。板内含沪深北非 ST 可比成员，排名按有效样本。', '']
    b = [e for e in data['peers']['candidates'] if e['stage'] == 'B']
    lines += ['## 今日 B 组与筛选结果', '']
    for e in b:
        lines.append(f"- {e['name']} {e['code']}｜{e['industry']}｜{e['limit_date']}涨停，板前{e['volume_ratio']:.2f}倍，"
                     f"回调{e['pullback_bars']}根，回调均量/事件均量{e['post_mean_ratio']:.1%}，当日量/事件均量{e['today_volume_ratio']:.1%}。")
    if not b:
        lines += ['已核验样本中今日 B 组无命中。']
    funnel = data['B_diagnostics']
    names = {**recent_shapes.REASONS, 'matched': '通过原B形态'}
    lines += ['', f"沪深北底稿共 {funnel['total']} 只，按首个判定结果计数，含资格未核验 {funnel['unknown']} 只。"
              '最终 B 组另核验沪深范围与收盘跌停。', '',
              '|B 组判定结果|只数|', '|---|---:|']
    for k, n in sorted(funnel['reasons'].items(), key=lambda item: -item[1]):
        lines.append(f"|{names.get(k,k)}|{n}|")
    if 'stage_c' in data:
        lines.extend(['', stage_c.report(data['stage_c'])])
    feedback = data['feedback']
    lines += ['', '## 首次命中后的表现', '',
              f"统计最近最多 {cohorts.LOOKBACK} 个开放日内可核验的首次命中。相邻开放日连续入选只计首日，按首日第三根形态分组。"
              '以首日收盘为起点，超额为个股前复权涨幅减去首日同申万二级沪深非 ST 同业涨幅中位数，同业剔除本股。'
              '最大回撤按完整逐日复权收盘路径从此前高点计算，表中为各事件最大回撤的中位数。'
              '同业缺价时，超额按可比成员计算。部分覆盖包括同业缺价、个股收益或回撤未能核全的到期事件。', '',
              '|首日形态|后续开放日|到期/首次命中|有效超额样本（信号日数）|超额中位|回撤样本|最大回撤中位|到期中部分覆盖|未到期|',
              '|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for m in feedback['summary']:
        lines.append(f"|{cohorts.BRANCHES[m['branch']]}|{m['horizon']}|{m['due']}/{m['events']}|{m['excess_n']}（{m['signal_days']}日）|"
                     f"{formatted(m['excess_median_pp'],'个百分点')}|{m['drawdown_n']}|{formatted(m['drawdown_median_pct'],'%')}|{m['partial']}|{m['not_due']}|")
    lines += ['', f"前一开放日资格待核的命中 {len(feedback['unknown_starts'])} 条，归档缺口 {len(feedback['archive_gaps'])} 天。"
              '每个期限分别列实际样本。这里是已观察结果，筛选阈值尚未回测。']
    for gap in feedback['archive_gaps']:
        lines.append(f"- {gap['date']}　{gap['reason']}")
    lines += ['',
              '## 名单变化与最近五日', '']
    name_map = {x['code']: x['name'] for x in recent['current_rule_exclusions']}
    if not diff['previous_date']:
        lines.append('上一开放日归档待核，新增、保留及退出未计算。')
    else:
        lines.append(f"与 {diff['previous_date']} 比较。")
        for stage, g in diff['stages'].items():
            for k, label in [('new','新增'),('retained','保留'),('exited','退出'),('entry_unknown','入选待比'),('exit_unknown','退出待比')]:
                if g[k]:
                    lines.append(f"- {stage} {label}　" + '、'.join(name_map.get(code,'')+' '+code for code in g[k]))
        if diff['A_to_B']:
            lines.append('- A 转 B　' + '、'.join(diff['A_to_B']))
    lines += ['', f"近五日合计 {recent['counts']['union_observed']} 只，各形态日、旧 B 结构和资格排除均可回查。"
              f"[逐股完整记录]({os.path.relpath(base_path,out)})", '',
              '## 同板块对照', '']
    lookup = {p['code']: p for p in data['peers']['peers']}
    for s in data['peers']['sectors']:
        if s['industry'] == '未分类':
            lines += ['### 行业待核', '', '以下个股保留自身量价，行业成分、板内名次与同行对照待核。', '']
            for code in s['candidate_codes']:
                p = lookup[code]
                lines.append(f"- {p['name']} {code}｜当日涨跌 {formatted(p['today_pct'],'%')}｜MACD {p['macd_class']}")
            lines.append('')
        else:
            lines.append(enrich.sector_md(s, lookup))
    lines += ['现有官方行业增量和个股前排身份按底稿覆盖披露。'
              f'[完整成分、逐日持续性、回看样本及缺口]({evidence_name})', '']
    return '\n'.join(lines)


def prepare(run, input_by, recent_path):
    sources = {}
    recent, v = cohorts.verified_recent(run, recent_path, sources)
    previous_full = recent_path.with_suffix('.full.md')
    cohorts.bound(previous_full, v['full_report_sha256'], sources)
    base_path = run / 'enhanced-v2/report.json'
    cohorts.bound(base_path, recent['sources'][str(base_path)], sources)
    base = enrich.read(base_path)
    if base['date'] != run.name or base['rule_version'] != enrich.VERSION:
        raise ValueError('量价底稿日期或版本不符')
    identities, mapping = cohorts.read_members(run, recent, sources)
    days = calendar(run, base['base_coverage'])
    path = run / 'cache/daily.pkl'
    cohorts.bound(path, recent['sources'][str(path)], sources)
    daily = pd.read_pickle(path)
    if set(daily.trade_date) != set(days) or daily.duplicated(['ts_code','trade_date']).any():
        raise ValueError('日线重复或与开放日不符')
    valid = enrich.valid_daily(daily)
    frame = current_peers(run, recent, base, valid, days, identities, mapping, sources)
    peer_codes = {p['code'] for p in frame['peers']}
    vols = daily.loc[daily.ts_code.isin(peer_codes) & daily.trade_date.isin(days[-30:]),
                     ['ts_code','trade_date','vol']]
    volume = persistence.build(frame, vols, days)
    checks = persistence.verify(volume, frame, vols)
    verify_volume_coverage(volume, frame, vols)
    focus = volume_focus.build(frame)
    for p in volume['peers'] + volume['candidates']:
        if p['industry'] == '未分类':
            p.update(valid_n=None, members=None)
    for g in focus['gaps']:
        if g['industry'] == '未分类':
            g.update(valid=None, members=None, reason='行业成分未核验，暂停同业比较')
    final_a = {x['code'] for x in recent['rows'] if 'A' in x['current_stages']}
    assert {x['code'] for x in volume['candidates']} == final_a
    assert sum(len(s['candidate_codes']) for s in frame['sectors']) == len(frame['candidates'])
    review, diff = cohorts.feedback(run, recent, valid, days, (identities, mapping), sources)
    reasons = cohorts.b_diagnostics(recent['current_rule_exclusions'])
    assert reasons['total'] == len(identities) == base['base_coverage']['eligible_universe']
    assert reasons['reasons'].get('matched', 0) == base['counts']['B']
    for stage in ('A', 'B'):
        group = diff['stages'][stage]
        assert len(group['new']) + len(group['retained']) + len(group['entry_unknown']) == frame['counts'][stage]
    group_c = stage_c.build(run, days, recent, sources)
    comparison = peer_five.build(days, valid, identities, mapping, recent, group_c)
    status = 'partial' if comparison['partial'] or group_c['status'] == 'partial' else recent['status']
    if (volume['gaps'] or focus['gaps'] or review['archive_gaps'] or not diff['previous_date']
            or any(s.get('status') == 'missing-data' for s in frame['sectors'])
            or any(m['partial'] for m in review['summary'])):
        status = 'partial'
    out = run / 'enhanced-v2/final-comparison'
    programs = {}
    for module in (enrich, persistence, volume_focus, cohorts, recent_shapes, stage_c, peer_five):
        path = Path(module.__file__)
        programs[path.name] = path
    programs[Path(__file__).name] = Path(__file__)
    hashes = {name: enrich.sha(source) for name, source in programs.items()}
    result = dict(version=VERSION, selection_version=recent['version'], date=run.name, input_by=input_by,
                  counts=recent['counts'], status=status, changes=diff, sources=sources, program_sha256=hashes,
                  peers=frame, persistence=volume, focus=focus, feedback=review, B_diagnostics=reasons, stage_c=group_c, peer_five=comparison,
                  market_coverage=base['base_coverage'], market_exclusions=base['base_exclusions'],
                  recent_evidence=str(recent_path), complete_shape_record=str(previous_full),
                  backtest='not_performed')
    encoded = recent_shapes.encode(result).encode()
    key = hashlib.sha256(encoded).hexdigest()
    evidence = out / (key + '.json')
    body = mobile(recent, result)
    body_codes = [r['code'].split('.')[0] for r in recent['rows']]
    present = [re.search(r' (\d{6})｜', line) for line in body.splitlines() if line.startswith('- ')]
    if any(m is None for m in present) or Counter(m[1] for m in present) != Counter(body_codes):
        raise ValueError('手机版名单与最终并集不一致')
    full = full_text(recent, result, previous_full, out, evidence.name)
    full_path, mobile_path = evidence.with_suffix('.full.md'), evidence.with_suffix('.mobile.md')
    for name, path in programs.items():
        contents = path.read_bytes()
        if hashlib.sha256(contents).hexdigest() != hashes[name]:
            raise ValueError('计算程序在生成期间变化')
        immutable(out/'program'/(hashes[name]+'-'+name), contents)
    # Read back each dependency and all outputs before validating a delivery edition.
    for path, digest in sources.items():
        if enrich.sha(path) != digest:
            raise ValueError('输入在生成期间变化 ' + path)
    for path, data in ((evidence, encoded), (full_path, full.encode()), (mobile_path, body.encode())):
        immutable(path, data)
    validation = dict(status='passed', version=VERSION, date=run.name, input_by=input_by, counts=recent['counts'],
                      recent_sha256=recent_path.stem, evidence_sha256=enrich.sha(evidence),
                      full_report_sha256=enrich.sha(full_path), mobile_sha256=enrich.sha(mobile_path),
                      peer_five_sha256=peer_five.digest(comparison), stage_c=group_c['counts'], persistence=checks, final_A=len(final_a), comparable_A=sum(x['status']=='complete' for x in volume['candidates']),
                      sectors=len(frame['sectors']), verified_phone_rows=len(present), observed_episodes=len(review['episodes']))
    immutable(evidence.with_suffix('.validation.json'), recent_shapes.encode(validation).encode())
    return body, str(full_path)


def main():
    from .phone_card import prepare as prepare_card

    parser = argparse.ArgumentParser(description='从事实日已核验归档生成本地预览。')
    parser.add_argument('--run-dir', required=True, type=Path)
    parser.add_argument('--input-by', required=True)
    args = parser.parse_args()
    run = args.run_dir.resolve()
    if not __debug__:
        parser.error('预览入口需启用 Python 校验断言')
    if not args.input_by.strip() or run.parent != (enrich.ROOT / 'data/reports/volume-buildup/runs').resolve():
        parser.error('须提供请求者和任务归档目录')
    path = cohorts.archived_recent(run, {})
    _, full = prepare(run, args.input_by, path)
    _, short = prepare_card(run, full, args.input_by, preview=True)
    info = dict(date=run.name, status='verified_preview', full_report=full,
                mobile=full[:-len('.full.md')] + '.mobile.md', **short)
    print(json.dumps(info, ensure_ascii=False))


if __name__ == '__main__':
    main()
