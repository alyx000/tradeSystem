"""Research-only v2 filter + current-constituent peer evidence. Never writes business data."""
import argparse, shutil, collections, datetime as dt, hashlib, json, math, pickle, sqlite3
from pathlib import Path
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
ROOT = Path(__file__).resolve().parents[3]
from utils.qfq import apply_qfq, OHLC_PRICE_KEYS
VERSION = 'v2-volume-2026-11-02'

def daily_run_dir(path):
    if not __debug__:
        raise ValueError('当日研究入口需启用 Python 校验断言')
    run = Path(path).resolve()
    if run.parent != (ROOT / 'data/reports/volume-buildup/runs').resolve():
        raise ValueError('须使用本任务的日期归档目录')
    today = dt.datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
    if run.name != today:
        raise ValueError('当日入口仅处理北京时间今天，历史请用完整报告预览')
    return run

def sha(p): return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def atomic(p, text):
    p=Path(p); tmp=p.with_suffix(p.suffix+'.tmp'); tmp.write_text(text); tmp.replace(p)
def dump(p, x): atomic(p,json.dumps(x,ensure_ascii=False,indent=2,allow_nan=False))
def read(p): return json.loads(Path(p).read_text())
def pkl(p): return pickle.loads(Path(p).read_bytes())
def finite(x): return x is not None and isinstance(x,(float,int,np.number)) and math.isfinite(float(x))
def mean(xs):
    xs=[float(x) for x in xs if finite(x)];return float(np.mean(xs)) if xs else None
def median(xs):
    xs=[float(x) for x in xs if finite(x)];return float(np.median(xs)) if xs else None

def verified_base(run):
    r=read(run/'report.json');v=read(run/'validation.json');rc=read(run/'run-receipt.json')
    assert r['date']==run.name==rc['market_date'] and r['status'] in ('complete','partial') and rc['delivery_ready']
    assert v['status']=='passed' and v['report_sha256']==sha(run/'report.json')
    for fn in ('report.json','report.md','validation.json','comparison.json','comparison.md','full-screen.csv','evaluate.py'):
        assert rc['artifact_sha256'][fn]==sha(run/fn),fn
    for path,h in r['source_sha256'].items():
        if sha(path)==h: continue
        # Only a separately retained, content-addressed contract is accepted after an authorized contract revision.
        snapshot=run.parent.parent/'contract-history'/f'{h}.md'
        assert Path(path).name=='recurring-contract.md' and snapshot.exists() and sha(snapshot)==h,path
    return r

def add_ranks(rows,key,prefix,board=False):
    for r in rows:
        valid=[x for x in rows if finite(x.get(key)) and (not board or x['board']==r['board'])]
        r[prefix+'_n']=len(valid)
        r[prefix]=1+sum(x[key]>r[key] for x in valid) if finite(r.get(key)) else None

def strict_reasons(candidate,peer):
    reasons=[]
    if not finite(candidate.get('volume_ratio')): reasons.append('堆量倍数未核验')
    elif candidate['volume_ratio']<2: reasons.append('堆量不足2倍')
    return reasons


def valid_daily(d):
    cols=['open','high','low','close','vol','amount','adj_factor']
    valid=np.isfinite(d[cols]).all(axis=1)&d[['open','high','low','close','adj_factor']].gt(0).all(axis=1)&d[['vol','amount']].ge(0).all(axis=1)
    valid &= d.high.ge(d[['open','close','low']].max(axis=1))&d.low.le(d[['open','close','high']].min(axis=1))
    assert valid.mean()>=.98;d=d[valid]
    return d


def confirmed_suspensions(paths):
    susp = set()
    for path in paths:
        day = path.stem[len('suspensions-'):]
        for x in pkl(path):
            if str(x.get('trade_date','')).replace('-','')==day.replace('-','') and x.get('suspend_type')=='S' and str(x.get('suspend_timing') or '').strip() in ('','全天'):
                susp.add((day,x['ts_code']))
    return susp


