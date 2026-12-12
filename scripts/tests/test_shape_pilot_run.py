import json
import sqlite3
from datetime import date, datetime, timedelta
from unittest.mock import Mock

import pytest
from services.shape_pilot import pilot as p
from services.shape_pilot import report, review

from .test_shape_pilot_review import candidate

NOW = datetime(2026, 12, 14, 22, 52, tzinfo=p.TZ)


def batch(n=2):
    rows = [dict(candidate(), code=f"{i + 1:06d}.SZ") for i in range(n)]
    return {
        "date": "2026-12-14",
        "previous": "2026-12-11",
        "ordinal": 1,
        "rows": rows,
        "sources": {"wave": {"status": "complete", "selected": n, "unknown": 0}},
    }


def payload():
    text = json.dumps({"verdict": "成立", "reason": review.REASONS["wave"]["成立"][0], "witness": -5})
    return {
        "status": "completed",
        "model": review.MODEL,
        "usage": {
            "input_tokens": 2000,
            "output_tokens": 200,
            "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
        },
        "output": [
            {"type": "message", "status": "completed", "content": [{"type": "output_text", "text": text}]}
        ],
    }


@pytest.fixture
def transport(monkeypatch):
    monkeypatch.setattr(p, "now", lambda: NOW)
    monkeypatch.setenv("OPENAI_API_KEY", "fake-only")
    mock = Mock(return_value=payload())
    monkeypatch.setattr(review, "request", mock)
    return mock


def test_ledger_charges_once_before_call_and_stores_only_allowed_fields(tmp_path, transport):
    def respond(prompt, timeout):
        saved = p.load_batches(tmp_path)[0]
        assert p.budget([saved], "2026-12")["reserved"] == review.reserve(prompt)
        assert 0 < timeout <= 60 and "600000" not in prompt
        return payload()

    transport.side_effect = respond
    result = p.process(tmp_path, batch(), "scheduled", "launchd")
    assert len(result["rows"]) == 2 and result["status"] == "complete"
    assert "fake-only" not in str(result) and "_bars" not in str(result)
    assert p.process(tmp_path, batch(), "scheduled", "launchd") == result
    assert transport.call_count == 2
    assert p.budget(p.load_batches(tmp_path), "2026-12") == {"metered": 48000, "reserved": 0}
    assert p.budget([result], "2027-01") == {"metered": 0, "reserved": 0}


def test_no_charge_after_failure_or_exhaustion(tmp_path, transport, monkeypatch):
    transport.side_effect = TimeoutError("secret-upstream")
    result = p.process(tmp_path, batch(), "scheduled", "launchd")
    assert result["status"] == "partial" and "secret-upstream" not in str(result)
    assert p.budget([result], "2026-12")["reserved"] > 0
    assert [r["status"] for r in result["rows"]] == ["source_failed", "not_run"]
    monkeypatch.setattr(review, "MONTHLY_MICRO_USD", 10)
    result = p.process(tmp_path, dict(batch(), date="2026-12-11"), "sample", "USER")
    assert result["rows"][0]["status"] == "not_run" and transport.call_count == 1


def test_wrong_model_or_suspect_usage_never_approved(tmp_path, transport):
    transport.return_value = dict(payload(), model="other", usage=None)
    result = p.process(tmp_path, batch(1), "scheduled", "launchd")
    assert p.budget([result], "2026-12")["reserved"] and result["rows"][0]["status"] == "source_failed"


def test_crash_does_not_rebill_or_drop_reservation(tmp_path, transport):
    transport.side_effect = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        p.process(tmp_path, batch(1), "scheduled", "launchd")
    existing = p.process(tmp_path, batch(1), "scheduled", "launchd")
    assert transport.call_count == 1 and p.budget([existing], "2026-12")["reserved"]
    assert existing["status"] == "partial"
    file = tmp_path / "scheduled" / "2026-12-14" / "report.json"
    file.write_text(file.read_text().replace("000001.SZ", "000008.SZ"))
    with pytest.raises(ValueError):
        p.load_batches(tmp_path)


