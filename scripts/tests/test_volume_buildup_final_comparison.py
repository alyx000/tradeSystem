from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

from tools.volume_buildup import final_cohorts as C
from tools.volume_buildup import final_comparison as F
from tools.volume_buildup import deliver_enriched as D
from tools.volume_buildup import persistence

YANG, YIN = C.BRANCHES
X, Y, Z = '000001.SZ','000002.SZ','600003.SH'
SECTOR = '半导体'


def sample(day, hits=(), unknown=(), pending=(), closed=()):
    codes = (X,Y,Z)
    events = {code:dict(code=code, name=code, industry=SECTOR, third_bar=branch)
              for code, branch in hits}
    return dict(date=day, signals={'A': events, 'B': {}},
                states={c:{'A': 'limit_data_missing' if c in unknown else 'matched' if c in events or c in pending else 'volume_shape_not_matched',
                           'B': 'no_recent_limit_up'} for c in codes}, pending=set(pending), excluded=set(closed))


def test_two_branches_and_prior_unknown_are_distinct():
    a=sample('01', [(X,YANG)], unknown=[Y])
    b=sample('02', [(X,YIN),(Y,YANG),(Z,YIN)])
    diff=C.changes(a,b)['stages']['A']
    assert diff == dict(new=[Z], retained=[X], exited=[], entry_unknown=[Y], exit_unknown=[])
    current=sample('03', pending=[Y], closed=[Z])
    diff=C.changes(b,current)['stages']['A']
    assert diff['exited']==[X,Z] and diff['exit_unknown']==[Y]
    assert C.changes(None,b)['stages']['A']['entry_unknown']==[X,Y,Z]


def test_first_hit_only_and_no_gap_bridge():
    days=['01','02','03','04','05','06','07','08','09']
    samples={d:sample(d) for d in days}
    samples['02']=sample('02',[(X,YANG)])
    samples['03']=sample('03',[(X,YIN)])
    samples['05']=sample('05',[(X,YIN)])
    del samples['06']
    samples['07']=sample('07',[(X,YANG)])
    samples['09']=sample('09',[(X,YIN)])
    result=C.cohort_changes(days,samples,{}, {})
    assert [(r['date'],r['branch']) for r in result['episodes']] == [('02',YANG),('05',YIN),('09',YIN)]
    assert result['unknown_starts']==[dict(date='07',code=X,reason='上一开放日资格待核')]
    assert result['episodes'][-1]['horizons']['1']['status']=='not_due'
    assert result['episodes'][0]['horizons']['3']['drawdown_pct'] is None


def test_matched_returns_ex_self_and_drawdown_from_peak():
    days=['0','1','2','3']
    prices={(stock,d):v for stock,vs in [(X,[10,12,9,11]),(Y,[20,22,23,24]),(Z,[100,100,100,100])]
            for d,v in zip(days,vs)}
    prices[(X,'future')]=0.01
    r=C.horizon_result(X,[X,Y,Z],days,prices)
    assert r['peer_n']==r['peer_total']==2
    assert r['peer_median_pct']==pytest.approx(10) and r['excess_pp']==pytest.approx(0)
    assert r['drawdown_pct']==pytest.approx(-25)
    del prices[(X,'1')]
    del prices[(Z,'3')]
    r=C.horizon_result(X,[X,Y,Z],days,prices)
    assert r['return_pct']==pytest.approx(10) and r['drawdown_pct'] is None
    assert r['peer_n']==1 and r['peer_total']==2 and r['missing_peer_codes']==[Z]
    assert r['excess_pp']==pytest.approx(-10) and r['status']=='partial'
    assert C.horizon_result(X,None,days,prices)['peer_total'] is None
    assert C.horizon_result(X,[X],days,prices)['peer_total']==0
    del prices[(X,'3')]
    assert C.horizon_result(X,[X,Y],days,prices)['excess_pp'] is None


def test_preexisting_sector_constituents_and_ties():
    ids={c:{} for c in (X,Y,Z,'920000.BJ')}
    assert C.sector_book(ids,{X:{'sw_l2':'旧板块'},Y.split('.')[0]:{'sw_l2':'旧板块'},'920000.BJ':{'sw_l2':'旧板块'}})=={'旧板块':[X,Y]}
    days=[f'd{i:02}' for i in range(30)]
    vols=pd.DataFrame([{'ts_code':c,'trade_date':d,'vol':10.0} for c in (X,Y,Z) for d in days if not(c==Z and d==days[0])])
    peers=[dict(code=c,name=c,industry=SECTOR,sw_l1='电子',board='10cm',amount_yi=4.,return_20d=0.,volume_ratio_3_20=1.) for c in (X,Y,Z)]
    frame=dict(date=days[-1],peers=peers,sectors=[dict(industry=SECTOR,members=3)],status='partial',
               candidates=[dict(code=c,name=c,industry=SECTOR,stage='A',third_bar=b,volume_ratio=1.,macd_class='跨零轴') for c,b in [(X,YANG),(Z,YIN)]],counts={'A':2,'B':0})
    p=persistence.build(frame,vols,days)
    check=persistence.verify(p,frame,vols)
    assert check['candidates']==2
    x,z=p['candidates']
    assert (x['rank5'],x['valid_n'],x['members'],x['relative5'])==(1,2,3,1)
    assert z['status']=='missing-data' and 'rank5' not in z


