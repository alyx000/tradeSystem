"""规则推算、顺延、倒计时及缺口展示的业务边界。"""
import sqlite3
from datetime import date, timedelta

import pytest

from services.index_futures_delivery import GAP, load_delivery_window, render_delivery_window


@pytest.fixture
def calendar(tmp_path):
    path = tmp_path / "calendar.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE trade_calendar(date TEXT, is_open INTEGER, exchange TEXT)")
        start = date(2026, 1, 1)
        conn.executemany("INSERT INTO trade_calendar VALUES (?,?,?)", [
            ((start + timedelta(days=n)).isoformat(), int((start + timedelta(days=n)).weekday() < 5), "SSE")
            for n in range(410)
        ])
    return path


@pytest.mark.parametrize("day,expiry,remaining,near,month", [
    ("2026-09-10", "2026-09-18", 6, False, "2609"),
    ("2026-09-11", "2026-09-18", 5, True, "2609"),
    ("2026-09-13", "2026-09-18", 5, True, "2609"),
    ("2026-09-16", "2026-09-18", 2, True, "2609"),
    ("2026-09-18", "2026-09-18", 0, True, "2609"),
    ("2026-09-19", "2026-10-16", 20, False, "2610"),
    ("2026-12-19", "2027-01-15", 20, False, "2701"),
    ("2026-05-14", "2026-05-15", 1, True, "2605"),
    ("2026-08-20", "2026-08-21", 1, True, "2608"),
])
def test_next_delivery_and_reminder_boundary(calendar, day, expiry, remaining, near, month):
    before = calendar.read_bytes()
    window = load_delivery_window(calendar, day)
    assert window["status"] == "complete"
    assert window["delivery_date"] == expiry
    assert window["remaining_open_days"] == remaining
    assert window["near"] is near
    assert window["contract_month"] == month
    assert calendar.read_bytes() == before


def test_holiday_rolls_forward_without_losing_contract_month(calendar):
    with sqlite3.connect(calendar) as conn:
        conn.execute("UPDATE trade_calendar SET is_open=0 WHERE date BETWEEN '2026-09-18' AND '2026-09-21'")
    window = load_delivery_window(calendar, "2026-09-19")
    assert window["delivery_date"] == "2026-09-22"
    assert window["remaining_open_days"] == 1
    html, brief, ops = render_delivery_window(window, "2026-09-19")
    assert "顺延" in html and "IF2609" in html
    assert "2026-09-22" in brief and not ops


@pytest.mark.parametrize("mutation", [
    "DELETE FROM trade_calendar WHERE date='2026-09-17'",
    "DELETE FROM trade_calendar WHERE date='2026-09-12'",
    "DELETE FROM trade_calendar WHERE date='2026-09-18'",
    "UPDATE trade_calendar SET is_open=2 WHERE date='2026-09-17'",
    "UPDATE trade_calendar SET exchange='SZSE' WHERE date='2026-09-17'",
    "INSERT INTO trade_calendar VALUES ('2026-09-17',1,'SSE')",
])
def test_missing_invalid_duplicate_calendar_never_becomes_zero_or_none(calendar, mutation):
    with sqlite3.connect(calendar) as conn:
        conn.execute(mutation)
    window = load_delivery_window(calendar, "2026-09-11")
    assert window["status"] == "missing-data"
    assert window["remaining_open_days"] is None
    html, brief, ops = render_delivery_window(window, "2026-09-11")
    assert 'data-index-futures-delivery="missing-data"' in html
    assert not brief and GAP in ops


def test_missing_day_in_postponement_cannot_skip_to_next_known_open(calendar):
    with sqlite3.connect(calendar) as conn:
        conn.execute("UPDATE trade_calendar SET is_open=0 WHERE date='2026-09-18'")
        conn.execute("DELETE FROM trade_calendar WHERE date='2026-09-20'")
    assert load_delivery_window(calendar, "2026-09-18")["status"] == "missing-data"


def test_missing_database_not_created(tmp_path):
    path = tmp_path / "missing.db"
    assert load_delivery_window(path, "2026-09-16")["status"] == "missing-data"
    assert not path.exists()


def test_near_render_is_visible_and_exposes_rule_proxy_notice_boundary(calendar):
    html, brief, ops = render_delivery_window(load_delivery_window(calendar, "2026-09-16"), "2026-09-16")
    assert 'data-index-futures-delivery="v1"' in html
    assert "<details" not in html
    assert "还有 2 个交易日" in html and "还有 2 个交易日" in brief
    assert all(code + "2609" in html for code in ("IF", "IH", "IC", "IM"))
    assert "SSE" in html and "尚未核验当月交割公告" in html
    assert "不预设涨跌方向" in html and "www.cffex.com.cn" in html and not ops


def test_far_render_has_no_attention_banner(calendar):
    html, brief, ops = render_delivery_window(load_delivery_window(calendar, "2026-09-10"), "2026-09-10")
    assert 'data-index-futures-delivery="none"' in html
    assert not brief and not ops


def test_wrong_report_date_is_missing(calendar):
    window = load_delivery_window(calendar, "2026-09-16")
    html, brief, ops = render_delivery_window(window, "2026-09-17")
    assert 'data-index-futures-delivery="missing-data"' in html
    assert not brief and GAP in ops
