"""Dated, read-only volume persistence supplement. No membership changes."""
import argparse
import hashlib
import json
import math
import os
import re
import statistics
from decimal import Decimal
from pathlib import Path

import pandas as pd

VERSION = 'volume-persistence-2026-11-16'
DEFINITION = ('近5日均量÷此前20日均量；逐日量能＝当日量÷当日前20日均量。'
              '固定最近30个市场开放日，缺日或无效量不补0、不移动端点。'
              '连续高量最多回看10日，连续增量最多检查10次；达到上限标至少。'
              '1.5倍、2倍仅作描述，不改变A/B筛选；B事件窗口独立，不混排。')


def metrics(rows, days):
    bydate = {x['trade_date']: x for x in rows}
    if len(bydate) != len(rows):
        return dict(status='missing-data', reason='duplicate_date')
    missing = sorted(set(days[-30:]) - set(bydate))
    if len(days) < 30 or missing:
        return dict(status='missing-data', reason='open_day_gap_or_short_history', missing_dates=missing)
    vols = [bydate[d]['vol'] for d in days[-30:]]
    if not all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for v in vols):
        return dict(status='missing-data', reason='invalid_volume')
    exact = [Decimal(str(v)) for v in vols]
    daily = [float(exact[i]*20/sum(exact[i-20:i])) for i in range(20,30)]
    flags = {str(t):[exact[i]*20 >= Decimal(str(t))*sum(exact[i-20:i])
                    for i in range(20,30)] for t in (1.5,2)}
    streaks = {}
    for threshold in (1.5, 2):
        n = 0
        for passed in reversed(flags[str(threshold)]):
            if not passed:
                break
            n += 1
        streaks[str(threshold)] = dict(days=n, at_least=n == 10)
    increases = 0
    for i in range(29, 19, -1):
        if vols[i] <= vols[i-1]:
            break
        increases += 1
    return dict(status='complete', ratio5=float(sum(exact[-5:])*4/sum(exact[-25:-5])),
                daily_ratios=daily, streaks=streaks, increases=increases,
                increases_at_least=increases == 10,
                above_1_5_last5=sum(flags['1.5'][-5:]),
                above_2_last5=sum(flags['2'][-5:]),
                last5=[dict(date=d, ratio=v, volume=vols[-5+i],
                            volume_change_pct=(vols[-5+i]/vols[-6+i]-1)*100)
                       for i, (d, v) in enumerate(zip(days[-5:], daily[-5:]))])


def build(r, daily, days):
    groups = {k: g.to_dict('records') for k, g in daily.groupby('ts_code')}
    peers = [dict(code=p['code'], name=p['name'], industry=p['industry'],
                  **metrics(groups.get(p['code'], []), days)) for p in r['peers']]
    for p in peers:
        members = [q for q in peers if q['industry'] == p['industry']]
        valid = [q for q in members if q['status'] == 'complete']
        p.update(valid_n=len(valid), members=len(members))
        if p['status'] == 'complete' and p['industry'] != '未分类':
            med = statistics.median(q['ratio5'] for q in valid)
            p.update(median5=med, relative5=p['ratio5']/med,
                     rank5=1+sum(q['ratio5'] > p['ratio5'] for q in valid))
    lookup = {p['code']: p for p in peers}
    candidates = [dict(lookup[x['code']], stage=x['stage'], ratio3=x['volume_ratio'])
                  for x in r['candidates'] if x['stage'] == 'A']
    from .volume_focus import build as focus
    focus_result=focus(r)
    selected = [x['code'] for x in focus_result['selected']]
    focus_bycode={x['code']:x for x in focus_result.get('all_A_comparisons',[])}
    for x in candidates:
        f=focus_bycode.get(x['code'])
        if f:x.update(relative3=f['relative_volume'],rank3=f['sector_volume_rank'],rank3_n=f['sector_volume_n'])
    return dict(version=VERSION, date=r['date'], status=r['status'], definition=DEFINITION,
                days=days[-30:], candidates=candidates, peers=peers, selected=selected,
                B_count=r['counts']['B'], gaps=[p for p in peers if p['status'] != 'complete'],
                boundary='主报告partial及缺口继续适用。排名不代表龙头或未来收益；未回测。')


