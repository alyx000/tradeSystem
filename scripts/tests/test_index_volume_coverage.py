"""指数成交额覆盖率只反映当时的盘中回执。"""
import json
from datetime import date, datetime

import pytest

from services.index_volume_monitor import coverage
from .test_index_volume_monitor import calendar, setup  # shared temporary day, registry and pusher


DAY = date(2026, 11, 27)
PREVIOUS = "2026-11-26"


def moment(hm):
    return datetime.fromisoformat(f"{DAY}T{hm}+08:00")


def receipt(root, slot, hhmm, status, number, **extra):
    folder = root / str(DAY)
    folder.mkdir(exist_ok=True)
    body = {"captured_at": moment(hhmm).isoformat(), "status": status,
            "input_by": "launchd", "previous_trade_date": PREVIOUS,
            "evaluations": [], "errors": [], **extra}
    path = folder / f"{slot}-{number:032x}.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


@pytest.fixture
def read_day(monkeypatch, tmp_path):
    monkeypatch.setattr(coverage, "calendar_basis", lambda *_: ("complete", PREVIOUS))

    def read(hm="15:06"):
        return coverage.receipt_coverage(tmp_path, DAY, DAY, now=moment(hm))["days"][0]

    return read


def test_final_attempt_counts_once_and_splits_sessions(tmp_path, read_day):
    # 故意让文件名排序与执行时间排序相反。
    receipt(tmp_path, "0935", "09:36", "source_failed", 99)
    receipt(tmp_path, "0935", "09:39", "complete", 1)
    receipt(tmp_path, "1305", "13:07", "partial", 4)
    receipt(tmp_path, "1500", "15:03", "source_failed", 5)
    result = read_day()
    assert result["counts"] == {"complete": 1, "partial": 1, "source_failed": 1,
                                "no_receipt": 45, "invalid_receipt": 0, "in_progress": 0}
    assert result["morning"]["no_receipt"] == 23
    assert result["afternoon"]["no_receipt"] == 22
    assert result["slots"]["0935"] == "complete" and result["slots"]["1500"] == "source_failed"


def test_latest_timestamp_conflict_and_agreement(tmp_path, read_day):
    receipt(tmp_path, "0935", "09:37", "complete", 1)
    receipt(tmp_path, "0935", "09:37", "partial", 2)
    receipt(tmp_path, "0940", "09:43", "partial", 3)
    receipt(tmp_path, "0940", "09:43", "partial", 4)
    result = read_day()
    assert result["slots"]["0935"] == "invalid_receipt"
    assert result["slots"]["0940"] == "partial"


@pytest.mark.parametrize("stamp", ["2026-11-27T09:37", "2026-11-26T09:37+08:00",
                                   "2026-11-27T09:41+08:00", "garbage"])
def test_unorderable_timestamps_mark_slot_invalid(tmp_path, read_day, stamp):
    receipt(tmp_path, "0935", "09:37", "complete", 1, captured_at=stamp)
    assert read_day()["slots"]["0935"] == "invalid_receipt"


def test_prior_invalid_payload_does_not_hide_later_valid_receipt(tmp_path, read_day):
    receipt(tmp_path, "0935", "09:36", "complete", 1, previous_trade_date="2026-11-25")
    receipt(tmp_path, "0935", "09:39", "partial", 2)
    assert read_day()["slots"]["0935"] == "partial"


def test_as_of_uses_only_received_attempts_and_due_slots(tmp_path, read_day):
    receipt(tmp_path, "0935", "09:37", "complete", 1)
    receipt(tmp_path, "0935", "09:39", "unknown_status", 2)
    assert read_day("09:35")["slots"] == {}
    assert read_day("09:36")["slots"] == {"0935": "in_progress"}
    assert read_day("09:38")["slots"] == {"0935": "complete"}
    assert read_day("09:42")["slots"] == {"0935": "invalid_receipt", "0940": "in_progress"}


def test_coverage_waits_for_fetch_to_finish(tmp_path, read_day):
    receipt(tmp_path, "0935", "09:37", "complete", 1, observed_at=moment("09:39").isoformat())
    assert read_day("09:38")["slots"] == {"0935": "in_progress"}
    assert read_day("09:39")["slots"] == {"0935": "complete"}


