"""成交额服务真实入口，临时账本和模拟钉钉。"""
import json
from copy import deepcopy
from decimal import Decimal

import pytest

from services.index_volume_monitor import rules
from services.index_volume_monitor.bar_archive import archive_fetched
from services.index_volume_monitor.service import run_index_volume
from services.index_volume_monitor.window_price import verified_window_change
from services.intraday_monitor.state import save_state
from .test_index_volume_monitor import CODE, bars, calendar, moment, setup


def quotes():
    result = []
    for row in bars(CODE, current="140"):
        stamp = row["trade_time"]
        opening = {"2026-11-04 09:35": "110", "2026-11-04 09:50": "90"}.get(stamp, "100")
        result.append({**row, "open": opening, "high": "115", "low": "88", "close": "99", "volume": "50"})
    return result


def own_events(result):
    return {e["period_minutes"]: e for e in result["evaluations"] if e["code"] == CODE}


def archive_quotes(kw, rows, hm="10:01"):
    archive_fetched(kw["report_root"] / "ohlcv-5m", {CODE: (rows, None)}, end=moment("10:00"),
                    previous="2026-11-03", captured_at=moment(hm).isoformat(), input_by="pytest")


def test_open_to_close_by_period_with_actual_acquisition_time(setup, monkeypatch):
    registry, _, kw = setup
    monkeypatch.setattr(rules, "DEFAULT_INDEX_VOLUME_RULES",
                        (rules.IndexVolumeRule("price", periods=(5, 15, 30), codes=(CODE,)),))
    registry.dirty[CODE] = quotes()
    times = iter([moment("10:02"), moment("10:03")])
    kw["clock"] = lambda: next(times)
    result = run_index_volume(registry, dry_run=True, **kw)
    events = own_events(result)
    assert {p: verified_window_change(e) for p, e in events.items()} == {5: -1, 15: 10, 30: -10}
    assert result["events"] == list(events.values()) and len(registry.calls) == 1
    for period, e in events.items():
        evidence = e["window_price"]
        assert len(evidence["bars"]) == period // 5
        assert e["captured_at"] == moment("10:02").isoformat()
        assert evidence["observed_at"] == moment("10:03").isoformat()
        assert all(b["origin"] == "live" and b["captured_at"] == evidence["observed_at"]
                   for b in evidence["bars"])


@pytest.mark.parametrize("change", ["missing", "bad_middle", "conflict", "future_only"])
def test_invalid_price_isolated_from_amount_event(setup, change):
    registry, _, kw = setup
    rows = quotes()
    middle = next(r for r in rows if r["trade_time"] == "2026-11-04 09:55")
    if change in ("future_only", "conflict"):
        archive_quotes(kw, rows, "10:04" if change == "future_only" else "10:01")
    if change in ("missing", "future_only"):
        for field in ("open", "high", "low", "close"):
            middle.pop(field)
    elif change == "bad_middle":
        middle["high"] = "0"
    else:
        middle["high"] = "116"
    registry.dirty[CODE] = rows
    result = run_index_volume(registry, dry_run=True, **kw)
    events = own_events(result)
    assert events[15]["matched"] and events[15]["window_price"]["status"] == "unavailable"
    assert verified_window_change(events[15]) is None and verified_window_change(events[5]) == -1


def test_archive_and_mixed_same_source_bars(setup):
    registry, _, kw = setup
    rows = quotes()
    archive_quotes(kw, rows)
    registry.failures.add(CODE)
    event = own_events(run_index_volume(registry, dry_run=True, **kw))[15]
    assert verified_window_change(event) == 10
    assert {b["origin"] for b in event["window_price"]["bars"]} == {"archive"}
    assert {b["captured_at"] for b in event["window_price"]["bars"]} == {moment("10:01").isoformat()}

    registry.failures.clear()
    registry.dirty[CODE] = [row for row in rows if row["trade_time"] != "2026-11-04 09:55"]
    event = own_events(run_index_volume(registry, dry_run=True, **kw))[15]
    assert verified_window_change(event) == 10
    assert [b["origin"] for b in event["window_price"]["bars"]] == ["live", "archive", "live"]
    assert event["data_origin"]["kind"] == "live_and_archive"


def test_existing_conflict_keeps_live_amount_but_suppresses_price(setup):
    registry, _, kw = setup
    rows = quotes()
    archive_quotes(kw, rows)
    changed = [dict(row, close="98") for row in rows if row["trade_time"] == "2026-11-04 09:55"]
    archive_quotes(kw, changed, "10:02")
    registry.dirty[CODE] = rows
    events = own_events(run_index_volume(registry, dry_run=True, **kw))
    assert events[15]["matched"] and not events[15].get("data_origin")
    assert verified_window_change(events[15]) is None and verified_window_change(events[5]) == -1


def test_archived_prices_are_labeled_separately_from_live_amounts(setup):
    registry, pusher, kw = setup
    rows = quotes()
    archive_quotes(kw, rows)
    registry.dirty[CODE] = [{key: value for key, value in row.items() if key not in ("open", "high", "low", "close")}
                            for row in rows]
    result = run_index_volume(registry, **kw)
    event = own_events(result)[15]
    assert result["pushed"] and "data_origin" not in event
    assert verified_window_change(event) == 10
    assert "含同源归档价格" in pusher.messages[0]["content"]


def test_price_evidence_revalidated_on_retry_and_missing_legacy_field_supported(setup):
    registry, pusher, kw = setup
    registry.dirty[CODE] = quotes()
    pusher.ok = False
    assert run_index_volume(registry, **kw)["status"] == "push_failed"
    state = json.loads(kw["state_path"].read_text())
    event = next(e for e in state["pending_events"] if e["code"] == CODE and e["period_minutes"] == 15)
    for key, value in (("amount", "900"), ("high", "1"), ("trade_time", "2026-11-03 09:55"),
                       ("captured_at", moment("10:04").isoformat()), ("origin", "other")):
        dirty = deepcopy(event)
        dirty["window_price"]["bars"][1][key] = value
        assert verified_window_change(dirty) is None
    assert verified_window_change(event) == Decimal("10")
    for index, pending in enumerate(state["pending_events"]):
        if index % 2:
            pending["window_price"] = {"status": "complete", "change_pct": "999"}
        else:
            pending.pop("window_price", None)
        assert verified_window_change(pending) is None
    save_state(kw["state_path"], state)
    pusher.ok = True
    assert run_index_volume(registry, **kw)["pushed"] and len(registry.calls) == 4
