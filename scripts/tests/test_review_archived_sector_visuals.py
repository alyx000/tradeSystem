from copy import deepcopy

import pytest

from services.review_archived_sector_visuals import recover_archived_sector_charts
from services.review_identity_flows import build_identity_flows
from tests.test_review_sector_visuals import inputs
from tests.test_review_identity_flows import DAY


def fixture():
    raw, manifest = inputs()
    mapping = [dict(ts_code=f'{600000+i}.SH', industry='行业甲' if i % 2 == 0 else '行业乙') for i in range(4000)]
    snapshot = dict(date=DAY, source=f'daily/{DAY}/post-market.yaml', raw_data=dict(sector_increment=dict(
        schema='sector-increment-v1', status='partial', trade_date=DAY, industry_basis='current_snapshot',
        generated_at=DAY+'T20:02:00+08:00',
        sources=[dict(source='tushare:index_member_all', fetched_at=DAY+'T20:02:00')], components=mapping)))
    raw[DAY.replace('-','')+'_identity']['status']='source_failed'
    return raw, manifest, snapshot


def test_recovery_uses_fixed_fact_day_mapping_and_preserves_raw_identity():
    raw, manifest, snapshot = fixture(); before=deepcopy((raw,manifest,snapshot))
    result=recover_archived_sector_charts(snapshot,raw,manifest,DAY)
    limits,heat=result['sector_limits'],result['sector_heatmap']
    assert limits['status']==heat['status']=='partial'
    assert limits['totals']=={'previous':4,'current':3}
    assert limits['classification_basis']=='same_day_archived_components'
    assert [d['total'] for d in heat['days']]==[4,4,4,4,3]
    assert heat['days'][0]['counts']=={'archive-l2:行业甲':2,'archive-l2:行业乙':2}
    assert heat['days'][-1]['counts']=={'archive-l2:行业甲':2,'archive-l2:行业乙':1}
    assert before==(raw,manifest,snapshot)


def test_missing_member_keeps_total_and_lower_bound_without_using_other_industry():
    raw,m,s=fixture();s['raw_data']['sector_increment']['components'][4]['ts_code']='920099.BJ'
    s['raw_data']['limit_up']={'stocks':[{'code':'600004.SH','industry':'行业甲'}]}
    out=recover_archived_sector_charts(s,raw,m,DAY)
    assert out['sector_limits']['unclassified']['current']==['600004.SH']
    assert out['sector_limits']['totals']['current']==3
    assert out['sector_heatmap']['days'][-1]['status']=='partial'
    assert sum(out['sector_heatmap']['days'][-1]['counts'].values())==3


@pytest.mark.parametrize('mutate',[
    lambda s:s.update(date='2026-10-30'),
    lambda s:s['raw_data']['sector_increment'].update(generated_at='2026-10-30T20:00:00'),
    lambda s:s['raw_data']['sector_increment'].update(status='source_failed'),
    lambda s:s['raw_data']['sector_increment'].update(sources=[]),
    lambda s:s['raw_data']['sector_increment']['sources'][0].update(fetched_at='2026-10-30T20:00:00'),
    lambda s:s['raw_data']['sector_increment']['components'].pop(),
    lambda s:s['raw_data']['sector_increment']['components'][1].update(ts_code='600000.SH'),
])
def test_invalid_or_newer_archive_never_recovers(mutate):
    raw,m,s=fixture();mutate(s)
    out=recover_archived_sector_charts(s,raw,m,DAY)
    assert all(v['status']=='source_failed' for v in out.values())


def test_failed_source_day_remains_gap_and_blocks_two_day_comparison():
    raw,m,s=fixture();raw['20261028_U']['status']='source_failed'
    out=recover_archived_sector_charts(s,raw,m,DAY)
    assert out['sector_limits']['status']=='source_failed'
    assert out['sector_heatmap']['days'][-2]['counts'] is None
    assert out['sector_heatmap']['days'][-2]['total'] is None


def test_empty_verified_source_is_zero_but_not_failed():
    from tests.test_review_identity_flows import source
    raw,m,s=fixture();raw['20261023_U']=source('limit_list_d','20261023',[],'U')
    d=recover_archived_sector_charts(s,raw,m,DAY)['sector_heatmap']['days'][0]
    assert d['total']==0 and d['counts']=={} and d['status']=='complete'


def test_official_builder_recovers_only_two_charts_with_explicit_failure_reason():
    raw,m,s=fixture()
    from services.review_visual_context import visual_context
    result=build_identity_flows(m,raw,DAY,visual_context=visual_context(DAY),market_snapshot=s)
    assert result['sector_limits']['status']=='partial'
    assert result['sector_heatmap']['primary_failure']
    assert result['sector_breadth']['status']=='source_failed'
    assert result['ladder']['status']=='source_failed'


def test_valid_original_classification_is_never_replaced_by_fallback():
    raw,m=inputs();_,_,s=fixture()
    out=build_identity_flows(m,raw,DAY,market_snapshot=s)
    assert out['sector_limits']['status']=='complete'
    assert out['sector_heatmap']['status']=='complete'
    assert 'classification_basis' not in out['sector_limits']
    assert out['sector_heatmap']['selected']==['801001.SI','801002.SI']


