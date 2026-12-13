from unittest.mock import Mock
import pytest
from tools.volume_buildup import phone_tracking as t
from tools.volume_buildup import phone_wording as w
from tools.volume_buildup.enrich import read, dump

def test_strength_and_endurance_do_not_duplicate():
    rows = [dict(code=str(i), ratio=r, days=n) for i,(r,n) in
            enumerate([(6,3),(4.5,3),(3,2),(2,7),(1.99,0)])]
    assert [p['code'] for p in t.pick(rows)] == ['0','1','3']
    rows[0]['days'] = 10
    assert [p['code'] for p in t.pick(rows)] == ['0','1','2']
    assert t.pick([rows[-1]]) == []

def test_days_boundaries_and_gaps():
    days = list(range(30))
    rows = [dict(trade_date=i, vol=10 if i<29 else 20) for i in days]
    assert t.measure(rows,days)['days']==1
    assert t.measure(rows[1:],days)['status']=='missing-data'
    assert t.measure(rows+rows[-1:],days)['status']=='missing-data'
    rows[-1]['vol']=19.9999
    assert t.measure(rows,days)['days']==0
    assert t.ratio_text(t.measure(rows,days)['ratio'])=='<2.00'
    rows[-1]['vol']=0
    assert t.measure(rows,days)['status']=='missing-data'

def test_sector_groups_use_whole_board():
    p=dict(industry='酒店',status='complete',ratio5=2)
    peers=[p,p,dict(p,ratio5=5),dict(p,status='missing-data')]
    assert '酒店 2/3 只' in t.sector_line([p,p,dict(p,industry='电力')],peers)
    assert '2.00倍' in t.sector_line([p,p],peers)
    assert '3/4' in t.sector_line([p,p],peers)
    assert not t.sector_line([p],peers)
    assert not t.sector_line([dict(p,industry='未分类')]*2,peers)

@pytest.mark.parametrize('failure',[RuntimeError('timeout'), ValueError('invalid output')])
def test_fixed_template_only_for_new_generation(tmp_path, monkeypatch, failure):
    model=Mock(side_effect=failure)
    monkeypatch.setattr(w,'request_wording',model)
    args=tmp_path,'[[s]]',{'s':('甲','乙')}
    phrases,proof=w.select(*args,allow_template=True)
    assert proof['provider']=='verified_template' and phrases=={'s':'甲'}
    assert w.select(*args,allow_template=True)==(phrases,proof)
    model.assert_called_once()
    path=next((tmp_path/'wording').glob('*.json'))
    dump(path,dict(read(path),phrases={'s':'篡改'}))
    with pytest.raises(ValueError):
        w.select(*args,allow_template=True)
    model.assert_called_once()

def test_fixed_template_drops_invented_text(tmp_path,monkeypatch):
    monkeypatch.setattr(w,'request_wording',lambda brief:{'s':'增加了错误数字 99'})
    assert w.select(tmp_path,'[[s]]',{'s':('甲','乙')},allow_template=True)[0]=={'s':'甲'}


def test_tracking_and_prior_breaks(tmp_path,monkeypatch):
    import pandas as pd
    import hashlib
    day='2026-12-11'
    run=tmp_path/day
    path=run/'cache/daily.pkl'
    path.parent.mkdir(parents=True)
    days=list(range(30))
    rows=[dict(ts_code='X',trade_date=i,vol=10 if i!=28 else 25) for i in days]
    pd.DataFrame(rows).to_pickle(path)
    data=dict(market_coverage={},persistence=dict(days=days,candidates=[],peers=[]),
              sources={str(path):hashlib.sha256(path.read_bytes()).hexdigest()})
    recent=dict(days=days[-5:])
    old=dict(status='complete',name='甲',streaks={'2':dict(days=9,at_least=False)},
             last5=[dict(date=28,ratio=2.5)])
    monkeypatch.setattr(t,'calendar',lambda *a:days)
    monkeypatch.setattr(t,'prior_focus',lambda *a:{'X':old})
    history=[dict(code='X'),dict(code='Y')]
    result=t.build(run,recent,data,history)
    assert result['verified']==1 and result['active']==0 and result['samples']==[]
    assert '连续9天达2倍后中断' in ''.join(t.sections(result))
    old['last5'][0]['ratio']=3
    result=t.build(run,recent,data,history)
    assert result['prior_pending']==1 and not result['breaks']
    path.write_bytes(b'drift')
    with pytest.raises(ValueError,match='摘要'):
        t.build(run,recent,data,history)