def peer_comparisons(run, d, calendar, identities, industries, env, candidates, context, susp,
                     unclassified_self_only=False):
    """Use the same dated market scopes and peer metrics for either candidate population."""
    T = run.name
    def industry(code):
        info = industries.get(code, industries.get(code.split('.')[0], {})) or {}
        if unclassified_self_only and not info.get('sw_l2'):
            return dict(info, sw_l2='未分类')
        return info
    targetsectors = sorted({row['industry'] for row in context})
    members={s:sorted(k for k in identities if industry(k).get('sw_l2','未分类')==s) for s in targetsectors}
    if unclassified_self_only and '未分类' in members:
        members['未分类'] = sorted(c['code'] for c in candidates if c['industry'] == '未分类')
    selected=set(k for codes in members.values() for k in codes)
    current=d[d.trade_date.eq(T)].set_index('ts_code');prev=d[d.trade_date.eq(calendar[-2])].set_index('ts_code')
    assert len(set(identities)&set(current.index))/len(identities)>=.98
    groups={k:g.sort_values('trade_date').reset_index(drop=True) for k,g in d[d.ts_code.isin(selected)].groupby('ts_code')}
    lim=pd.DataFrame(pkl(run/f'limits-{T}.pkl'));assert not lim.ts_code.duplicated().any() and lim.trade_date.str.replace('-','').eq(T.replace('-','')).all()
    limits=lim.set_index('ts_code').to_dict('index');basec={x['code']:x for x in context}
    rows=[]
    for code in sorted(selected):
        info=industry(code);g=groups.get(code);board='30cm' if code.endswith('.BJ') else '20cm' if code.startswith(('300','301','688','689')) else '10cm'
        x=dict(code=code,name=identities[code]['name'],industry=info.get('sw_l2','未分类'),sw_l1=info.get('sw_l1','未分类'),sw_l3=info.get('sw_l3'),board=board,
            candidate_stage=basec.get(code,{}).get('stage'),gaps=[],today_pct=None,amount_yi=None,return_5d=None,return_20d=None,volume_ratio_3_20=None,
            ma20=None,ma20_previous=None,above_ma20=None,ma20_rising=None,macd_class='未计算',dif=None,dea=None,limit_up=None)
        if code not in current.index:
            x['gaps'].append('当日停牌' if (T,code) in susp else '当日行情缺失未核验');rows.append(x);continue
        a=apply_qfq(g.to_dict('records'),g[['trade_date','adj_factor']].to_dict('records'),keys=OHLC_PRICE_KEYS)
        assert a is not None,code
        q=pd.DataFrame(a);last=g.iloc[-1];assert last.trade_date==T
        x.update(today_pct=float(last.pct_chg) if finite(last.pct_chg) else None,amount_yi=float(last.amount/100000),qfq_close=float(q.close.iloc[-1]))
        lp=limits.get(code,{}).get('up_limit')
        if finite(lp) and lp>0 and last.close<=lp+.005:x['limit_up']=bool(abs(last.close-lp)<1e-8)
        else:x['gaps'].append('涨停价未知或无涨跌幅限制')
        # Peer returns use the same MARKET endpoints; suspension does not shift a 20-day comparison.
        prices=q.set_index('trade_date').close
        for n in (5,20):
            if calendar[-n-1] in prices.index:x[f'return_{n}d']=float((prices.loc[T]/prices.loc[calendar[-n-1]]-1)*100)
            else:x['gaps'].append(f'{n}日基准收盘缺失')
        def enough(n):
            if len(q)<n:return False
            tail=q.tail(n);holes=set(day for day in calendar if day>=tail.trade_date.iloc[0])-set(tail.trade_date)
            return not any((day,code) not in susp for day in holes) and bool(tail.vol.gt(0).all())
        if enough(21):
            x.update(ma20=float(q.close.tail(20).mean()),ma20_previous=float(q.close.iloc[-21:-1].mean()))
            # Adjacent MA20 windows share 19 closes: direction equals incoming minus outgoing close.
            # Comparing two floating sums falsely marked flat 002706.SZ as rising on 2026-11-03.
            # Compare raw close*factor in decimal arithmetic; the common positive QFQ denominator cancels.
            # A mathematically equal close/MA must remain flat (002324.SZ, 2026-11-04).
            from decimal import Decimal
            adjusted_products=[Decimal(str(c))*Decimal(str(factor)) for c,factor in zip(g.close.tail(21),g.adj_factor.tail(21))]
            x.update(above_ma20=bool(adjusted_products[-1]*20>sum(adjusted_products[-20:])),
                     ma20_rising=bool(adjusted_products[-1]>adjusted_products[-21]))
        else:x['gaps'].append('MA20历史不足或缺日未核验')
        if enough(23):x['volume_ratio_3_20']=float(q.vol.tail(3).mean()/q.vol.iloc[-23:-3].mean())
        else:x['gaps'].append('3/20均量历史不足或缺日未核验')
        if len(q)>=100 and enough(len(q)):
            dif=q.close.ewm(span=12,adjust=False).mean()-q.close.ewm(span=26,adjust=False).mean();dea=dif.ewm(span=9,adjust=False).mean()
            x.update(dif=float(dif.iloc[-1]),dea=float(dea.iloc[-1]),macd_class='均上零轴' if dif.iloc[-1]>0 and dea.iloc[-1]>0 else '均下零轴' if dif.iloc[-1]<0 and dea.iloc[-1]<0 else '跨零轴')
        else:x['gaps'].append('MACD历史不足100根或缺日未核验')
        rows.append(x)
    bycode = {row['code']: row for row in rows}
    sectors=[];market_today=sum(current.loc[k,'amount']/100000 for k in identities if k in current.index)
    block=env.get('sector_increment') or {};indexrows=(env.get('sector_industry') or {}).get('data',[])
    for s,codes in members.items():
        if unclassified_self_only and s == '未分类':
            sectors.append(dict(industry=s, members=len(codes), candidate_codes=codes, display_codes=codes,
                                member_scope='仅本组未分类候选，行业成分与排名未核验', status='missing-data'))
            continue
        peers=[bycode[k] for k in codes];quoted=[x for x in peers if x['amount_yi'] is not None]
        for key,prefix in [('today_pct','rank_today'),('return_20d','rank_20d'),('amount_yi','rank_amount')]:add_ranks(peers,key,prefix)
        add_ranks(peers,'return_20d','rank_20d_board',True)
        values=[x['today_pct'] for x in peers if x['today_pct'] is not None]
        pair=[k for k in codes if k in current.index and k in prev.index]
        pa=sum(float(prev.loc[k,'amount']) for k in pair)/100000;ta=sum(float(current.loc[k,'amount']) for k in pair)/100000
        complete=[]
        for k in codes:
            g=groups.get(k)
            if g is not None and set(calendar[-21:])<=set(g.trade_date):complete.append(k)
        ds=d[d.ts_code.isin(complete)&d.trade_date.isin(calendar[-21:])].groupby('trade_date').amount.sum().reindex(calendar[-21:])
        amount_ratio=float(ds.iloc[-1]/ds.iloc[:-1].mean()) if complete and ds.notna().all() and ds.iloc[:-1].mean()>0 else None
        sector=dict(industry=s,sw_l1=sorted({x['sw_l1'] for x in peers}),members=len(codes),quoted=len(quoted),quote_coverage=len(quoted)/len(codes) if codes else None,
            absent=[dict(code=x['code'],name=x['name'],gaps=x['gaps']) for x in peers if x['amount_yi'] is None],
            pct_mean=mean(values),pct_median=median(values),up=sum(v>0 for v in values),down=sum(v<0 for v in values),flat=sum(v==0 for v in values),pct_n=len(values),
            up_ratio=sum(v>0 for v in values)/len(values) if values else None,
            return_5d_median=median(x['return_5d'] for x in peers),return_5d_n=sum(x['return_5d'] is not None for x in peers),
            return_20d_median=median(x['return_20d'] for x in peers),return_20d_n=sum(x['return_20d'] is not None for x in peers),
            amount_yi=sum(x['amount_yi'] for x in quoted),market_share_pct=sum(x['amount_yi'] for x in quoted)/market_today*100,
            paired_n=len(pair),paired_amount_delta_yi=ta-pa,paired_amount_change_pct=(ta/pa-1)*100 if pa else None,
            amount_20d_common_n=len(complete),amount_20d_ratio=amount_ratio,
            limit_up=sum(x['limit_up'] is True for x in peers),limit_known=sum(x['limit_up'] is not None for x in peers),
            limit_unknown=[x['code'] for x in peers if x['amount_yi'] is not None and x['limit_up'] is None],
            official_increment_status=block.get('status','missing-data'),official_increment_used=False,
            official_index=[x for x in indexrows if x.get('name')==s],candidate_codes=[x['code'] for x in candidates if x['industry']==s])
        # Select peers by two transparent single-metric ranks, including ties, plus ALL new candidates.
        chosen=[x for x in peers if x['code'] in sector['candidate_codes'] or (x['rank_amount'] is not None and x['rank_amount']<=3) or (x['rank_20d'] is not None and x['rank_20d']<=3)]
        sector['display_codes']=[x['code'] for x in sorted(chosen,key=lambda x:(x['code'] not in sector['candidate_codes'],x['code']))]
        sectors.append(sector)
    smap={x['industry']:x for x in sectors}
    for x in candidates:
        p=bycode[x['code']];s=smap[x['industry']]
        p['excess_20d_pp']=p['return_20d']-s['return_20d_median'] if p['return_20d'] is not None and s.get('return_20d_median') is not None else None
    return rows, sectors


