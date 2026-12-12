"""事件日程收据到只读HTML的边界测试。"""
import copy
import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest
import yaml

from services.calendar_report import (
    GAP, load_event_window, refresh_event_ops, render_event_window, replace_event_window,
)


@pytest.fixture
def source(tmp_path):
    db = tmp_path / "calendar.db"
    days = [f"2026-09-{n:02}" for n in range(8, 15)]
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE trade_calendar(date TEXT PRIMARY KEY,is_open INTEGER)")
        conn.executemany("INSERT INTO trade_calendar VALUES (?,?)", [(d, int(d not in days[4:6])) for d in days])
    receipt = dict(status="complete", from_date=days[0], to_date=days[-1],
                   covered_dates=days, fetched_at="2026-09-07T23:00:00+08:00",
                   source="jin10:calendar", source_url="https://rili.jin10.com/", errors=[])
    payload = {"receipt": receipt, "events": [dict(date=days[1], time="09:30", event="CPI计划发布",
        region="中国", importance="高", source=receipt["source"], source_id="1",
        fetched_at=receipt["fetched_at"], actual="绝不能出现在报告的未来公布值")]}
    path = tmp_path / "calendar.yaml"
    def load(data=None):
        path.write_text(yaml.safe_dump(data or payload, allow_unicode=True), encoding="utf-8")
        return load_event_window(path, db, "2026-09-07")
    return payload, load, db, path


def test_complete_seven_days_empty_days_and_no_actual(source):
    _, load, db, _ = source
    before = db.read_bytes()
    window = load()
    html, ops = render_event_window(window)
    assert window["status"] == "complete"
    assert html.count('data-event-date=') == 7
    assert 'data-event-window="v1"' in html
    assert "该源当日无已列计划" in html
    assert "CPI计划发布" in html
    assert "绝不能出现在报告" not in html
    assert ops == ""
    assert db.read_bytes() == before


@pytest.mark.parametrize("mutation, reason", [
    (lambda p: p["receipt"]["covered_dates"].pop(), "6/7"),
    (lambda p: p["receipt"].update(status="source_failed"), "未返回完整"),
    (lambda p: p["receipt"].update(to_date="2026-09-13"), "起止日期"),
    (lambda p: p["receipt"].update(fetched_at="2026-09-07T23:00:00"), "时点无效"),
    (lambda p: p["events"][0].update(source="old_source"), "不一致"),
    (lambda p: p["events"][0].update(fetched_at="2026-09-06T23:00:00+08:00"), "不一致"),
])
def test_incomplete_receipt_never_complete(source, mutation, reason):
    payload, load, _, _ = source
    mutation(payload)
    window = load(payload)
    assert window["status"] == "partial"
    assert reason in "；".join(window["errors"])
    html, ops = render_event_window(window)
    assert 'data-event-window="missing-data"' in html
    assert 'data-event-window="v1"' not in html
    assert GAP in ops


def test_late_capture_is_visible_supplement_not_historical_fact(source):
    payload, load, _, _ = source
    payload["receipt"]["fetched_at"] = payload["events"][0]["fetched_at"] = "2026-09-08T00:25:00+08:00"
    window = load(payload)
    html, ops = render_event_window(window)
    assert 'data-event-window-supplement="v1"' in html
    assert "2026-09-08T00:25:00+08:00" in html
    assert "CPI计划发布" in html
    assert "同日历史快照" in ops
    assert 'data-event-window="v1"' not in html


def test_calendar_missing_day_is_not_guessed_weekend(source):
    _, load, db, _ = source
    with sqlite3.connect(db) as conn:
        conn.execute("DELETE FROM trade_calendar WHERE date='2026-09-12'")
    window = load()
    assert window["status"] == "partial"
    html, _ = render_event_window(window)
    assert 'data-market-status="unknown"' in html


def test_missing_sources_do_not_create_database(tmp_path):
    db = tmp_path / "nonexistent.db"
    window = load_event_window(tmp_path / "no.yaml", db, "2026-09-07")
    assert not db.exists()
    assert window["status"] == "partial"
    html, ops = render_event_window(window)
    assert GAP in html and GAP in ops


def test_compact_selection_counts_and_html_escaping(source):
    payload, load, _, _ = source
    seed = payload["events"][0]
    payload["events"] = [{**seed, "event": f"event{i}<script>"} for i in range(5)]
    payload["receipt"]["source_url"] = 'javascript:alert(1)'
    html, _ = render_event_window(load(payload))
    assert "另2项" in html
    assert "&lt;script&gt;" in html and "<script>" not in html
    assert "javascript:" not in html


def test_source_full_empty_is_explicit_source_scope(source):
    payload, load, _, _ = source
    payload["events"] = []
    html, ops = render_event_window(load(payload))
    assert "共0项" in html
    assert "不涵盖全部行业展会" in html
    assert "未来7个自然日无影响" not in html
    assert not ops


def test_current_empty_snapshot_excludes_cancelled_historical_entries(source):
    payload, load, _, _ = source
    payload["events"][0]["fetched_at"] = "2026-09-06T23:00:00+08:00"
    payload["snapshot_events"] = []
    window = load(payload)
    assert window["status"] == "complete"
    assert window["events"] == []


def test_ops_gap_first_does_not_remove_following_semicolon_limits():
    html = '<section id="ops"><p>[事实] ' + GAP + '；ETF仅覆盖143/344；两融源过期。</p></section>'
    result = refresh_event_ops(html, "")
    assert GAP not in result
    assert "ETF仅覆盖143/344" in result
    assert "两融源过期" in result


def test_replacement_and_ops_preserve_unrelated_evidence(source):
    _, load, _, _ = source
    html, ops = render_event_window(load())
    chunks = '<section id="s5">保持其他章节</section><section id="s6"><h2>⑥节点</h2><p data-event-window="verdict">旧事件</p></section>'
    replaced = replace_event_window(chunks, html)
    assert "保持其他章节" in replaced and "旧事件" not in replaced
    original = f'<section id="ops"><ul><li>[事实] 持仓缺失效条件。{GAP}：旧事件库06-11。</li><li>ETF覆盖不足</li></ul></section>'
    revised = refresh_event_ops(original, ops)
    assert "持仓缺失效条件" in revised and "ETF覆盖不足" in revised
    assert GAP not in revised and "06-11" not in revised


def test_rendered_event_contract_passes_official_parser(source):
    # 用正式解析器单独验证事件硬契约，不依赖其他18个报告模块的外部事实。
    root = Path(__file__).resolve().parents[2]
    path = root / ".agents/skills/daily-review/references/html-report-template/assemble_report.py"
    spec = importlib.util.spec_from_file_location("calendar_test_assembler", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    payload, load, _, _ = source
    for late in (False, True):
        data = copy.deepcopy(payload)
        if late:
            data["receipt"]["fetched_at"] = data["events"][0]["fetched_at"] = "2026-09-08T00:25:00+08:00"
        html, ops = render_event_window(load(data))
        parser = module._ReportParser()
        parser.feed(f'<article id="report-document"><section id="s6">{html}</section><section id="ops">{ops}</section></article>')
        from datetime import date
        parser._validate_event_window_contract(date(2026, 9, 7))
