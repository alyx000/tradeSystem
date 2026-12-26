"""Five-session price comparisons, independent of the volume and membership screens."""
from collections import defaultdict
from fractions import Fraction
import hashlib
import json
import math


def targets(recent, group):
    stages = defaultdict(set)
    for row in recent['rows']:
        stages[row['code']].update(row['current_stages'])
    for row in group['rows']:
        if row['state'] == 'matched':
            stages[row['code']].add('C')
    return {code: sorted(tags) for code,tags in sorted(stages.items()) if tags}


def build(days, daily, identities, mapping, recent, group):
    if len(days) < 6 or days != sorted(set(days)) or any(
            obj.get('date', days[-1]) != days[-1] for obj in (recent, group)):
        raise ValueError('五日涨幅缺少固定开放日端点')
    start, end = days[-6], days[-1]
    selected = targets(recent, group)
    if not selected.keys() <= identities.keys():
        raise ValueError('当日命中缺少身份记录')
    industries = {}
    for code in identities:
        info = mapping.get(code, mapping.get(code.split('.')[0], {})) or {}
        industries[code] = info.get('sw_l2') or '未分类'
    needed = {industries[c] for c in selected} - {'未分类'}
    columns = ['ts_code', 'trade_date', 'close', 'adj_factor', 'vol']
    ends = daily.loc[daily.trade_date.isin((start, end)), columns]
    if ends.duplicated(['ts_code', 'trade_date']).any():
        raise ValueError('五日涨幅行情端点重复')
    prices = {}
    for code, day, close, factor, volume in ends.itertuples(index=False, name=None):
        if all(math.isfinite(v) and v > 0 for v in (close, factor, volume)):
            prices[code,day] = Fraction(str(close)) * Fraction(str(factor))
    # Use exact ratios for ties. The common qfq adjustment denominator cancels.
    returns = {}
    members = defaultdict(list)
    for code, sector in industries.items():
        if sector not in needed and code not in selected:
            continue
        if (code,start) in prices and (code,end) in prices:
            returns[code] = 100 * (prices[code,end] / prices[code,start] - 1)
        if sector in needed:
            members[sector].append(code)

    def item(code):
        return dict(code=code, name=identities[code]['name'],
                    return_pct=float(returns[code]) if code in returns else None)

    rows, sectors = {}, {}
    for sector, codes in sorted(members.items()):
        ordered = sorted((c for c in codes if c in returns), key=lambda c: (-returns[c],c))
        sectors[sector] = dict(members=[item(c) for c in ordered], missing=sorted(set(codes)-set(ordered)))
    partial = False
    for code, stages in selected.items():
        sector = industries[code]
        valid = [p['code'] for p in sectors.get(sector, {}).get('members', [])]
        total = len(members[sector])
        rank = None
        if code in valid:
            rank = 1 + sum(returns[c] > returns[code] for c in valid)
        peers = [c for c in valid if c != code]
        leaders = [c for c in peers if returns[c] == returns[peers[0]]]
        gap = float(returns[leaders[0]] - returns[code]) if rank and leaders else None
        rows[code] = dict(**item(code), stages=stages, industry=sector, rank=rank,
                          valid=len(valid), total=total, gap_pp=gap, others=[item(c) for c in leaders])
        partial |= not total or len(valid) != total
    return dict(start=start, end=end, partial=partial, rows=rows, sectors=sectors)


def verify(result, *args):
    if result != build(*args):
        raise ValueError('五日对照名单、行情或板块排名不符')


def digest(result):
    payload = json.dumps(result, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    return hashlib.sha256(payload).hexdigest()


def pct(value):
    return '待核' if value is None else f'{value:+.2f}%'


def comparison(row):
    if not row['total']:
        return '板块待核'
    if not row['others']:
        if row['rank'] is None:
            return '涨幅待核'
        return '无其他成员' if row['total']==1 else '仅本股可核，其他成员待核'
    if row['rank']==1:
        scope = '可比样本内，' if row['valid'] < row['total'] else ''
        label = scope + ('并列第一' if row['gap_pp']==0 else '本股第一，次席')
    else:
        label = '同板块第一' if row['valid']==row['total'] else '可比第一'
    return label + ' ' + '、'.join(f"{p['name']} {p['code'][:6]} {pct(p['return_pct'])}" for p in row['others'])


def short(result, code):
    row = result['rows'][code]
    gap = f"（可比{row['valid']}/{row['total']}）" if row['valid'] < row['total'] else ''
    return f"5日涨幅 {pct(row['return_pct'])} · {comparison(row)}{gap}"


def report(result):
    lines = ['## 当日命中股与同板块 5 日涨幅第一名', '',
             f"{result['start']} 至 {result['end']} 收盘，按前复权涨跌幅排名。"
             '取当日申万二级沪深北非 ST 成员，缺价不移动端点。覆盖不足时仅在可比成员中排名。'
             '本股独占第一时列次席，并列全部保留。对照股不因排名入选。', '']
    if not result['rows']:
        return '\n'.join(lines + ['本期无已核验的当日命中股。', ''])
    lines += ['|组别|行业|命中股|5日涨幅|板内名次|可比/成员|同板块对照|',
              '|---|---|---|---:|---:|---:|---|']
    for row in sorted(result['rows'].values(), key=lambda x:(x['stages'],x['industry'],x['rank'] or math.inf,x['code'])):
        coverage = f"{row['valid']}/{row['total']}" if row['total'] else '待核'
        lines.append(f"|{'/'.join(row['stages'])}|{row['industry']}|{row['name']} {row['code']}|"
                     f"{pct(row['return_pct'])}|{row['rank'] or '待核'}|{coverage}|{comparison(row)}|")
    return '\n'.join(lines) + '\n'
