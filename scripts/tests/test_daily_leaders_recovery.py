"""仅用临时盘后归档、内存数据库和假源核验定向补采。"""
import datetime as dt
import json
import sqlite3
from unittest.mock import Mock

import pandas as pd
import pytest
import yaml

from providers.base import DataResult
from providers.tushare_provider import TushareProvider
from services.daily_leaders import readiness as R, recovery

DAY = '2026-11-26'
STAMP = DAY + 'T20:15:00'
NOW = dt.datetime.fromisoformat(DAY + 'T21:05:00+08:00')
GAP = {'error': 'source_failed'}


@pytest.fixture
def archive(tmp_path):
    path = tmp_path / DAY / 'post-market.yaml'
    path.parent.mkdir()
    env = {'date': DAY, 'generated_at': STAMP,
           'raw_data': {'date': DAY, 'sector_concept': GAP, 'limit_step': GAP, 'other': {'ok': 1}}}
    path.write_text(yaml.safe_dump(env))
    conn = sqlite3.connect(':memory:')
    conn.executescript('CREATE TABLE daily_market(date TEXT PRIMARY KEY, raw_data TEXT);'
                       'CREATE TABLE trade_calendar(date TEXT PRIMARY KEY, is_open INTEGER, exchange TEXT);')
    conn.execute('INSERT INTO trade_calendar VALUES (?,1,"SSE")', (DAY,))
    conn.execute('INSERT INTO daily_market VALUES (?,?)', (DAY, json.dumps(env)))
    conn.commit()
    yield conn, path
    conn.close()


def ranking():
    rows = [{'name': f'概念{i}', 'change_pct': 100-i, 'trade_date': DAY, 'ts_code': f'{i:06d}.TI'}
            for i in range(35)]
    return {'top': rows[:30], 'bottom': rows[30:][::-1], 'universe_count': 35}


def recover(archive, key='sector_concept', *, provider=None, input_by='launchd', now=lambda: NOW):
    conn, path = archive
    registry = Mock()
    registry.get_provider.return_value = provider
    issue = R.SourceNotReady('缺源', key, GAP, STAMP)
    return recovery.recover_source(conn, DAY, issue, registry, input_by=input_by,
                                   daily_dir=path.parent.parent, now=now)


@pytest.mark.parametrize('empty_first', [False, True])
def test_concept_gap_is_auditable_but_still_blocks_publication(empty_first):
    provider = TushareProvider()
    provider.initialize = Mock(return_value=True)
    provider.pro = Mock()
    catalog = [{'ts_code': f'88{i:04d}.TI', 'name': f'概念{i}'} for i in range(40)]
    provider.get_concept_catalog_snapshot = Mock(return_value=DataResult(data={'rows': catalog}, source='catalog'))
    df = pd.DataFrame([dict(r, trade_date='20261126', pct_change=1) for r in catalog[:-1]])
    provider.pro.ths_daily.return_value = pd.DataFrame() if empty_first else df
    provider.pro.query.return_value = df
    issue = R.SourceNotReady('缺来源', 'sector_concept', GAP, STAMP)
    registry = Mock()
    registry.get_provider.return_value = provider
    assert recovery._fetch(registry, DAY, issue.key, issue) is None
    assert '39/40' in issue.recovery_reason and '880039.TI' in issue.recovery_reason
    assert provider.pro.query.call_count == int(empty_first)


def test_concept_diagnostic_never_exposes_raw_response():
    provider = Mock()
    provider.get_sector_rankings.return_value = DataResult(
        data=None, source='tushare:ths_daily', error='概念日线未完整覆盖目录 39/40，缺 880039.TI secret-url')
    registry = Mock()
    registry.get_provider.return_value = provider
    issue = R.SourceNotReady('缺来源', 'sector_concept', GAP, STAMP)
    assert recovery._fetch(registry, DAY, issue.key, issue) is None
    assert 'secret' not in issue.recovery_reason


