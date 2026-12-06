"""Re-evaluate v2 on all v1 calculable stocks; B selects the longest 2x segment anew."""
import importlib.util,math
from pathlib import Path
import pandas as pd
import numpy as np
from .enrich import pkl

def classifier(run):
    spec=importlib.util.spec_from_file_location('base_evaluate',run/'evaluate.py');core=importlib.util.module_from_spec(spec);spec.loader.exec_module(core)
    original=core.buildup
    def stricter(g,end,length):
        x=original(g,end,length)
        return x if x and x['volume_ratio']>=2 else None
    core.buildup=stricter
    return core

def scan(run,base):
    from utils.qfq import apply_qfq, OHLC_PRICE_KEYS
    core=classifier(run)
    d=pkl(run/'cache/daily.pkl');fs=pd.read_csv(run/'full-screen.csv');u={x['ts_code']:x for x in pkl(run/'universe.pkl')};inds=pkl(run/'industries.pkl')
    excluded={'target_suspended','target_missing_unverified','insufficient_history','historical_gap_unverified','nontrading_volume'}
    usable=fs[~fs.A.isin(excluded)]
    limits={};down={}
    for path in run.glob('limits-*.pkl'):
        day=path.stem[len('limits-'):];records=pkl(path)
        assert len({x['ts_code'] for x in records})==len(records)
        for x in records:
            assert x['trade_date'].replace('-','')==day.replace('-','')
            if x.get('up_limit') is not None:limits[(day,x['ts_code'])]=float(x['up_limit'])
            if x.get('down_limit') is not None:down[(day,x['ts_code'])]=float(x['down_limit'])
    cols=['open','high','low','close','vol','amount','adj_factor']
    valid=np.isfinite(d[cols]).all(axis=1)&d[['open','high','low','close','adj_factor']].gt(0).all(axis=1)&d[['vol','amount']].ge(0).all(axis=1)
    valid &= d.high.ge(d[['open','close','low']].max(axis=1))&d.low.le(d[['open','close','high']].min(axis=1))
    d=d[valid]
    candidates=[];states=[]
    grouped={k:g.sort_values('trade_date').reset_index(drop=True) for k,g in d.groupby('ts_code')}
    for row in usable.itertuples():
        raw=grouped[row.code];adjusted=apply_qfq(raw.to_dict('records'),raw[['trade_date','adj_factor']].to_dict('records'),keys=OHLC_PRICE_KEYS);assert adjusted is not None
        g=pd.DataFrame(adjusted);a,ar,b,br=core.classify(raw,g,limits);states.append(dict(code=row.code,name=row.name,A=ar,B=br,B_event=b))
        if ar!='matched' and br!='matched':continue
        code=row.code;info=inds.get(code,inds.get(code.split('.')[0],{}));industry=info.get('sw_l2','未分类')
        item=dict(code=code,name=row.name,industry=industry,board='30cm' if code.endswith('.BJ') else '20cm' if code.startswith(('300','301','688','689')) else '10cm',
            today_pct=float(raw.pct_chg.iloc[-1]),return_3d=float((g.close.iloc[-1]/g.close.iloc[-4]-1)*100),return_20d=float((g.close.iloc[-1]/g.close.iloc[-21]-1)*100),distance_20d_high_pct=float((g.close.iloc[-1]/g.high.tail(20).max()-1)*100),
            dif=None,dea=None,macd_class='待同板块模块核验',front_rank='未确认',today_limit_down=bool(abs(raw.close.iloc[-1]-down.get((base['date'],code),math.inf))<1e-8))
        for st,state,details in [('A',ar,a),('B',br,b)]:
            if state=='matched':candidates.append(dict(item,stage=st,**details))
    for row in fs[fs.A.isin(excluded)].itertuples():states.append(dict(code=row.code,name=row.name,A=row.A,B=row.B,B_event=None))
    return sorted(candidates,key=lambda x:(x['stage'],x['industry'],x['code'])),states
