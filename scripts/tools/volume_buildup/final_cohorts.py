"""Point-in-time changes and forward observations from sealed final-A snapshots."""
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median
import math
import re

import pandas as pd
from tools.volume_buildup_recent import REASONS, UNKNOWN, VERSION, read, sha

BRANCHES = {'rising_yang': '三阳', 'raised_yin': '阴线上移'}
HORIZONS = (1, 3, 5)
FIRST_RULE_DATE = '2026-11-17'
LOOKBACK = 20


def bound(path, digest, sources):
    if sha(path) != digest:
        raise ValueError('来源摘要不符 ' + str(path))
    sources[str(path)] = digest
    return path


def archived_recent(run, sources):
    """Select the exact edition referenced by the day's receipt, never the newest filename."""
    path = run / 'enhanced-v2/run-receipt.json'
    receipt = read(path)
    if receipt['date'] != run.name or receipt.get('validation') != 'passed':
        raise ValueError('当日回执日期或验证不符')
    if receipt.get('rule_version') != VERSION:
        raise ValueError('该日正式归档使用不同筛选口径')
    hashes = receipt['sha256']
    names = [name for name in hashes if re.fullmatch(r'enhanced-v2/recent-shapes/[0-9a-f]{64}\.json', name)]
    if len(names) != 1:
        raise ValueError('回执未唯一绑定最终名单')
    evidence = run / names[0]
    for suffix in ('.json', '.validation.json'):
        artifact = evidence.with_suffix(suffix)
        bound(artifact, hashes[str(artifact.relative_to(run))], sources)
    sources[str(path)] = sha(path)
    return evidence


def verified_recent(run, path, sources):
    if path.parent != run / 'enhanced-v2/recent-shapes' or not re.fullmatch('[0-9a-f]{64}', path.stem):
        raise ValueError('最终名单路径无效')
    bound(path, path.stem, sources)
    validation_path = path.with_suffix('.validation.json')
    validation = read(validation_path)
    result = read(path)
    if (validation['status'] != 'passed' or validation['date'] != run.name
            or validation['evidence_sha256'] != path.stem or validation['version'] != VERSION
            or result['version'] != VERSION or result['date'] != run.name
            or result['status'] not in ('partial', 'complete') or run.name not in result['verified_dates']
            or validation['counts'] != result['counts']):
        raise ValueError('最终名单未通过日期、版本或摘要核验')
    sources[str(validation_path)] = sha(validation_path)
    return result, validation


def read_members(run, result, sources):
    paths = [run / 'full-screen.csv', run / 'industries.pkl']
    for path in paths:
        bound(path, result['sources'][str(path)], sources)
    frame = pd.read_csv(paths[0], usecols=['code', 'name'], dtype=str)
    if frame.code.duplicated().any() or frame[['code', 'name']].isna().any().any():
        raise ValueError('身份缺失或重复')
    identities = frame.set_index('code').to_dict('index')
    mapping = pd.read_pickle(paths[1])
    if set(identities) != {s['code'] for s in result['current_rule_exclusions']}:
        raise ValueError('股票范围与事实日全量扫描不符')
    return identities, mapping


def snapshot(result):
    """A positive requires a current event surviving that fact date's final filters."""
    day = result['date']
    signals = {'A': {}, 'B': {}}
    for stock in result['rows']:
        for stage in stock['current_stages']:
            events = [e for e in stock['events'] if e['stage'] == stage and e['occurrence_date'] == day]
            if len(events) != 1 or stock['code'] in signals[stage]:
                raise ValueError('当日形态缺失或重复')
            event = events[0]
            if stage == 'A' and event['third_bar'] not in BRANCHES:
                raise ValueError('A形态未识别')
            signals[stage][stock['code']] = dict(event, industry=event.get('industry') or '未分类')
    if any(len(signals[s]) != result['counts']['current_' + s] for s in signals):
        raise ValueError('最终名单数量不符')
    return dict(date=day, signals=signals,
                states={r['code']: r for r in result['current_rule_exclusions']},
                pending={r['code'] for r in result['pending_limit_down']},
                excluded={r['code'] for k in ('excluded_beijing', 'excluded_limit_down', 'excluded_risk') for r in result.get(k, [])})


def membership(sample, stage, code):
    if sample is None:
        return None
    if code in sample['signals'][stage]:
        return True
    if code in sample['excluded']:
        return False
    if code in sample['pending']:
        return None
    reason = sample['states'].get(code, {}).get(stage)
    if reason in REASONS and reason not in UNKNOWN:
        return False
    return None


def changes(previous, current):
    diff = {}
    for stage in ('A', 'B'):
        today = current['signals'][stage]
        old = previous['signals'][stage] if previous is not None else {}
        group = dict(new=[], retained=[], exited=[], entry_unknown=[], exit_unknown=[])
        for code in sorted(today):
            was = membership(previous, stage, code)
            group['retained' if was is True else 'new' if was is False else 'entry_unknown'].append(code)
        for code in sorted(old.keys() - today.keys()):
            now = membership(current, stage, code)
            group['exited' if now is False else 'exit_unknown'].append(code)
        diff[stage] = group
    previous_date = previous['date'] if previous is not None else None
    transitions = sorted(previous['signals']['A'].keys() & current['signals']['B'].keys()) if previous is not None else None
    return dict(previous_date=previous_date, stages=diff, A_to_B=transitions)