def snapshots(archive):
    conn, path = archive
    return (yaml.safe_load(path.read_text())['raw_data'],
            json.loads(conn.execute('SELECT raw_data FROM daily_market').fetchone()[0])['raw_data'])


def test_only_failed_block_is_repaired_then_no_repeated_mutation(archive):
    provider = Mock()
    provider.get_sector_rankings.return_value = DataResult(data=ranking(), source='tushare:ths_daily')
    assert recover(archive, provider=provider)
    a, b = snapshots(archive)
    assert a == b and a['other'] == {'ok': 1} and a['limit_step'] == GAP
    assert a['sector_concept']['_recovery']['fact_date'] == DAY
    provider.get_sector_rankings.assert_called_once_with(DAY, 'concept', require_dated=True)
    assert not recover(archive, provider=provider)
    assert provider.get_sector_rankings.call_count == 1


@pytest.mark.parametrize('bad', ['wrong_date','no_date','invalid_pct','undated_source','empty','bad_bottom','short','duplicate','unordered'])
def test_unverified_rankings_never_replace_gap(archive, bad):
    data = ranking(); source = 'tushare:ths_daily'
    if bad == 'wrong_date': data['top'][0]['trade_date'] = '2026-11-25'
    if bad == 'no_date': del data['top'][0]['trade_date']
    if bad == 'invalid_pct': data['top'][0]['change_pct'] = float('nan')
    if bad == 'undated_source': source = 'akshare:board_concept'
    if bad == 'short': data['top'] = data['top'][:1]
    if bad == 'duplicate': data['bottom'][0] = data['top'][0]
    if bad == 'unordered': data['top'].reverse()
    if bad == 'empty': data['top'] = []
    if bad == 'bad_bottom': data['bottom'][0]['trade_date'] = '2026-11-25'
    provider = Mock(); provider.get_sector_rankings.return_value = DataResult(data=data, source=source)
    before = archive[1].read_bytes()
    assert not recover(archive, provider=provider)
    assert archive[1].read_bytes() == before and snapshots(archive)[1]['sector_concept'] == GAP


def test_targeted_ladder_recovery_resumes_after_yaml_only_publication(archive):
    provider = Mock()
    rows = [{'ts_code': '600001.SH', 'nums': 2, 'trade_date': '20261126'}]
    provider.get_limit_step.return_value = DataResult(data=rows, source='tushare:limit_step')
    # Simulate an interrupted commit after the verified block reached the file.
    assert recover(archive, 'limit_step', provider=provider)
    conn,path = archive
    db = json.loads(conn.execute('SELECT raw_data FROM daily_market').fetchone()[0])
    db['raw_data'].update(limit_step=GAP, db_only='preserved')
    conn.execute('UPDATE daily_market SET raw_data=?', (json.dumps(db),))
    conn.commit()
    before = path.read_bytes()
    assert recover(archive, 'limit_step', provider=None)
    assert before == path.read_bytes()
    assert snapshots(archive)[1]['db_only'] == 'preserved'
    assert snapshots(archive)[1]['limit_step']['data'] == rows
    provider.get_limit_step.assert_called_once_with(DAY)


@pytest.mark.parametrize('race', ['target_file','target_db','version','other_file','other_db','closed','deadline'])
def test_compare_before_publication(archive, race):
    conn, path = archive
    clock = [NOW]
    def fetch(*args, **kwargs):
        if race in ('target_file','version','other_file'):
            env = yaml.safe_load(path.read_text())
            if race == 'version': env['generated_at'] = DAY + 'T21:03:00'
            else: env['raw_data']['sector_concept' if race == 'target_file' else 'other'] = {'newer': 2}
            path.write_text(yaml.safe_dump(env))
        if race in ('target_db','other_db'):
            env = json.loads(conn.execute('SELECT raw_data FROM daily_market').fetchone()[0])
            env['raw_data']['sector_concept' if race == 'target_db' else 'other'] = {'newer': 2}
            conn.execute('UPDATE daily_market SET raw_data=?', (json.dumps(env),)); conn.commit()
        if race == 'closed':
            conn.execute('UPDATE trade_calendar SET is_open=0'); conn.commit()
        if race == 'deadline': clock[0] = NOW.replace(hour=23)
        return DataResult(data=ranking(), source='tushare:ths_daily')
    provider = Mock(); provider.get_sector_rankings.side_effect = fetch
    if race == 'deadline':
        with pytest.raises(TimeoutError): recover(archive, provider=provider, now=lambda:clock[0])
        assert snapshots(archive)[0]['sector_concept'] == GAP
    else:
        assert recover(archive, provider=provider) == race.startswith('other')
        a, b = snapshots(archive)
        if race.endswith('_db'): assert b['other' if race == 'other_db' else 'sector_concept'] == {'newer':2}
        if race.endswith('_file'): assert a['other' if race == 'other_file' else 'sector_concept'] == {'newer':2}


