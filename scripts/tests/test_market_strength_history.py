from datetime import datetime
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
import yaml

from analyzers import market_strength as m
from services import market_strength_history as h
from tests.test_market_strength import block, sources

DAY = '2026-10-30'
NOW = datetime(2026, 11, 3, 1, tzinfo=ZoneInfo('Asia/Shanghai'))


@pytest.fixture
def env(tmp_path):
    db = tmp_path / 'test.db'
    c = sqlite3.connect(db)
    c.execute('CREATE TABLE trade_calendar(exchange TEXT,date TEXT,is_open INTEGER)')
    c.execute('INSERT INTO trade_calendar VALUES(?,?,1)', ('SSE', DAY))
    c.commit(); c.close()
    daily = tmp_path / 'daily'
    path = daily / DAY / 'post-market.yaml'
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump(dict(date=DAY, raw_data={'other': [1, 2]}, extra='keep')))
    return dict(db_path=db, daily_dir=daily, report_dir=tmp_path / 'reports',
                evidence_dir=tmp_path / 'evidence', now=NOW, input_by='test', days=1)


def test_backfill_preserves_other_fields_backup_and_retry_sync(env, monkeypatch):
    path = env['daily_dir'] / DAY / 'post-market.yaml'
    before = path.read_bytes()
    monkeypatch.setattr(h, 'collect_snapshot', lambda *a, **k: (block(DAY), {}))
    calls = []
    result = h.backfill(None, DAY, sync_fn=lambda d, e: calls.append(e) or True, **env)
    after = yaml.safe_load(path.read_text())
    assert after['extra'] == 'keep' and after['raw_data']['other'] == [1, 2]
    assert after['raw_data'][m.KEY]['collection_receipt']['input_by'] == 'test'
    assert calls == [after] and result['status'] == 'complete'
    assert (Path(result['run_dir']) / f'{DAY}.post-market.before.yaml').read_bytes() == before
    monkeypatch.setattr(h, 'collect_snapshot', lambda *a, **k: pytest.fail('不得重新采集'))
    env['now'] = NOW.replace(second=1)
    result = h.backfill(None, DAY, sync_fn=lambda *a: False, **env)
    assert result['status'] == 'partial' and result['receipts'][0]['status'] == 'sync_failed'
    assert yaml.safe_load(path.read_text()) == after


def test_failure_and_concurrent_update_never_overwrite(env, monkeypatch):
    path = env['daily_dir'] / DAY / 'post-market.yaml'
    before = path.read_bytes()
    monkeypatch.setattr(h, 'collect_snapshot', lambda *a, **k: (m.failed(DAY, 'source_down'), {}))
    result = h.backfill(None, DAY, sync_fn=lambda *a: pytest.fail('不得写库'), **env)
    assert result['receipts'][0]['status'] == 'source_failed'
    assert path.read_bytes() == before
    def concurrent(*a, **k):
        path.write_text('concurrent update')
        return block(DAY), {}
    monkeypatch.setattr(h, 'collect_snapshot', concurrent)
    env['now'] = NOW.replace(second=1)
    result = h.backfill(None, DAY, sync_fn=lambda *a: pytest.fail('不得写库'), **env)
    assert result['receipts'][0]['status'] == 'failed'
    assert path.read_text() == 'concurrent update'


@pytest.mark.parametrize('kind', ['future', 'unclosed', 'no_user', 'calendar_gap'])
def test_prewrite_guards(env, kind):
    if kind == 'future': env['now'] = NOW.replace(month=10, day=29)
    if kind == 'unclosed': env['now'] = NOW.replace(month=10, day=30, hour=15)
    if kind == 'no_user': env['input_by'] = ' '
    if kind == 'calendar_gap': env['days'] = 2
    with pytest.raises(ValueError):
        h.backfill(None, DAY, **env)
    assert not env['report_dir'].exists()