def test_current_st_source_failure_blocks_both_charts():
    raw,m,s=fixture();raw['20261029_st']['status']='source_failed'
    out=recover_archived_sector_charts(s,raw,m,DAY)
    assert all(v['status']=='source_failed' for v in out.values())


def test_no_valid_mapping_is_source_failure_not_empty_sector_market():
    raw,m,s=fixture()
    for r in s['raw_data']['sector_increment']['components']:r['industry']='UNCLASSIFIED'
    assert all(v['status']=='source_failed' for v in recover_archived_sector_charts(s,raw,m,DAY).values())


def test_unknown_industry_whitespace_does_not_create_false_sector():
    raw,m,s=fixture()
    s['raw_data']['sector_increment']['components'][4]['industry']='  UNCLASSIFIED  '
    out=recover_archived_sector_charts(s,raw,m,DAY)
    assert out['sector_limits']['unclassified']['current']==['600004.SH']
    assert all('UNCLASSIFIED' not in row['name'] for row in out['sector_limits']['sectors'])


def archived_run(tmp_path):
    import pickle, json, hashlib
    mapping={f'{600000+i}.SH':dict(name=f'股票{i}',sw_l1='一级',sw_l2='行业甲' if i%2==0 else '行业乙') for i in range(4000)}
    sources=[dict(capability='get_stock_sw_industry_map',args=[],success=True,error=None,source='tushare:index_member_all',fetched_at=DAY+'T21:41:05+08:00')]
    (tmp_path/'industries.pkl').write_bytes(pickle.dumps(mapping))
    (tmp_path/'source-receipts.json').write_text(json.dumps(sources))
    receipt=dict(run_date=DAY,market_date=DAY,status='partial',delivery_ready=True,completed_at=DAY+'T21:42:57+08:00',artifact_sha256={})
    for f in ('industries.pkl','source-receipts.json'):
        receipt['artifact_sha256'][f]=hashlib.sha256((tmp_path/f).read_bytes()).hexdigest()
    (tmp_path/'run-receipt.json').write_text(json.dumps(receipt))
    return tmp_path


def test_separate_verified_provider_archive_completes_sample_coverage(tmp_path):
    from services.review_archived_sector_visuals import load_archived_industry_mapping
    path=archived_run(tmp_path);mapping,proof=load_archived_industry_mapping(path,DAY)
    assert len(mapping)==4000 and proof['source_type']=='archived_provider_mapping'
    raw,m,s=fixture();s['archived_industry_run_dir']=str(path)
    result=build_identity_flows(m,raw,DAY,market_snapshot=s)
    assert result['sector_limits']['status']==result['sector_heatmap']['status']=='complete'
    assert result['sector_limits']['classification_basis']=='same_day_archived_provider_mapping'
    assert result['sector_limits']['archive_provenance']['sha256']==proof['sha256']
    assert result['sector_breadth']['status']=='source_failed'


@pytest.mark.parametrize('change',['hash','source_hash','wrong_day','wrong_time','no_timezone','cache_reused','failed','duplicate_source','bad_pickle','run_day'])
def test_invalid_provider_archive_cannot_replace_missing_snapshot(tmp_path,change):
    import json,hashlib,pickle
    p=archived_run(tmp_path)
    receipt=json.loads((p/'run-receipt.json').read_text());sources=json.loads((p/'source-receipts.json').read_text())
    if change=='hash':(p/'industries.pkl').write_bytes(b'corrupt')
    if change=='source_hash':(p/'source-receipts.json').write_text('[]')
    if change=='wrong_day':sources[0]['fetched_at']='2026-10-30T21:41:05+08:00'
    if change=='wrong_time':sources[0]['fetched_at']=DAY+'T23:41:05-08:00'
    if change=='no_timezone':sources[0]['fetched_at']=DAY+'T21:41:05'
    if change=='cache_reused':sources[0]['cache_reused_from']='yesterday.pkl'
    if change=='failed':sources[0]['success']=False
    if change=='duplicate_source':sources.append(dict(sources[0]))
    if change=='run_day':receipt['market_date']='2026-10-30'
    if change=='bad_pickle':
        from datetime import datetime
        (p/'industries.pkl').write_bytes(pickle.dumps(datetime.now()))
        receipt['artifact_sha256']['industries.pkl']=hashlib.sha256((p/'industries.pkl').read_bytes()).hexdigest()
    if change not in ('hash','source_hash'):
        (p/'source-receipts.json').write_text(json.dumps(sources))
        receipt['artifact_sha256']['source-receipts.json']=hashlib.sha256((p/'source-receipts.json').read_bytes()).hexdigest()
    (p/'run-receipt.json').write_text(json.dumps(receipt))
    raw,m,s=fixture();s['archived_industry_run_dir']=str(p)
    # An explicitly chosen bad archive does not silently fall back to a weaker
    # mapping while reporting that this archive was used.
    assert all(v['status']=='source_failed' for v in recover_archived_sector_charts(s,raw,m,DAY).values())