def test_manual_input_never_fetches(archive):
    provider = Mock()
    assert not recover(archive, input_by='USER', provider=provider)
    provider.initialize.assert_not_called()


@pytest.mark.parametrize('problem', [None, 'wrong_day', 'small', 'duplicate', 'missing_catalog_member', 'nan'])
def test_provider_verifies_whole_dated_universe_before_ranking(problem):
    p = TushareProvider.__new__(TushareProvider)
    data = ranking()
    scope = data['top'] + data['bottom']
    p.get_concept_catalog_snapshot = Mock(return_value=DataResult(data={'rows': scope}, source='catalog'))
    rows = [{'ts_code': r['ts_code'], 'trade_date': '20261126', 'pct_change': str(r['change_pct'])} for r in scope]
    if problem == 'small': rows = rows[:1]
    if problem == 'missing_catalog_member': rows.pop()
    if problem == 'duplicate': rows[-1] = rows[0]
    if problem == 'wrong_day': rows[-1]['trade_date'] = '20261125'
    if problem == 'nan': rows[-1]['pct_change'] = float('nan')
    p.pro=Mock(); p.pro.ths_daily.return_value = pd.DataFrame(rows)
    result = p.get_sector_rankings(DAY, 'concept', require_dated=True)
    assert result.success is (problem is None)
    if result.success:
        assert result.data['universe_count'] == 35
        assert result.data['top'][0]['change_pct'] == 100
        assert result.data['bottom'][0]['change_pct'] == 66


@pytest.mark.parametrize('wait,push,input_by,should_repair', [
    (True,True,'launchd',True), (True,True,'USER',False), (False,True,'launchd',False),
    (False,False,'USER',False),
])
def test_cli_only_scheduled_attempt_recovers_and_rebuilds_prefill(monkeypatch, wait, push, input_by, should_repair):
    from argparse import Namespace
    from cli import daily_leaders as cli
    from api.routes import review
    from api import deps
    conn = Mock()
    args = Namespace(date=DAY, wait_ready=wait, push=push, input_by=input_by, no_llm=True, max_candidates=10)
    registry = Mock()
    prefill = Mock(side_effect=[{'revision': 1}, {'revision': 2}])
    propose = Mock(side_effect=[R.SourceNotReady('来源缺失', 'limit_step', GAP, STAMP), {'ok': True}])
    repair = Mock(return_value=True)
    send = Mock(return_value=True)
    monkeypatch.setattr(cli, 'run_when_ready', lambda f,*a,**k: f())
    monkeypatch.setattr(cli, 'check_window', Mock())
    monkeypatch.setattr(cli, 'is_open_day', lambda *a: True)
    monkeypatch.setattr(cli, 'get_connection', lambda: conn)
    monkeypatch.setattr(deps, 'get_provider_registry', lambda: registry)
    monkeypatch.setattr(review, 'build_daily_leaders_prefill', prefill)
    monkeypatch.setattr(cli.service, 'propose', propose)
    monkeypatch.setattr(recovery, 'recover_source', repair)
    monkeypatch.setattr(cli.renderer, 'render_markdown', Mock(return_value='稿'))
    monkeypatch.setattr(cli, '_push_to_dingtalk', send)
    if should_repair:
        cli._handle_propose(args)
        repair.assert_called_once()
        assert propose.call_count == prefill.call_count == 2
        assert propose.call_args.args[2] == {'revision': 2}
        assert propose.call_args.kwargs['require_ready'] is True
        send.assert_called_once()
    else:
        with pytest.raises(SystemExit) as err:
            cli._handle_propose(args)
        assert err.value.code == 75
        repair.assert_not_called()
        send.assert_not_called()