def test_post_close_ohlcv_cannot_backfill_intraday_receipts(tmp_path, read_day):
    archive = tmp_path / "ohlcv-5m"
    archive.mkdir()
    path = archive / f"{DAY}.json"
    content = json.dumps({"schema": "index-ohlcv-5m-v1", "trade_date": str(DAY),
                          "status": "complete", "valid_count": 192, "expected_full_day": 192})
    path.write_text(content, encoding="utf-8")
    receipt(tmp_path, "1500", "15:03", "source_failed", 1)
    result = read_day()
    assert result["counts"]["no_receipt"] == 47
    assert result["slots"]["1500"] == "source_failed"
    assert result["counts"]["complete"] == 0 and path.read_text(encoding="utf-8") == content


def test_legacy_frequency_rejected_and_closed_day_excluded(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="2026-11-18"):
        coverage.receipt_coverage(tmp_path, date(2026, 11, 17), DAY, now=moment("15:06"))
    monkeypatch.setattr(coverage, "calendar_basis", lambda *_: ("non_trade_day", None))
    saturday = date(2026, 11, 28)
    result = coverage.receipt_coverage(tmp_path, saturday, saturday,
                                       now=datetime.fromisoformat("2026-11-28T12:00+08:00"))
    assert result["days"] == [{"date": str(saturday), "status": "non_trade_day"}]
    assert sum(result["counts"].values()) == 0


def fallback_example(code, hm="09:35", period=5, kind="live", stamp="09:37", *, legacy=False):
    from datetime import timedelta
    from services.index_volume_monitor.core import compare_window
    from services.index_volume_monitor.rules import INDEX_VOLUME_GROWTH, LEGACY_INDEX_VOLUME_GROWTH

    end = moment(hm)
    rows = [{"ts_code": code, "trade_time": f"{day} {(end-timedelta(minutes=i)):%H:%M}",
             "period_minutes": 5, "amount": "100", "amount_unit": "CNY"}
            for day in (PREVIOUS, str(DAY)) for i in range(0, period, 5)]
    rule = LEGACY_INDEX_VOLUME_GROWTH if legacy else INDEX_VOLUME_GROWTH
    event = compare_window(code, period, end, PREVIOUS, rows, rule=rule)
    event["captured_at"] = moment(stamp).isoformat()
    if kind != "live":
        archived = rows if kind == "archive_only" else rows[:1]
        event["data_origin"] = {"kind": kind, "primary_error": "缺少完整同窗金额",
            "archive_rows": [{"trade_time": row["trade_time"], "amount": row["amount"], "amount_unit": "CNY",
                              "captured_at": moment(stamp).isoformat(),
                              "archive": f"ohlcv-5m/{row['trade_time'][:10]}.json"} for row in archived]}
    return event


def marker(hm="09:35"):
    from services.index_volume_monitor.rules import INDEX_VOLUME_GROWTH
    from services.index_volume_monitor.core import windows_at, MIN_DELAY

    slots = windows_at(moment(hm) + MIN_DELAY)
    return coverage.fallback_observation(INDEX_VOLUME_GROWTH, slots)


def test_recovery_combines_retries_and_counts_only_actual_fallback(tmp_path, read_day):
    from services.index_volume_monitor.rules import INDEX_NAMES
    codes = list(INDEX_NAMES)
    failed = [f"{code}/5分钟: 来源不可用" for code in codes[1:]]
    first = fallback_example(codes[0], kind="live_and_archive")
    receipt(tmp_path, "0935", "09:37", "partial", 1, evaluations=[first], errors=failed,
            archive_fallback_observation=marker())
    receipt(tmp_path, "0935", "09:37", "partial", 2, evaluations=[first], errors=failed,
            archive_fallback_observation=marker())  # 相同评估去重
    result = read_day("09:38")["archive_fallback"]
    assert result["verified_slots"] == 1 and result["recovered_slots"] == 1
    assert result["recovered_checks"] == 1 and result["completed_with_fallback_slots"] == 0

    last = [fallback_example(code, kind="archive_only" if index == 0 else "live", stamp="09:39")
            for index, code in enumerate(codes[1:])]
    receipt(tmp_path, "0935", "09:39", "complete", 3, evaluations=last, archive_fallback_observation=marker())
    result = read_day("09:40")["archive_fallback"]
    assert result["status"] == "complete" and result["completed_with_fallback_slots"] == 1
    assert result["recovered_checks"] == 2 and result["recovered_slots"] == 1
    assert result["recovered_by_index_period"] == {f"{code}/5分钟": 1 for code in codes[:2]}


