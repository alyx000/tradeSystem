"""定时等待、旧日证据和分项缺口。无外部调用。"""
import argparse
import datetime as dt
import hashlib
import json
import sqlite3
from unittest.mock import Mock

import pytest

from automations.course_models_daily import coverage_details
from cli import daily_leaders as cli
from services.board_break_intraday import data
from services.daily_leaders import readiness as ready, recovery, retry
from services.emotion_leader.history import discover_lifecycles, load_history
from services.emotion_leader.state import plan_incremental_refresh
from services.shape_pilot import sources

DAY = '2026-12-25'
STAMP = DAY + 'T20:31:05'
GAP = {'error': 'failed'}
NOW = dt.datetime.fromisoformat(DAY + 'T21:00:00+08:00')


def snapshot(block, stamp=STAMP):
    return {'date': DAY, 'raw_data': {'date': DAY, 'generated_at': stamp,
            'raw_data': {'date': DAY, 'sector_concept': block}}}


@pytest.mark.parametrize('arrival', ['none', 'db', 'provider', 'version'])
def test_repeated_gap_probes_each_time_but_prefills_only_on_change(monkeypatch, arrival):
    # FastAPI 在首次导入路由时绑定依赖，须在替换 CLI 的数据源工厂前加载。
    from api import deps
    from api.routes import review

    original_registry = deps.get_provider_registry
    conn = Mock()
    monkeypatch.setattr(cli, 'get_connection', Mock(return_value=conn))
    monkeypatch.setattr(cli, 'is_open_day', lambda *a: True)
    monkeypatch.setattr(deps, 'get_provider_registry', Mock())
    prefill = Mock(return_value={})
    monkeypatch.setattr(review, 'build_daily_leaders_prefill', prefill)
    monkeypatch.setattr(cli, 'check_window', Mock())
    stop, send = Mock(), Mock(return_value=True)
    monkeypatch.setattr('services.daily_leaders.store.write_readiness_stop', stop)
    monkeypatch.setattr(cli, '_push_to_dingtalk', send)
    monkeypatch.setattr(cli.renderer, 'render_markdown', Mock(return_value='ok'))
    now = [NOW]

    def sleep(seconds):
        now[0] += dt.timedelta(seconds=seconds)

    def run(attempt, day, wait):
        return retry.run_when_ready(attempt, day, wait=wait, now=lambda: now[0], sleep=sleep)

    monkeypatch.setattr(cli, 'run_when_ready', run)
    late = NOW + dt.timedelta(minutes=115)

    def current(*_):
        if now[0] == late and arrival == 'db':
            return snapshot({'data': []})
        if now[0] == late and arrival == 'version':
            return snapshot(GAP, DAY + 'T22:54:59')
        return snapshot(GAP)

    monkeypatch.setattr(ready.Q, 'get_daily_market', current)
    repair = Mock(side_effect=lambda *a, **kw: now[0] == late and arrival == 'provider')
    monkeypatch.setattr(recovery, 'recover_source', repair)
    proposal = Mock(side_effect=[ready.SourceNotReady('缺来源', 'sector_concept', GAP, STAMP), {}])
    monkeypatch.setattr(cli.service, 'propose', proposal)
    args = argparse.Namespace(date=DAY, push=True, wait_ready=True, input_by='launchd',
                              no_llm=False, max_candidates=15)
    if arrival == 'none':
        with pytest.raises(SystemExit) as exc:
            cli._handle_propose(args)
        assert exc.value.code == 75 and stop.call_args.args[3] == 24
        send.assert_not_called()
    else:
        cli._handle_propose(args)
        send.assert_called_once()
        stop.assert_not_called()
    assert repair.call_count == (23 if arrival in {'db', 'version'} else 24)
    assert conn.close.call_count == 24
    assert proposal.call_count == prefill.call_count == (1 if arrival == 'none' else 2)

    assert review.get_provider_registry is original_registry


def test_probe_accepts_new_dated_empty_receipt_only_after_validation(monkeypatch):
    monkeypatch.setattr(ready.Q, 'get_daily_market', lambda *_: snapshot(GAP))
    monkeypatch.setattr(ready, '_verified_empty', Mock(side_effect=[False, True]))
    with pytest.raises(ready.SourceNotReady):
        ready.recheck_blocked_source(None, DAY, ('limit_step', STAMP, None))
    ready.recheck_blocked_source(None, DAY, ('limit_step', STAMP, None))


@pytest.mark.parametrize('case', ['good', 'on_target', 'future', 'tampered', 'non_sse', 'target_failed',
                                  'conflict', 'wrong_day', 'invalid_page', 'empty', 'missing_amount', 'bad_amount'])