@pytest.mark.parametrize('problem', [None, 'missing_active', 'unknown_flag', 'short_catalog', 'past_date'])
def test_industry_recovery_only_requires_current_published_l2_codes(monkeypatch, problem):
    from providers import tushare_provider as tp

    class SessionDateTime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW if tz else NOW.replace(tzinfo=None)

    monkeypatch.setattr(tp, 'datetime', SessionDateTime)
    p = TushareProvider.__new__(TushareProvider)
    p.pro = Mock()
    # 124 个已发布行业、10 个历史退役码，行情只给已发布行业。
    catalog = [{'index_code': f'{801000+i:06d}.SI', 'is_pub': str(int(i<124))} for i in range(134)]
    rows = [{'ts_code': r['index_code'], 'name': f'行业{i}', 'pct_change': 124-i, 'trade_date': '20261126'}
            for i,r in enumerate(catalog[:124])]
    if problem == 'missing_active':
        rows.pop()
    if problem == 'unknown_flag':
        catalog[-1]['is_pub'] = None
    if problem == 'short_catalog':
        catalog.pop()
    p.pro.index_classify.return_value = pd.DataFrame(catalog)
    p.pro.sw_daily.return_value = pd.DataFrame(rows)
    result = p.get_sector_rankings('2026-11-25' if problem == 'past_date' else DAY, 'industry', require_dated=True)
    assert result.success is (problem is None)
    if result.success:
        assert result.data['universe_count'] == 124
        assert len(result.data['top']) == 30 and len(result.data['bottom']) == 5


def test_post_rerun_keeps_only_verified_recovered_block(archive):
    from generators.report import _retain_recovered_sources

    provider = Mock()
    provider.get_sector_rankings.return_value = DataResult(data=ranking(), source='tushare:ths_daily')
    assert recover(archive, provider=provider)
    archived = snapshots(archive)[0]
    saved = archived['sector_concept']
    assert _retain_recovered_sources(archived, {'sector_concept': GAP}, DAY) == {'sector_concept': saved}
    assert not _retain_recovered_sources(archived, archived, DAY)
    assert not _retain_recovered_sources(archived, {}, '2026-11-25')


def test_concept_catalog_requires_qualified_identities_and_closed_pagination(monkeypatch):
    from providers import tushare_provider as tp

    class FixedDateTime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW if tz else NOW.replace(tzinfo=None)

    monkeypatch.setattr(tp, 'datetime', FixedDateTime)
    p = TushareProvider.__new__(TushareProvider)
    p.pro = Mock()
    row = {'ts_code': '880001.TI', 'name': '示例', 'exchange': 'A', 'type': 'N'}
    p.pro.query.side_effect = [pd.DataFrame([row]), pd.DataFrame()]
    result = p.get_concept_catalog_snapshot(DAY)
    assert result.success and result.data['pages'] == [1, 0]
    assert [call.kwargs['offset'] for call in p.pro.query.call_args_list] == [0, 1]
    p.pro.query.side_effect = [pd.DataFrame([row]), pd.DataFrame([row])]
    assert not p.get_concept_catalog_snapshot(DAY).success
    assert not p.get_concept_catalog_snapshot('2026-11-25').success