def verify(s, r, daily):
    """Independent Decimal arithmetic and pandas rankings, not a second build()."""
    assert s['date'] == r['date'] and s['version'] == VERSION
    assert {x['code'] for x in s['candidates']} == {x['code'] for x in r['candidates'] if x['stage']=='A'}
    gs = {k:g.set_index('trade_date') for k,g in daily.groupby('ts_code')}
    for x in s['peers']:
        if x['status'] != 'complete':
            continue
        g = gs[x['code']].loc[s['days']]
        vs = [Decimal(str(v)) for v in g.vol.tolist()]
        expected = float(sum(vs[-5:])*4/sum(vs[-25:-5]))
        assert math.isclose(x['ratio5'], expected, rel_tol=1e-12)
        ratios = [float(vs[i]*20/sum(vs[i-20:i])) for i in range(20,30)]
        assert all(math.isclose(a,b,rel_tol=1e-12) for a,b in zip(x['daily_ratios'],ratios))
        for threshold in (1.5,2):
            flags=[vs[i]*20>=Decimal(str(threshold))*sum(vs[i-20:i]) for i in range(20,30)]
            failed=[i for i,passed in enumerate(flags) if not passed]
            n=9-max(failed) if failed else 10
            assert x['streaks'][str(threshold)]==dict(days=n,at_least=n==10)
            key='above_1_5_last5' if threshold==1.5 else 'above_2_last5'
            assert x[key]==sum(flags[-5:])
        changes=[vs[i]>vs[i-1] for i in range(20,30)]
        failed=[i for i,v in enumerate(changes) if not v]
        assert x['increases']==(9-max(failed) if failed else 10)
    if s['peers']:
        valid=pd.DataFrame([p for p in s['peers'] if p['status']=='complete' and p['industry']!='未分类'])
        if not valid.empty:
            ranks=valid.groupby('industry').ratio5.rank(ascending=False,method='min')
            medians=valid.groupby('industry').ratio5.transform('median')
            for i,p in valid.iterrows():
                assert p.rank5==ranks.loc[i] and math.isclose(p.median5,medians.loc[i],rel_tol=1e-12)
    return dict(status='passed', date=s['date'], candidates=len(s['candidates']),
                valid_peers=sum(p['status']=='complete' for p in s['peers']))


def mobile_section(s, all_candidates=False, compact=False):
    rows=s['candidates'] if all_candidates else [x for x in s['candidates'] if x['code'] in s['selected']]
    lines=['### 量能持续性对比','', '以下为A组'+('完整名单' if all_candidates else '量能突出名单')+'；B组继续独立看涨停前后事件。','']
    if not rows:
        lines += ['暂无可比较的A组样本；原A/B名单及缺口保持。','']
    valid=[x for x in rows if x['status']=='complete']
    if valid:
        summaries=[]
        for key,label in [('ratio5','5日自身放量最高'),('increases','连续增量次数最多')]:
            maximum=max(x[key] for x in valid)
            summaries.append(label+'：'+'、'.join(x['name'] for x in valid if x[key]==maximum))
        longest=max(x['streaks']['2']['days'] for x in valid)
        summaries.append('连续≥2倍天数最多：'+'、'.join(x['name'] for x in valid if x['streaks']['2']['days']==longest))
        lines += ['[事实] 仅在以下可比样本中，'+ '；'.join(summaries)+'。','']
    if compact:
        lines=[f"## 量能持续性｜{s['date'][5:]}",'']
        if valid:
            best=max(x['ratio5'] for x in valid)
            longest=max(x['increases'] for x in valid)
            lines += ['**5日放量最强：'+'、'.join(x['name'] for x in valid if x['ratio5']==best)+'；增量持续最久：'+'、'.join(x['name'] for x in valid if x['increases']==longest)+'。**','']
        for x in rows:
            lines += [f"**{x['name']} {x['code'].split('.')[0]}｜{x['industry']}**",'']
            if x['status']!='complete':
                lines += ['持续性未计算：缺日或历史/量能不足。',''];continue
            rank=f"，板内{x['rank5']}/{x['valid_n']}" if 'rank5' in x else '，板内名次未核验'
            st=x['streaks']['2']
            lines += [f"3日{x['ratio3']:.2f}倍 → 5日{x['ratio5']:.2f}倍{rank}。",'',
                      f"连续日量≥2倍{'至少' if st['at_least'] else ''}{st['days']}天；连续增量{'至少' if x['increases_at_least'] else ''}{x['increases']}次。",'']
        coverage=[]
        for industry in sorted({x['industry'] for x in rows}):
            x=next(x for x in rows if x['industry']==industry)
            coverage.append(f"{industry}{x['valid_n']}/{x['members']}")
        lines += ['量能覆盖：'+'；'.join(coverage)+'。','',
                  '仅已核验样本（partial）；倍数以各窗口之前20日均量为基准，日量另比此前20日均量，持续性看近10日。B事件独立；未回测。','']
        return '\n'.join(lines)
    for x in rows:
        lines += [f"**{x['name']} {x['code'].split('.')[0]}｜{x['industry']}**",'']
        if x['status']!='complete':
            lines += ['持续性未计算：最近30开放日缺日、历史不足或成交量无效。',''];continue
        rank_text=f"板内 {x['rank5']}/{x['valid_n']}" if 'rank5' in x else '板内排名未核验'
        lines += [f"3根堆量 {x['ratio3']:.2f}倍 → 5日 {x['ratio5']:.2f}倍 · {rank_text}",'']
        if 'relative3' in x:
            lines += [f"3根相对板块 {x['relative3']:.2f}倍 · 板内 {x['rank3']}/{x['rank3_n']}",'']
        if 'relative5' in x:
            lines += [f"5日相对板块 {x['relative5']:.2f}倍 · 板块中位 {x['median5']:.2f}倍",'']
        st=x['streaks']['2'];inc=('至少' if x['increases_at_least'] else '')+str(x['increases'])
        lines += [f"连续单日量≥2倍：{'至少' if st['at_least'] else ''}{st['days']}天 · 连续增量{inc}次",'',
                  '最近5日：'+' → '.join(f"{v['ratio']:.2f}" for v in x['last5'])+'倍','',
                  f"5日对比覆盖 {x['valid_n']}/{x['members']}只",'']
    lines += ['最近5日日期：'+' / '.join(d[5:] for d in s['days'][-5:]),'',
              '逐日倍数＝当日量÷此前20日均量；5日倍数＝5日均量÷该段之前20日均量。原始量递增时，滚动倍数也可能下降。','',
              '持续性最多回看10天，达到上限标“至少”；缺日不补0，板内排名只限可核验成员。','',
              s['boundary'],'']
    return '\n'.join(lines)