def test_snapshot_uses_only_today_final_both_branches_and_no_history_or_excluded():
    def row(code, stage, branch, date):
        event=dict(code=code,name=code,industry=SECTOR,stage=stage,third_bar=branch,occurrence_date=date)
        return dict(code=code,current_stages=[stage] if date=='02' else [],events=[event])
    left,right,old=row(X,'A',YANG,'02'),row(Y,'A',YIN,'02'),row(Z,'A',YANG,'01')
    raw=dict(date='02',rows=[left,right,old],counts={'current_A':2,'current_B':0},current_rule_exclusions=[],
             pending_limit_down=[],excluded_beijing=[{'code':'920000.BJ'}],excluded_limit_down=[])
    s=C.snapshot(raw)
    assert s['signals']['A'].keys()=={X,Y} and not s['signals']['B']
    raw['counts']['current_A']=3
    with pytest.raises(ValueError): C.snapshot(raw)


def test_unknown_b_is_counted_separately():
    block=C.b_diagnostics([{'B':v} for v in ['no_prelimit_buildup','no_prelimit_buildup','limit_data_missing','future_reason','matched']])
    assert block['unknown']==2 and block['total']==5 and block['reasons']['matched']==1


def test_binding_and_immutable_write(tmp_path):
    path=tmp_path/'p.md'
    F.immutable(path,b'first')
    F.immutable(path,b'first')
    with pytest.raises(ValueError): F.immutable(path,b'other')
    with pytest.raises(ValueError): C.bound(path,'wrong',{})
    assert path.read_bytes()==b'first'


def test_daily_stops_if_final_comparison_fails(tmp_path):
    run=tmp_path/'2026-12-04'
    with patch.object(D,'load_verified',return_value={'date':run.name}), patch.object(D,'prepare_persistence',return_value=({},'p.full.md')), patch.object(D,'prepare_recent_shapes',return_value=({},'r.full.md')), patch.object(D,'prepare_daily_comparison',side_effect=ValueError('来源漂移')), patch('pushers.dingtalk_pusher.DingTalkPusher') as sender:
        with pytest.raises(ValueError,match='来源漂移'):
            D.main(run,'codex_automation',True)
        sender.assert_not_called()
    assert not (run/'enhanced-v2/dingtalk').exists()


def test_unknown_floor_even_with_negative_raw_shape_is_uncomparable():
    prior=sample('01',[(X,YANG)])
    now=sample('02')
    now['pending']={X}
    assert now['states'][X]['A']=='volume_shape_not_matched'
    assert C.changes(prior,now)['stages']['A']['exit_unknown']==[X]
    assert C.changes(now,prior)['stages']['A']['entry_unknown']==[X]


def test_unclassified_candidates_have_own_volume_but_no_peer_ranks(tmp_path):
    from tools.volume_buildup import enrich
    day='2026-02-05'
    run=tmp_path/day
    run.mkdir()
    days=pd.bdate_range(end=day,periods=25).strftime('%Y-%m-%d').tolist()
    prices=pd.DataFrame([dict(ts_code=c,trade_date=d,open=10.,high=11.,low=9.,close=10.5,adj_factor=1.,vol=100.,amount=500.,pct_chg=1.) for c in (X,Y) for d in days])
    pd.to_pickle([dict(ts_code=c,trade_date=day,up_limit=11.) for c in (X,Y)],run/f'limits-{day}.pkl')
    item=dict(code=X,name='甲',industry='未分类',stage='A')
    peers,sectors=enrich.peer_comparisons(run,prices,days,{X:{'name':'甲'},Y:{'name':'乙'}},{},{},
                                         [item],[item],set(),unclassified_self_only=True)
    assert [p['code'] for p in peers]==[X] and peers[0]['volume_ratio_3_20']==1
    assert 'rank_amount' not in peers[0] and 'rank_20d' not in peers[0]
    assert sectors[0]['status']=='missing-data' and sectors[0]['display_codes']==[X]


def test_mature_partial_and_pending_use_separate_denominators():
    days=['1','2','3','4']
    samples={d:sample(d) for d in days}
    samples['2']=sample('2',[(X,YANG)])
    prices={(X,'2'):10., (X,'3'):11., (Y,'2'):10., (Y,'3'):12.}
    r=C.cohort_changes(days,samples,{'2':{SECTOR:[X,Y,Z]}},prices)
    t1=next(m for m in r['summary'] if m['branch']==YANG and m['horizon']==1)
    t3=next(m for m in r['summary'] if m['branch']==YANG and m['horizon']==3)
    assert (t1['due'],t1['partial'],t1['excess_n'],t1['drawdown_n'])==(1,1,1,1)
    assert t1['excess_median_pp']==pytest.approx(-10)
    assert (t3['due'],t3['partial'],t3['not_due'])==(0,0,1)
    assert t3['drawdown_median_pct'] is None