def _retired_concept_provider(*, mode='trade_date', missing_codes=('886109.TI',),
                              ref_dates=('20261126', '20261125', '20261124', '20261123', '20261120', '20261119'),
                              recent_map=None, hist_map=None, active_count=35):
    day8 = DAY.replace('-', '')
    active = [{'name': f'概念{i}', 'change_pct': 100 - i, 'trade_date': DAY, 'ts_code': f'880{i:03d}.TI'}
              for i in range(active_count)]
    catalog = active + [{'name': f'缺口{i}', 'ts_code': c} for i, c in enumerate(missing_codes)]
    daily_rows = [{'ts_code': r['ts_code'], 'trade_date': day8, 'pct_change': str(r['change_pct'])} for r in active]
    recent_map = recent_map or {}
    hist_map = hist_map or {}
    single_calls = []

    def ths_daily(**kw):
        if kw.get('trade_date') == day8:
            return pd.DataFrame() if mode == 'start_date=end_date' else pd.DataFrame(daily_rows)
        code = kw.get('ts_code')
        single_calls.append(kw)
        if code == active[0]['ts_code'] and kw.get('start_date'):
            return pd.DataFrame([{'ts_code': code, 'trade_date': d} for d in ref_dates])
        if kw.get('start_date'):
            return pd.DataFrame(recent_map.get(code, []))
        return pd.DataFrame(hist_map.get(code, []))

    p = TushareProvider.__new__(TushareProvider)
    p.get_concept_catalog_snapshot = Mock(return_value=DataResult(data={'rows': catalog}, source='catalog'))
    p.pro = Mock()
    p.pro.ths_daily.side_effect = ths_daily
    if mode == 'start_date=end_date':
        p.pro.query.return_value = pd.DataFrame(daily_rows)
    return p, single_calls


@pytest.mark.parametrize('mode', ['trade_date', 'start_date=end_date'])
def test_concept_recovery_excludes_verified_retired_concept(archive, mode, monkeypatch, tmp_path):
    hist = {'886109.TI': [{'ts_code': '886109.TI', 'trade_date': '20261009', 'close': 1114.108}]}
    p, calls = _retired_concept_provider(mode=mode, hist_map=hist)
    result = p.get_sector_rankings(DAY, 'concept', require_dated=True)
    assert result.success
    assert result.data['universe_count'] == 35
    assert result.data['query_mode'] == mode
    assert result.data['retired_codes'] == ['886109.TI']
    assert len(result.data['top']) == 30 and len(result.data['bottom']) == 5
    assert any(c.get('ts_code') == '886109.TI' and c.get('start_date') == '20261119' for c in calls)
    assert any(c.get('ts_code') == '886109.TI' and c.get('end_date') == '20261118' for c in calls)
    # 只有当基准日线与本机最近六个 SSE 开放日完全一致时才允许覆盖。
    conn = archive[0]
    conn.executemany("INSERT INTO trade_calendar VALUES (?,1,'SSE')",
                     [(f'2026-11-{d}',) for d in (18, 20, 23, 24, 25)])
    conn.commit()
    provider = Mock()
    provider.get_sector_rankings.return_value = result
    assert not recover(archive, provider=provider)
    conn.execute("INSERT INTO trade_calendar VALUES ('2026-11-19',1,'SSE')")
    conn.commit()
    # 周末也需有日历证据，不能把缺记录的自然日默认为休市。
    assert not recover(archive, provider=provider)
    conn.executemany("INSERT INTO trade_calendar VALUES (?,0,'SSE')",
                     [(f'2026-11-{d}',) for d in (21, 22)])
    conn.commit()
    # 恢复流程可原子写回并透传 retired_codes 审计留痕。
    provider = Mock()
    provider.get_sector_rankings.return_value = result
    assert recover(archive, provider=provider)
    a, b = snapshots(archive)
    assert a == b and a['sector_concept']['retired_codes'] == ['886109.TI']
    assert a['sector_concept']['universe_count'] == 35
    assert a['sector_concept']['retirement_days'] == result.data['retirement_days']
    # 再次生成报告时同样依赖日历。只读连接独立于写入侧，不能凭上次确认跳过校验。
    from db import connection
    from generators.report import _retain_recovered_sources
    db_path = tmp_path / "calendar.db"
    with sqlite3.connect(db_path) as copy:
        conn.backup(copy)
    copy.close()
    original = connection.get_readonly_connection
    monkeypatch.setattr(connection, "get_readonly_connection", lambda: original(db_path))
    assert _retain_recovered_sources(a, {"sector_concept": GAP}, DAY) == {"sector_concept": a["sector_concept"]}
    assert not _retain_recovered_sources(a, a, DAY)
    assert not recovery.verified_recovery_block(None, DAY, "sector_concept", a["sector_concept"])
    with sqlite3.connect(db_path) as copy:
        copy.execute("DELETE FROM trade_calendar WHERE date='2026-11-21'")
    copy.close()
    assert not _retain_recovered_sources(a, {"sector_concept": GAP}, DAY)


