"""通过既有多日覆盖入口核对主动补查的认领、旧回执与实发结果。"""
import hashlib
import json

import pytest

from services.index_volume_monitor.core import event_id
from services.index_volume_monitor.rules import INDEX_VOLUME_GROWTH
from .test_index_volume_coverage import DAY, PREVIOUS, fallback_example, marker, moment, read_day, receipt
from .test_index_volume_monitor import calendar, setup


CODES = ["000001.SH", "399001.SZ"]
END = moment("09:35")


def eid(code):
    return event_id(code, 5, END, INDEX_VOLUME_GROWTH.rule_id)


def first(root):
    scope = {**marker(), "codes": CODES}
    return receipt(root, "0935", "09:36", "partial", 1, retry_eligible=[eid(CODES[1])],
                   archive_fallback_observation=scope, observed_at=moment("09:36").isoformat(),
                   evaluations=[fallback_example(CODES[0], stamp="09:36")], errors=[f"{CODES[1]}/5分钟: 超时"])


def attempt(root, original, **overrides):
    row = fallback_example(CODES[1], stamp="09:39")
    row.update(current_amount="160", growth_pct="60.0", matched=True)
    info = {"rule_id": INDEX_VOLUME_GROWTH.rule_id, "previous_trade_date": PREVIOUS,
            "window_end": END.isoformat(), "first_report": original.name, "claimed_at": moment("09:38").isoformat(),
            "requested_codes": [CODES[1]], "requested_checks": [eid(CODES[1])],
            "recovered_checks": [eid(CODES[1])], "matched_checks": [eid(CODES[1])], **overrides}
    return receipt(root, "0935", "09:39", "complete", 2, targeted_retry=info,
                   archive_fallback_observation={**marker(), "codes": CODES}, evaluations=[row])


def claim(root, original, **changes):
    folder = root / "targeted-retry" / str(DAY)
    folder.mkdir(parents=True, exist_ok=True)
    rule_id = INDEX_VOLUME_GROWTH.rule_id
    digest = hashlib.sha256(rule_id.encode()).hexdigest()[:16]
    contents = {"status": "claimed", "claimed_at": moment("09:38").isoformat(), "window_end": END.isoformat(),
                "rule_id": rule_id, "previous_trade_date": PREVIOUS, "first_report": original.name,
                "requested_checks": [eid(CODES[1])], "planned_codes": [CODES[1]], **changes}
    (folder / f"0935-{digest}.json").write_text(json.dumps(contents))


def test_multiple_copies_one_batch_adds_one_request_and_one_hit(tmp_path, read_day):
    a = first(tmp_path)
    b = attempt(tmp_path, a)
    b.with_name(f"0935-{3:032x}.json").write_bytes(b.read_bytes())
    claim(tmp_path, a)
    result = read_day("09:40")["targeted_retry"]
    assert result["verified_slots"] == result["retry_slots"] == result["additional_requests"] == 1
    assert result["recovered_checks"] == result["matched_checks"] == result["completed_by_retry_slots"] == 1


@pytest.mark.parametrize("wrong", [{"requested_codes": [CODES[0]]}, {"first_report": "../wrong.json"},
                                   {"matched_checks": []}, {"requested_checks": [eid(CODES[0]), eid(CODES[1])]}])
def test_bad_link_wrong_index_or_inconsistent_result_is_unknown(tmp_path, read_day, wrong):
    attempt(tmp_path, first(tmp_path), **wrong)
    summary = read_day("09:40")["targeted_retry"]
    assert summary["evidence_states"] == {"invalid_evidence": 1}
    assert summary["additional_requests"] is None


def test_candidate_claim_crash_and_expired_transport_distinct(tmp_path, read_day):
    a = first(tmp_path)
    assert read_day("09:37")["targeted_retry"]["evidence_states"] == {"missing_outcome": 1}
    claim(tmp_path, a)
    unknown = read_day("09:38")["targeted_retry"]
    assert unknown["additional_requests"] is None and unknown["evidence_states"] == {"claimed_without_result": 1}
    claim(tmp_path, a, status="expired_window", observed_at=moment("09:41").isoformat(),
          report_path=None, requested_codes=[CODES[1]], recovered_checks=[], matched_checks=[])
    assert read_day("09:39")["targeted_retry"]["additional_requests"] is None
    final = read_day("09:41")["targeted_retry"]
    assert final["additional_requests"] == 1 and final["recovered_checks"] == 0


def test_legacy_and_verified_no_candidate(tmp_path, read_day):
    receipt(tmp_path, "0935", "09:36", "source_failed", 1)
    assert read_day("09:38")["targeted_retry"]["retry_slots"] is None
    receipt(tmp_path, "0940", "09:42", "source_failed", 2,
            archive_fallback_observation={**marker("09:40"), "codes": CODES}, retry_eligible=[],
            errors=[f"{code}/5分钟: 不支持" for code in CODES])
    summary = read_day("09:43")["targeted_retry"]
    assert summary["status"] == "partial" and summary["additional_requests"] == 0
    assert summary["evidence_states"] == {"legacy": 1, "verified": 1}


def test_finalized_claim_conflict_only_visible_after_settlement(tmp_path, read_day):
    a = first(tmp_path)
    b = attempt(tmp_path, a)
    claim(tmp_path, a, status="complete", observed_at=moment("09:40").isoformat(), report_path=b.name,
          requested_codes=[CODES[1]], recovered_checks=[eid(CODES[1])], matched_checks=[])
    assert read_day("09:39")["targeted_retry"]["matched_checks"] == 1
    assert read_day("09:40")["targeted_retry"]["evidence_states"] == {"invalid_evidence": 1}


def test_production_controlled_outage_recovers_two_comparisons_with_one_provider_call(setup, monkeypatch):
    from providers.base import DataResult
    from services.index_volume_monitor import coverage
    from services.index_volume_monitor.service import run_index_volume, run_volume_retry
    from .test_index_volume_monitor import CODE, moment as test_time

    registry, _, options = setup
    original = registry.call_specific
    def fetch(provider, method, code, previous, today, *, period_minutes, max_attempts=None):
        if code == CODE and max_attempts is None:
            return DataResult(None, "eastmoney:index_5min", error="指数K线请求失败：timeout")
        return original(provider, method, code, previous, today, period_minutes=period_minutes)
    monkeypatch.setattr(registry, "call_specific", fetch)
    options.update(input_by="launchd", clock=lambda: test_time("10:02"))
    first_result = run_index_volume(registry, **options)
    assert first_result["status"] == "partial"
    options["clock"] = lambda: test_time("10:03")
    result = run_volume_retry(registry, first_result, **options)
    assert result["status"] == "complete"
    now = test_time("10:04")
    monkeypatch.setattr(coverage, "FIRST_5M_DAY", now.date())
    report = coverage.receipt_coverage(options["report_root"], now.date(), now.date(), now=now,
                                       db_path=options["db_path"])
    for summary in (report["targeted_retry"], report["days"][0]["targeted_retry"]):
        assert summary["additional_requests"] == 1 and summary["completed_by_retry_slots"] == 1
        assert summary["recovered_checks"] == summary["matched_checks"] == 2
