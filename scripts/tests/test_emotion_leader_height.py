from __future__ import annotations

import json
import sqlite3
import hashlib

import pytest

from services.emotion_leader.height import current_height_from_payload, load_current_height, load_current_height_history


def _payload():
    return {"date": "2026-10-23", "raw_data": {"date": "2026-10-23", "limit_up": {
        "count": 3, "stocks": [
            {"code": "000001.SZ", "name": "甲公司", "limit_times": 6},
            {"code": "000002.SZ", "name": "ST乙", "limit_times": 9},
            {"code": "000003.SZ", "name": "丙公司", "limit_times": 1},
        ],
    }, "limit_down": {"error": "unavailable"}}}


def test_current_height_is_independent_of_history_and_down_limit_failures():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE daily_market (date TEXT, raw_data TEXT)")
    conn.execute("INSERT INTO daily_market VALUES (?, ?)", ("2026-10-23", json.dumps(_payload())))
    fact = load_current_height(conn, "2026-10-23")
    assert fact["source_status"] == "complete"
    assert fact["current_max_height"] == 6
    assert fact["eligible_count"] == 1


@pytest.mark.parametrize("mutation", [
    lambda p: p.update(date="2026-10-22"),
    lambda p: p["raw_data"].update(date="2026-10-22"),
    lambda p: p["raw_data"]["limit_up"].update(error="timeout"),
    lambda p: p["raw_data"]["limit_up"].update(status="partial"),
    lambda p: p["raw_data"]["limit_up"].update(count=2),
    lambda p: p["raw_data"]["limit_up"]["stocks"][0].update(limit_times=True),
    lambda p: p["raw_data"]["limit_up"]["stocks"][0].update(limit_times=101),
    lambda p: p["raw_data"]["limit_up"]["stocks"][1].update(code="000001.SZ"),
    lambda p: p["raw_data"]["limit_up"]["stocks"][0].update(trade_date="20261022"),
    lambda p: p["raw_data"]["limit_up"]["stocks"][0].update(ts_code="000002.SZ"),
])
def test_current_height_rejects_invalid_or_conflicting_fact(mutation):
    payload = _payload()
    mutation(payload)
    fact = current_height_from_payload(payload, "2026-10-23")
    assert fact["source_status"] == "source_failed"
    assert fact["current_max_height"] is None


def test_current_height_distinguishes_confirmed_zero_from_missing():
    payload = _payload()
    payload["raw_data"]["limit_up"] = {"stocks": [], "count": 0}
    assert current_height_from_payload(payload, "2026-10-23")["current_max_height"] == 0
    assert current_height_from_payload(None, "2026-10-23")["current_max_height"] is None
    del payload["date"]
    del payload["raw_data"]["date"]
    assert current_height_from_payload(payload, "2026-10-23")["current_max_height"] is None


@pytest.mark.parametrize("status", ["missing-data", "missing_data", "skipped", None, "", "unknown", {}, []])
def test_current_height_rejects_non_success_status_even_when_stocks_empty(status):
    payload = _payload()
    payload["raw_data"]["limit_up"] = {"status": status, "stocks": [], "count": 0}
    result = current_height_from_payload(payload, "2026-10-23")
    assert result["source_status"] == "source_failed"
    assert result["current_max_height"] is None


@pytest.mark.parametrize("status", ["ok", "success", "complete", "empty"])
def test_current_height_accepts_explicit_successful_empty_sample(status):
    payload = _payload()
    payload["raw_data"]["limit_up"] = {"status": status, "stocks": [], "count": 0}
    assert current_height_from_payload(payload, "2026-10-23")["current_max_height"] == 0


def test_current_height_rejects_empty_status_with_nonempty_rows():
    payload = _payload()
    payload["raw_data"]["limit_up"]["status"] = "empty"
    assert current_height_from_payload(payload, "2026-10-23")["current_max_height"] is None


def _recovery(tmp_path):
    proof = {"status": "complete", "endpoint": "limit_list_d", "source": "tushare.xyz",
             "source_date": "2026-10-23", "params": {"trade_date": "20261023", "limit_type": "U"},
             "input_by": "USER", "retrieved_at": "2026-10-26T20:00:00+08:00",
             "pages": [{"offset": 0, "rows": 1}],
             "rows": [{"ts_code": "000001.SZ", "name": "甲公司", "limit_times": 5,
                       "trade_date": "20261023", "limit": "U"}]}
    return proof


def _write_recovery(tmp_path, proof):
    path = tmp_path / "limit_list_d-2026-10-23-U.json"
    path.write_text(json.dumps(proof))
    path.with_suffix(".sha256").write_text(hashlib.sha256(path.read_bytes()).hexdigest())
    return path


def test_recovered_height_validates_receipt_and_preserves_original_priority(tmp_path):
    proof = _recovery(tmp_path)
    path = _write_recovery(tmp_path, proof)
    fact = load_current_height_history(tmp_path / "daily", tmp_path, "2026-10-23")
    assert fact["current_max_height"] == 5
    assert fact["recovered_at"] == proof["retrieved_at"]
    path.write_text(path.read_text() + " ")
    assert load_current_height_history(tmp_path / "daily", tmp_path, "2026-10-23")["current_max_height"] is None
    day = tmp_path / "daily" / "2026-10-23"
    day.mkdir(parents=True)
    (day / "post-market.yaml").write_text(json.dumps(_payload()))
    original = load_current_height_history(tmp_path / "daily", tmp_path, "2026-10-23")
    assert original["current_max_height"] == 6
    assert "recovered_at" not in original


@pytest.mark.parametrize("mutation", [
    lambda p: p.update(source_date="2026-10-22"),
    lambda p: p.update(status="partial"),
    lambda p: p.update(retrieved_at="2026-10-26T20:00:00"),
    lambda p: p["params"].update(limit_type="D"),
    lambda p: p["rows"][0].update(trade_date="20261022"),
    lambda p: p["rows"][0].update(limit="D"),
    lambda p: p["rows"][0].update(code="000002.SZ"),
    lambda p: p["pages"][0].update(rows=2000),
    lambda p: p["pages"][0].update(offset=2000),
    lambda p: p["pages"][0].update(offset=False),
    lambda p: p["rows"].append(dict(p["rows"][0])),
])
def test_height_recovery_rejects_cross_date_partial_or_incomplete_evidence(tmp_path, mutation):
    proof = _recovery(tmp_path)
    mutation(proof)
    _write_recovery(tmp_path, proof)
    assert load_current_height_history(tmp_path / "daily", tmp_path, "2026-10-23")["current_max_height"] is None