def test_retirement_dates_rechecked_after_lock(archive, monkeypatch):
    from contextlib import contextmanager

    conn, _ = archive
    conn.executemany("INSERT INTO trade_calendar VALUES (?,?,'SSE')",
                     [(f"2026-11-{n}", int(n not in (21, 22))) for n in range(19, 26)])
    conn.commit()
    before = snapshots(archive)
    provider = Mock()
    provider.get_sector_rankings.return_value = DataResult(
        dict(ranking(), retired_codes=["886109.TI"], retirement_days=[f"202611{n}" for n in (26,25,24,23,20,19)]),
        source="tushare:ths_daily",
    )
    acquired = []

    @contextmanager
    def changed(_):
        acquired.append(True)
        conn.execute("DELETE FROM trade_calendar WHERE date='2026-11-21'")
        conn.commit()
        yield

    monkeypatch.setattr(recovery, "archive_lock", changed)
    assert not recover(archive, provider=provider)
    assert acquired and snapshots(archive) == before


@pytest.mark.parametrize("fault", ["unknown", "wrong_exchange", "extra_open", "wrong_dates", "duplicate"])
def test_concept_retirement_requires_unbroken_calendar(archive, fault):
    conn = archive[0]
    conn.executemany("INSERT INTO trade_calendar VALUES (?,?,'SSE')",
                     [(f"2026-11-{n}", int(n not in (21, 22))) for n in range(19, 26)])
    ranked = ranking()
    block = dict(_source="tushare:ths_daily", data=ranked["top"], bottom=ranked["bottom"],
                 universe_count=35, retired_codes=["886109.TI"],
                 retirement_days=[f"202611{n}" for n in (26,25,24,23,20,19)])
    assert recovery.verified_recovery_block(conn, DAY, "sector_concept", block)
    if fault == "wrong_dates":
        block["retirement_days"][-1] = "20261118"
    elif fault == "duplicate":
        block["retirement_days"][-1] = "20261120"
    elif fault == "wrong_exchange":
        conn.execute("UPDATE trade_calendar SET exchange='SZSE' WHERE date='2026-11-21'")
    else:
        conn.execute("UPDATE trade_calendar SET is_open=? WHERE date='2026-11-21'",
                     (None if fault == "unknown" else 1,))
    assert not recovery.verified_recovery_block(conn, DAY, "sector_concept", block)


