"""独立按上一开放日回执核对分母；只用临时目录、日历和模拟推送。"""
import hashlib
import json
import sqlite3
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from services.index_volume_monitor.archive_fallback import ArchiveFallback
from services.index_volume_monitor.bar_archive import archive_fetched
from services.index_volume_monitor.core import compare_window, windows_at
from services.index_volume_monitor.fallback_coverage import fallback_observation, slot_observation
from services.index_volume_monitor.rules import INDEX_VOLUME_GROWTH, LEGACY_INDEX_VOLUME_GROWTH
from services.index_volume_monitor.service import run_index_volume
from services.intraday_monitor.state import save_state
from .test_index_volume_monitor import CODE, bars, calendar, moment, setup


DAY = "2026-11-03"
OLDER = "2026-11-02"


def baseline_receipt(options, hm="10:00", amount="100", period=5, modify=None, *,
                     rule=INDEX_VOLUME_GROWTH, older_amount="91", marked=False):
    end = moment(hm, DAY)
    started = end + timedelta(minutes=2)
    rows = []
    for day, value in ((DAY, amount), (OLDER, older_amount)):
        for minutes in range(0, period, 5):
            label = (end - timedelta(minutes=minutes)).strftime("%H:%M")
            rows.append({"ts_code": CODE, "trade_time": f"{day} {label}", "period_minutes": 5,
                         "amount": value, "amount_unit": "CNY"})
    item = compare_window(CODE, period, end, OLDER, rows, rule=rule)
    item.update(captured_at=started.isoformat(), input_by="pytest")
    receipt = {"captured_at": started.isoformat(), "previous_trade_date": OLDER, "status": "partial",
               "evaluations": [item], "errors": [], "input_by": "pytest"}
    if marked:
        receipt["archive_fallback_observation"] = fallback_observation(rule, windows_at(started, periods=rule.periods))
    if modify:
        modify(receipt, item)
    path = options["report_root"] / DAY / f"{end:%H%M}-{uuid4().hex}.json"
    save_state(path, receipt)
    return path


def only_today(registry):
    registry.dirty[CODE] = [row for row in bars() if row["trade_time"].startswith("2026-11-04")]


def own(result):
    return {e["period_minutes"]: e for e in result["evaluations"] if e["code"] == CODE}


def checker(options, as_of=None):
    return ArchiveFallback(options["report_root"] / "ohlcv-5m", as_of or moment(),
                           db_path=options["db_path"])