def test_prepared_card_and_wording_are_pinned(tmp_path):
    from tools.volume_buildup import deliver_enriched as delivery
    out=tmp_path/'enhanced-v2'
    out.mkdir()
    body=out/'card.md'
    body.write_text('已核验')
    proof=out/'validation.json'
    proof.write_text('{}')
    details=dict(phone_card=str(body),phone_card_validation=str(proof),
                 phone_card_validation_sha256=delivery.sha(proof),wording={'provider':'verified_template'})
    digest=delivery.sha(body)
    dump(out/'delivery-prepared.json',dict(status='prepared',parts=1,body=str(body),sha256=digest,
                                           full_report='full',**details))
    delivery.check_prepared(tmp_path,details,body,digest,'full')
    with pytest.raises(ValueError):
        delivery.check_prepared(tmp_path,dict(details,wording={'provider':'antigravity'}),body,digest,'full')
    proof.write_text('changed')
    with pytest.raises(ValueError):
        delivery.check_prepared(tmp_path,details,body,digest,'full')


def test_prior_failure_has_no_automatic_preview(tmp_path):
    root=tmp_path/'2026-12-11/enhanced-v2'
    root.mkdir(parents=True)
    path=root/'run-receipt.json'
    dump(path,dict(date='2026-12-11',validation='passed',phone_card_validation=None))
    data=dict(changes=dict(previous_date='2026-12-11'), sources={str(path):t.sha(path)})
    assert t.prior_focus(tmp_path/'2026-12-14',data,'2026-12-11') is None
    path.write_text('drift')
    with pytest.raises(ValueError):
        t.prior_focus(tmp_path/'2026-12-14',data,'2026-12-11')


def test_only_unique_verified_preview_can_supply_prior_focus(tmp_path):
    import json
    day = '2026-12-11'
    other = tmp_path/day
    root = other/'enhanced-v2'
    folder = root/'final-comparison/phone-cards'
    folder.mkdir(parents=True)
    ledger = root/'dingtalk'
    ledger.mkdir()
    def seal(path, obj, suffix='.json'):
        import hashlib
        raw = json.dumps(obj).encode()
        target = path/(hashlib.sha256(raw).hexdigest()+suffix)
        target.write_bytes(raw)
        return target

    stock = dict(code='000001.SZ', name='样本')
    evidence = seal(folder.parent,dict(date=day,persistence=dict(candidates=[stock])))
    manifest = root/'run-receipt.json'
    dump(manifest,dict(date=day, validation='passed',phone_card_validation=None,
        full_report=str(evidence.with_suffix('.full.md')), delivery={'reason':'wording_failed'},
        sha256={str(evidence.relative_to(other)):evidence.stem}))
    data = dict(changes=dict(previous_date=day),sources={str(manifest):t.sha(manifest)})
    body = seal(ledger,'样本', '.md')
    proof = seal(folder,dict(date=day,status='passed',content_sha256=body.stem,
                 evidence_sha256=evidence.stem,featured_codes=[stock['code']]),'.validation.json')
    card = folder/'card.md'
    card.write_bytes(body.read_bytes())
    item = dict(date=day,delivery_kind='user_requested_archived_phone_card',status='sent',
                source_archive_sha256=t.sha(manifest),content_sha256=body.stem,total_parts=1,
                sent_parts=[0],part_sha256=[body.stem],attempts=[dict(result='confirmed_success',part=0)],
                phone_card_validation=str(proof),phone_card_validation_sha256=t.sha(proof),phone_card=str(card))
    dump(body.with_suffix('.json'),item)
    run = tmp_path/'2026-12-14'
    assert t.prior_focus(run,data,day) == {stock['code']:stock}
    card.write_text('正文变化')
    with pytest.raises(ValueError, match='回执不符'):
        t.prior_focus(run,data,day)
    dump(ledger/'another.json',item)
    assert t.prior_focus(run,data,day) is None
