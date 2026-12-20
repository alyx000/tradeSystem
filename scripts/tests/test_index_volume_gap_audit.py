from datetime import date, datetime, timedelta
import json
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from services.index_volume_monitor import gap_audit as audit
from services.index_volume_monitor.core import compare_window
from services.index_volume_monitor.opening_environment import opening_observation
from services.index_volume_monitor.fallback_coverage import fallback_observation
from services.index_volume_monitor.rules import INDEX_NAMES, INDEX_VOLUME_GROWTH, LEGACY_INDEX_VOLUME_GROWTH
from services.intraday_monitor.state import save_state


CODE = "399006.SZ"
PREV, DAY, NEXT = (date(2026, 11, n) for n in (20, 23, 24))
OPEN = [date(2026, 11, n) for n in (18, 19, 20, 23, 24, 25)]
TZ = ZoneInfo("Asia/Shanghai")


def clock(day, hm):
    return datetime.fromisoformat(f"{day}T{hm}").replace(tzinfo=TZ)


def write(root, day, amounts=None, minute=2, hm="13:05", *, rule=LEGACY_INDEX_VOLUME_GROWTH):
    previous = str(OPEN[OPEN.index(day) - 1])
    end = clock(day, hm)
    started = end + timedelta(minutes=minute)
    checked = []
    if amounts is not None:
        rows = [{"ts_code": CODE, "trade_time": f"{d} {hm}", "amount_unit": "CNY",
                 "period_minutes": 5, "amount": v} for d, v in zip((str(day), previous), amounts)]
        checked.append({**compare_window(CODE, 5, end, previous, rows, rule=rule), "captured_at": started.isoformat()})
    periods = (5, 15) if end.minute % 15 == 0 else (5,)
    errors = [f"{c}/{period}分钟: timeout" for c in INDEX_NAMES for period in periods
              if not checked or c != CODE or period != 5]
    path = root / str(day) / f"{end:%H%M}-{uuid4().hex}.json"
    receipt = {"captured_at": started.isoformat(), "observed_at": started.isoformat(),
               "status": "partial" if checked else "source_failed", "evaluations": checked,
               "errors": errors, "previous_trade_date": previous}
    if rule == INDEX_VOLUME_GROWTH:
        receipt["archive_fallback_observation"] = fallback_observation(rule, [(p, end) for p in periods])
    save_state(path, receipt)
    return path


def write_opening(root, day, current="130", base="100", minute=2):
    end = clock(day, "10:00")
    previous = str(OPEN[OPEN.index(day) - 1])
    morning = ("09:35", "09:40", "09:45", "09:50", "09:55", "10:00")
    rows = [{"ts_code": CODE, "trade_time": f"{d} {hm}", "period_minutes": 5, "amount_unit": "CNY",
             "amount": amount, "open": "5", "close": "5", "low": "4", "high": "6", "volume": "100"}
            for d, labels, amount in [(previous, (*morning, "15:00"), base), (str(day), morning, current)] for hm in labels]
    path = write(root, day, (current, base), minute=minute, hm="10:00")
    receipt = json.loads(path.read_bytes())
    receipt["opening_environment"] = opening_observation({CODE: (rows, None)}, LEGACY_INDEX_VOLUME_GROWTH.codes,
        end, previous, rule=LEGACY_INDEX_VOLUME_GROWTH, input_by="pytest", captured_at=receipt["captured_at"])
    receipt["evaluations"].append({**compare_window(CODE, 15, end, previous, rows, rule=LEGACY_INDEX_VOLUME_GROWTH), "captured_at": receipt["captured_at"]})
    receipt["errors"].remove(f"{CODE}/15分钟: timeout")
    save_state(path, receipt)
    return path


