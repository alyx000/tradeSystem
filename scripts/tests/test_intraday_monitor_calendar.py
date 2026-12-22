"""只使用临时库、离线日历与临时登记簿。"""
import argparse
import json
import sqlite3
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from cli import intraday_monitor as cli
from providers.base import DataResult
from services.intraday_monitor.catalog import manage_rule
from services.intraday_monitor.calendar_sync import sync_calendar


NOW = datetime(2026, 12, 22, 22)


@pytest.fixture
def setup_calendar(tmp_path):
    db = tmp_path / "calendar.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE trade_calendar(date TEXT PRIMARY KEY, is_open INTEGER, exchange TEXT)")
        for i in range(9):
            day = date(2026, 12, 23) + timedelta(days=i)
            conn.execute("INSERT INTO trade_calendar VALUES (?, ?, 'SSE')", (str(day), int(day.weekday() < 5)))
    rows = []
    prev = "20261231"
    for i in range(365):
        day = date(2027, 1, 1) + timedelta(days=i)
        opened = i > 0 and day.weekday() < 5 and not date(2027, 2, 5) <= day <= date(2027, 2, 14)
        rows.append(dict(exchange="SSE", cal_date=day.strftime("%Y%m%d"),
                         is_open=int(opened), pretrade_date=prev))
        if opened:
            prev = rows[-1]["cal_date"]
    provider = SimpleNamespace(initialize=lambda: True, get_trade_calendar=lambda d:
                               DataResult(rows[::-1], "tushare:trade_cal"))
    return rows, dict(db_path=db, input_by="USER", year=2027, provider=provider, now=NOW)


def count(db):
    with sqlite3.connect(db) as conn:
        return conn.execute("SELECT count(*) FROM trade_calendar WHERE date >= '2027-01-01'").fetchone()[0]


def test_real_rule_window_and_retry(setup_calendar, tmp_path):
    _, opts = setup_calendar
    rule = dict(input_by="USER", now=NOW, db_path=opts["db_path"], path=tmp_path / "book.json")
    created = manage_rule("add", code="688435.SH", name="英方软件", direction="above",
                          threshold=39.36, days=7, **rule)
    assert created["valid_until"] == "2026-12-31"
    extend = dict(rule_id=created["rule_id"], expected_until="2026-12-31", days=3, **rule)
    assert "2027-01-01" in manage_rule("extend", **extend)["error"]
    assert sync_calendar(**opts, dry_run=True)["missing"] == 365
    assert count(opts["db_path"]) == 0
    assert sync_calendar(**opts)["inserted"] == 365
    assert sync_calendar(**opts)["inserted"] == 0
    assert count(opts["db_path"]) == 365
    result = manage_rule("extend", **extend)
    assert (result["valid_from"], result["valid_until"]) == ("2026-12-23", "2027-01-06")
    assert manage_rule("extend", **extend)["status"] == "error"


@pytest.mark.parametrize("bad", ["missing", "duplicate", "exchange", "flag", "day", "previous", "failed"])
def test_bad_reply_never_commits(setup_calendar, bad):
    rows, opts = setup_calendar
    if bad == "missing":
        rows.pop()
    elif bad == "duplicate":
        rows.append(rows[0])
    elif bad == "failed":
        opts["provider"].initialize = lambda: False
    else:
        rows[2].update({"exchange": dict(exchange="SZSE"), "flag": dict(is_open=None),
                        "day": dict(cal_date="20270230"), "previous": dict(pretrade_date="20270102")}[bad])
    assert sync_calendar(**opts)["status"] == "error"
    assert count(opts["db_path"]) == 0


def test_consistently_wrong_year_boundary(setup_calendar):
    rows, opts = setup_calendar
    for row in rows[:4]:
        row["pretrade_date"] = "20261230"
    assert "上年日历冲突" in sync_calendar(**opts)["error"]
    assert count(opts["db_path"]) == 0


@pytest.mark.parametrize("failure", ["conflict", "rollback", "partial"])
def test_atomic_insert_only(setup_calendar, failure):
    _, opts = setup_calendar
    with sqlite3.connect(opts["db_path"]) as conn:
        conn.execute("INSERT INTO trade_calendar VALUES ('2027-01-01', ?, 'SSE')", (int(failure == "conflict"),))
        if failure == "rollback":
            conn.execute("""CREATE TRIGGER fail BEFORE INSERT ON trade_calendar WHEN NEW.date='2027-02-01'
                            BEGIN SELECT RAISE(ABORT,'test'); END""")
    result = sync_calendar(**opts)
    if failure == "partial":
        assert result["inserted"] == 364
    else:
        assert result["status"] == "error"
        assert count(opts["db_path"]) == 1


def test_cli_audit_and_preview(monkeypatch, capsys):
    parser = argparse.ArgumentParser()
    cli.register_subparser(parser.add_subparsers())
    argv = ["intraday-monitor", "sync-calendar", "--year", "2027", "--json", "--dry-run"]
    with pytest.raises(SystemExit):
        parser.parse_args(argv)
    def fake(**kwargs):
        assert kwargs["year"] == 2027 and kwargs["input_by"] == "USER" and kwargs["dry_run"]
        return {"status": "preview"}
    monkeypatch.setattr("services.intraday_monitor.calendar_sync.sync_calendar", fake)
    assert cli.handle_command({}, parser.parse_args(argv + ["--input-by", "USER"])) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "preview"