def test_unknown_legacy_and_reported_zero_remain_distinct(tmp_path, read_day):
    from services.index_volume_monitor.rules import INDEX_NAMES
    receipt(tmp_path, "0935", "09:37", "source_failed", 1)
    result = read_day("09:39")["archive_fallback"]
    assert result["status"] == "unverified" and result["recovered_checks"] is None
    assert result["completed_with_fallback_slots"] is None and result["evidence_states"] == {"legacy": 1}
    receipt(tmp_path, "0940", "09:42", "source_failed", 2, archive_fallback_observation=marker("09:40"),
            errors=[f"{code}/5分钟: 未能取得行情" for code in INDEX_NAMES])
    result = read_day("09:50")["archive_fallback"]
    assert result["status"] == "partial" and result["recovered_checks"] == 0
    assert result["verified_slots"] == 1 and result["unverified_slots"] == 1
    assert read_day("09:51")["archive_fallback_slots"]["0945"]["status"] == "no_receipt"


@pytest.mark.parametrize("corruption", ["time", "amount", "unit", "date", "source", "duplicate", "mixed", "rule"])
def test_conflicting_or_false_fallback_claim_never_counts(tmp_path, read_day, corruption):
    from services.index_volume_monitor.rules import INDEX_NAMES
    event = fallback_example(next(iter(INDEX_NAMES)), kind="archive_only")
    rows = event["data_origin"]["archive_rows"]
    if corruption == "time":
        rows[0]["captured_at"] = moment("09:38").isoformat()
    elif corruption == "amount":
        rows[0]["amount"] = "50"
    elif corruption == "unit":
        rows[0]["amount_unit"] = "手"
    elif corruption == "date":
        rows[0]["archive"] = f"ohlcv-5m/{DAY}.json"
    elif corruption == "source":
        event["source"] = "tdx"
    elif corruption == "duplicate":
        rows.append(rows[0])
    elif corruption == "mixed":
        conflicting = fallback_example(next(iter(INDEX_NAMES)), kind="live")
        receipt(tmp_path, "0935", "09:37", "partial", 2, evaluations=[conflicting],
                archive_fallback_observation=marker())
    else:
        event["rule_id"] = "different"
    receipt(tmp_path, "0935", "09:37", "partial", 1, evaluations=[event], archive_fallback_observation=marker())
    result = read_day("09:38")
    assert result["slots"]["0935"] == "partial"
    assert result["archive_fallback"]["evidence_states"] == {"invalid_evidence": 1}
    assert result["archive_fallback"]["recovered_checks"] is None


def test_partial_old_evidence_supplies_only_a_verified_lower_bound(tmp_path, read_day):
    code = "000001.SH"
    rows = [fallback_example(code, "09:45", p, kind="live_and_archive", stamp="09:48", legacy=True) for p in (5, 15)]
    receipt(tmp_path, "0945", "09:48", "complete", 1, evaluations=rows)
    result = read_day("09:50")["archive_fallback"]
    assert result["recovered_slots"] == 1 and result["recovered_checks"] == 2
    assert result["recovered_by_index_period"] == {f"{code}/5分钟": 1, f"{code}/15分钟": 1}
    assert result["completed_with_fallback_slots"] is None
    assert result["verified_slots"] == 0 and result["status"] == "partial"


def test_production_receipt_and_archive_fallback_join(setup, monkeypatch):
    from .test_index_volume_monitor import CODE, _archive_window, moment as test_time
    from services.index_volume_monitor.service import run_index_volume

    registry, _, options = setup
    _archive_window(registry, options, test_time("10:02").isoformat())
    result = run_index_volume(registry, **options)
    assert result["status"] == "complete"
    sample = test_time("10:03")
    monkeypatch.setattr(coverage, "FIRST_5M_DAY", sample.date())
    report = coverage.receipt_coverage(options["report_root"], sample.date(), sample.date(),
                                       now=sample, db_path=options["db_path"])
    slot = report["days"][0]["archive_fallback_slots"]["1000"]
    assert slot == {"status": "verified", "recovered": [f"{CODE}/15分钟", f"{CODE}/5分钟"],
                    "completed_with_fallback": True}
    assert report["archive_fallback"]["recovered_checks"] == 2