def build(run,input_by):
    run = daily_run_dir(run)
    r=verified_base(run); T=r['date'];out=run/'enhanced-v2';out.mkdir(exist_ok=True)
    prior_report=out/'report.json'; prior_validation=out/'validation.json'
    if prior_report.exists() and prior_validation.exists():
        pv=read(prior_validation)
        if pv.get('status')=='passed' and pv.get('report_sha256')==sha(prior_report):
            archive=out/'versions'/sha(prior_report);archive.mkdir(parents=True,exist_ok=True)
            for old in out.iterdir():
                if old.is_file() and not (archive/old.name).exists():shutil.copy2(old,archive/old.name)
            if (out/'program').exists() and not (archive/'program').exists():shutil.copytree(out/'program',archive/'program')
    c=sqlite3.connect(f'file:{ROOT}/data/trade.db?mode=ro',uri=True)
    calendar=[x[0] for x in c.execute("SELECT date FROM trade_calendar WHERE exchange='SSE' AND is_open=1 AND date<=? ORDER BY date DESC LIMIT 140",(T,))][::-1]
    assert len(calendar)==140 and calendar[-1]==T
    # Freeze the exact, date-bound envelope used for the addition. No business writes.
    envpath=out/'sector-source.json'
    if not envpath.exists():
        row=c.execute('SELECT raw_data FROM daily_market WHERE date=?',(T,)).fetchone()
        env=json.loads(row[0]) if row else {}; raw=env.get('raw_data',env)
        good=env.get('date')==T and raw.get('date')==T
        dump(envpath,dict(date=T,input_by=input_by,read_at=dt.datetime.now().isoformat(),
            source='daily_market.raw_data (read-only)',status='available' if good else 'missing-data',
            sector_increment=raw.get('sector_increment') if good else None,
            sector_industry=raw.get('sector_industry') if good else None))
    env=read(envpath);assert env['date']==T
    d=pkl(run/'cache/daily.pkl').copy();assert not d.duplicated(['ts_code','trade_date']).any()
    assert set(d.trade_date)==set(calendar)
    d=valid_daily(d)
    u=pd.DataFrame(pkl(run/'universe.pkl')); assert not u.ts_code.duplicated().any()
    st=pkl(run/'cache/stock_st.pkl');assert st and all(x['trade_date'].replace('-','')==T.replace('-','') for x in st)
    u=u[(u.list_date<=T.replace('-',''))&(u.delist_date.fillna('').eq('')|u.delist_date.fillna('').gt(T.replace('-','')))]
    u=u[~u.ts_code.str.startswith(('200','201','900'))&~u.name.str.contains('ST|退',case=False)&~u.ts_code.isin({x['ts_code'] for x in st})]
    identities=u.set_index('ts_code').to_dict('index'); inds=pkl(run/'industries.pkl')
    from .screen_v2 import scan
    from tools.volume_buildup_recent import observation_risk
    risk = observation_risk(r["date"])
    strict, v2states=scan(run,r)
    strict = risk.keep(strict)
    for state in v2states:
        for stage in ("A", "B"):
            if state[stage] == "matched" and risk.excludes(state["code"], state.get("name")):
                state[stage] = "选股风险过滤"
    dump(out/'v2-screen.json',v2states)
    strict_keys={(x['code'],x['stage']) for x in strict}
    state_map={x['code']:x for x in v2states}
    susp = confirmed_suspensions(sorted(run.glob('suspensions-*.pkl')))
    rows, sectors = peer_comparisons(run, d, calendar, identities, inds, env, strict,
                                    r['candidates'] + strict, susp)
    bycode={x['code']:x for x in rows};removed=[]
    for x in r['candidates']:
        if (x['code'],x['stage']) not in strict_keys:
            reasons=strict_reasons(x,bycode.get(x['code']))
            if not reasons:reasons=['2倍重新选段后：'+state_map[x['code']][x['stage']]]
            removed.append(dict(x,rejection_reasons=reasons))
    for x in strict:
        peer=bycode[x['code']]
        x.update(dif=peer['dif'],dea=peer['dea'],macd_class=peer['macd_class'])
    block=env.get('sector_increment') or {}
    sources={str(run/n):sha(run/n) for n in ['report.json','validation.json','run-receipt.json','comparison.json','comparison.md','full-screen.csv','evaluate.py','cache/daily.pkl','cache/stock_st.pkl','industries.pkl','universe.pkl',f'limits-{T}.pkl']}
    sources[str(envpath)]=sha(envpath)
    sources[str(Path(__file__).with_name('plot_peers.py'))]=sha(Path(__file__).with_name('plot_peers.py'))
    sources[str(out/'v2-screen.json')]=sha(out/'v2-screen.json')
    sources[str(Path(__file__).with_name('screen_v2.py'))]=sha(Path(__file__).with_name('screen_v2.py'))
    for p in run.glob('suspensions-*.pkl'):sources[str(p)]=sha(p)
    previous=None;previous_paths=[]
    for directory in sorted(run.parent.iterdir(),reverse=True):
        path=directory/'enhanced-v2/report.json';vp=directory/'enhanced-v2/validation.json'
        if directory.name<T and path.exists() and vp.exists():
            pr=read(path);pv=read(vp)
            if pr.get('rule_version')==VERSION and pv.get('status')=='passed' and pv.get('report_sha256')==sha(path):previous=pr;previous_paths=[path,vp];break
    for path in previous_paths:sources[str(path)]=sha(path)
    changes=dict(status='baseline',note='v2首日建立基线；v1名单变化与收紧条件排除分开，不能将规则排除认定为结构失效。')
    if previous:
        changes=dict(status='compared',from_date=previous['date'],stages={})
        full=state_map
        for stage in ('A','B'):
            old={x['code']:x for x in previous['candidates'] if x['stage']==stage};new={x['code']:x for x in strict if x['stage']==stage}
            exits=[];unknown=[]
            for code in sorted(old.keys()-new.keys()):
                reason=full.get(code,{}).get(stage,'source_missing');rejected=next((x for x in removed if x['code']==code and x['stage']==stage),None)
                uncertain=reason in ('source_missing','target_suspended','target_missing_unverified','insufficient_history','historical_gap_unverified','nontrading_volume','limit_data_missing') or (rejected and any('不足或缺日' in s or '未核验' in s for s in rejected['rejection_reasons']))
                (unknown if uncertain else exits).append(dict(code=code,name=old[code]['name'],reason=rejected['rejection_reasons'] if rejected else reason))
            changes['stages'][stage]=dict(entrants=[new[k] for k in sorted(new.keys()-old.keys())],retained=[new[k] for k in sorted(new.keys()&old.keys())],exits=exits,uncomparable=unknown)
        olda={x['code'] for x in previous['candidates'] if x['stage']=='A'};newb={x['code'] for x in strict if x['stage']=='B'};changes['A_to_B']=sorted(olda&newb)
    if previous:
        changes['previous_B_events']=[]
        for old in (x for x in previous['candidates'] if x['stage']=='B'):
            raw=d[d.ts_code.eq(old['code'])].sort_values('trade_date')
            event=dict(code=old['code'],name=old['name'],limit_date=old['limit_date'],start_date=old['start_date'],status='无法比较',first_broken_date=None)
            if not raw.empty and raw.trade_date.iloc[-1]==T and old['start_date'] in set(raw.trade_date) and old['limit_date'] in set(raw.trade_date):
                holes=set(day for day in calendar if old['start_date']<=day<=T)-set(raw.trade_date)
                if all((day,old['code']) in susp for day in holes):
                    q=pd.DataFrame(apply_qfq(raw.to_dict('records'),raw[['trade_date','adj_factor']].to_dict('records'),keys=OHLC_PRICE_KEYS))
                    anchor=float(q.loc[q.trade_date.eq(old['start_date']),'low'].iloc[0]);post=q[q.trade_date.gt(old['limit_date'])];broken=post[post.low.lt(anchor-1e-10)]
                    event.update(status='结构失效' if not broken.empty else '未破坏',first_broken_date=None if broken.empty else broken.trade_date.iloc[0],bars_since_limit=len(post),anchor_low=anchor)
            changes['previous_B_events'].append(event)
        changes['macd_changes']=[]
        for old in previous['candidates']:
            new=bycode.get(old['code'])
            if new is None:
                changes['macd_changes'].append(dict(code=old['code'],name=old['name'],previous=old['macd_class'],current='本次未覆盖',status='无法比较'))
            if new and new['macd_class']!=old['macd_class']:
                changes['macd_changes'].append(dict(code=old['code'],name=old['name'],previous=old['macd_class'],current=new['macd_class'],status='无法比较' if new['macd_class']=='未计算' or old['macd_class']=='未计算' else '可比'))
    oldkeys={(x['code'],x['stage']) for x in r['candidates']}
    introduced=[x for x in strict if (x['code'],x['stage']) not in oldkeys]
    result=dict(date=T,input_by=input_by,rule_version=VERSION,status='partial',parameters=dict(buildup_min_ratio=2.0,close_above_ma20=False,ma20_rising=False,base_rule='v1',macd_filter=False),
        definition='v1的A/B全部原条件上，仅增加堆量段均量≥2倍；MA20位置与方向仅展示，不筛除。不限制候选数，不以MACD或排名筛除。',
        counts={s:sum(x['stage']==s for x in strict) for s in ('A','B')},base_counts=r['counts'],selection_risk=risk.audit,candidates=strict,threshold_excluded=removed,threshold_introduced=introduced,
        sectors=sectors,peers=rows,changes=changes,base_comparison=read(run/'comparison.json'),base_coverage=r['coverage'],base_exclusions=r['exclusions'],
        source_sha256=sources,script_sha256=sha(__file__),peer_scope='当日申万二级成分∩沪深北非ST A股；当前快照回看，非历史指数回放。排行同分同名次，分母为该指标可核验样本；同时列同板型20日排名。',
        gap_notes=['申万三级接口未提供，不根据公司名称猜细分业务','官方sector_increment为'+block.get('status','missing-data')+'，未用于判定板块量能支持；成交额比较为本报告明确口径的成分重算','前排/龙头身份及题材催化未核验','筛选与新增阈值均未回测，不作买卖建议'],
        source_calls=0,retry_calls=0,validation_status='pending')
    program=out/'program';program.mkdir(exist_ok=True)
    for fn in ('enrich.py','screen_v2.py','verify_enriched.py','deliver_enriched.py','plot_peers.py'):
        shutil.copy2(Path(__file__).with_name(fn),program/fn)
    dump(out/'report.json',result)
    from .plot_peers import draw
    drawn=draw(result,out)
    markdown=render(result,run)
    if drawn:markdown=markdown.replace('## 板块与同板块个股对比','![候选与同板块20日表现](peer-comparison.png)\n\n## 板块与同板块个股对比')
    atomic(out/'report.md',markdown)
    print(json.dumps(dict(status=result['status'],counts=result['counts'],peers=len(rows),sectors=len(sectors),focus_sectors=sum(bool(s['candidate_codes']) for s in sectors)),ensure_ascii=False))
    return result