def test_scheduled_evidence_respects_asof_and_keeps_target_strict(tmp_path, case):
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript('CREATE TABLE daily_market(date,raw_data); CREATE TABLE trade_calendar(date,is_open,exchange);')
    old = '2026-12-22'
    for d in [old, DAY]:
        leg = {'error': 'private-original'} if d == old or case == 'target_failed' else {'stocks': []}
        if case == 'conflict' and d == old:
            leg['stocks'] = [{}]
        raw = {'date': d, 'limit_up': leg, 'limit_down': {'stocks': []}}
        db.execute('INSERT INTO daily_market VALUES (?,?)', (d, json.dumps({'raw_data': raw})))
        db.execute('INSERT INTO trade_calendar VALUES (?,1,?)', (d, 'SZSE' if case == 'non_sse' else 'SSE'))
        proof = {'status': 'complete', 'endpoint': 'limit_list_d', 'source': 'tushare.xyz',
                 'source_date': DAY if case == 'wrong_day' else d,
                 'params': {'trade_date': d.replace('-', ''), 'limit_type': 'U'},
                 'input_by': 'USER', 'retrieved_at': {'future': '2026-12-26T00:00:00+08:00',
                     'on_target': '2026-12-24T16:01:00Z'}.get(case, '2026-12-24T20:30:00+08:00'),
                 'pages': [{'offset': 0, 'rows': 2 if case == 'invalid_page' else 3}],
                 'rows': [{'ts_code': f'00000{i}.SZ', 'trade_date': d.replace('-', ''), 'name': '乙',
                           'limit_times': 2, 'limit': 'U', 'amount': i * 1000} for i in range(1, 4)]}
        if case == 'empty':
            proof['rows'] = []
            proof['pages'][0]['rows'] = 0
        if case == 'missing_amount':
            del proof['rows'][0]['amount']
        if case == 'bad_amount':
            proof['rows'][0]['amount'] = True
        path = tmp_path / f'limit_list_d-{d}-U.json'
        path.write_text(json.dumps(proof))
        path.with_suffix('.sha256').write_text('bad' if case == 'tampered' else hashlib.sha256(path.read_bytes()).hexdigest())
    assert load_history(db, DAY)['missing_dates'][0] == old
    result = load_history(db, DAY, prior_evidence_dir=tmp_path)
    assert bool(result['recovered_sources']) == (case in {'good', 'target_failed'})
    assert 'private-original' not in str(result['recovered_sources'])
    assert result['target_ok'] == (case != 'target_failed')
    if case == 'good':
        promoted = discover_lifecycles(db, result)['promoted']
        assert {row['code'] for row in promoted} == {'000002.SZ', '000003.SZ'}
    assert db.total_changes == 4
    db.close()


def test_changed_launch_date_invalidates_metric_cache():
    current = {'code': '000001.SZ', 'launch_date': '2026-12-22'}
    previous = {'archived': [{**current, 'launch_date': '2026-12-23'}]}
    refresh, cached, _ = plan_incremental_refresh([current], previous, set(), DAY)
    assert refresh == [current] and not cached


def test_model_counts_and_inherited_partial_are_separate():
    reports = {'amp-20cm': {'status': 'complete', 'errors': []},
               'macd-cyq': {'status': 'partial', 'insufficient': [{}], 'errors': ['private'],
                            'summary': {'evaluated_count': 18, 'candidate_count': 19}}}
    result = coverage_details(reports, {'status': 'partial'}, needs_parent=True)
    assert result['parent'] == 'partial'
    assert result['models']['amp-20cm'] == {'status': 'complete', 'errors': 0}
    assert result['models']['macd-cyq']['insufficient'] == 1 and 'private' not in str(result)
    assert coverage_details({}, None, needs_parent=True)['parent'] == 'missing'
    assert coverage_details({}, None, needs_parent=False)['parent'] == 'not_required'


def test_safe_failure_categories_preserve_blocking(monkeypatch, tmp_path):
    monkeypatch.setattr(data, 'calculate', lambda *_: {'status': 'partial', 'amount_count': 11, 'count': 12})
    with pytest.raises(data.EvidenceError, match='成交额覆盖 11/12'):
        data.baseline({'consecutive_pool': {'trade_date': DAY}}, DAY)
    for error, label in [('duplicate_or_missing_ts_code_pagination_rejected', '分页代码'), ('private', '采集失败')]:
        monkeypatch.setattr(sources, 'read_receipt', lambda *_: {'status': 'source_failed', 'error': error})
        with pytest.raises(ValueError, match=label):
            sources._range_receipt(tmp_path)