@pytest.fixture
def sample(tmp_path, monkeypatch):
    def calendar(day, _):
        d = date.fromisoformat(str(day))
        return ("complete", str(OPEN[OPEN.index(d) - 1])) if d in OPEN else ("non_trade_day", None)
    monkeypatch.setattr(audit, "calendar_basis", calendar)
    write(tmp_path, PREV, ("100", "80"))
    write(tmp_path, DAY)
    write(tmp_path, NEXT, ("90", "130"))
    return tmp_path


@pytest.mark.parametrize("day", [PREV, NEXT])
def test_backup_evidence_is_not_a_primary_reconstruction_witness(sample, day):
    path, = (sample / str(day)).glob("*.json")
    receipt = json.loads(path.read_bytes())
    receipt["evaluations"][0]["kline_endpoint"] = "eastmoney_7"
    save_state(path, receipt)
    write(sample, DAY, hm="09:45")
    opening = write_opening(sample, DAY)
    receipt = json.loads(opening.read_bytes())
    for item in receipt["opening_environment"]["items"]:
        item["kline_endpoint"] = "eastmoney_7"
    save_state(opening, receipt)
    result = audit.gap_audit(sample, DAY, DAY, now=clock(NEXT, "15:06"))
    assert result["reconstructed_checks"] == 0
    assert result["confirmed_missed_checks"] is None  # 缺证据不等于确认没有漏报


def test_later_receipt_confirms_historical_miss_without_rewriting_or_double_count(sample):
    write(sample, NEXT, ("90", "130"))
    saved = {p: p.read_bytes() for p in sample.rglob("*.json")}
    result = audit.gap_audit(sample, DAY, DAY, now=clock(NEXT, "15:06"))
    day = result["days"][0]
    assert day["failed_checks"] == 4 and day["unresolved_checks"] == 3
    assert result["confirmed_missed_checks"] == result["reconstructed_checks"] == 1
    hit, = day["confirmed_hits"]
    assert hit["code"] == CODE and float(hit["growth_pct"]) == 30
    assert all((sample / hit[k]).is_file() for k in ("baseline_receipt", "failure_receipt", "next_day_receipt"))
    assert saved == {p: p.read_bytes() for p in sample.rglob("*.json")}


@pytest.mark.parametrize("amount,hits", [("130", 0), ("150", 1)])
def test_new_failed_window_uses_its_own_threshold_with_old_amount_witnesses(sample, amount, hits):
    for day in (DAY, NEXT):
        path, = (sample / str(day)).glob("*.json")
        path.unlink()
    write(sample, DAY, rule=INDEX_VOLUME_GROWTH)
    write(sample, NEXT, ("90", amount), rule=INDEX_VOLUME_GROWTH)
    day = audit.gap_audit(sample, DAY, DAY, now=clock(NEXT, "15:06"))["days"][0]
    assert day["reconstructed_checks"] == 1 and day["confirmed_missed_checks"] == hits


def test_opening_native_bars_supply_both_dates_and_keep_real_source_paths(sample):
    failure = write(sample, DAY, hm="09:45")
    opening = write_opening(sample, DAY)
    saved = {p: p.read_bytes() for p in sample.rglob("*.json")}
    before = audit.gap_audit(sample, DAY, DAY, now=clock(DAY, "10:01"))["days"][0]
    assert not before["confirmed_hits"]
    item = audit.gap_audit(sample, DAY, DAY, now=clock(DAY, "10:03"))["days"][0]
    hits = item["confirmed_hits"]
    assert item["opening_bar_checks"] == 2 and item["opening_bar_hits"] == 2
    assert [h["period_minutes"] for h in hits] == [5, 15]
    assert [(h["current_amount"], h["previous_amount"]) for h in hits] == [("130", "100"), ("390", "300")]
    assert all(h["next_day_receipt"] is None and h["current_receipt"] == h["baseline_receipt"] == str(opening.relative_to(sample))
               and h["failure_receipt"] == str(failure.relative_to(sample)) for h in hits)
    assert all(h["current_field"] == h["baseline_field"] == "opening_environment.items.source_bars" for h in hits)
    assert saved == {p: p.read_bytes() for p in sample.rglob("*.json")}


