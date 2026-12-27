"""两融历史和风险观察只读同日及此前的快照。"""
from datetime import date, timedelta
import json
import sqlite3

import pytest

from db.schema import init_schema
from services.margin_index_correlation import repo, web_payload
from services.market_timing import limit_down, web_payload as timing

DAYS = [(date(2026, 5, 1) + timedelta(i)).isoformat() for i in range(100)
        if (date(2026, 5, 1) + timedelta(i)).weekday() < 5]
FULL = "BSE+SSE+SZSE"


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    init_schema(conn)
    for i in range(100):
        day = date(2026, 5, 1) + timedelta(i)
        conn.execute("INSERT INTO trade_calendar(date,is_open) VALUES (?,?)",
                     (day.isoformat(), int(day.weekday() < 5)))
    yield conn
    conn.close()


def save(conn, i, value, *, observed=None, scope=FULL):
    day = DAYS[i]
    actual = DAYS[i if observed is None else observed]
    repo.save(conn, {
        "date": day, "data_trade_date": actual, "windows": [5], "indices": [],
        "base_index": "000001.SH", "balance": {
            "total": {"latest_yi": value}, "sse": {"latest_yi": 50}},
        "meta": {"market_scope": scope, "analysis_trade_date": actual},
    })


def test_history_respects_both_dates_scope_and_null_gaps(db):
    save(db, 0, 100)
    save(db, 1, 101, scope="SSE+SZSE")
    save(db, 3, 103)
    save(db, 4, 92, observed=3, scope="SSE+SZSE")
    save(db, 5, 105, observed=4)
    save(db, 6, 999, observed=4)
    db.execute("PRAGMA query_only=ON")
    history = web_payload.build_daily_payload(db, DAYS[5])["balance_history"]
    assert history["status"] == "partial"
    assert [p["trade_date"] for p in history["series"]] == DAYS[:5]
    assert [p["total_yi"] for p in history["series"]] == [100, None, None, 103, 105]
    assert history["series"][3]["snapshot_date"] == DAYS[3]
    assert history["series"][3]["szse_yi"] is None
    assert history["covered"] == 3 and history["scope"] == FULL
    reduced = web_payload.build_daily_payload(db, DAYS[4])["balance_history"]
    assert reduced["scope"] == "SSE+SZSE"
    assert [p["total_yi"] for p in reduced["series"]] == [None, 101, None, 92]
    assert reduced["series"][-1]["snapshot_date"] == DAYS[4]


@pytest.mark.parametrize("actual,meta", [
    (DAYS[3], {}), (None, {}), ("2026-04-31", {}), (DAYS[2], []),
    (DAYS[2], {"analysis_trade_date": DAYS[3]}),
])
def test_invalid_cutoff_suppresses_the_entire_snapshot(db, actual, meta):
    save(db, 2, 123)
    db.execute("UPDATE margin_index_correlation_daily SET data_trade_date=?,meta_json=?",
               (actual, json.dumps(meta)))
    assert web_payload.build_daily_payload(db, DAYS[2]) == {
        "date": DAYS[2], "available": False, "status": "source_failed"}


def test_bad_calendar_never_projects_a_balance(db):
    save(db, 2, 123)
    db.execute("DELETE FROM trade_calendar WHERE date=?", (DAYS[2],))
    assert not web_payload.build_daily_payload(db, DAYS[2])["balance_history"]["available"]


def test_gap_and_corrupt_snapshots_do_not_produce_an_invented_curve(db):
    for i in range(6):
        save(db, i, 100)
    db.execute("UPDATE margin_index_correlation_daily SET balance_json='{' WHERE date=?", (DAYS[4],))
    db.execute("UPDATE margin_index_correlation_daily SET meta_json='[]' WHERE date=?", (DAYS[3],))
    db.execute("DELETE FROM trade_calendar WHERE date=?", (DAYS[1],))
    history = web_payload.build_daily_payload(db, DAYS[5])["balance_history"]
    assert [p["total_yi"] for p in history["series"]] == [100, None, None, 100]
    assert history["status"] == "partial"


