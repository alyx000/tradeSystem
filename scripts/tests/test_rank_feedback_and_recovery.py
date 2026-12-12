from __future__ import annotations

from datetime import datetime
import hashlib
import json
import sqlite3
from unittest.mock import Mock

import pandas as pd
import pytest

from providers.adj_factor_evidence import FactorDayEvidence, interface_factors
from providers.base import DataResult
from providers.tushare_provider import TushareProvider
from services.board_break import rank_feedback as feedback
from services.daily_leaders import retry, store
from services.daily_leaders.readiness import SourceNotReady


def receipt(path, *, value=2.5, changes=None):
    rows = [dict(ts_code="000001.SZ", trade_date="20260629", adj_factor=value)]
    params = {"trade_date": "20260629"}
    payload = dict(biz_date="2026-06-29", interface_name="adj_factor", provider="tushare:adj_factor",
                   params=params, rows=rows, summary={"row_count": len(rows)})
    meta = dict(source=payload['provider'], data=rows, fetched_at="2026-06-29T20:00:00")
    values = dict(id=77, interface_name="adj_factor", provider=payload["provider"], stage="post_core",
                  raw_table="raw_adj_factor", status="success", target_date=payload["biz_date"],
                  biz_date=payload["biz_date"], payload_json=json.dumps(payload), params_json=json.dumps(params),
                  row_count=len(rows), source_meta_json=json.dumps(meta), inserted_at="2026-06-29 12:00:00")
    values["payload_hash"] = hashlib.sha256(values['payload_json'].encode()).hexdigest()
    values.update(changes or {})
    with sqlite3.connect(path) as conn:
        conn.execute("create table raw_interface_payloads (" + ", ".join(values) + ")")
        conn.execute("insert into raw_interface_payloads values (" + ",".join("?" for _ in values) + ")",
                     tuple(values.values()))


@pytest.mark.parametrize('changes', [{}, {"payload_hash": "wrong"}, {"target_date": "2026-06-30"},
                                     {"row_count": 2}, {"inserted_at": "2026-12-07 05:00:00"},
                                     {"params_json": '{"trade_date":"20260630"}'}])
def test_raw_native_receipt_requires_identity_hash_count_and_visibility(tmp_path, changes):
    path = tmp_path / 'trade.db'
    receipt(path, changes=changes)
    data, origin = interface_factors('2026-06-29', '2026-12-04', path)
    assert bool(data) == (not changes)
    if data:
        assert data == {"000001.SZ": 2.5} and '#77/sha256=' in origin


def test_stock_range_reconciles_only_one_of_original_alternatives(monkeypatch, tmp_path):
    path = tmp_path / 'trade.db'
    receipt(path)
    monkeypatch.setattr('providers.adj_factor_evidence.interface_factors',
                        lambda day, as_of: interface_factors(day, as_of, path))
    monkeypatch.setattr('providers.adj_factor_evidence.archived_factors', lambda *_: {})
    p = TushareProvider({})
    p.pro = Mock()
    p._initialized = True
    row = dict(ts_code="000001.SZ", trade_date="20260629", adj_factor=2.5)
    p.pro.query.return_value = pd.DataFrame([row, {**row, "adj_factor": 3}])
    out = p.get_stock_adj_factor_range("000001.SZ", "2026-06-01", "2026-12-04")
    assert out.success and out.data[0]["adj_factor"] == 2.5 and "#77/sha256=" in out.note
    p.pro.query.return_value = pd.DataFrame([{**row, "adj_factor": n} for n in (3, 4)])
    assert not p.get_stock_adj_factor_range("000001.SZ", "2026-06-01", "2026-12-04").success
    monkeypatch.setattr('providers.adj_factor_evidence.archived_factors', lambda *_: {'000001': 3.0})
    with pytest.raises(ValueError, match="两份归档"):
        FactorDayEvidence().for_stock(p, '2026-06-29', '2026-12-04', '000001.SZ')


@pytest.mark.parametrize('bad', ["", "wrong_day", "missing", "duplicate", "empty", "offline"])
def test_concept_recovery_window_checks_same_catalog_and_date(bad):
    day = "20261204"
    rows = [dict(ts_code=f'88{i:04d}.TI', trade_date=day, pct_change=i-15) for i in range(40)]
    catalog = [dict(ts_code=r["ts_code"], name="概念"+str(i)) for i,r in enumerate(rows)]
    p = TushareProvider({})
    p.pro = Mock()
    p.get_concept_catalog_snapshot = Mock(return_value=DataResult({"rows": catalog}, "tushare:ths_index:concept_snapshot"))
    p.pro.ths_daily.return_value = pd.DataFrame()
    if bad == "wrong_day":
        rows[0]["trade_date"] = "20261203"
    if bad == "missing":
        rows.pop()
    if bad == "duplicate":
        rows.append(rows[-1])
    if bad == "empty":
        rows = []
    if bad == "offline":
        p.pro.query.side_effect = ConnectionError("secret-endpoint")
    else:
        p.pro.query.return_value = pd.DataFrame(rows)
    result = p._sector_rankings_ths(day, require_dated=True)
    assert result.success == (not bad)
    if result.success:
        assert result.data['query_mode'] == 'start_date=end_date' and result.data['universe_count'] == 40
        assert len(result.data['top']) == 30 and len(result.data['bottom']) == 5
    else:
        assert result.error.startswith('trade_date=目标日无数据') and 'secret-endpoint' not in result.error


