import csv
from datetime import date, timedelta

import pytest

from db.connection import get_connection, get_readonly_connection
from db.schema import init_schema
from services.volume_concentration import capacity_repair, capacity_trend as ct, repo


@pytest.fixture
def archive_case(tmp_path):
    path = tmp_path / "trade.db"
    target = date(2026, 11, 26)
    day = target.isoformat()
    codes = [f"{i:06}.SZ" for i in range(1, 21)]
    conn = get_connection(path)
    init_schema(conn)
    natural_days = [target - timedelta(days=i) for i in range(90, -1, -1)]
    conn.executemany("INSERT INTO trade_calendar (date,is_open) VALUES (?,?)",
                     [(d.isoformat(), int(d.weekday() < 5)) for d in natural_days])
    record = dict(date=day, total_amount_billion=200,
                  stocks=[dict(code=code) for code in codes],
                  source={"other": {"status": "complete"}, ct.KEY: None},
                  gain_universe=[{"code": codes[0]}])
    repo.save_concentration(conn, record)
    rows = [(code, d.isoformat(), 10, 1) for code in codes for d in natural_days if d.weekday() < 5]
    yield path, conn, day, rows
    conn.close()


def _write_archive(path, rows):
    with path.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["ts_code", "trade_date", "close", "adj_factor"])
        writer.writerows(rows)


def test_archive_repair_preview_persists_only_capacity_and_is_idempotent(archive_case, tmp_path):
    path, conn, day, rows = archive_case
    archive = tmp_path / "verified.csv"
    _write_archive(archive, rows)
    before = repo.get_concentration(conn, day)
    read_only = get_readonly_connection(path)
    try:
        preview = capacity_repair.repair(read_only, day, archive, input_by="USER", persist=False)
    finally:
        read_only.close()
    assert preview["complete_count"] == 20
    assert repo.get_concentration(conn, day) == before
    repaired = capacity_repair.repair(conn, day, archive, input_by="USER", persist=True)
    after = repo.get_concentration(conn, day)
    assert ct.from_record(after, day) == repaired
    assert repaired["previous_capacity"]["status"] == "source_failed"
    assert repaired["audit"]["input_by"] == "USER"
    assert repaired["rows"][0]["quote_source"] == "archive:capacity-repair"
    assert after["source"]["other"] == before["source"]["other"]
    assert after["stocks"] == before["stocks"]
    assert after["gain_universe"] == before["gain_universe"]
    assert capacity_repair.repair(conn, day, archive, input_by="USER", persist=True) == repaired


def test_incomplete_old_universe_cannot_skip_repair(archive_case, tmp_path):
    _, conn, day, rows = archive_case
    archive = tmp_path / "verified.csv"
    _write_archive(archive, rows)
    preview = capacity_repair.repair(conn, day, archive, input_by="USER", persist=False)
    wrong_universe = {**preview, "rows": preview["rows"][:1], "complete_count": 1, "total_count": 1}
    with conn:
        repo.update_source(conn, day, {ct.KEY: wrong_universe})

    repaired = capacity_repair.repair(conn, day, archive, input_by="USER", persist=True)
    assert repaired["complete_count"] == 20
    assert repaired["previous_capacity"]["total_count"] == 1


@pytest.mark.parametrize("damage", ["duplicate", "future", "missing_today", "calendar_gap"])
def test_invalid_archive_preserves_original_snapshot(archive_case, tmp_path, damage):
    _, conn, day, rows = archive_case
    before = repo.get_concentration(conn, day)
    if damage == "duplicate":
        rows.append(rows[0])
    elif damage == "future":
        rows.append(("000001.SZ", "2026-11-27", 10, 1))
    elif damage == "missing_today":
        rows.pop()
    else:
        conn.execute("DELETE FROM trade_calendar WHERE date='2026-11-22'")
        conn.commit()
    archive = tmp_path / "invalid.csv"
    _write_archive(archive, rows)
    with pytest.raises(ValueError):
        capacity_repair.repair(conn, day, archive, input_by="USER", persist=True)
    assert repo.get_concentration(conn, day) == before