def test_receipt_old_rule_and_multiple_pinned_editions_rejected(tmp_path):
    import json
    root=tmp_path/'2026-12-04'; out=root/'enhanced-v2';out.mkdir(parents=True)
    rc=out/'run-receipt.json'
    base=dict(date=root.name,validation='passed',rule_version='old',sha256={})
    rc.write_text(json.dumps(base))
    with pytest.raises(ValueError,match='不同筛选'): C.archived_recent(root,{})
    base.update(rule_version=C.VERSION,sha256={f"enhanced-v2/recent-shapes/{k*64}.json":k*64 for k in ('1','2')})
    rc.write_text(json.dumps(base))
    with pytest.raises(ValueError,match='未唯一'): C.archived_recent(root,{})


def test_coverage_rejects_lost_valid_peer_or_wrong_denominator():
    days=[str(i) for i in range(30)]
    q=pd.DataFrame([dict(ts_code=c,trade_date=d,vol=1.) for c in (X,Y) for d in days if c==X or d!=days[0]])
    frame=dict(peers=[dict(code=c,industry=SECTOR) for c in (X,Y)])
    vol=dict(days=days,peers=[dict(code=X,industry=SECTOR,status='complete',rank5=1,valid_n=1,members=2,relative5=1.,ratio5=1.,median5=1.),
                              dict(code=Y,industry=SECTOR,status='missing-data',valid_n=1,members=2)])
    F.verify_volume_coverage(vol,frame,q)
    vol['peers'][1]['valid_n']=2
    with pytest.raises(ValueError,match='覆盖'):F.verify_volume_coverage(vol,frame,q)
    vol['peers'][1]['valid_n']=1
    vol['peers'][0]['status']='missing-data'
    with pytest.raises(ValueError,match='覆盖'):F.verify_volume_coverage(vol,frame,q)
    F.verify_volume_coverage({'days':days,'peers':[]},{'peers':[]},q.iloc[:0])


def test_mobile_changes_branches_history_and_missing_volume_once():
    day='2026-12-04'
    def stock(code,branch,current):
        d=day if current else '2026-12-01'
        return dict(code=code,name='股'+code[:2],industry=SECTOR if current else None,last_date=d,
                    current_stages=['A'] if current else [],current_status='今日仍满足A' if current else '仅历史命中；今日不满足',
                    events=[dict(stage='A',volume_ratio=2.,occurrence_date=d,third_bar=branch)],B_structures=[])
    result=dict(date=day,rows=[stock(X,YANG,True),stock(Y,YIN,True),stock(Z,YIN,False)],
                counts=dict(current_A=2,current_B=0,union_observed=3,historical_only_observed=1,current_unknown_observed=0,pending_limit_down=0),
                verified_dates=[day])
    change=C.changes(sample('03',[(X,YANG)]),sample(day,[(X,YANG),(Y,YIN)]))
    s=dict(changes=change,persistence={'candidates':[dict(code=X,status='complete',ratio5=3.,rank5=1,valid_n=100,streaks={'2':{'at_least':False,'days':3}}),
                                                   dict(code=Y,status='missing-data')]}, status='partial',
           market_coverage={'target_covered':90,'eligible_universe':100},B_diagnostics={'reasons':{'volume_not_shrunk':5}})
    body=F.mobile(result,s)
    assert 'A 2（新增 1、保留 1、退出 0）｜B 0｜近5日 3（仅历史 1）' in body
    assert '新·阴线上移' in body and '续·三阳' in body and '5日量待核' in body
    assert '（1/100）' in body and '回调缩量不足 5 只' in body and '未分类' in body
    assert all(body.count(code[:6])==1 for code in (X,Y,Z))


def test_b_only_event_uses_buildup_and_pullback_not_five_day_rank():
    day='2026-12-04'
    old=sample('2026-12-03',[(Y,YIN)]);current=sample(day)
    event=dict(code=Y,name='乙',industry=SECTOR,stage='B',occurrence_date=day,limit_date='2026-12-01',
               volume_ratio=2.65,pullback_bars=3,post_mean_ratio=.55)
    current['signals']['B'][Y]=event
    row=dict(code=Y,name='乙',industry=SECTOR,current_stages=['B'],events=[event],B_structures=[],
             last_date=day,current_status='今日仍满足B')
    result=dict(date=day,rows=[row],counts=dict(current_A=0,current_B=1,union_observed=1,historical_only_observed=0,current_unknown_observed=0,pending_limit_down=0),verified_dates=[day])
    data=dict(changes=C.changes(old,current),persistence={'candidates':[]},status='partial',
              market_coverage={'target_covered':100,'eligible_universe':100},B_diagnostics={'reasons':{'matched':1}})
    body=F.mobile(result,data)
    assert '今日 B · 涨停后缩量' in body and '板前2.65倍' in body and '回调3根均量55%' in body
    assert 'A转B 1 只' in body and '5日量待核' not in body