def test_archived_mapping_rejects_wrong_day_unclosed_pages_and_conflicts(tmp_path):
    folder = tmp_path / DAY
    folder.mkdir()
    path = folder / f'visual_identity_sources_{DAY}.json'
    row = dict(ts_code='600000.SH', is_new='Y', l2_name='银行', name='测试')
    source = dict(api='index_member_all', status='complete', as_of=DAY,
                  fetched_at=DAY+'T20:00:00+08:00', rows=[row],
                  pages=[dict(offset=0, count=1), dict(offset=2000, count=0)])
    def save(): path.write_text(json.dumps({DAY.replace('-', '')+'_identity': source}))
    save()
    mapping, receipt = h.archived_mapping(DAY, tmp_path)
    assert list(mapping.values()) == [{'sw_l2': '银行', 'name': '测试'}] and receipt['sha256']
    source['fetched_at'] = '2026-11-03T20:00:00+08:00'; save()
    assert h.archived_mapping(DAY, tmp_path)[0] is None
    source['fetched_at'] = DAY+'T20:00:00+08:00'
    source['pages'].pop(); save()
    assert h.archived_mapping(DAY, tmp_path)[0] is None
    source['rows'].append(dict(row, l2_name='证券'))
    source['pages'] = [dict(offset=0, count=2), dict(offset=2000, count=0)]; save()
    assert h.archived_mapping(DAY, tmp_path)[0] is None


def test_collect_never_fetches_current_industry(tmp_path):
    calls = []
    class Registry:
        def call(self, name, day):
            calls.append((name, day))
            return SimpleNamespace(success=True, data=[{}], source='fake')
    snapshot, _ = h.collect_snapshot(Registry(), DAY, evidence_dir=tmp_path)
    assert len(calls) == 3 and all(day == DAY for _, day in calls)
    assert snapshot['sources']['industry']['status'] == 'source_failed'
    assert snapshot['status'] == 'source_failed' and snapshot['market'] is None


@pytest.mark.parametrize('bad', [None, {'rows': [None]}, {'rows': [{}], 'pages': [None]}])
def test_corrupt_industry_isolated_from_market(tmp_path, bad):
    folder = tmp_path / DAY; folder.mkdir()
    source = dict(api='index_member_all',status='complete',as_of=DAY,
                  fetched_at=DAY+'T20:00:00+08:00',rows=[{}],pages=[])
    if bad is None: source = None
    else: source.update(bad)
    (folder / f'visual_identity_sources_{DAY}.json').write_text(
        json.dumps({DAY.replace('-', '')+'_identity': source}))
    q, identities, st, _ = sources(DAY, 4000)
    values = {'get_market_daily_quotes': q, 'get_stock_universe_as_of': identities, 'get_stock_st': st}
    class Registry:
        def call(self, name, day):
            return SimpleNamespace(success=True, data=values[name], source='test')
    snapshot, _ = h.collect_snapshot(Registry(), DAY, evidence_dir=tmp_path)
    assert snapshot['status'] == 'partial' and snapshot['market']['sample_count'] == 4000
    assert snapshot['coverage']['unclassified_count'] == 4000


def test_historical_qualification_uses_dated_st_and_listing_not_current_names():
    q, identities, st, sw = sources(DAY, 100)
    identities[0]['name'] = '*ST新简称'
    identities[1]['name'] = '退市新简称'
    identities[2]['delist_date'] = DAY
    st.append({'ts_code': identities[3]['ts_code'], 'trade_date': DAY})
    historical = m.calculate(q, identities, st, sw, DAY, min_count=1, filter_name_flags=False)
    daily = m.calculate(q, identities, st, sw, DAY, min_count=1)
    assert historical['market']['sample_count'] == 98
    assert daily['market']['sample_count'] == 96
    assert m.view(historical, DAY)['status'] == 'complete'
    verified = m.calculate(q, identities, st, sw, DAY, min_count=1, filter_name_flags=False,
                           historical_names={identities[1]['ts_code']: '当日退'})
    assert verified['market']['sample_count'] == 97