@pytest.mark.parametrize('case', [
    'recent_active', 'no_history', 'bad_history_code', 'bad_history_date',
    'bad_history_close', 'weekend', 'short_ref_window', 'mixed_retired_and_active', 'too_many_missing',
])
def test_concept_recovery_rejects_unverified_or_active_missing_concept(case):
    valid_hist = {'886109.TI': [{'ts_code': '886109.TI', 'trade_date': '20261009', 'close': 1114.108}]}
    kwargs = dict(hist_map=valid_hist)
    if case == 'recent_active':
        kwargs['recent_map'] = {'886109.TI': [{'ts_code': '886109.TI', 'trade_date': '20261125'}]}
    elif case == 'no_history':
        kwargs['hist_map'] = {}
    elif case == 'bad_history_code':
        kwargs['hist_map'] = {'886109.TI': [{'ts_code': '886999.TI', 'trade_date': '20261009', 'close': 100.0}]}
    elif case == 'bad_history_date':
        kwargs['hist_map'] = {'886109.TI': [{'ts_code': '886109.TI', 'trade_date': '20261119', 'close': 100.0}]}
    elif case == 'bad_history_close':
        kwargs['hist_map'] = {'886109.TI': [{'ts_code': '886109.TI', 'trade_date': '20261009', 'close': 0.0}]}
    elif case == 'weekend':
        kwargs['ref_dates'] = ('20261126','20261125','20261124','20261123','20261122','20261121')
    elif case == 'short_ref_window':
        kwargs['ref_dates'] = ('20261126', '20261125', '20261124', '20261123', '20261120')
    elif case == 'mixed_retired_and_active':
        kwargs['missing_codes'] = ('886109.TI', '886108.TI')
        kwargs['recent_map'] = {'886108.TI': [{'ts_code': '886108.TI', 'trade_date': '20261125'}]}
        kwargs['hist_map'] = {
            '886109.TI': [{'ts_code': '886109.TI', 'trade_date': '20261009', 'close': 1114.108}],
            '886108.TI': [{'ts_code': '886108.TI', 'trade_date': '20261118', 'close': 1000.0}],
        }
    elif case == 'too_many_missing':
        kwargs['missing_codes'] = tuple(f'889{i:03d}.TI' for i in range(21))
    p, calls = _retired_concept_provider(**kwargs)
    result = p.get_sector_rankings(DAY, 'concept', require_dated=True)
    assert not result.success
    if case == 'mixed_retired_and_active':
        assert result.error == '概念日线未完整覆盖目录 35/36，缺 886108.TI'
        p.pro.query.assert_not_called()
    if case == 'too_many_missing':
        assert not calls


@pytest.mark.parametrize('bad_retired', [
    [], ['bad'], ['886109.TI', '886109.TI'], ['000000.TI'], '886109.TI',
    [f'889{i:03d}.TI' for i in range(21)],
])
def test_verified_recovery_block_rejects_invalid_retired_codes(archive, bad_retired):
    conn, _ = archive
    data = ranking()
    block = {'_source': 'tushare:ths_daily', 'data': data['top'], 'bottom': data['bottom'],
             'universe_count': 35, 'retired_codes': bad_retired}
    assert not recovery.verified_recovery_block(conn, DAY, 'sector_concept', block)


def test_retired_codes_rejected_for_industry_and_malformed_passthrough(archive):
    conn, _ = archive
    data = ranking()
    block = {'_source': 'tushare:sw_daily', 'data': data['top'], 'bottom': data['bottom'],
             'universe_count': 35, 'retired_codes': ['886109.TI']}
    assert not recovery.verified_recovery_block(conn, DAY, 'sector_industry', block)
    # _fetch 不得静默丢弃空列表等畸形 retired_codes，必须透传交由 verified_recovery_block 拒收。
    provider = Mock()
    provider.get_sector_rankings.return_value = DataResult(
        data={**data, 'retired_codes': []}, source='tushare:ths_daily',
    )
    assert not recover(archive, provider=provider)