def populate(db, monkeypatch):
    monkeypatch.setattr(limit_down, "archive_fact",
                        lambda conn, d: {"status": "verified", "count": 12, "trade_date": d})
    for i, day in enumerate(DAYS[:63]):
        save(db, i, 98 if i == 61 else 100, observed=i-1 if i else i)
        db.execute("INSERT INTO market_timing_signal(trade_date,index_code,close,market_amount_yi,ma_state_json) "
                   "VALUES (?,'000001.SH',100,?,?)",
                   (day, 60 if i == 61 else 100, json.dumps({"weekly": {"above": False, "dir": "down"}})))
        db.execute("INSERT INTO daily_market(date,seal_rate,highest_board) VALUES (?,?,?)",
                   (day, 60, 3 if i == 61 else 6))


def panel(db, i=61):
    return timing.build_daily_payload(db, DAYS[i])["risk_panel"]


def test_market_panel_distinguishes_reference_confirm_and_environment(db, monkeypatch):
    populate(db, monkeypatch)
    db.execute("PRAGMA query_only=ON")
    risk = panel(db)
    assert risk["status"] == "complete" and risk["alert"]["tier"] == "alarm"
    assert risk["alert"]["margin_asof_date"] == DAYS[60]
    assert risk["confirm"]["board_collapse"] is True
    assert risk["environment"] == "weak"
    assert risk["reference"]["volume_high_position"] is True
    assert panel(db, 60)["alert"]["tier"] == "normal"


def test_old_timing_table_retains_prices_without_optional_columns(db, monkeypatch):
    populate(db, monkeypatch)
    db.execute("ALTER TABLE market_timing_signal RENAME TO old_timing")
    db.execute("CREATE TABLE market_timing_signal AS SELECT trade_date,index_code,close FROM old_timing")
    db.execute("PRAGMA query_only=ON")
    risk = panel(db)
    assert risk["alert"]["tier"] == "alarm"
    assert risk["reference"]["volume_high_position"] is None
    assert timing.build_history_payload(db, 1)["series"][0]["resonance_count"] is None
    assert timing.build_daily_payload(db, DAYS[61])["resonance_count"] is None


@pytest.mark.parametrize("actual", [None, DAYS[62], "2026-06-31"])
def test_invalid_latest_disclosure_is_not_a_reporting_delay(db, monkeypatch, actual):
    populate(db, monkeypatch)
    db.execute("UPDATE margin_index_correlation_daily SET data_trade_date=? WHERE date=?", (actual, DAYS[61]))
    risk = panel(db)
    assert risk["alert"]["tier"] == "unknown" and risk["status"] == "partial"


@pytest.mark.parametrize("gap", ["scope", "calendar", "missing", "nonfinite", "latest", "late", "index"])
def test_panel_missing_observations_never_imply_normal(db, monkeypatch, gap):
    populate(db, monkeypatch)
    if gap == "scope":
        save(db, 59, 111, observed=58, scope="SSE+SZSE")
    elif gap == "missing":
        db.execute("DELETE FROM margin_index_correlation_daily WHERE date=?", (DAYS[59],))
    elif gap == "late":
        db.execute("DELETE FROM margin_index_correlation_daily WHERE date>=?", (DAYS[60],))
    elif gap == "nonfinite":
        save(db, 59, float("nan"), observed=58)
    elif gap == "latest":
        save(db, 61, float("nan"), observed=60)
    elif gap == "index":
        db.execute("UPDATE market_timing_signal SET close=NULL WHERE trade_date=?", (DAYS[58],))
    else:
        db.execute("DELETE FROM trade_calendar WHERE date=?", (DAYS[59],))
    risk = panel(db)
    assert risk["alert"]["tier"] == "unknown" and risk["status"] == "partial"


@pytest.mark.parametrize("block", [{"error": "failed"}, {"_status": "partial"},
                                    {"seal_rate_pct_ex_st": 75, "highest_board_ex_st": 7}])
def test_declared_failure_or_inconsistent_facts_disable_confirmation(db, monkeypatch, block):
    populate(db, monkeypatch)
    raw = {"date": DAYS[61], "raw_data": {"date": DAYS[61], "limit_up": block}}
    db.execute("UPDATE daily_market SET raw_data=?,seal_rate=32 WHERE date=?",
               (json.dumps(raw), DAYS[61]))
    risk = panel(db)
    assert risk["status"] == "partial"
    assert risk["confirm"]["seal_rate"] is None and risk["confirm"]["board_collapse"] is None


