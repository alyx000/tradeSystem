import hashlib
import json
from copy import deepcopy

import pytest

from tools.fx_history import URL, load_recoveries, parameters, parse_response

DAY = '2026-09-29'


def response(day=DAY):
    return {'head': {'rep_code': '200'}, 'data': {
        'startDate': day, 'endDate': day, 'message': '', 'curveType': 'USD.CNY',
        'total': 1, 'count': 1, 'page': 1}, 'records': [{
        'tenor': '1Y', 'curveType': 'USD.CNY', 'curveTime': day+' 16:30:00',
        'time': '16:30', 'swapPnt': -2139.79, 'swapPntStr': '-2139.79',
        'swapAllPrc': 6.4898, 'swapAllPrcStr': '6.4898', 'dataSource': '报价数据'}]}


def save(root, name='one', payload=None):
    p=root/name;p.mkdir(parents=True)
    raw=json.dumps(response() if payload is None else payload).encode()
    (p/'response.json').write_bytes(raw)
    receipt={'schema_version':1,'source_url':URL,'source_date':DAY,'params':parameters(DAY),
             'http_status':200,'input_by':'TEST','fetched_at':'2026-10-26T01:30:00+08:00',
             'sha256':hashlib.sha256(raw).hexdigest()}
    (p/'receipt.json').write_text(json.dumps(receipt))
    return p


def test_history_accepts_late_fetch_without_inventing_spot(tmp_path):
    save(tmp_path)
    got=load_recoveries(tmp_path,'2026-10-25')[DAY]
    assert got['forward_rate']==6.4898 and got['swap_point_pips']==-2139.79
    assert 'spot_mid' not in got
    assert load_recoveries(tmp_path,'2026-09-28')=={}


@pytest.mark.parametrize('mutation', ['wrong_date','wrong_pair','duplicate','truncated','wrong_tenor','price_conflict','nan','wrong_origin','failed'])
def test_history_rejects_invalid_response(mutation):
    x=response();r=x['records'][0]
    if mutation=='wrong_date':r['curveTime']='2026-09-30 16:30:00'
    if mutation=='wrong_pair':r['curveType']='USD.CNH'
    if mutation=='duplicate':x['records'].append(deepcopy(r));x['data']['total']=2
    if mutation=='truncated':x['data']['total']=12
    if mutation=='wrong_tenor':r['tenor']='6M'
    if mutation=='price_conflict':r['swapPntStr']='-1'
    if mutation=='nan':r['swapPnt']=float('nan');r['swapPntStr']='nan'
    if mutation=='wrong_origin':r['dataSource']='unknown'
    if mutation=='failed':x['head']['rep_code']='500'
    with pytest.raises(ValueError):parse_response(json.dumps(x).encode(),DAY)


@pytest.mark.parametrize('mutation',['hash','host','params','before_fixing','naive_time','no_actor'])
def test_history_rejects_invalid_receipt(tmp_path,mutation):
    p=save(tmp_path);r=json.loads((p/'receipt.json').read_text())
    if mutation=='hash':r['sha256']='bad'
    if mutation=='host':r['source_url']='https://example.com/history'
    if mutation=='params':r['params']['endDate']='2026-09-30'
    if mutation=='before_fixing':r['fetched_at']='2026-09-29T16:00:00+08:00'
    if mutation=='naive_time':r['fetched_at']='2026-10-26T01:30:00'
    if mutation=='no_actor':r['input_by']=''
    (p/'receipt.json').write_text(json.dumps(r))
    assert load_recoveries(tmp_path,'2026-10-25')=={}


def test_history_conflicting_recoveries_reject_date(tmp_path):
    save(tmp_path);x=response();x['records'][0]['swapAllPrc']=6.5;x['records'][0]['swapAllPrcStr']='6.5000'
    save(tmp_path,'two',x)
    assert load_recoveries(tmp_path,'2026-10-25')=={}


def test_history_incomplete_commit_marker_ignored(tmp_path):
    p=save(tmp_path);(p/'receipt.json').unlink()
    assert load_recoveries(tmp_path,'2026-10-25')=={}


def test_history_cli_rejects_bad_date_before_network(capsys):
    from tools.fx_history import main
    with pytest.raises(SystemExit) as exc:
        main(['--date', 'not-a-date', '--input-by', 'TEST'])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert 'YYYY-MM-DD' in err and 'Traceback' not in err


def test_history_accepts_legacy_org_cn_and_uses_com_cn_primary(tmp_path):
    assert URL.startswith('https://www.chinamoney.com.cn/')
    p = save(tmp_path, 'legacy')
    receipt = json.loads((p / 'receipt.json').read_text())
    receipt['source_url'] = 'https://www.chinamoney.org.cn/ags/ms/cm-u-bk-fx/FxCSwapHisory'
    (p / 'receipt.json').write_text(json.dumps(receipt))
    got = load_recoveries(tmp_path, '2026-10-25')[DAY]
    assert got['forward_rate'] == 6.4898 and got['swap_point_pips'] == -2139.79