def relocate_links(text, original_dir, new_dir):
    def replace(match):
        target=match.group(1)
        if target.startswith(('/', '#')) or re.match(r'^[a-zA-Z][a-zA-Z0-9+.-]*:',target):
            return match.group(0)
        relative=os.path.relpath(original_dir/target,new_dir)
        return ']('+relative+')'
    return re.sub(r'\]\(([^)]+)\)',replace,text)


def prepare(run, r, input_by):
    from .enrich import sha, dump, atomic
    source=run/'cache/daily.pkl'
    assert r['source_sha256'][str(source)]==sha(source)
    daily=pd.read_pickle(source)
    # Do not infer a trading calendar from observed quote dates.
    import sqlite3
    from .enrich import ROOT
    with sqlite3.connect(f'file:{ROOT}/data/trade.db?mode=ro',uri=True) as db:
        days=[x[0] for x in db.execute("SELECT date FROM trade_calendar WHERE exchange='SSE' AND is_open=1 AND date<=? ORDER BY date DESC LIMIT 30",(r['date'],))][::-1]
    assert len(days)==30 and days[-1]==r['date']
    s=build(r,daily,days);v=verify(s,r,daily)
    sources={str(run/'enhanced-v2/report.json'):sha(run/'enhanced-v2/report.json'),str(run/'enhanced-v2/validation.json'):sha(run/'enhanced-v2/validation.json'),str(source):sha(source),str(Path(__file__)):sha(__file__)}
    s.update(input_by=input_by,sources=sources,validation=v)
    digest=hashlib.sha256(json.dumps(s,sort_keys=True,ensure_ascii=False,allow_nan=False).encode()).hexdigest()
    out=run/'enhanced-v2/persistence';out.mkdir(exist_ok=True)
    def preserve(path,text):
        if path.exists():assert path.read_text()==text
        else:atomic(path,text)
    preserve(out/(digest+'.json'),json.dumps(s,ensure_ascii=False,indent=2,allow_nan=False))
    preserve(out/(digest+'.py'),Path(__file__).read_text())
    md=f"# 量能持续性｜{r['date']}\n\n{s['definition']}\n\n"+mobile_section(s,True)
    preserve(out/(digest+'.md'),md)
    original=relocate_links((run/'enhanced-v2/report.md').read_text(),run/'enhanced-v2',out)
    preserve(out/(digest+'.full.md'),original+'\n\n'+md)
    for path,h in sources.items():assert sha(path)==h
    # Pin both rendering and primary report in a separate, immutable receipt.
    v.update(evidence_sha256=sha(out/(digest+'.json')),markdown_sha256=sha(out/(digest+'.md')),full_report_sha256=sha(out/(digest+'.full.md')),input_by=input_by)
    preserve(out/(digest+'.validation.json'),json.dumps(v,ensure_ascii=False,indent=2))
    return s, str(out/(digest+'.full.md'))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--run-dir',required=True,type=Path);p.add_argument('--input-by',required=True,choices=['codex_automation']);a=p.parse_args()
    from .deliver_enriched import load_verified
    run=a.run_dir.resolve();r=load_verified(run);s,path=prepare(run,r,a.input_by)
    print(json.dumps(dict(status='verified',date=r['date'],report=path,validation=s['validation']),ensure_ascii=False))