def test_deadline_records_only_scheduled_dated_status(tmp_path):
    d = "2026-12-04"
    clock = [datetime.fromisoformat(d+"T22:59:59+08:00")]
    problem = SourceNotReady("缺来源", "sector_concept", {}, d+'T20:10')
    problem.recovery_reason = '目标日无数据'
    def advance(seconds):
        assert seconds == 1
        clock[0] = datetime.fromisoformat(d+"T23:00:00+08:00")
    with pytest.raises(TimeoutError) as caught:
        retry.run_when_ready(Mock(side_effect=problem), d, wait=True, now=lambda:clock[0], sleep=advance)
    err = caught.value
    assert err.attempts == 1 and err.last_issue is problem
    store.write_readiness_stop(d, "launchd", err.last_issue, err.attempts, clock[0], root=tmp_path)
    status = store.readiness_summary(d, {}, tmp_path)
    assert status['state'] == "blocked" and status['reason'] == "目标日无数据" and status['latest'] is None


def test_first_nightly_snapshot_cannot_be_replaced_by_retrospective(tmp_path):
    d, next_day = '2026-12-03', '2026-12-04'
    path = tmp_path / (d+'.md')
    now = datetime.fromisoformat(d+"T21:21:03+08:00")
    feedback.freeze_scheduled(path,d,'manual','USER',now=now)
    assert not (tmp_path/'published').exists()
    feedback.freeze_scheduled(path,d,'original','launchd',now=now)
    feedback.freeze_scheduled(path,d,'other','launchd',now=now)
    assert feedback._original(tmp_path,d,next_day,{}) == ('original',now.isoformat())
    f = tmp_path/'published'/(d+'.json')
    original = json.loads(f.read_bytes())
    f.write_text(json.dumps({**original,'created_at':next_day+'T09:15:00+08:00'}))
    assert feedback._original(tmp_path,d,next_day,{}) == ('','')