def precise(x):return '未计算' if x is None else f'{x:.4f}'
def f(x,suffix='',signed=False):return ('未计算' if x is None else format(x,'+.2f' if signed else '.2f')+suffix)
def rank(x,key):return '未计算' if x.get(key) is None else str(x[key])+'/'+str(x[key+'_n'])
def sector_md(s,lookup):
    lines=[f"### {' / '.join(s['sw_l1'])} → {s['industry']}",'',
        f"当日有行情{s['quoted']}/{s['members']}只；上涨{s['up']}、下跌{s['down']}、平盘{s['flat']}，上涨占比{f(None if s['up_ratio'] is None else s['up_ratio']*100,'%')}。等权平均涨跌{f(s['pct_mean'],'%',True)}，中位{f(s['pct_median'],'%',True)}。",
        f"5日涨幅中位{f(s['return_5d_median'],'%',True)}（{s['return_5d_n']}只）；20日中位{f(s['return_20d_median'],'%',True)}（{s['return_20d_n']}只）。收盘涨停{s['limit_up']}只，涨停价可核验{s['limit_known']}/{s['quoted']}只。",
        f"成交额{f(s['amount_yi'],'亿元')}，占沪深北非ST成交额{f(s['market_share_pct'],'%')}；同一批{s['paired_n']}只比上一开放日{f(s['paired_amount_change_pct'],'%',True)}（{f(s['paired_amount_delta_yi'],'亿元',True)}）；固定可比{s['amount_20d_common_n']}只成交额为此前20日均额{f(s['amount_20d_ratio'],'倍')}。",'']
    if s['official_index']:lines += [f"申万二级指数当日涨跌{f(s['official_index'][0].get('change_pct'),'%',True)}（Tushare sw_daily指数口径，区别于上述剔ST/含北交所成分统计）。",'']
    lines += ['对照名单 = 全部本次候选 ∪ 板块成交额前3名 ∪ 板块20日涨幅前3名（并列保留）。对照股不自动成为候选。','',
        '|股票｜身份|板型|今日 / 5日 / 20日涨幅|20日名次 / 同板型名次|成交额亿元 / 名次|3根均量÷此前20根|MA20位置·方向|MACD|',
        '|---|---|---|---|---|---:|---|---|']
    for code in s['display_codes']:
        x=lookup[code];label='候选'+x['candidate_stage'] if code in s['candidate_codes'] else '对照'
        ma='未计算' if x['ma20'] is None else ('线上' if x['above_ma20'] else '线下/持平')+'·'+('向上' if x['ma20_rising'] else '未向上')
        lines.append(f"|{x['name']} {code}｜{label}|{x['board']}|{f(x['today_pct'],'%',True)} / {f(x['return_5d'],'%',True)} / {f(x['return_20d'],'%',True)}|{rank(x,'rank_20d')} / {rank(x,'rank_20d_board')}|{f(x['amount_yi'])} / {rank(x,'rank_amount')}|{f(x['volume_ratio_3_20'],'倍')}|{ma}|{x['macd_class']}|")
    lines+=['']
    for code in s['candidate_codes']:
        x=lookup[code];lines.append(f"- {x['name']}：20日涨幅比板块中位数{f(x.get('excess_20d_pp'),'个百分点',True)}；涨幅名次{rank(x,'rank_20d')}、成交额名次{rank(x,'rank_amount')}。上述为单指标排序，前排地位仍未确认。")
    gaps=[x for x in lookup.values() if x['industry']==s['industry'] and x['gaps']]
    if gaps:lines+=['','本板块缺口：'+'；'.join(x['name']+' '+x['code']+'：'+','.join(x['gaps']) for x in gaps)+'。']
    return '\n'.join(lines)+'\n'