def test_concept_retired_verification_edge_guards(monkeypatch):
    # 1. 非法日历日期 20261131 绝不引发未捕获 strptime 异常且严格拒收。
    hist = {'886109.TI': [{'ts_code': '886109.TI', 'trade_date': '20261009', 'close': 1114.108}]}
    p, _ = _retired_concept_provider(
        ref_dates=('20261126', '20261125', '20261124', '20261123', '20261120', '20261131'),
        hist_map=hist,
    )
    res = p.get_sector_rankings(DAY, 'concept', require_dated=True)
    assert not res.success and '886109.TI' in res.error

    # 2. 首个基准探针失败时自动顺延至第 2 个探针并核验成功。
    day8 = DAY.replace('-', '')
    active = [{'name': f'概念{i}', 'change_pct': 100 - i, 'trade_date': DAY, 'ts_code': f'880{i:03d}.TI'}
              for i in range(35)]
    catalog = active + [{'name': '停更', 'ts_code': '886109.TI'}]
    daily_rows = [{'ts_code': r['ts_code'], 'trade_date': day8, 'pct_change': str(r['change_pct'])} for r in active]
    good_ref_dates = ('20261126', '20261125', '20261124', '20261123', '20261120', '20261119')

    def probe_fallback(**kw):
        if kw.get('trade_date') == day8:
            return pd.DataFrame(daily_rows)
        code = kw.get('ts_code')
        if code == active[0]['ts_code']:
            raise ConnectionError('probe0 failed')
        if code == active[1]['ts_code']:
            return pd.DataFrame([{'ts_code': code, 'trade_date': d} for d in good_ref_dates])
        if kw.get('start_date'):
            return pd.DataFrame()
        return pd.DataFrame(hist['886109.TI'])

    p2 = TushareProvider.__new__(TushareProvider)
    p2.get_concept_catalog_snapshot = Mock(return_value=DataResult(data={'rows': catalog}, source='catalog'))
    p2.pro = Mock()
    p2.pro.ths_daily.side_effect = probe_fallback
    ok = p2.get_sector_rankings(DAY, 'concept', require_dated=True)
    assert ok.success and ok.data['retired_codes'] == ['886109.TI']

    # 3. recent 查询抛网络异常时 fail-closed。
    def recent_error(**kw):
        if kw.get('ts_code') == '886109.TI' and kw.get('start_date'):
            raise TimeoutError('network')
        return probe_fallback(**kw)

    p2.pro.ths_daily.side_effect = recent_error
    assert not p2.get_sector_rankings(DAY, 'concept', require_dated=True).success

    # 4. 超出总时间预算时 fail-closed 返回缺口。
    p3, _ = _retired_concept_provider(hist_map=hist)
    monkeypatch.setattr('providers.tushare_provider.monotonic', Mock(side_effect=[0.0, 31.0]))
    assert not p3.get_sector_rankings(DAY, 'concept', require_dated=True).success


@pytest.mark.parametrize("changed", ["calendar", "archive", "none"])
def test_recheck_borrowed_retirement_at_report_publish(archive, monkeypatch, tmp_path, changed):
    from contextlib import contextmanager, closing
    from db import connection
    from generators import report

    conn, path = archive
    conn.executemany("INSERT INTO trade_calendar VALUES (?,?,'SSE')",
                     [(f"2026-11-{n}", int(n not in (21, 22))) for n in range(19, 26)])
    conn.commit()
    provider = Mock()
    provider.get_sector_rankings.return_value = DataResult(
        dict(ranking(), retired_codes=["886109.TI"], retirement_days=[f"202611{n}" for n in (26,25,24,23,20,19)]),
        source="tushare:ths_daily",
    )
    assert recover(archive, provider=provider)
    db = tmp_path / "test-calendar.db"
    with closing(sqlite3.connect(db)) as c:
        conn.backup(c)
    reader = connection.get_readonly_connection
    monkeypatch.setattr(connection, "get_readonly_connection", lambda *_args, **_kwargs: reader(db))

    @contextmanager
    def gated(p):
        assert p == path
        if changed == "calendar":
            with closing(sqlite3.connect(db)) as c:
                c.execute("DELETE FROM trade_calendar WHERE date='2026-11-21'")
                c.commit()
        elif changed == "archive":
            source = yaml.safe_load(path.read_text())
            source["raw_data"]["sector_concept"]["retired_codes"] = ["886108.TI"]
            path.write_text(yaml.safe_dump(source))
        at_lock.append(p.read_bytes())
        yield

    at_lock = []
    monkeypatch.setattr(report, "archive_lock", gated)
    generator = report.ReportGenerator()
    generator.daily_dir = tmp_path
    raw = dict(date=DAY, sector_concept=GAP)
    if changed == "none":
        generator.generate_post_market(DAY, raw)
        assert snapshots(archive)[0]["sector_concept"]["retired_codes"] == ["886109.TI"]
    else:
        with pytest.raises(ValueError, match="停更"):
            generator.generate_post_market(DAY, raw)
        assert path.read_bytes() == at_lock[0]
