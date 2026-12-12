from services.top20_feedback import compute_feedback, validate_point
from services.review_feedback_trends import render_feedback_trends


def inputs():
    stocks = [dict(code=f'{i:06}.SZ', rank=i) for i in range(1, 21)]
    envelope = dict(date='2026-09-10', raw_data=dict(top_volume_stocks=stocks))
    quotes = [dict(code=s['code'], trade_date='20260911', pre_close=10, open=11, close=12) for s in stocks]
    return envelope, quotes


def run(envelope, quotes):
    return compute_feedback(envelope, quotes, '2026-09-10', '2026-09-11')


def test_all_twenty_and_quote_reference():
    e, q = inputs()
    e['raw_data']['top_volume_stocks'][0]['close'] = 20  # 旧收盘价不能作为除权日分母
    p = run(e, q)
    assert p['status'] == 'ok' and p['sample'] == 20
    assert round(p['values']['close']) == 20 and p['values']['up_rate'] == 100
    p['values']['close'] = 999
    assert round(validate_point(p, '2026-09-10', '2026-09-11')['values']['close']) == 20


def test_incomplete_missing_and_duplicate():
    e, q = inputs()
    p = run(e, q[:-1])
    assert p['status'] == 'partial' and p['sample'] == 19
    assert run(e, [])['values'] == {}
    assert run(e, q + q[:1])['status'] == 'source_failed'
    q[0]['trade_date'] = '20260910'
    assert run(e, q)['status'] == 'source_failed'
    e['raw_data']['top_volume_stocks'].pop()
    assert run(e, q)['status'] == 'source_failed'


def test_zero_nan_and_false_do_not_count():
    e, q = inputs()
    for row, val in zip(q, [0, float('nan'), True]):
        row['pre_close'] = val
    assert run(e,q)['sample'] == 17


def test_wrong_predecessor_cannot_use_cache():
    e,q = inputs()
    assert validate_point(run(e,q), '2026-09-09', '2026-09-11')['values'] == {}


def test_chart_contains_top20_and_separate_rate():
    e,q = inputs()
    html,gaps = render_feedback_trends({'top20':[run(e,q)]}, '2026-09-11', kinds=('top20',))
    assert not gaps
    assert '<style' not in html
    assert 'data-top20-feedback-trend="v1"' in html
    assert '20/20' in html and '收涨率' in html and '断板' not in html


def test_malformed_rank_and_code_fail_closed():
    for field, value in [('rank', '1'), ('rank', True), ('code', 1), ('code', '000001.FOO')]:
        e,q = inputs()
        e['raw_data']['top_volume_stocks'][0][field] = value
        assert run(e,q)['status'] == 'source_failed'
    assert run(None, [])['status'] == 'source_failed'


def test_post_collects_only_target_and_reuses_complete_cache(tmp_path, monkeypatch):
    import json
    import sqlite3
    from datetime import datetime, timedelta
    from types import SimpleNamespace
    from zoneinfo import ZoneInfo
    from services import top20_feedback_report as report
    days = [(datetime(2026, 8, 21) + timedelta(days=i)).date().isoformat() for i in range(22)]
    end, prev = days[-1], days[-2]
    monkeypatch.setattr(report, '_calendar', lambda *args: days)
    (tmp_path / 'data').mkdir()
    with sqlite3.connect(tmp_path / 'data/trade.db') as conn:
        conn.execute('CREATE TABLE trade_calendar(exchange TEXT,date TEXT,is_open INTEGER)')
        conn.execute('INSERT INTO trade_calendar VALUES(?,?,?)', ('SSE',end,1))
    e,q = inputs()
    e['date'] = prev
    source = tmp_path / 'daily' / prev
    source.mkdir(parents=True)
    (source / 'post-market.yaml').write_text(json.dumps(e))
    for row in q:
        row['trade_date'] = end
    calls = []
    def call(method, day):
        calls.append((method,day))
        return SimpleNamespace(success=True, data=q, source='test')
    registry = SimpleNamespace(call=call)
    kwargs = dict(root=tmp_path, registry=registry, collect_history=False,
                  now=datetime(2026,9,13,20,tzinfo=ZoneInfo('Asia/Shanghai')))
    receipt = report.run_report(end, 'system_post', **kwargs)
    assert calls == [('get_market_daily_quotes',end)]
    assert receipt['status'] == 'partial' and receipt['complete_days'] == 1
    assert len(list((tmp_path/'data/reports/top20-feedback').glob('*.json'))) == 1
    report.run_report(end, 'system_post', **kwargs)
    assert len(calls) == 1


def test_post_wrapper_isolates_failure_and_uses_same_registry(monkeypatch):
    import main
    from services import top20_feedback_report as report
    registry = object()
    calls = []
    def fail(end, input_by, **kwargs):
        calls.append((end, input_by, kwargs))
        raise RuntimeError('source failed')
    monkeypatch.setattr(report, 'run_report', fail)
    main._run_top20_feedback_for_post('2026-09-11', registry)
    assert calls == [('2026-09-11', 'system_post', {'registry':registry, 'collect_history':False})]
    import ast, inspect
    tree = ast.parse(inspect.getsource(main.cmd_post))
    assert sum(isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id == '_run_top20_feedback_for_post' for n in ast.walk(tree)) == 1