def test_calendar_does_not_infer_weekdays_or_skip_missing_days():
    conn = sqlite3.connect(":memory:")
    conn.execute("create table trade_calendar (date text, is_open int, exchange text)")
    start = date(2026, 12, 14)
    dates = [start + timedelta(days=i) for i in range(-175, 48)]
    conn.executemany(
        "insert into trade_calendar values (?, ?, 'SSE')",
        [(d.isoformat(), int(d.weekday() < 5 and d.day != 16)) for d in dates],
    )
    assert p.calendar(conn, "2026-12-14", True)[1] == 1
    assert p.calendar(conn, "2026-12-16", True) == ([], None)
    assert p.calendar(conn, "2026-12-17", True)[1] == 3
    assert p.calendar(conn, "2027-01-29", True) == ([], None)
    conn.execute("delete from trade_calendar where date='2026-12-12'")
    with pytest.raises(ValueError):
        p.calendar(conn, "2026-12-17", True)


@pytest.mark.parametrize("bad", [None, 0, 21, True, "1"])
def test_invalid_day_ordinal_blocks_charges(tmp_path, transport, bad):
    with pytest.raises(ValueError):
        p.process(tmp_path, dict(batch(), ordinal=bad), "scheduled", "launchd")
    transport.assert_not_called()


def test_incomplete_response_records_usage_but_wrong_model_holds_full_amount(tmp_path, transport):
    transport.side_effect = [dict(payload(), status="incomplete"), dict(payload(), model="other")]
    result = p.process(tmp_path, batch(3), "scheduled", "launchd")
    assert [r["status"] for r in result["rows"]] == ["source_failed", "source_failed", "not_run"]
    assert p.budget([result], "2026-12") == {"metered": 24000, "reserved": result["rows"][1]["hold"]}
    assert "usage" not in result["rows"][1]


def test_shared_monthly_billing_and_one_off_sample(tmp_path, transport, monkeypatch):
    sample = dict(batch(), date="2026-12-11", ordinal=None)
    sample["rows"].extend([candidate("range"), candidate("A"), candidate("B")])
    saved = p.process(tmp_path, sample, "sample", "USER")
    assert transport.call_count == 3
    assert sum(r.get("sample_skip", False) for r in saved["rows"]) == 2
    assert p.process(tmp_path, sample, "sample", "USER") == saved
    with pytest.raises(ValueError):
        p.process(tmp_path, dict(sample, date="2026-12-10"), "sample", "USER")
    hold = review.reserve(review.prepare(candidate())[0])
    monkeypatch.setattr(review, "MONTHLY_MICRO_USD", 3 * 24000 + hold - 1)
    skipped = p.process(tmp_path, batch(), "scheduled", "launchd")
    assert all(r["status"] == "not_run" for r in skipped["rows"])
    assert transport.call_count == 3
    monkeypatch.setattr(p, "now", lambda: NOW.replace(year=2027, month=1, day=5))
    following = p.process(tmp_path, dict(batch(1), date="2027-01-05", ordinal=16), "scheduled", "launchd")
    assert following["status"] == "complete" and transport.call_count == 4
    assert p.budget(p.load_batches(tmp_path), "2027-01") == {"metered": 24000, "reserved": 0}
    summary = report.summary(p.load_batches(tmp_path))
    assert summary["monthly_usd"] == {
        "2026-12": {"metered": 0.072, "reserved": 0},
        "2027-01": {"metered": 0.024, "reserved": 0},
    }


def test_missing_key_and_lock_held_never_bill(tmp_path, transport, monkeypatch):
    with p.locked(tmp_path), pytest.raises(BlockingIOError):
        p.process(tmp_path, batch(), "scheduled", "launchd")
    monkeypatch.delenv("OPENAI_API_KEY")
    result = p.process(tmp_path, batch(), "scheduled", "launchd")
    assert result["status"] == "partial"
    assert all("密钥" in r["reason"] and "hold" not in r for r in result["rows"])
    transport.assert_not_called()


def test_expired_total_time_stops_more_requests(tmp_path, transport, monkeypatch):
    times = iter([0, 0, p.MAX_SECONDS + 1])
    monkeypatch.setattr(p, "monotonic", lambda: next(times))
    result = p.process(tmp_path, batch(), "scheduled", "launchd")
    assert transport.call_count == 1 and result["rows"][-1]["status"] == "not_run"