def render(r,run):
    lookup={x['code']:x for x in r['peers']};lines=[f"# 大金重工类量价观察｜{r['date']}｜量能收紧版",'',
        f"A组{r['counts']['A']}只、B组{r['counts']['B']}只。原v1初筛A{r['base_counts']['A']}／B{r['base_counts']['B']}只；因新条件排除{len(r['threshold_excluded'])}只，B重新选段新增{len(r['threshold_introduced'])}只。状态partial，缺口单列。",'',
        '收紧条件：在原A/B条件全部成立的基础上，堆量段均量至少2倍；MA20位置、方向与MACD均只展示，不筛除。规则变化单列，规则排除不等于行情退出或结构失效。阈值未回测，仅研究观察。','']
    for st,title in [('A','持续堆量、尚未涨停'),('B','涨停前堆量、涨停后缩量回调')]:
        lines += [f'## {st}组｜{title}','']
        cs=[x for x in r['candidates'] if x['stage']==st]
        if not cs:lines+=['已核验样本暂无命中。','']
        for x in cs:
            p=lookup[x['code']]
            lines += [f"- **{x['name']} {x['code']}｜{p['sw_l1']} → {x['industry']}**：堆量{x['start_date']}～{x['end_date']}，{x['volume_ratio']:.2f}倍；MACD {x['macd_class']}（DIF {precise(x['dif'])} / DEA {precise(x['dea'])}）。收盘{f(p.get('qfq_close'))}，MA20 {f(p['ma20'])}，前一根MA20 {f(p['ma20_previous'])}（前复权，仅展示）。"]
            if st=='B':lines += [f"  涨停日{x['limit_date']}，回调{x['pullback_bars']}根；回调均量/事件均量{x['post_mean_ratio']:.1%}，今日量比例{x['today_volume_ratio']:.1%}，相对涨停收盘{x['pullback_pct']:+.2f}%；事件内未破堆量首根低点。"]
            if st=='B':lines += [f"  今日涨跌{x['today_pct']:+.2f}%"+('，**已核验收盘跌停**' if x['today_limit_down'] else '')+'。缩量和事件结构未破坏不代表承接或安全。']
        lines+=['']
    lines+=['## 板块与同板块个股对比','','所有板块统计均基于当日申万二级成分；剔ST、含沪深北。行业快照用于本次横向比较，不充当历史成分回放。3/20均量与A形态同口径；B候选事件堆量另见上文，不能与回调期3/20均量混同。','']
    for s in r['sectors']:
        if s['candidate_codes']:lines.append(sector_md(s,lookup))
    lines+=['## 原v1初筛名单与收紧排除原因','','原v1完整名单、报告与验证保留不覆盖；以下仅为新规则对同日名单的筛选影响。','',
        '|股票|申万二级|原阶段|堆量倍数|未通过的新条件|','|---|---|---|---:|---|']
    for x in r['threshold_excluded']:lines.append(f"|{x['name']} {x['code']}|{x['industry']}|{x['stage']}|{x['volume_ratio']:.2f}|{'；'.join(x['rejection_reasons'])}|")
    if r['threshold_introduced']:
        lines+=['','B按2倍重新选段后新成立：'+'、'.join(x['name']+' '+x['code'] for x in r['threshold_introduced'])+'；这是规则选段变化，与行情新增分开。']
    lines+=['','## 名单变化','',r['changes'].get('note',f"同口径v2与{r['changes'].get('from_date')}对比：")]
    if r['changes']['status']=='compared':
        for st,g in r['changes']['stages'].items():
            for key,label in [('entrants','新增'),('exits','退出'),('retained','保留'),('uncomparable','无法比较')]:lines.append(st+'组'+label+'：'+('、'.join(x['name']+' '+x['code'] for x in g[key]) or '无'))
    if r['changes']['status']=='compared':
        lines+=['v2 A转B：'+('、'.join(r['changes']['A_to_B']) or '无')]
        for e in r['changes']['previous_B_events']:lines.append(f"v2旧B事件：{e['name']} {e['code']}，涨停日{e['limit_date']}、堆量起点{e['start_date']}；{e['status']}，首次破坏日{e['first_broken_date'] or '无已核验证据'}。")
        for e in r['changes']['macd_changes']:lines.append(f"v2 MACD：{e['name']} {e['code']}，{e['previous']} → {e['current']}（{e['status']}）。")
    bc=r['base_comparison'];lines+=['',f"原v1口径对{bc['from_date']}的变化（不与v2混算）："]
    for st,g in bc['stages'].items():
        for key,label in [('entrants','新增'),('exits','退出'),('retained','保留'),('uncomparable','无法比较')]:lines.append(st+'组'+label+'：'+('、'.join(x['name']+' '+x['code'] for x in g[key]) or '无'))
    lines+=['','原v1结构与MACD完整变化见[comparison.md](../comparison.md)。','',
        '## 覆盖、来源与限制','',f"原扫描当日行情{r['base_coverage']['target_rows']}只，身份宇宙覆盖{r['base_coverage']['target_coverage']:.2%}；缺口{r['base_exclusions']}。本次读取已核验当日缓存，无新增网络取数。",'',
        '\n'.join('- '+g for g in r['gap_notes']), '',
        '板块成交额使用原始amount（千元÷100000=亿元），不称净流入。单日涨跌使用当日行情pct_chg；5/20日用前复权收盘和严格市场开放日端点，缺基准日不移动窗口。量能/MA20用有效个股K线，缺日须全天停牌证据；不明缺日不计算。板块成交额环比仅用两日都有行情的固定成员；20日均额比仅用21日都有行情的固定成员，均展示分母。名次按未舍入值降序，同值同名次。','',
        '同板块完整成分、每项指标与缺口见[report.json](report.json)的peers；原始名单及证据见[原报告](../report.md)。','']
    return '\n'.join(lines)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--run-dir',type=Path,required=True);p.add_argument('--input-by',required=True,choices=['codex_automation']);a=p.parse_args()
    build(a.run_dir, a.input_by)