def test_synthetic_study_keeps_ties_missing_data_and_daily_comparability(monkeypatch, tmp_path):
    ds = ["2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]
    monkeypatch.setattr('services.review_feedback_trends._calendar', lambda *args: ds)
    rows = [dict(code=f"00000{i}", pk_rank=rank) for i,rank in enumerate((1,2,3,3,5),1)]
    def parsed(text, day):
        return dict(digest="hash", state="v1", prev_date=ds[ds.index(day)-1], pk_only=True, rows=rows,
                    pk_status="melted" if day == ds[1] else "ok", invalid=0)
    monkeypatch.setattr(feedback, '_parse', lambda:parsed)
    monkeypatch.setattr(feedback, '_original', lambda *_: ('md','time'))
    def quotes(conn, day):
        return [dict(ts_code=r["code"]+".SZ", code=r["code"]+".SZ", trade_date=day,
                     open=None if day == ds[3] and i==0 else 11, close=10 if i==4 else 11, pre_close=10)
                for i,r in enumerate(rows)]
    monkeypatch.setattr(feedback, '_load_day', quotes)
    db = tmp_path/'temp.db'
    with sqlite3.connect(db) as conn:
        conn.execute('create table daily_market(date,raw_data)')
    result=feedback.study(db,tmp_path,ds[-1],log_path=tmp_path/'absent')
    assert [p["status"] for p in result['points']] == ['PK 未完整完赛','次日行情部分或缺失','可比']
    assert result['groups']['top']['n'] == 4 and result['groups']['rest']['up_pct'] == 0
    assert result['points'][1]['groups']['top']['closes'] == 4 and result['points'][1]['groups']['top']['opens'] == 3


def test_rank_feedback_excludes_duplicate_wrong_identity_and_date():
    row=dict(code='600001.SH', ts_code='600001.SH', trade_date='20261204', open=10, close=11, pre_close=10)
    def value(rows):
        return feedback._quotes(rows, {'600001'}, '2026-12-04')
    assert value([row]) == {'600001':(0,True)}
    assert not value([row,row])
    assert not value([{**row,'code':'600001.SZ','ts_code':'600001.SZ'}])
    assert not value([{**row,'trade_date':'20261203'}])


def test_incomplete_nonempty_primary_is_never_overwritten_by_conflicting_fallback():
    p = TushareProvider({})
    p.pro = Mock()
    rows = [dict(ts_code=f'88{i:04d}.TI', trade_date='20261204', pct_change=i) for i in range(40)]
    catalog = {r['ts_code']: r['ts_code'] for r in rows}
    p.pro.ths_daily.return_value = pd.DataFrame([{**r, "pct_change": -10} for r in rows[:-1]])
    p.pro.query.return_value = pd.DataFrame(rows)
    with pytest.raises(ValueError, match='未完整覆盖'):
        p._dated_concept_prices('20261204', catalog)
    p.pro.query.assert_not_called()


def test_raw_factor_not_available_before_historical_scan(tmp_path):
    path = tmp_path / 'market.db'
    receipt(path, changes={"inserted_at":"2026-12-04 15:01:00"})
    assert interface_factors("2026-06-29","2026-12-04",path) == ({}, '')


def test_mid_recovery_timeout_preserves_attempt_count_and_cause():
    day = '2026-12-04'
    exc = TimeoutError('窗口已关闭')
    exc.last_issue = SourceNotReady('缺来源', 'sector_concept', {}, day+'T20:00')
    with pytest.raises(TimeoutError) as caught:
        retry.run_when_ready(Mock(side_effect=exc), day, wait=True,
                             now=lambda:datetime.fromisoformat(day+'T22:59:59+08:00'))
    assert caught.value.last_issue.key == 'sector_concept' and caught.value.attempts == 1


def test_manual_actor_and_scheduled_command_are_distinct():
    import argparse
    from cli import board_break
    p = argparse.ArgumentParser()
    board_break.register_subparser(p.add_subparsers())
    assert p.parse_args(['board-break','daily','--no-push','--no-llm']).input_by == 'USER'
    runner = (feedback.ROOT/'deploy/launchd/board-break-runner.sh').read_text()
    assert 'board-break daily --input-by launchd' in runner


def test_study_uses_last_closed_open_day_and_rejects_future(tmp_path):
    from datetime import date, timedelta
    path = tmp_path/'trade.db'
    end = date.fromisoformat('2026-12-07')
    with sqlite3.connect(path) as conn:
        conn.execute('create table trade_calendar(date, is_open, exchange)')
        days = [end-timedelta(days=i) for i in range(60)]
        conn.executemany('insert into trade_calendar values (?,?,?)', [(d.isoformat(),int(d.weekday()<5),'SSE') for d in days])
        conn.execute('create table daily_market(date,raw_data)')
    sunday = datetime.fromisoformat('2026-12-06T16:00:00+08:00')
    r = feedback.study(path,tmp_path,'2026-12-06',now=sunday,log_path=tmp_path/'none')
    assert r['effective_day'] == r['points'][-1]['date'] == r['leaders']['date'] == '2026-12-04'
    assert not feedback.study(path,tmp_path,'2026-12-07',now=sunday)['calendar']
    midday = datetime.fromisoformat('2026-12-07T11:20:00+08:00')
    assert feedback.study(path,tmp_path,'2026-12-07',now=midday)['effective_day'] == '2026-12-04'
    # 正式组装器应只在正文中计算汇总表，历史明细进入独立证据层。
    from tests.test_daily_review_html_report import _load_assembler
    parser = _load_assembler()._ReportParser()
    parser.feed('<article id="report-document"><section id="s3">'+feedback.render(r)+'</section></article>')
    assert parser.sections['s3'].visible_tables == 1
    assert parser.sections['s3'].visible_rows == 3
    assert parser.sections['s3'].evidence_rows == 21


def test_gap_projection_is_read_only_and_scoped_to_this_database(tmp_path):
    from api.market_enrich import enrich_daily_market_row
    day = '2026-12-04'
    payload = dict(date=day, sector_concept={'error':'tushare: 无同花顺指数日线数据; akshare: ConnectionError'})
    raw = json.dumps(dict(date=day, raw_data=payload))
    with sqlite3.connect(tmp_path/'trade.db') as conn:
        view = enrich_daily_market_row({'date':day, 'raw_data':raw}, conn=conn)
    assert view['daily_leaders_readiness'] == dict(date=day, latest=None, state='archive_gap',
        source='sector_concept', reason='tushare 目标日无数据、akshare 连接失败')
    assert not (tmp_path/'reports').exists()


@pytest.mark.parametrize("conflict", [True, False])
def test_explicit_database_never_bypasses_factor_checks(tmp_path, monkeypatch, conflict):
    path = tmp_path / 'scoped.db'
    receipt(path, changes={} if conflict else {"source_meta_json": "broken"})

    def monthly(day, as_of, db_path):
        assert db_path == path
        return {'000001': 3.0} if conflict else {}

    monkeypatch.setattr('providers.adj_factor_evidence.archived_factors', monthly)
    with pytest.raises(ValueError, match="两份归档" if conflict else "没有可见"):
        FactorDayEvidence().for_stock(TushareProvider({}), '2026-06-29', '2026-12-04',
                                      '000001.SZ', allow_daily_archive=True, archive_db_path=path)
