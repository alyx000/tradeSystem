"""Read-only ranking of verified A candidates relative to their sector volume median.
Presentation layer only: never changes A/B membership or infers leadership.
"""
import argparse
import hashlib
import json
import math
import statistics
from pathlib import Path

VERSION = 'sector-volume-focus-2026-11-05'
KEY = 'volume_ratio_3_20'


def positive(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0


def cutoff(rows, key, n):
    """Descending raw values; include ties at the Nth value, never break ties by code."""
    ordered = sorted(rows, key=lambda x: -x[key])
    return [x for x in ordered if x[key] >= ordered[min(n, len(ordered))-1][key]] if ordered else []


def build(r):
    candidates = r['candidates']
    peers = r['peers']
    assert len({p['code'] for p in peers}) == len(peers), 'duplicate peer code'
    assert len({x['code'] for x in candidates}) == len(candidates), 'duplicate candidate code'
    sectors = {s['industry']: s for s in r['sectors']}
    rows, groups, gaps = [], [], []
    for industry in sorted({x['industry'] for x in candidates if x['stage'] == 'A'}):
        items = [x for x in candidates if x['stage'] == 'A' and x['industry'] == industry]
        members = [p for p in peers if p['industry'] == industry]
        valid = [p for p in members if positive(p.get(KEY))]
        expected = sectors[industry]['members']
        assert len(members) == expected, 'sector member identity count mismatch'
        # Partial ranking uses observed peers only; never call it a complete-sector rank.
        if len(valid) != expected or industry == '未分类':
            gaps.append(dict(industry=industry, valid=len(valid), members=expected,
                             missing=[dict(code=p['code'],name=p['name'],gaps=p.get('gaps',[])) for p in members if not positive(p.get(KEY))],
                             reason='仅已核验样本内排名，缺失不补0；未分类或无有效样本则暂停'))
        if industry == '未分类' or not valid:
            continue
        median = statistics.median(p[KEY] for p in valid)
        lookup = {p['code']: p for p in valid}
        sector_rows = []
        for x in items:
            if x['code'] not in lookup:
                continue
            p = lookup[x['code']]
            assert math.isclose(x['volume_ratio'], p[KEY], rel_tol=1e-12, abs_tol=1e-12), x['code']
            row = dict(code=x['code'], name=x['name'], industry=industry, sw_l1=p['sw_l1'],
                       stage='A', board=p['board'], volume_ratio=p[KEY], sector_median=median,
                       relative_volume=p[KEY]/median,
                       sector_volume_rank=1+sum(q[KEY] > p[KEY] for q in valid),
                       sector_volume_n=len(valid), sector_members=expected, amount_yi=p['amount_yi'],
                       rank_amount=p.get('rank_amount'), rank_amount_n=p.get('rank_amount_n'),
                       return_20d=p['return_20d'], macd_class=x['macd_class'])
            rows.append(row)
            sector_rows.append(row)
        groups.append(dict(industry=industry, candidates=len(items), members=expected, valid=len(valid),
                           sector_median=median, leaders=cutoff(sector_rows, 'volume_ratio', 3)))
    # First cap each sector at three candidates (including ties), then take overall five.
    pool = [x for g in groups for x in g['leaders']]
    selected = cutoff(pool, 'relative_volume', 5)
    return dict(version=VERSION, date=r['date'], status='partial' if gaps else r['status'], counts=r['counts'],
                selected=selected, sector_groups=groups, all_A_comparisons=rows, gaps=gaps,
                B_count=sum(x['stage']=='B' for x in candidates),
                definition='A组候选堆量倍数÷同申万二级全部有效成员堆量倍数中位数；先各板块前三，再总体前五，按未舍入值排序，边界并列保留。排名仅限已核验样本。B事件窗口不同，不与A排名；完整B另列。',
                boundary='仅展示排序，原A/B名单、2倍门槛与MA20不筛除均不变；未回测，不代表龙头、承接或未来收益。')


def mobile_section(focus):
    lines = ['### A组 · 量能突出', '', '按相对板块量能列前5，单板块前3。并列保留。', '']
    for x in focus['selected']:
        lines += [f"**{x['name']} {x['code'].split('.')[0]}｜{x['industry']}**", '',
                  f"堆量{x['volume_ratio']:.2f}倍 · 板块中位{x['sector_median']:.2f}倍", '',
                  f"相对板块{x['relative_volume']:.2f}倍 · 样本内第{x['sector_volume_rank']}/{x['sector_volume_n']}", '',
                  f"量能覆盖{x['sector_volume_n']}/{x['sector_members']}只", '']
    if not focus['selected']:
        lines += ['没有可列出的A组突出样本；缺口与原名单另列。', '']
    if focus['gaps']:
        lines += ['量能排序缺口：'+'；'.join(f"{g['industry']} {g['valid']}/{g['members']}只" for g in focus['gaps'])+'。', '']
    lines += ['量能为3根均量÷此前20根均量，非盘中量比。', '',
              '按未舍入值排序；仅已核验样本，不等于龙头。B组独立展示。', '', '以下保留完整观察名单。', '']
    return '\n'.join(lines)


def markdown(focus):
    lines = [f"# 同板块量能突出观察｜{focus['date']}", '', focus['definition'], '',
             f"原名单A {focus['counts']['A']}只／B {focus['counts']['B']}只；状态{focus['status']}。", '',
             '相对板块2倍，指个股的放量倍数为板块放量倍数中位数的2倍，并非成交量为板块总量的2倍。', '',
             '成交量使用有效K线：最近3根均量÷此前20根均量；不是盘中量比。板块分母包括非候选，剔ST、含沪深北；停牌可能使有效K线跨越不同自然日期。', '',
             '## 简短名单', '']
    def table(rows):
        result = ['|股票|申万二级|板型|堆量倍数|板块中位|相对板块|样本内量能名次|量能覆盖|今日成交额|',
                  '|---|---|---|---:|---:|---:|---:|---:|---:|']
        for x in rows:
            amount = '未计算' if x['amount_yi'] is None else f"{x['amount_yi']:.2f}亿"
            result.append(f"|{x['name']} {x['code']}|{x['industry']}|{x['board']}|{x['volume_ratio']:.2f}|{x['sector_median']:.2f}|{x['relative_volume']:.2f}|{x['sector_volume_rank']}/{x['sector_volume_n']}|{x['sector_volume_n']}/{x['sector_members']}|{amount}|")
        return result
    lines += table(focus['selected'])
    lines += ['', '## 各板块候选中堆量前三（并列保留）', '']
    for g in focus['sector_groups']:
        lines += [f"### {g['industry']}｜候选{g['candidates']}只，量能覆盖{g['valid']}/{g['members']}只", '']
        lines += table(g['leaders'])+['']
    lines += ['## 缺口与边界', '', focus['boundary'], '',
              'B回调期量能与涨停前事件堆量不是同一个窗口，因此不混排；B完整事件证据见原报告。', '',
              '主报告的覆盖缺口继续适用。量能缺失或非正值不补0，排名与中位数仅限已核验样本，并列明有效/全部成员覆盖。缺失成员可能影响名次；未分类或无有效样本时暂停。', '']
    for g in focus['gaps']:
        lines += [f"- {g['industry']}：{g['reason']}（{g['valid']}/{g['members']}）"]
        lines += [f"  - {x['name']} {x['code']}："+('；'.join(x['gaps']) or '有效正值量能不足') for x in g['missing']]
    lines += ['', '[完整A/B名单、同板块对照与覆盖缺口](../report.md)', '']
    return '\n'.join(lines)


def main(run, input_by):
    # Reuse the existing date, source, validation and SHA gates. No network or business writes.
    from .deliver_enriched import load_verified
    from .enrich import sha, dump, atomic
    r = load_verified(run)
    focus = build(r)
    focus.update(input_by=input_by, source_report_sha256=sha(run/'enhanced-v2/report.json'),
                 source_validation_sha256=sha(run/'enhanced-v2/validation.json'),
                 script_sha256=sha(__file__))
    digest = hashlib.sha256(json.dumps(focus,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    out=run/'enhanced-v2/volume-focus'
    out.mkdir(exist_ok=True)
    dump(out/(digest+'.json'), focus)
    atomic(out/(digest+'.md'), markdown(focus))
    atomic(out/(digest+'.py'),Path(__file__).read_text())
    print(json.dumps(dict(status='prepared',date=r['date'],selected=len(focus['selected']),report=str(out/(digest+'.md')),evidence=str(out/(digest+'.json'))),ensure_ascii=False))


if __name__ == '__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--run-dir',required=True,type=Path)
    p.add_argument('--input-by',required=True,choices=['codex_automation'])
    a=p.parse_args()
    main(a.run_dir.resolve(),a.input_by)