def test_uses_current_amount_from_each_prior_five_minute_receipt_and_only_for_baseline(setup):
    registry, pusher, options = setup
    only_today(registry)
    inputs = [baseline_receipt(options, hm) for hm in ("09:50", "09:55", "10:00")]
    result = run_index_volume(registry, **options)
    rows = own(result)
    assert result["pushed"] and len(registry.calls) == 4
    assert "分母用到上日5分钟回执" in pusher.messages[0]["content"]
    assert all(e["matched"] for e in rows.values())
    assert rows[5]["previous_amount"] == "100" and rows[15]["previous_amount"] == "300"
    for period, event in rows.items():
        used = event["data_origin"]["archive_rows"]
        assert len(used) == period // 5
        for bar in used:
            path = options["report_root"] / bar["archive"]
            assert path in inputs and bar["source_kind"] == "previous_receipt" and bar["code"] == CODE
            assert bar["receipt_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert event["window_price"]["status"] == "unavailable"

    registry.dirty[CODE] = []
    fresh = {**options, "state_path": options["state_path"].with_name("fresh.json")}
    assert not own(run_index_volume(registry, dry_run=True, **fresh))


def test_previous_fifteen_receipt_completes_only_the_whole_window(setup):
    registry, pusher, options = setup
    only_today(registry)
    path = baseline_receipt(options, period=15)
    result = run_index_volume(registry, **options)
    assert set(own(result)) == {15}
    event = own(result)[15]
    assert event["matched"] and event["previous_amount"] == "300" and event["current_amount"] == "450.00"
    evidence = event["data_origin"]["previous_window_receipt"]
    assert evidence["archive"].endswith(path.name) and evidence["receipt_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert "last_5m_amounts" not in event and "volume_split" not in event
    assert "上日15分钟整窗回执" in pusher.messages[0]["content"]
    assert len(registry.calls) == 4
    report = json.loads(Path(result["report_path"]).read_bytes())
    evidence = slot_observation([(moment(), report["status"], report)], report["status"],
                                moment("10:00"), DAY)
    assert evidence["status"] == "verified" and evidence["whole_window_baselines"] == [f"{CODE}/15分钟"]
    stats = checker(options).baseline_coverage(DAY)
    assert (stats["available_5m"], stats["available_15m"], stats["receipt_15m"], stats["expected_15m"]) == (0, 1, 1, 64)


@pytest.mark.parametrize("period,marked", [(5, True), (5, False), (15, True), (15, False)])
def test_old_receipt_supplies_only_verified_raw_amount_for_new_rule(setup, period, marked):
    registry, _, options = setup
    registry.dirty[CODE] = [row for row in bars(current="149.9") if row["trade_time"].startswith("2026-11-04")]
    path = baseline_receipt(options, period=period, rule=LEGACY_INDEX_VOLUME_GROWTH,
                            older_amount="60", marked=marked)
    source = json.loads(path.read_bytes())["evaluations"][0]
    assert source["matched"] and source["threshold_pct"] == 30
    result = run_index_volume(registry, **options)
    event, = own(result).values()
    assert event["period_minutes"] == period and event["rule_id"] == INDEX_VOLUME_GROWTH.rule_id
    assert event["threshold_pct"] == 50 and not event["matched"]
    assert event["previous_amount"] == source["current_amount"]
    origin = event["data_origin"]
    proof = origin["archive_rows"][0] if period == 5 else origin["previous_window_receipt"]
    assert proof["event_id"] == source["event_id"]
    assert proof["receipt_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    report = json.loads(Path(result["report_path"]).read_bytes())
    assert slot_observation([(moment(), report["status"], report)], report["status"],
                            moment("10:00"), DAY)["status"] == "verified"


@pytest.mark.parametrize("field,value", [
    ("amount", "301"), ("period_minutes", 5), ("receipt_sha256", "bad"), ("source_kind", "previous_receipt"),
    ("trade_time", "2026-11-03 09:55"), ("event_id", "wrong-rule"), ("code", "399006.SZ"),
    ("captured_at", "2026-11-04T10:02:00+08:00")])
def test_tampered_fifteen_receipt_cannot_certify_a_recovery(setup, field, value):
    registry, _, options = setup
    only_today(registry)
    baseline_receipt(options, period=15)
    result = run_index_volume(registry, **options)
    report = json.loads(Path(result["report_path"]).read_bytes())
    target = next(e for e in report["evaluations"] if e["code"] == CODE and e["period_minutes"] == 15)
    target["data_origin"]["previous_window_receipt"][field] = value
    assert slot_observation([(moment(), report["status"], report)], report["status"], moment("10:00"), DAY
                            )["status"] == "invalid_evidence"


@pytest.mark.parametrize("case", ["missing_current", "partial_exceeds", "full_conflict", "two_totals", "wrong_source", "wrong_window", "zero"])
def test_previous_whole_receipt_cannot_hide_missing_current_or_conflicts(setup, case):
    registry, _, options = setup
    only_today(registry)
    def modify(receipt, row):
        if case == "wrong_source":
            row["source"] = "eastmoney:index_15min"
        if case == "wrong_window":
            row["end_time"] = "10:15"
    baseline_receipt(options, period=15, amount="0" if case == "zero" else "100", modify=modify)
    if case == "missing_current":
        registry.dirty[CODE] = [r for r in registry.dirty[CODE] if not r["trade_time"].endswith("09:55")]
    if case == "two_totals":
        baseline_receipt(options, period=15, amount="102")
    if case == "partial_exceeds":
        baseline_receipt(options, "09:55", amount="301")
    if case == "full_conflict":
        for label in ("09:50", "09:55", "10:00"):
            baseline_receipt(options, label, amount="99")
    assert 15 not in own(run_index_volume(registry, dry_run=True, **options))


def test_fifteen_receipt_agrees_with_native_roots_without_double_count(setup):
    registry, _, options = setup
    only_today(registry)
    baseline_receipt(options, period=15)
    for label in ("09:50", "09:55", "10:00"):
        baseline_receipt(options, label)
    event = own(run_index_volume(registry, dry_run=True, **options))[15]
    assert event["previous_amount"] == "300" and "previous_window_receipt" not in event["data_origin"]
    stats = checker(options).baseline_coverage(DAY)
    assert stats["available_15m"] == stats["overlap_agree_15m"] == stats["from_5m_15m"] == 1


@pytest.mark.parametrize("case", ["future", "identity", "calendar", "source", "unit", "rule", "arithmetic"])
def test_rejects_wrong_basis_identity_or_unavailable_evidence(setup, case):
    registry, _, options = setup
    only_today(registry)
    def dirty(receipt, row):
        if case == "future":
            receipt["observed_at"] = moment("10:05").isoformat()
        if case == "calendar":
            row["previous_trade_date"] = receipt["previous_trade_date"] = "2026-10-29"
        if case in ("identity", "source", "unit", "rule", "arithmetic"):
            field = {"identity": "event_id", "source": "source", "unit": "amount_unit",
                     "rule": "rule_id", "arithmetic": "growth_pct"}[case]
            row[field] = "incorrect"
    baseline_receipt(options, modify=dirty)
    assert not own(run_index_volume(registry, dry_run=True, **options))
    assert not options["state_path"].exists()


def test_conflicts_and_duplicate_receipts_are_per_code_per_minute(setup):
    registry, _, options = setup
    only_today(registry)
    first = baseline_receipt(options)
    baseline_receipt(options)
    initial = checker(options).baseline_coverage(DAY)
    assert initial["receipt_5m"] == initial["available_5m"] == 1
    fingerprint = first.read_bytes()
    baseline_receipt(options, amount="101")
    result = run_index_volume(registry, dry_run=True, **options)
    assert not own(result) and len(result["evaluations"]) == 6
    summary = checker(options).baseline_coverage(DAY)
    assert summary["conflicts_5m"] == 1 and summary["available_5m"] == 0
    assert first.read_bytes() == fingerprint


def test_conflict_with_saved_day_and_live_precedence(setup):
    registry, _, options = setup
    only_today(registry)
    baseline_receipt(options)
    end = moment("10:00", DAY)
    row = {"ts_code": CODE, "trade_time": f"{DAY} 10:00", "period_minutes": 5, "amount_unit": "CNY",
           "amount": "102", "open": "99", "high": "102", "low": "98", "close": "101", "volume": "1"}
    archive_fetched(options["report_root"] / "ohlcv-5m", {CODE: ([row], None)}, previous=None,
                    end=end, captured_at=end.isoformat(), input_by="pytest")
    check = checker(options).baseline_coverage(DAY)
    assert check["receipt_5m"] == check["archive_5m"] == check["conflicts_5m"] == 1
    assert check["overlap_agree_5m"] == check["available_5m"] == 0
    assert not own(run_index_volume(registry, dry_run=True, **options))
    registry.dirty[CODE] = bars(previous="98")
    direct = own(run_index_volume(registry, dry_run=True, **options))[5]
    assert direct["previous_amount"] == "98" and "data_origin" not in direct


def test_as_of_calendar_and_zero_denominator(setup):
    registry, _, options = setup
    only_today(registry)
    baseline_receipt(options, amount="0")
    for hm in ("09:50", "09:55"):
        baseline_receipt(options, hm, amount="120")
    summary = checker(options).baseline_coverage(DAY)
    assert summary["available_5m"] == 2 and summary["receipt_5m"] == 3 and summary["zero_5m"] == 1
    rows = own(run_index_volume(registry, dry_run=True, **options))
    assert set(rows) == {15} and rows[15]["previous_amount"] == "240"
    as_of = checker(options, moment("09:51", DAY))
    assert as_of.baseline_coverage(DAY)["available_5m"] == 0
    assert checker(options, moment("09:53", DAY)).baseline_coverage(DAY)["available_5m"] == 0
    assert checker(options, moment("09:55", DAY)).baseline_coverage(DAY)["available_5m"] == 1
    assert as_of.baseline_coverage("2026-11-04")["status"] == "future_date"
    with sqlite3.connect(options["db_path"]) as conn:
        conn.execute("DELETE FROM trade_calendar WHERE date=?", (OLDER,))
    assert checker(options).baseline_coverage(DAY)["status"] == "blocked_calendar"
    assert not own(run_index_volume(registry, dry_run=True, **options))
