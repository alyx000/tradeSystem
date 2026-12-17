"""Independent arithmetic/readback validation for the research addition."""
import argparse, hashlib, json, math, pickle, statistics, sys
from pathlib import Path
import pandas as pd
import numpy as np
from .enrich import VERSION, sha, read, dump, verified_base, strict_reasons, daily_run_dir

def near(a,b):
    assert (a is None and b is None) or (a is not None and b is not None and math.isclose(a,b,rel_tol=1e-9,abs_tol=1e-9)),(a,b)
def main(run,input_by):
    run = daily_run_dir(run)
    out=run/'enhanced-v2';r=read(out/'report.json');base=verified_base(run)
    assert r['date']==run.name and r['rule_version']==VERSION
    assert r['script_sha256']==sha(Path(__file__).with_name('enrich.py'))
    for p,h in r['source_sha256'].items():assert sha(p)==h,p
    assert r['parameters']==dict(buildup_min_ratio=2.0,close_above_ma20=False,ma20_rising=False,base_rule='v1',macd_filter=False)
    # Boundary checks: 2.0 inclusive; MA20 down/unknown must never remove a candidate.
    assert strict_reasons({'volume_ratio':2.0},{'ma20':1,'ma20_rising':False})==[]
    assert strict_reasons({'volume_ratio':2.0},None)==[]
    assert strict_reasons({'volume_ratio':1.999999},None)==['堆量不足2倍']
    assert strict_reasons({'volume_ratio':None},None)==['堆量倍数未核验']
    actual={(x['code'],x['stage']) for x in r['candidates']}
    assert len(actual)==len(r['candidates'])
    old={(x['code'],x['stage']) for x in base['candidates']}
    assert {(x['code'],x['stage']) for x in r['threshold_excluded']}==old-actual
    assert {(x['code'],x['stage']) for x in r['threshold_introduced']}==actual-old
    for stage in ('A','B'):assert r['counts'][stage]==sum(x['stage']==stage for x in r['candidates'])
    d=pickle.loads((run/'cache/daily.pkl').read_bytes());days=sorted(d.trade_date.unique())
    gs={k:g.sort_values('trade_date').set_index('trade_date') for k,g in d.groupby('ts_code')}
    fs=pd.read_csv(run/'full-screen.csv')
    invalid={'target_suspended','target_missing_unverified','insufficient_history','historical_gap_unverified','nontrading_volume'}
    limitmap={}
    for path in run.glob('limits-*.pkl'):
        day=path.stem[len('limits-'):]
        for x in pickle.loads(path.read_bytes()):limitmap[(day,x['ts_code'])]=x.get('up_limit')
    expected=set()
    from tools.volume_buildup_recent import observation_risk
    risk = observation_risk(r['date'])
    for row in fs[~fs.A.isin(invalid)].itertuples():
        g=gs[row.code];px=g[['open','close','low']].mul(g.adj_factor/g.adj_factor.iloc[-1],axis=0);vol=g.vol.tolist();n=len(g)
        def segment(end,length):
            start=end-length
            if start<20:return None
            vv=vol[start:end];basevol=statistics.mean(vol[start-20:start]);cp=px.close.iloc[start:end].tolist();op=px.open.iloc[start:end].tolist()
            if basevol>0 and all(a>b for a,b in zip(cp,op)) and all(b>a for a,b in zip(cp,cp[1:])) and all(b>a for a,b in zip(vv,vv[1:])) and min(vv)>=basevol and statistics.mean(vv)>=2*basevol:
                return start,statistics.mean(vv)/basevol
            return None
        def flag(i):
            up=limitmap.get((g.index[i],row.code));close=g.close.iloc[i]
            if up is None or not math.isfinite(up) or up<=0 or close>up+.005:return None
            return bool(abs(close-up)<1e-8)
        flags=[flag(i) for i in range(n-10,n)]
        if segment(n,3) and all(x is False for x in flags) and not risk.excludes(row.code, row.name):
            expected.add((row.code,'A'))
        bf=[flag(i) for i in range(n-6,n)]
        if any(x is None for x in bf) or not any(bf) or bf[-1]:continue
        L=n-6+max(i for i,v in enumerate(bf) if v)
        pre=next(((ln,segment(L,ln)) for ln in (5,4,3,2) if segment(L,ln)),None)
        if pre:
            ln,(start,ratio)=pre;event=statistics.mean(vol[start:L+1]);post=vol[L+1:]
            if statistics.mean(post)<=.7*event and vol[-1]<=.7*event and px.close.iloc[-1]<px.close.iloc[L] and not (px.low.iloc[L+1:]<px.low.iloc[start]-1e-10).any():
                if risk.excludes(row.code, row.name):
                    continue
                expected.add((row.code,'B'))
                candidate=next(x for x in r['candidates'] if x['code']==row.code and x['stage']=='B');assert candidate['length']==ln;near(candidate['volume_ratio'],ratio)
    assert risk.audit["excluded"] == r["selection_risk"]["excluded"], "选股风险剔除依据已变化"
    assert actual==expected,(actual-expected,expected-actual)
    peers={x['code']:x for x in r['peers']};assert len(peers)==len(r['peers'])
    for x in r['peers']:
        if x['amount_yi'] is None:continue
        g=gs[x['code']];last=g.loc[r['date']];near(x['amount_yi'],float(last.amount)/100000);near(x['today_pct'],float(last.pct_chg))
        prices=(g.close*g.adj_factor/g.adj_factor.iloc[-1]).tolist()
        for n in (5,20):
            b=g.loc[days[-n-1]] if days[-n-1] in g.index else None
            want=None if b is None else float((last.close*last.adj_factor/(b.close*b.adj_factor)-1)*100)
            near(x[f'return_{n}d'],want)
        if x['ma20'] is not None:
            near(x['ma20'],statistics.mean(prices[-20:]));near(x['ma20_previous'],statistics.mean(prices[-21:-1]))
            from decimal import Decimal
            exact_products=[Decimal(str(c))*Decimal(str(factor)) for c,factor in zip(g.close.tolist()[-20:],g.adj_factor.tolist()[-20:])]
            exact_mean=sum(exact_products)/Decimal(20)
            assert x['above_ma20']==(exact_products[-1]>exact_mean),(x['code'],'MA20 position')
            # Decimal endpoint comparison independently avoids cancellation in near-equal MA sums.
            from decimal import Decimal
            incoming=Decimal(str(g.close.iloc[-1]))*Decimal(str(g.adj_factor.iloc[-1]))
            outgoing=Decimal(str(g.close.iloc[-21]))*Decimal(str(g.adj_factor.iloc[-21]))
            assert x['ma20_rising']==(incoming>outgoing),(x['code'],'MA20 direction')
        if x['volume_ratio_3_20'] is not None:
            near(x['volume_ratio_3_20'],statistics.mean(g.vol.tolist()[-3:])/statistics.mean(g.vol.tolist()[-23:-3]))
    index=pd.DataFrame(r['peers'])
    for s in r['sectors']:
        p=index[index.industry.eq(s['industry'])];assert len(p)==s['members']
        near(s['amount_yi'],float(p.amount_yi.sum()));near(s['pct_median'],float(p.today_pct.median()))
        near(s['pct_mean'],float(p.today_pct.mean()));assert int(p.today_pct.notna().sum())==s['pct_n']
        assert (int(p.today_pct.gt(0).sum()),int(p.today_pct.lt(0).sum()),int(p.today_pct.eq(0).sum()))==(s['up'],s['down'],s['flat'])
        near(s['up_ratio'],s['up']/s['pct_n'] if s['pct_n'] else None)
        for key,prefix in [('today_pct','rank_today'),('return_20d','rank_20d'),('amount_yi','rank_amount')]:
            expected=p[key].rank(ascending=False,method='min')
            for i,x in p.iterrows():
                assert (pd.isna(expected.loc[i]) and pd.isna(x[prefix])) or expected.loc[i]==x[prefix]
                assert x[prefix+'_n']==int(p[key].notna().sum())
        for board,bp in p.groupby('board'):
            ranks=bp.return_20d.rank(ascending=False,method='min')
            for i,x in bp.iterrows():
                assert (pd.isna(ranks.loc[i]) and pd.isna(x.rank_20d_board)) or ranks.loc[i]==x.rank_20d_board
                assert x.rank_20d_board_n==int(bp.return_20d.notna().sum())
        common=[k for k in p.code if set(days[-21:])<=set(gs[k].index)]
        assert len(common)==s['amount_20d_common_n']
        sums=[sum(gs[k].loc[day,'amount'] for k in common) for day in days[-21:]]
        near(s['amount_20d_ratio'],sums[-1]/statistics.mean(sums[:-1]) if common and statistics.mean(sums[:-1])>0 else None)
        assert s['limit_up']==sum(x['limit_up'] is True for x in r['peers'] if x['industry']==s['industry'])
        assert s['limit_known']==sum(x['limit_up'] is not None for x in r['peers'] if x['industry']==s['industry'])
        chosen=set(s['candidate_codes'])|set(p.loc[p.rank_amount.le(3)|p.rank_20d.le(3),'code'])
        assert set(s['display_codes'])==chosen
        pair=[k for k in p.code if days[-1] in gs.get(k,pd.DataFrame()).index and days[-2] in gs.get(k,pd.DataFrame()).index]
        now=sum(gs[k].loc[days[-1],'amount'] for k in pair)/100000;old=sum(gs[k].loc[days[-2],'amount'] for k in pair)/100000
        assert len(pair)==s['paired_n'];near(s['paired_amount_delta_yi'],now-old);near(s['paired_amount_change_pct'],(now/old-1)*100 if old else None)
    md=(out/'report.md').read_text()
    for x in r['candidates']:assert x['code'] in md
    for s in r['sectors']:
        if s['candidate_codes']:
            for code in s['display_codes']:assert code in md
    # Every supplementary source is bound; sources remain unchanged through verification.
    for p,h in r['source_sha256'].items():assert sha(p)==h
    result=dict(status='passed',date=r['date'],input_by=input_by,rule_version=VERSION,report_sha256=sha(out/'report.json'),markdown_sha256=sha(out/'report.md'),chart_sha256=sha(out/'peer-comparison.png') if (out/'peer-comparison.png').exists() else None,
        candidate_count=len(actual),peer_rows_checked=len(peers),sector_count=len(r['sectors']),checks=['2倍包含边界','MA20不筛除','全体可计算股票独立重算A/B二倍阈值和B最长段','全体同板块单日/5日/20日前复权收益和均量独立重算','MA20独立重算','板块聚合与逐项名次重算','两日固定成员成交额变化及21日完整成员均额比','同板型20日名次','展示对照集合及正文读回','来源SHA核验'],
        verifier_sha256=sha(__file__),limitations=['同一行情源，非独立供应商核验','未执行历史效果回测'])
    dump(out/'validation.json',result);print(json.dumps(result,ensure_ascii=False))
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--run-dir',type=Path,required=True);p.add_argument('--input-by',required=True,choices=['codex_automation']);a=p.parse_args();main(a.run_dir,a.input_by)