def sector_book(identities, mapping):
    sectors = defaultdict(list)
    for code in sorted(identities):
        info = mapping.get(code, mapping.get(code.split('.')[0], {})) or {}
        industry = info.get('sw_l2')
        if code.endswith(('.SH', '.SZ')) and industry and industry != '未分类':
            sectors[industry].append(code)
    return dict(sectors)


def horizon_result(code, members, days, prices):
    start, end = days[0], days[-1]
    peers = [p for p in (members or []) if p != code]
    def price(stock, day):
        v = prices.get((stock, day))
        return v if v is not None and math.isfinite(v) and v > 0 else None

    def change(stock):
        first, last = price(stock, start), price(stock, end)
        return (last / first - 1) * 100 if first and last else None

    returns = {p: value for p in peers if (value := change(p)) is not None}
    own = change(code)
    benchmark = median(returns.values()) if returns else None
    path = [price(code, d) for d in days]
    drawdown = None
    if all(v is not None for v in path):
        peak, drawdown = path[0], 0.0
        for v in path[1:]:
            peak = max(peak, v)
            drawdown = min(drawdown, (v / peak - 1) * 100)
    return dict(end_date=end, return_pct=own, peer_median_pct=benchmark,
                excess_pp=own - benchmark if own is not None and benchmark is not None else None,
                drawdown_pct=drawdown, peer_n=len(returns) if members is not None else None,
                peer_total=len(peers) if members is not None else None,
                missing_peer_codes=sorted(set(peers) - returns.keys()),
                status='complete' if own is not None and benchmark is not None and drawdown is not None
                and len(returns) == len(peers) else 'partial')


def cohort_changes(days, samples, members, prices):
    episodes, uncertain = [], []
    for index, day in enumerate(days):
        if index == 0 or day not in samples:
            continue
        previous = samples.get(days[index - 1])
        for code, event in sorted(samples[day]['signals']['A'].items()):
            was = membership(previous, 'A', code)
            if was is None:
                uncertain.append(dict(date=day, code=code, reason='上一开放日资格待核'))
                continue
            if was:
                continue
            sector = event['industry']
            row = dict(date=day, code=code, name=event['name'], branch=event['third_bar'],
                       industry=sector, horizons={})
            for horizon in HORIZONS:
                period = days[index:index + horizon + 1]
                if len(period) == horizon + 1:
                    value = horizon_result(code, members.get(day, {}).get(sector), period, prices)
                else:
                    value = dict(status='not_due', end_date=None)
                row['horizons'][str(horizon)] = value
            episodes.append(row)
    summary = []
    for branch in BRANCHES:
        group = [e for e in episodes if e['branch'] == branch]
        for horizon in HORIZONS:
            outcomes = [e['horizons'][str(horizon)] for e in group]
            due = [o for o in outcomes if o['status'] != 'not_due']
            excess = [o['excess_pp'] for o in due if o['excess_pp'] is not None]
            dd = [o['drawdown_pct'] for o in due if o['drawdown_pct'] is not None]
            paired_dates = {e['date'] for e in group if e['horizons'][str(horizon)].get('excess_pp') is not None}
            summary.append(dict(branch=branch, horizon=horizon, events=len(group), due=len(due),
                                not_due=len(group) - len(due), excess_n=len(excess), drawdown_n=len(dd),
                                signal_days=len(paired_dates), partial=sum(o['status']=='partial' for o in due),
                                excess_median_pp=median(excess) if excess else None,
                                drawdown_median_pct=median(dd) if dd else None))
    return dict(episodes=episodes, unknown_starts=uncertain, summary=summary)


def feedback(run, recent, daily, days, current_members, sources):
    window = days[-(LOOKBACK + 1):]  # first day is used only to establish a prior state
    samples, members, gaps = {}, {}, []
    for day in window:
        if day < FIRST_RULE_DATE:
            continue
        if day == run.name:
            samples[day] = snapshot(recent)
            members[day] = sector_book(*current_members)
            continue
        old_run = run.parent / day
        staged = {}
        try:
            path = archived_recent(old_run, staged)
            old, _ = verified_recent(old_run, path, staged)
            samples[day] = snapshot(old)
            ids, mapping = read_members(old_run, old, staged)
            members[day] = sector_book(ids, mapping)
        except (OSError, KeyError, ValueError, TypeError) as exc:
            gaps.append(dict(date=day, reason=str(exc)))
        sources.update(staged)
    relevant = daily[daily.trade_date.isin(window) & daily.vol.gt(0)]
    prices = (relevant.close * relevant.adj_factor).set_axis(
        pd.MultiIndex.from_frame(relevant[['ts_code','trade_date']])).to_dict()
    result = cohort_changes(window, samples, members, prices)
    used = {e['date']: set() for e in result['episodes']}
    for e in result['episodes']:
        used[e['date']].add(e['industry'])
    result.update(window=[d for d in window[1:] if d >= FIRST_RULE_DATE],
                  baseline=window[0], verified_signal_dates=sorted(samples), archive_gaps=gaps,
                  peer_members={d: {s: members.get(d, {}).get(s) for s in sorted(sectors)}
                                for d, sectors in used.items()})
    return result, changes(samples.get(days[-2]), samples[run.name])


def b_diagnostics(states):
    counts = Counter(row['B'] for row in states)
    return dict(scope='沪深北非ST底稿，最终沪深及收盘跌停过滤前，每只计一个判定结果',
                total=len(states), reasons=dict(counts),
                unknown=sum(n for k, n in counts.items() if k in UNKNOWN or k not in {*REASONS, 'matched'}))
