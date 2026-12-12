"""Weekend reports retain verified Friday facts, never synthesize Sunday outcomes."""
from copy import deepcopy
import sqlite3
import re

import pytest

from scripts.tests import test_daily_review_html_report as h
from scripts.tests import test_market_strength as strength_fixture
from scripts.tests import test_strong_stock_feedback as feedback_fixture
from services.review_visual_context import load_visual_context, visual_context

F, R = '2026-10-30', '2026-11-01'


@pytest.fixture
def assembler():
    return h._load_assembler()


def context():
    return visual_context(R, F, dict(report_date=R, calendar=[
        [F, 1], ['2026-10-31', 0], [R, 0]]))


@pytest.mark.parametrize('mode', ['closed', 'open', 'missing', 'wrong_exchange'])
def test_fact_date_requires_complete_sse_closed_window(assembler, tmp_path, mode):
    db = tmp_path/'calendar.db'
    rows = [(F, 1, 'SSE'), ('2026-10-31', 0, 'SSE'), (R, int(mode == 'open'), 'SSE')]
    if mode == 'missing': rows.pop(1)
    if mode == 'wrong_exchange': rows[1] = ('2026-10-31', 0, 'SZSE')
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE trade_calendar(date TEXT,is_open INTEGER,exchange TEXT)')
        conn.executemany('INSERT INTO trade_calendar VALUES(?,?,?)', rows)
    checked = load_visual_context(db, R)
    assert assembler._market_fact_date(R, checked) == (F if mode == 'closed' else R)
    if mode in {'missing', 'wrong_exchange'}:
        assert checked['status'] == 'source_failed'


def test_weekend_render_preserves_market_payloads_and_report_day_observations(assembler, tmp_path, monkeypatch):
    paths = h._write_chunks(tmp_path, R)
    # Authored historical facts stay F; observation templates and automatic events use R.
    for name, path in paths.items():
        path.write_text(h._valid_chunks(F)[name].replace(f'data-reviewed-through="{F}"', f'data-reviewed-through="{R}"'))
    minute_file = h._write_index_intraday_manifest(tmp_path, date=F)
    minute = assembler.load_index_intraday_manifest(minute_file, R, visual_context=context())
    emotion = h._emotion_leader_report(F)
    feedback = feedback_fixture.compute()
    strength = dict(date=F, status='partial', current=strength_fixture.block(F, 5),
                    points=[], windows={}, gaps=['history unavailable'])
    originals = deepcopy((emotion, feedback, strength))
    from services.volume_concentration import capacity_trend
    from services.emotion_leader import review_change
    from services.calendar_report import load_event_window
    reads = []
    original_read, original_build = capacity_trend.read_snapshot, review_change.build
    def read(day, *args):
        reads.append(('capacity', day))
        return original_read(day, tmp_path/'absent.db')
    def build(payload, day, **kwargs):
        reads.append(('emotion-change', day))
        return original_build(payload, day, **kwargs)
    monkeypatch.setattr(capacity_trend, 'read_snapshot', read)
    monkeypatch.setattr(review_change, 'build', build)
    html = assembler.render_report(tmp_path, R, visual_context=context(),
        calendar_window=load_event_window(tmp_path/'calendar.yaml', tmp_path/'absent.db', R),
        emotion_leader_report=emotion, index_intraday_manifest=minute,
        strong_stock_feedback=feedback, market_strength_report=strength)
    assert ('capacity', F) in reads and ('emotion-change', F) in reads
    assert f'data-emotion-leader="v2" data-as-of="{F}"' in html
    assert f'data-strong-stock-feedback="v1" data-as-of="{F}" data-source-status="complete"' in html
    assert f'观察日 {F} · 名单来源日 2026-10-29' in html
    assert f'data-market-strength="{F}"' in html
    assert '当日有效样本 5只' in html
    assert f'data-report-date="{R}"' in html
    assert f'data-review-template="sector" data-as-of="{R}"' in html
    assert f'data-as-of="{R}"' in re.search(r'<[^>]+data-event-window="missing-data"[^>]*>', html)[0]
    assert f'data-as-of="{R}"' in re.search(r'<[^>]+data-teacher-core-anchors="v1"[^>]*>', html)[0]
    assert (emotion, feedback, strength) == originals
    assembler.validate_report(html, visual_context=context(), index_intraday_manifest=minute,
        wave_evidence_report=emotion, strong_stock_feedback=feedback, market_strength_report=strength)
    # The identical source cannot be relabeled as Sunday, even if its value is unchanged.
    bad = html.replace(f'data-emotion-leader="v2" data-as-of="{F}"',
                       f'data-emotion-leader="v2" data-as-of="{R}"')
    with pytest.raises(assembler.ReportValidationError, match='invalid_emotion_leader'):
        assembler.validate_report(bad, visual_context=context())
    with pytest.raises(assembler.ReportValidationError, match='invalid_visual_context'):
        assembler.validate_report(html)
    failed_context = dict(schema='review-visual-context-v1', report_date=R,
                          fact_date=None, status='source_failed', reason='calendar missing')
    with pytest.raises(assembler.ReportValidationError, match='invalid_visual_context'):
        assembler.validate_report(html, visual_context=failed_context)
    # A broken Friday source stays broken; it cannot be replaced by an older good day.
    broken = dict(date=F, status='source_failed', errors=['Friday source missing'])
    broken_html = assembler.render_report(tmp_path, R, visual_context=context(),
        index_intraday_manifest=minute, strong_stock_feedback=broken)
    assert f'data-strong-stock-feedback="v1" data-as-of="{F}" data-source-status="source_failed"' in broken_html
    assert '已核验行情 1/1只' not in broken_html


def test_forged_weekend_calendar_rejected_before_render(assembler, tmp_path):
    bad = context()
    bad['review_context']['calendar'][1][1] = 1
    with pytest.raises(ValueError, match='休市窗口'):
        assembler.render_report(tmp_path, R, visual_context=bad)


def test_open_day_does_not_accept_friday_feedback_as_today(assembler, tmp_path):
    h._write_chunks(tmp_path, R)
    feedback = feedback_fixture.compute()
    html = assembler.render_report(tmp_path, R, strong_stock_feedback=feedback)
    assert f'data-strong-stock-feedback="v1" data-as-of="{R}" data-source-status="source_failed"' in html
    assert '已核验行情 1/1只' not in html
