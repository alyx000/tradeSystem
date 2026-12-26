"""周线来源只读隔离库与本地临时归档。"""

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import date, timedelta

import pandas as pd
import pytest
from services.course_0323 import weekly_sources as ws

from .test_course_0323_weekly_rules import daily


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:")) as c:
        c.row_factory = sqlite3.Row
        c.executescript("""
        CREATE TABLE trade_calendar(exchange,date,is_open);
        CREATE TABLE weekly_dip_bar_manifests(trade_date,status,certified_at);
        CREATE TABLE weekly_dip_daily_bars(ts_code,trade_date,open,high,low,close,vol,amount,adj_factor,updated_at);
        """)
        mon = date(2025, 10, 6)
        for i in range(420):
            d = mon + timedelta(days=i)
            c.execute("INSERT INTO trade_calendar VALUES('SSE',?,?)", (d.isoformat(), int(d.weekday() < 5)))
        yield c


def test_holiday_early_close_and_calendar_gap(db):
    db.execute(
        "UPDATE trade_calendar SET is_open=0 WHERE date='2026-11-20' OR date BETWEEN '2026-11-02' AND '2026-11-08'"
    )
    weeks, end = ws.calendar(db, "2026-11-19", 2)
    assert len(weeks) == 53 and end == "2026-11-19"
    assert weeks[-1][-1] == end and weeks[-2][-1] == "2026-11-13" and weeks[-3][-1] == "2026-10-30"
    assert ws.calendar(db, "2026-11-20", 1)[0] == []
    part, finish = ws.calendar(db, "2026-11-18", 1)
    assert finish == end and part[-1][-1] == "2026-11-18"
    db.execute("DELETE FROM trade_calendar WHERE date='2026-11-21'")
    with pytest.raises(ValueError):
        ws.calendar(db, "2026-11-18", 1)


@pytest.fixture
def sample(db, tmp_path):
    rows = [{**r, "ts_code": "600001.SH", "adj_factor": 1.0} for r in daily()]
    dates = [x["trade_date"] for x in rows]
    rows[0]["adj_factor"] = 0.5
    for bar in rows[:64]:
        db.execute(
            "INSERT INTO weekly_dip_bar_manifests VALUES(?,'certified',?)",
            (bar["trade_date"], bar["trade_date"] + " 11:00:00"),
        )
        db.execute(
            "INSERT INTO weekly_dip_daily_bars VALUES(:ts_code,:trade_date,:open,:high,:low,:close,:vol,:amount,:adj_factor,:trade_date || ' 10:30:00')",
            bar,
        )
    return dates, rows


def save(tmp_path, rows, day):
    folder = tmp_path / "volume-buildup" / "runs" / day
    (folder / "cache").mkdir(parents=True, exist_ok=True)
    f = folder / "cache" / "daily.pkl"
    pd.DataFrame(rows).to_pickle(f)
    manifest = {
        "date": day,
        "run_date": day,
        "status": "partial",
        "coverage": {
            "start": rows[0]["trade_date"],
            "end": day,
            "total_rows": len(rows),
            "open_days": len({r["trade_date"] for r in rows}),
            "target_rows": sum(r["trade_date"] == day for r in rows),
        },
        "source_sha256": {str(f.resolve()): hashlib.sha256(f.read_bytes()).hexdigest()},
    }
    (folder / "report.json").write_text(json.dumps(manifest))
    return f


def test_adjust_and_verify(db, tmp_path, sample):
    dates, rows = sample
    p = save(tmp_path, rows[40:], dates[-1])
    data, receipt = ws.history(db, tmp_path, dates, ["600001.SH"])
    adjusted, common, _ = ws.join_rows(dates, "600001.SH", data)
    assert adjusted[0]["high"] == rows[0]["high"] * 0.5 and adjusted[-1]["close"] == 11
    assert common == 24 and receipt["older"]["sha256"]
    p.write_bytes(b"damaged")
    with pytest.raises(ValueError):
        ws.history(db, tmp_path, dates, ["600001.SH"])


def test_local_time_and_changed_after_certification(db, tmp_path, sample, monkeypatch):
    dates, rows = sample
    from .test_course_0323_sources import clock

    monkeypatch.setattr(ws.sources, "shanghai_now", lambda: clock("19:00", dates[-1]))
    db.execute("UPDATE weekly_dip_bar_manifests SET certified_at=?", (dates[-1] + " 18:00:00",))
    save(tmp_path, rows[40:], dates[-1])
    data, _ = ws.history(db, tmp_path, dates, ["600001.SH"])
    assert ws.join_rows(dates, "600001.SH", data)[1] == 24
    db.execute(
        "UPDATE weekly_dip_daily_bars SET updated_at=? WHERE trade_date=?",
        (dates[-1] + " 18:00:01", dates[4]),
    )
    data, _ = ws.history(db, tmp_path, dates, ["600001.SH"])
    with pytest.raises(ValueError, match="缺 1 个开放日"):
        ws.join_rows(dates, "600001.SH", data)


def test_fallback_to_earlier_archived_window(db, tmp_path, sample):
    dates, rows = sample
    db.execute("DELETE FROM weekly_dip_bar_manifests")
    save(tmp_path, rows[40:], dates[-1])
    save(tmp_path, rows[:46], dates[45])
    data, receipt = ws.history(db, tmp_path, dates, ["600001.SH"])
    assert receipt["older"]["end"] == dates[45]
    assert ws.join_rows(dates, "600001.SH", data)[1] == 6


@pytest.mark.parametrize("field", ["close", "vol", "adj_factor", "amount"])
def test_conflict_never_silently_overridden(db, tmp_path, sample, field):
    dates, rows = sample
    rows[41][field] += 0.02
    save(tmp_path, rows[40:], dates[-1])
    data, _ = ws.history(db, tmp_path, dates, ["600001.SH"])
    with pytest.raises(ValueError, match="冲突"):
        ws.join_rows(dates, "600001.SH", data)


@pytest.mark.parametrize("issue", ["missing", "duplicate", "factor", "future", "uncertified"])
def test_missing_and_duplicate(db, tmp_path, sample, issue):
    dates, rows = sample
    if issue == "missing":
        del rows[48]
    if issue == "duplicate":
        rows.insert(48, rows[48])
    if issue == "factor":
        rows[78]["adj_factor"] = 0
    if issue == "future":
        db.execute("UPDATE weekly_dip_bar_manifests SET certified_at='2026-12-30 18:30:00'")
    if issue == "uncertified":
        db.execute("UPDATE weekly_dip_bar_manifests SET status='partial' WHERE trade_date=?", (dates[5],))
    save(tmp_path, rows[40:], dates[-1])
    with pytest.raises(ValueError):
        data, _ = ws.history(db, tmp_path, dates, ["600001.SH"])
        ws.join_rows(dates, "600001.SH", data)