@pytest.mark.parametrize("case", ["future", "old_before_close", "wrong_source", "wrong_date", "duplicate_index",
                                  "wrong_unit", "wrong_code", "summary_disagrees", "missing_bar", "zero_base",
                                  "conflicting_native", "conflicting_comparison"])
def test_bad_or_late_opening_data_cannot_confirm_gap(sample, case):
    write(sample, DAY, hm="09:45")
    path = write_opening(sample, DAY)
    receipt = json.loads(path.read_bytes())
    env = receipt["opening_environment"]
    item = next(i for i in env["items"] if i["code"] == CODE)
    now = clock(DAY, "11:00")
    if case == "future": now = clock(DAY, "10:01")
    if case == "old_before_close":
        receipt.pop("observed_at")
        now = clock(DAY, "10:03")
    if case == "wrong_source": env["source"] = "other"
    if case == "wrong_date": env["previous_trade_date"] = "2026-11-19"
    if case == "duplicate_index": env["items"].append(item)
    if case == "wrong_unit": item["source_bars"][0]["amount_unit"] = "万元"
    if case == "wrong_code": item["source_bars"][0]["ts_code"] = "000001.SH"
    if case == "summary_disagrees": item["current_amount"] = "1000000"
    if case == "missing_bar": item["source_bars"].pop(1)
    if case == "zero_base":
        for row in item["source_bars"]:
            if row["trade_time"].startswith(str(PREV)): row["amount"] = "0"
    if case == "conflicting_native": write_opening(sample, NEXT, current="160", base="140")
    if case in ("conflicting_native", "conflicting_comparison"):
        now = clock(NEXT, "11:00")
        if case == "conflicting_comparison": write(sample, NEXT, ("125", "150"), hm="09:45")
    save_state(path, receipt)
    result = audit.gap_audit(sample, DAY, DAY, now=now)["days"][0]
    assert not any(h["period_minutes"] == 5 for h in result["confirmed_hits"])
    if case.startswith("conflicting"):
        assert result["conflicting_amount_checks"] >= 1


def test_same_fifteen_minute_total_with_conflicting_five_minute_bars_is_unresolved(sample):
    write(sample, DAY, hm="09:45")
    write_opening(sample, DAY)
    later = write_opening(sample, NEXT, current="160", base="130")
    receipt = json.loads(later.read_bytes())
    item = next(i for i in receipt["opening_environment"]["items"] if i["code"] == CODE)
    item["source_bars"][0]["amount"], item["source_bars"][1]["amount"] = "135", "125"
    save_state(later, receipt)
    day = audit.gap_audit(sample, DAY, DAY, now=clock(NEXT, "11:00"))["days"][0]
    assert [(h["end_time"], h["period_minutes"]) for h in day["confirmed_hits"]] == [("09:45", 5)]
    assert day["conflicting_amount_checks"] == 1


def test_opening_contains_previous_close_bar_but_no_complete_fifteen_minute_close(sample):
    write(sample, DAY, hm="15:00")
    before = write_opening(sample, DAY)
    after = write_opening(sample, NEXT, base="145")
    item = audit.gap_audit(sample, DAY, DAY, now=clock(NEXT, "11:00"))["days"][0]
    hit, = [h for h in item["confirmed_hits"] if h["end_time"] == "15:00"]
    assert hit["period_minutes"] == 5 and float(hit["growth_pct"]) == 45
    assert hit["baseline_receipt"] == str(before.relative_to(sample)) and hit["current_receipt"] == str(after.relative_to(sample))


