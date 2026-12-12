"""正式复盘三个章节的课程回验使用选定的来源，并保留同日校验和缺口。"""
from datetime import date, timedelta
import sqlite3

import pytest

from analyzers import strong_stock_feedback_history
from services import review_core_open, review_due_market_conditions, review_prior_limit_down
from services.market_timing import index_repair
from services.trend_leader import review_evidence
from tests.test_daily_review_html_report import _load_assembler, _write_chunks
from tests.test_limit_pullback import fixture as limit_pullback_inputs


DAY = '2026-11-27'


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    db = tmp_path / 'fixture' / 'data' / 'trade.db'
    db.parent.mkdir(parents=True)
    daily = tmp_path / 'custom-daily'
    daily.mkdir()
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE trade_calendar(date TEXT, exchange TEXT, is_open INTEGER)')
        start = date(2026, 8, 1)
        days = [start + timedelta(days=n) for n in range((date.fromisoformat(DAY) - start).days + 1)]
        conn.executemany('INSERT INTO trade_calendar VALUES (?, ?, ?)', [
            (d.isoformat(), 'SSE', int(d.weekday() < 5)) for d in days])

    calls = []
    for service in (review_core_open, review_due_market_conditions, review_prior_limit_down):
        loader = service.load

        def record(daily_dir, db_path, report_date, *, _loader=loader, _name=service.__name__, **kw):
            calls.append((_name, daily_dir, db_path, report_date, kw))
            return _loader(daily_dir, db_path, report_date, **kw)

        monkeypatch.setattr(service, 'load', record)
    payloads = dict(
        strong_stock_history=strong_stock_feedback_history.build(daily, DAY, db_path=db),
        index_repair=index_repair.load_for_review(db, DAY),
        trend_review_evidence=review_evidence.load_for_review(tmp_path / 'trend-leader', DAY, db),
    )
    assert calls == [
        (review_prior_limit_down.__name__, daily, db, DAY, {}),
        (review_due_market_conditions.__name__, None, db, DAY, {}),
        (review_core_open.__name__, None, db, DAY, {'reports_dir': db.parent / 'reports'}),
    ]
    return db, daily, payloads


def test_official_report_routes_three_courses_and_checks_their_sources(tmp_path, inputs):
    db, daily, payloads = inputs
    asm = _load_assembler()
    _write_chunks(tmp_path, DAY)
    doc = asm.render_report(tmp_path, DAY, fx_daily_dir=daily, capacity_trend_db_path=db,
                            emotion_history_dir=tmp_path/'emotion', fx_history_dir=tmp_path/'fx',
                            **payloads)
    asm.validate_report(doc, **payloads)
    for marker, section, next_section, error_code in (
        ('data-due-market-conditions', 's1', 's2', 'index_repair_source_mismatch'),
        ('data-prior-limit-down-feedback', 's3', 's4', 'strong_stock_feedback_source_mismatch'),
        ('data-course-core-open', 's5', 's6', 'trend_review_evidence_source_mismatch'),
    ):
        label = marker + '='
        assert doc.count(label) == 1
        assert doc.index(f'id="{section}"') < doc.index(label) < doc.index(f'id="{next_section}"')
        altered = doc.replace(label, 'data-tampered-followup=', 1)
        with pytest.raises(asm.ReportValidationError, match=error_code):
            asm.validate_report(altered, **payloads)
        duplicate = doc.replace('</body>', f'<div {marker}="forged">伪造内容</div></body>')
        with pytest.raises(asm.ReportValidationError, match=error_code):
            asm.validate_report(duplicate, **payloads)
    ops = doc[doc.index('id="ops"'):]
    assert '老师笔记或日历不可读' in ops
    assert '核心开盘' in ops
    assert '连续跌停股今日修复' in ops


def test_large_stock_gap_lists_remain_folded_with_counts_in_ops():
    evidence = limit_pullback_inputs()
    day = evidence['open_days'][-1]
    stocks = [dict(code=str(600100 + i), name=f'样本{i}', industry='银行') for i in range(200)]
    evidence.update(candidates=stocks, quotes={}, upstream_gaps=['原始页未归档'])
    summary = dict(
        date=day, research_cards=[],
        launch_pullbacks=[dict(trade_date=day, code=r['code'], name=r['name'],
                               state='missing_data', status='partial') for r in stocks],
        research_coverage=dict(eligible=200, collected=0, not_collected=[r['code'] for r in stocks]),
        limit_pullback=review_evidence.limit_pullback.calculate(day, evidence),
        volume_cluster=review_evidence.volume_cluster.collect(day, stocks, {}, None, ['原始页未归档']),
    )
    html, gaps = review_evidence.render(review_evidence.build(summary, '报告'), day)
    ops = '；'.join(gaps)
    assert len(ops) < 300
    assert ops.count('200只个股存在缺口') == 2
    assert '回踩/板块支持证据不完整：200只' in ops
    assert '证据卡未覆盖：200只' in ops
    assert '原始页未归档' in ops
    for block in (summary['limit_pullback'], summary['volume_cluster']):
        for gap in (block['gaps'][1], block['gaps'][-1]):
            assert gap in html and gap not in ops
            assert html.rfind('<details', 0, html.index(gap)) > html.rfind('</details>', 0, html.index(gap))