def test_refetch_rejects_native_blocks_and_preserves_on_failure(env, monkeypatch):
    path = env['daily_dir']/DAY/'post-market.yaml'
    native = dict(date=DAY,raw_data={m.KEY:block(DAY)})
    path.write_text(yaml.safe_dump(native));original=path.read_bytes()
    result=h.backfill(None,DAY,sync_fn=lambda *a:pytest.fail('不得写库'),refetch=True,**env)
    assert result['receipts'][0]['status']=='failed' and path.read_bytes()==original
    native['raw_data'][m.KEY]['collection_receipt']={'mode':'historical_backfill'}
    path.write_text(yaml.safe_dump(native));original=path.read_bytes();env['now']=NOW.replace(second=1)
    monkeypatch.setattr(h,'collect_snapshot',lambda *a,**k:(m.failed(DAY,'source_down'),{}))
    result=h.backfill(None,DAY,sync_fn=lambda *a:pytest.fail('不得写库'),refetch=True,**env)
    assert result['receipts'][0]['status']=='source_failed' and path.read_bytes()==original


def test_refetch_allows_dated_exclusion_but_rejects_quote_loss(env,monkeypatch):
    path=env['daily_dir']/DAY/'post-market.yaml'
    original=block(DAY);original['collection_receipt']={'mode':'historical_backfill'}
    path.write_text(yaml.safe_dump(dict(date=DAY,raw_data={m.KEY:original})))
    q,b,st,sw=sources(DAY,100)
    corrected=m.calculate(q,b,st,sw,DAY,min_count=1,filter_name_flags=False,
                          historical_names={b[0]['ts_code']:'当日退'})
    monkeypatch.setattr(h,'collect_snapshot',lambda *a,**k:(corrected,{}))
    result=h.backfill(None,DAY,sync_fn=lambda *a:True,refetch=True,**env)
    assert result['receipts'][0]['status']=='persisted'
    before=path.read_bytes();q.pop()
    degraded=m.calculate(q,b,st,sw,DAY,min_count=1,filter_name_flags=False,
                         historical_names={b[0]['ts_code']:'当日退'})
    monkeypatch.setattr(h,'collect_snapshot',lambda *a,**k:(degraded,{}));env['now']=NOW.replace(second=1)
    result=h.backfill(None,DAY,sync_fn=lambda *a:pytest.fail('不得写库'),refetch=True,**env)
    assert result['receipts'][0]['status']=='fallback_preserved' and path.read_bytes()==before


def test_retirement_names_use_effective_dates_not_industry_alias():
    calls=[]
    class Provider:
        def _query_records(self,api,**kwargs):
            calls.append(api)
            return [dict(ts_code='002731.SZ',name='萃华退',start_date='20261023',end_date=None),
                    dict(ts_code='002731.SZ',name='*ST萃华',start_date='20260707',end_date='20261022')]
    provider=Provider()
    registry=SimpleNamespace(get_provider=lambda name:provider)
    ids=[dict(ts_code='002731.SZ',name='萃华退',list_date='20141104',delist_date=None)]
    assert h.retirement_names(registry,ids,'2026-10-22')[0]=={'002731.SZ':'*ST萃华'}
    assert h.retirement_names(registry,ids,'2026-10-23')[0]=={'002731.SZ':'萃华退'}
    assert calls==['namechange']


def test_industry_old_st_names_do_not_override_dated_st_list(tmp_path,monkeypatch):
    q,ids,st,sw=sources(DAY,4000)
    for value in sw.values():value['name']='ST旧简称'
    monkeypatch.setattr(h,'archived_mapping',lambda *a:(sw,{'status':'success'}))
    values={'get_market_daily_quotes':q,'get_stock_universe_as_of':ids,'get_stock_st':st}
    registry=SimpleNamespace(call=lambda name,day:SimpleNamespace(success=True,data=values[name],source='test'))
    snapshot,_=h.collect_snapshot(registry,DAY,evidence_dir=tmp_path)
    assert snapshot['market']['sample_count']==4000 and snapshot['status']=='complete'
