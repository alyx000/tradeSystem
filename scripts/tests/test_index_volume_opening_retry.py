"""开盘两个窗口的最后一次补查通过正式入口，账本、行情与推送全部隔离。"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from providers.base import DataResult
from services.index_volume_monitor import coverage, service
from .test_index_volume_monitor import bars, calendar, moment, setup
from .test_index_volume_targeted_retry import CODES, TIMEOUT, production


class Clock:
    def __init__(self, start):
        self.now = start
        self.waits = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += timedelta(seconds=seconds)


def summary(options, now, monkeypatch):
    monkeypatch.setattr(coverage, "FIRST_5M_DAY", now.date())
    return coverage.receipt_coverage(options["report_root"], now.date(), now.date(), now=now,
                                     db_path=options["db_path"])


@pytest.mark.parametrize("start,label,periods,failed_push", [
    ("09:47", "09:45", 2, None), ("09:52", "09:50", 1, None),
    ("09:47", "09:45", 2, 2), ("09:52", "09:50", 1, 1),
])
def test_scheduled_chain_counts_only_fresh_checks_and_preserves_other_monitors(setup, monkeypatch, start, label, periods, failed_push):
    from services import index_volume_monitor, tdx_index_archive
    from services.intraday_monitor import market_scan, service as intraday

    registry, pusher, options = setup
    clock = Clock(moment(start))
    options.update(clock=clock, input_by="launchd")
    def send(**kw):
        pusher.messages.append(kw)
        return len(pusher.messages) != failed_push
    pusher.send_markdown = send
    attempts = Counter()
    def fetch(provider, method, code, previous, today, *, period_minutes, max_attempts=None):
        attempts[code] += 1
        assert max_attempts == (None if attempts[code] == 1 else 1)
        error = ""
        if code == CODES[2]:
            error = "指数K线请求失败：http_429"
        elif attempts[code] <= {CODES[0]: 1, CODES[1]: 2}.get(code, 0):
            error = TIMEOUT
        return DataResult(None if error else bars(code), "eastmoney:index_5min", error=error)
    registry.call_specific = fetch
    monkeypatch.setattr(index_volume_monitor, "run_index_volume", lambda registry, **kwargs:
                        service.run_index_volume(registry, **{**options, **kwargs}))
    run_retry = service.run_volume_retry
    monkeypatch.setattr(service, "run_volume_retry", lambda registry, first, **kwargs:
                        run_retry(registry, first, sleep_fn=clock.sleep, **{**options, **kwargs}))
    for module, name in ((market_scan, "run_market_scan"), (intraday, "run_check"), (tdx_index_archive, "run_archive")):
        monkeypatch.setattr(module, name, lambda *a, **kw: {"status": "complete"})

    result = intraday.run_all_checks(registry, input_by="launchd")["index_volume_monitor"]
    assert clock.waits == [5, 30]
    assert attempts == {CODES[0]: 2, CODES[1]: 3, CODES[2]: 1, CODES[3]: 1}
    assert result["status"] == "partial" and result["quotes_checked"] == 7
    assert result["pushed"] and result["opening_retry_pushed"]
    assert result["first_pushed"] is (failed_push != 1) and result["retry_pushed"] is (failed_push != 2)
    if failed_push == 2:
        assert result["targeted_retry"]["status"] == "push_failed" and result["targeted_retry"]["data_status"] == "partial"
    assert len(pusher.messages) == 3
    assert len(result["events"]) == len({e["event_id"] for e in result["evaluations"]}) == 3 * periods
    ledger = json.loads(options["state_path"].read_text())
    assert not ledger["pending_events"] and len(set(ledger["sent_event_ids"])) == 3 * periods
    assert all(CODES[2] in err for err in result["errors"]) and len(result["errors"]) == periods
    assert result["opening_retry"]["first_report"] == result["targeted_retry"]["report_path"]
    report = summary(options, clock(), monkeypatch)
    regular = report["targeted_retry"]
    assert regular["additional_requests"] == 2 and regular["recovered_checks"] == periods
    stats = report["opening_retry_by_window"][label]
    assert stats["additional_requests"] == stats["retry_slots"] == 1
    assert stats["recovered_checks"] == stats["matched_checks"] == periods
    assert stats["completed_by_retry_slots"] == 0


def regular_failure(production, start):
    registry, pusher, options, calls, errors = production
    clock = Clock(start)
    options["clock"] = clock
    first = service.run_index_volume(registry, **options)
    regular = service.run_volume_retry(registry, first, sleep_fn=clock.sleep, **options)
    return registry, pusher, options, calls, errors, clock, first, regular


def test_no_final_when_time_budget_or_operator_mode_excludes_it(production, monkeypatch):
    items = regular_failure(production, moment("09:49") + timedelta(seconds=10))
    registry, _, options, calls, _, clock, first, regular = items
    for override in ({}, {"dry_run": True}, {"input_by": "USER"}):
        result = service.run_volume_retry(registry, regular, opening=True, sleep_fn=Mock(side_effect=AssertionError),
                                          **{**options, **override})
        assert result["status"] == "retry_skipped"
    assert len(calls) == 5 and clock.waits == [5]
    assert not (options["report_root"] / "opening-retry").exists()
    assert summary(options, clock(), monkeypatch)["opening_retry_by_window"]["09:45"]["additional_requests"] == 0
    assert service.run_volume_retry(registry, first, opening=True, **options)["status"] == "retry_skipped"


def test_opening_claim_requires_settled_parent_and_current_receipt_then_is_unique(production, monkeypatch):
    reg, pusher, opts, calls, errors, clock, first, regular = regular_failure(production, moment("09:52"))
    errors.clear()
    clock.sleep(30)
    settle, = (opts["report_root"] / "targeted-retry").rglob("*.json")
    authentic = settle.read_text()
    settle.write_text(json.dumps({**json.loads(authentic), "report_path": Path(first["report_path"]).name}))
    run = lambda: service.run_volume_retry(reg, regular, opening=True, **opts)
    assert run()["status"] == "retry_skipped" and len(calls) == 5
    settle.write_text(authentic)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: run(), range(2)))
    assert sorted(r["status"] for r in results) == ["partial", "retry_skipped"]
    assert calls.count((CODES[0], 1)) == 2 and len(pusher.messages) == 2
    assert run()["status"] == "retry_skipped" and len(calls) == 6
    final = next(r for r in results if "opening_retry" in r)
    assert "opening_retry_offer" not in final and final["opening_retry"]["requested_codes"] == [CODES[0]]
    outcome = Path(final["report_path"])
    item = json.loads(outcome.read_text())
    item["opening_retry"]["matched_checks"] = []
    outcome.write_text(json.dumps(item))
    invalid = summary(opts, clock(), monkeypatch)["opening_retry_by_window"]["09:50"]
    assert invalid["evidence_states"] == {"invalid_evidence": 1} and invalid["additional_requests"] is None


def test_interrupted_final_never_reissues_and_counts_stay_unknown(production, monkeypatch):
    reg, _, opts, calls, _, clock, _, regular = regular_failure(production, moment("09:47"))
    clock.sleep(30)
    original = service._run_locked
    monkeypatch.setattr(service, "_run_locked", Mock(side_effect=OSError("interrupted after claim")))
    run = lambda: service.run_volume_retry(reg, regular, opening=True, **opts)
    assert run()["status"] == "state_error"
    monkeypatch.setattr(service, "_run_locked", original)
    assert run()["status"] == "retry_skipped" and len(calls) == 5
    stats = summary(opts, clock(), monkeypatch)["opening_retry_by_window"]["09:45"]
    assert stats["evidence_states"] == {"claimed_without_result": 1} and stats["recovered_checks"] is None


def test_late_parent_settlement_proves_zero_only_after_that_time(production, monkeypatch):
    reg, _, opts, calls, _, clock, _, regular = regular_failure(production, moment("09:48"))
    path, = (opts["report_root"] / "targeted-retry").rglob("*.json")
    observed = moment("09:49") + timedelta(seconds=45)
    parent = json.loads(path.read_text())
    parent["observed_at"] = observed.isoformat()
    path.write_text(json.dumps(parent))
    regular["targeted_retry"] = parent
    clock.now = observed - timedelta(seconds=30)
    before = summary(opts, clock(), monkeypatch)["opening_retry_by_window"]["09:45"]
    assert before["additional_requests"] is None
    assert service.run_volume_retry(reg, regular, opening=True, **opts)["status"] == "retry_skipped"
    # 直接进账本锁的调用也须拒绝父轮结算之前的倒序认领。
    assert service.run_index_volume(reg, _retry=regular["opening_retry_offer"], **opts)["status"] == "retry_skipped"
    clock.now = observed
    assert service.run_volume_retry(reg, regular, opening=True, **opts)["status"] == "retry_skipped" and len(calls) == 5
    after = summary(opts, clock(), monkeypatch)["opening_retry_by_window"]["09:45"]
    assert after["additional_requests"] == after["recovered_checks"] == 0


def test_final_rejects_eligibility_added_only_to_parent_receipt(production, monkeypatch):
    reg, _, opts, calls, errors = production
    clock = Clock(moment("09:47"))
    opts["clock"] = clock
    errors[CODES[1]] = TIMEOUT
    first = service.run_index_volume(reg, **opts)
    errors[CODES[1]] = "指数K线请求失败：http_403"
    regular = service.run_volume_retry(reg, first, sleep_fn=clock.sleep, **opts)
    path = Path(regular["report_path"])
    item = json.loads(path.read_text())
    assert len(item["opening_retry_eligible"]) == 2
    item["opening_retry_eligible"] = item["targeted_retry"]["requested_checks"]
    path.write_text(json.dumps(item))
    clock.sleep(30)
    assert service.run_volume_retry(reg, regular, opening=True, **opts)["status"] == "retry_skipped"
    stats = summary(opts, clock(), monkeypatch)["opening_retry_by_window"]["09:45"]
    assert stats["evidence_states"] == {"invalid_evidence": 1} and len(calls) == 6


def test_only_transient_remaining_outcomes_offer_a_final_and_legacy_is_unknown(production, monkeypatch):
    reg, _, opts, calls, errors = production
    clock = Clock(moment("09:52"))
    opts["clock"] = clock
    first = service.run_index_volume(reg, **opts)
    errors[CODES[0]] = "指数K线请求失败：http_403"
    regular = service.run_volume_retry(reg, first, sleep_fn=clock.sleep, **opts)
    assert not regular.get("opening_retry_offer") and len(calls) == 5
    info = summary(opts, clock(), monkeypatch)["opening_retry_by_window"]["09:50"]
    assert info["additional_requests"] == 0
    # 旧回执没有启用与资格字段，不能把没有记录解释为零。
    for result, field in ((first, "opening_retry_enabled"), (regular, "opening_retry_eligible")):
        path = Path(result["report_path"])
        item = json.loads(path.read_text())
        del item[field]
        path.write_text(json.dumps(item))
    info = summary(opts, clock(), monkeypatch)["opening_retry_by_window"]["09:50"]
    assert info["evidence_states"] == {"legacy": 1} and info["additional_requests"] is None


def test_other_slot_does_not_offer_a_final(production):
    reg, _, opts, calls, _, _, _, regular = regular_failure(production, moment("09:57"))
    assert "opening_retry_offer" not in regular
    assert service.run_volume_retry(reg, regular, opening=True, **opts)["status"] == "retry_skipped"
    assert len(calls) == 5


def test_late_final_quotes_are_counted_without_promoting_or_alerting(production, monkeypatch):
    reg, pusher, opts, _, errors, clock, _, regular = regular_failure(production, moment("09:47"))
    errors.clear()
    fetch = reg.call_specific
    def late_response(*args, **kwargs):
        clock.now = moment("09:51")
        return fetch(*args, **kwargs)
    reg.call_specific = late_response
    final = service.run_volume_retry(reg, regular, opening=True, sleep_fn=clock.sleep, **opts)
    assert final["status"] == "expired_window" and not final["pushed"] and len(pusher.messages) == 1
    assert not final["opening_retry"]["report_path"]
    stats = summary(opts, clock(), monkeypatch)["opening_retry_by_window"]["09:45"]
    assert stats["additional_requests"] == 1 and stats["recovered_checks"] == stats["matched_checks"] == 0