@pytest.mark.parametrize("message", ["同源日档原值有冲突", "指数K线身份错位", "payload_invalid：指数成交量非法"])
def test_known_conflict_stays_unresolved_even_after_another_failed_attempt(sample, message):
    path, = (sample / str(DAY)).glob("*.json")
    receipt = json.loads(path.read_bytes())
    receipt["errors"] = [error.replace("timeout", message) if error.startswith(CODE) else error
                         for error in receipt["errors"]]
    save_state(path, receipt)
    write(sample, DAY, minute=3)
    result = audit.gap_audit(sample, DAY, DAY, now=clock(NEXT, "15:06"))
    item = result["days"][0]
    assert item["disputed_checks"] == 1 and item["unresolved_checks"] == item["failed_checks"] == 4
    assert result["confirmed_missed_checks"] is None


@pytest.mark.parametrize("case", ["awaiting", "future_evidence", "conflict", "archived_base", "intraday_recovered", "calendar_gap"])
def test_as_of_conflicts_and_successful_in_window_retry(sample, monkeypatch, case):
    now = clock(NEXT, "13:10")
    if case == "awaiting":
        now = clock(DAY, "15:06")
    if case == "future_evidence":
        now = clock(NEXT, "13:06")
    if case == "conflict":
        write(sample, NEXT, ("90", "132"))
    if case == "archived_base":
        path, = (sample / str(NEXT)).glob("*.json")
        receipt = json.loads(path.read_bytes())
        receipt["evaluations"][0]["data_origin"] = {
            "kind": "live_and_archive", "primary_error": "缺少上日成交额", "archive_rows": [{
                "trade_time": f"{DAY} 13:05", "captured_at": clock(DAY, "13:08").isoformat(),
                "amount": "130", "amount_unit": "CNY", "archive": f"ohlcv-5m/{DAY}.json"}]}
        save_state(path, receipt)
    if case == "intraday_recovered":
        write(sample, DAY, ("130", "100"), minute=3)
    if case == "calendar_gap":
        calendar = audit.calendar_basis
        monkeypatch.setattr(audit, "calendar_basis", lambda day, db: ("blocked_calendar", None)
                            if day == str(NEXT) else calendar(day, db))
    result = audit.gap_audit(sample, DAY, DAY, now=now)
    assert result["confirmed_missed_checks"] is None and not result["days"][0]["confirmed_hits"]
    assert result["days"][0]["status"] == {"awaiting": "awaiting_next_open", "calendar_gap": "blocked_calendar"}.get(case, "partial")


@pytest.mark.parametrize("failed", ["realtime_coverage", "previous_session_gap_audit"])
def test_readonly_closing_summary_error_preserves_completed_delivery(tmp_path, monkeypatch, failed):
    from services.index_volume_monitor import coverage
    from services.index_volume_monitor.service import run_index_volume
    from .test_index_volume_monitor import Pusher, Registry, moment

    monkeypatch.setattr(coverage, "FIRST_5M_DAY", date(2026, 11, 3))
    from services.index_volume_monitor import service
    monkeypatch.setattr(service, "calendar_basis", lambda *args: ("complete", "2026-11-03"))
    def fail(*args, **kwargs):
        raise OSError("unreadable")
    monkeypatch.setattr(coverage, "receipt_coverage", fail if failed == "realtime_coverage" else
                        lambda *args, **kwargs: {"status": "complete", "days": []})
    monkeypatch.setattr(audit, "gap_audit", fail if failed == "previous_session_gap_audit" else
                        lambda *args, **kwargs: {"days": [{"status": "partial"}]})
    pusher = Pusher()
    kwargs = dict(input_by="pytest", state_path=tmp_path/"state.json", report_root=tmp_path/"reports",
                  clock=lambda: moment("15:03"), pusher_factory=lambda: pusher)
    registry = Registry()
    result = run_index_volume(registry, **kwargs)
    assert result["pushed"] and result["status"] == "complete" and len(result["events"]) == 8
    assert result[failed]["status"] == "unavailable" and result[failed]["error"] == "OSError"
    other = "realtime_coverage" if failed == "previous_session_gap_audit" else "previous_session_gap_audit"
    assert result[other]["status"] in ("complete", "partial")
    assert not run_index_volume(registry, **kwargs)["pushed"] and len(pusher.messages) == 1
