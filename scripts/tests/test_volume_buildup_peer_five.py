"""Offline comparisons of all three screen groups to the complete sector."""
import pandas as pd
import pytest
from tools.volume_buildup import peer_five as pf

DAYS = pd.bdate_range('2026-12-07', periods=6).strftime('%Y-%m-%d').tolist()
X,Y,Z,W='000001.SZ','600002.SH','920003.BJ','600004.SH'


def fixture():
    ids = {c:dict(name=n) for c,n in zip((X,Y,Z,W), '甲乙丙丁')}
    mapping = {c:dict(sw_l2='行业一' if c!=W else '行业二') for c in ids}
    recent = dict(rows=[dict(code=X,current_stages=['A']),dict(code=W,current_stages=['B'])])
    group = dict(rows=[dict(code=X,state='matched'),dict(code=Y,state='matched')])
    daily = pd.DataFrame([dict(ts_code=c, trade_date=d, close=float(value), adj_factor=factor, vol=100)
         for c,end,fac in [(X,11,1),(Y,6,2),(Z,12,1),(W,20,1)]
         for d,value,factor in [(DAYS[0],10,1),(DAYS[-1],end,fac)]])
    return [DAYS,daily,ids,mapping,recent,group]


def test_full_sector_adjustment_ties_and_overlap():
    result=pf.build(*fixture())
    assert result['start']==DAYS[0] and result['end']==DAYS[-1]
    assert set(result['rows'])=={X,Y,W}
    x,y,w=(result['rows'][c] for c in (X,Y,W))
    assert x['stages']==['A','C'] and x['rank']==3 and x['valid']==3
    assert x['return_pct']==pytest.approx(10) and x['gap_pp']==pytest.approx(10)
    assert [p['code'] for p in x['others']]==[Y,Z]
    assert y['rank']==1 and y['others'][0]['code']==Z and y['gap_pp']==0
    assert not w['others'] and '无其他' in pf.short(result,W)
    assert '并列' in pf.short(result,Y)
    assert pf.report(result).count('甲 000001')==1


def test_first_stock_gets_actual_runner_up_and_unrounded_rank():
    args=fixture()
    args[1].loc[1,'close']=12.00001
    result=pf.build(*args)
    x=result['rows'][X]
    assert x['rank']==1 and x['gap_pp']<0 and len(x['others'])==2
    assert '本股第一' in pf.short(result,X)
    assert '乙' in pf.short(result,X) and '丙' in pf.short(result,X)


def test_missing_endpoint_and_missing_industry_never_fill():
    args=fixture()
    args[1].loc[0,'trade_date']=DAYS[1]
    args[1].loc[5,'adj_factor']=float('nan')
    args[3].pop(W)
    result=pf.build(*args)
    assert result['partial'] and result['rows'][X]['rank'] is None
    assert result['rows'][X]['valid']==1 and result['rows'][X]['total']==3
    assert '待核' in pf.short(result,X) and '待核' in pf.short(result,W)
    assert '1/3' in pf.short(result,Y)
    assert not result['rows'][W]['others']


def test_duplicate_and_drift_fail_closed():
    args=fixture()
    args[1]=pd.concat([args[1],args[1].iloc[:1]])
    with pytest.raises(ValueError):
        pf.build(*args)
    result=pf.build(*fixture())
    result['rows'][X]['others'].clear()
    with pytest.raises(ValueError):
        pf.verify(result,*fixture())


def test_all_negative_sector_and_date_guard():
    args=fixture()
    args[1]['close'] = [10.,9.1,10.,4.7,10.,9.3,10.,9.5]
    result=pf.build(*args)
    assert result['rows'][X]['others'][0]['code']==Y
    assert '乙 600002 -6.00%' in pf.short(result,X)
    args[-1]['date']=DAYS[0]
    with pytest.raises(ValueError):
        pf.build(*args)


def test_card_labels_controls_without_adding_featured_stocks():
    from tools.volume_buildup import phone_card
    args = fixture()
    result = pf.build(*args)
    candidate = dict(code=X, industry='行业一', name='甲', rank5=1, members=3, valid_n=3,
                     status='complete', relative5=2., streaks={'2':dict(days=3, at_least=False)})
    recent = dict(date=DAYS[-1],counts=dict(current_A=1,current_B=0,historical_only_observed=0,
                  current_unknown_observed=0,pending_limit_down=0),rows=[])
    data=dict(status='complete',persistence={'candidates':[candidate]},peer_five=result,
              changes=dict(stages={'A':dict(new=[X],entry_unknown=[],exit_unknown=[])},
                           previous_date=DAYS[-2],A_to_B=[]))
    text,codes=phone_card.render(recent,data)
    assert codes==[X] and pf.short(result,X) in text and '乙' in text and '丙' in text