def test_panel_missing_confirmation_and_volume_are_not_false(db, monkeypatch):
    populate(db, monkeypatch)
    db.execute("UPDATE market_timing_signal SET market_amount_yi=NULL, ma_state_json='{}' WHERE trade_date=?",
               (DAYS[61],))
    db.execute("UPDATE daily_market SET highest_board=NULL WHERE date=?", (DAYS[60],))
    monkeypatch.setattr(limit_down, "archive_fact", lambda conn, d: {"status": "unknown", "count": None})
    risk = panel(db)
    assert risk["confirm"]["limit_down"] is None and risk["confirm"]["board_collapse"] is None
    assert risk["environment"] == "unknown"
    assert risk["alert"]["tier"] == "alarm" and risk["reference"]["volume_high_position"] is None
    assert risk["status"] == "partial"


@pytest.mark.parametrize("second", [None, 2])
def test_partial_rerun_keeps_disagreement_unknown_without_rewriting_signals(db, monkeypatch, second):
    populate(db, monkeypatch)
    day = DAYS[61]
    db.execute("UPDATE market_timing_signal SET resonance_count=0,advance=3051,decline=1270,"
               "amount_pctile_20d=0.5 WHERE trade_date=?", (day,))
    db.execute("INSERT INTO market_timing_signal(trade_date,index_code,close,market_amount_yi,"
               "resonance_count,amount_pctile_20d,advance,decline) VALUES (?,'399001.SZ',101,?,?,?,3051,?)",
               (day, second, second, 0.6 if second else None, second))
    original = list(db.execute("SELECT * FROM market_timing_signal WHERE trade_date=?", (day,)))
    db.execute("PRAGMA query_only=ON")
    out = timing.build_daily_payload(db, day)
    assert out["resonance_count"] is None and len(out["signals"]) == 2
    assert out["context"]["market_amount_yi"] is None
    assert out["context"]["advance"] is None and out["context"]["decline"] is None
    assert out["context"]["amount_pctile_20d"] is None
    assert out["risk_panel"]["reference"]["volume_high_position"] is None
    assert out["risk_panel"]["alert"]["tier"] == "alarm"
    history = timing.build_history_payload(db, 1, day)["series"][0]
    assert history["resonance_count"] is None and history["amount_pctile_20d"] is None
    assert list(db.execute("SELECT * FROM market_timing_signal WHERE trade_date=?", (day,))) == original


def test_consistent_zeroes_remain_known(db, monkeypatch):
    populate(db, monkeypatch)
    day = DAYS[61]
    db.execute("INSERT INTO market_timing_signal(trade_date,index_code,close) VALUES (?,'399001.SZ',102)", (day,))
    db.execute("UPDATE market_timing_signal SET resonance_count=0,advance=0,decline=4000,"
               "market_amount_yi=60,amount_pctile_20d=0.0 WHERE trade_date=?", (day,))
    db.execute("PRAGMA query_only=ON")
    out = timing.build_daily_payload(db, day)
    assert out["resonance_count"] == out["context"]["advance"] == 0
    assert out["context"]["amount_pctile_20d"] == 0 and out["context"]["decline"] == 4000
    assert timing.build_history_payload(db, 1, day)["series"][0]["resonance_count"] == 0


def test_only_conflicting_amount_is_hidden_and_rolls_out_of_volume_window(db, monkeypatch):
    populate(db, monkeypatch)
    day = DAYS[61]
    db.execute("UPDATE market_timing_signal SET amount_pctile_20d=0.1,limit_down_count=4 WHERE trade_date=?", (day,))
    db.execute("INSERT INTO market_timing_signal(trade_date,index_code,close,market_amount_yi,"
               "amount_pctile_20d,limit_down_count) VALUES (?,'399001.SZ',101,70,0.1,4)", (day,))
    out = timing.build_daily_payload(db, day)
    assert out["context"]["market_amount_yi"] is None
    assert out["context"]["amount_pctile_20d"] == 0.1
    assert out["context"]["recorded_limit_down"]["count"] == 4
    assert [s["close"] for s in out["signals"]] == [100, 101]
    assert timing.build_history_payload(db, 1, day)["series"][0]["amount_pctile_20d"] == 0.1
    for offset, expected in [(19, None), (20, True)]:
        db.execute("UPDATE market_timing_signal SET trade_date=? WHERE index_code='399001.SZ'",
                   (DAYS[61-offset],))
        assert panel(db)["reference"]["volume_high_position"] is expected
