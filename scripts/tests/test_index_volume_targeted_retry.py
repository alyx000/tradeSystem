"""在隔离账本上验证生产定向补查、唯一认领和有限窗口。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from providers.base import DataResult
from providers.eastmoney_provider import EastmoneyProvider
from services.index_volume_monitor.service import run_index_volume, run_volume_retry
from services.index_volume_monitor.targeted_retry import can_retry, retry_deadline
from .test_index_volume_monitor import calendar, setup, moment, INDEX_NAMES, bars


CODES = tuple(INDEX_NAMES)
TIMEOUT = "指数K线请求失败：timeout → timeout"


@pytest.fixture
def production(setup):
    registry, pusher, kw = setup
    kw["input_by"] = "launchd"
    calls, errors = [], {CODES[0]:TIMEOUT, CODES[1]:"payload_invalid：身份错位"}
    def call(provider, method, code, previous, today, *, period_minutes, max_attempts=None):
        calls.append((code, max_attempts))
        return DataResult(None, "eastmoney:index_5min", error=errors[code]) if code in errors else DataResult(
            bars(code), "eastmoney:index_5min")
    registry.call_specific = call
    return registry, pusher, kw, calls, errors


def test_only_failed_transient_codes_retried_once_with_cumulative_receipt(production):
    registry, pusher, kw, calls, errors = production
    first = run_index_volume(registry, **kw)
    original = json.loads(Path(first["report_path"]).read_text())
    assert len(original["retry_eligible"]) == 2 and first["pushed"]
    errors.clear()
    kw["clock"] = lambda: moment() + timedelta(seconds=5)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: run_volume_retry(registry, first, **kw), range(2)))
    assert sorted(r["status"] for r in results) == ["partial", "retry_skipped"]
    retry = next(r for r in results if r.get("targeted_retry"))
    audit = retry["targeted_retry"]
    assert audit["requested_codes"] == [CODES[0]] and calls.count((CODES[0], 1)) == 1 and len(calls) == 5
    assert audit["requested_checks"] == audit["recovered_checks"] == audit["matched_checks"] == original["retry_eligible"]
    assert audit["first_report"] == Path(first["report_path"]).name and audit["status"] == "partial"
    stored = json.loads(Path(retry["report_path"]).read_text())
    assert len(stored["errors"]) == 2 and all(CODES[1] in error for error in stored["errors"])
    assert stored["targeted_retry"]["requested_codes"] == [CODES[0]]
    assert len(pusher.messages) == 2


@pytest.mark.parametrize("failure,eligible", [
    (TIMEOUT, True), ("指数K线请求失败：http_503 → connection_error", True),
    ("指数K线请求失败：http_403 → http_403", False), ("指数K线请求失败：http_429", False),
    ("指数K线请求失败：tls_error", False), ("指数K线请求失败：json_decode_error", False),
    ("source failed", False),
])
def test_failure_categories(failure, eligible):
    assert can_retry(failure, failure, "2026-11-04") is eligible
    assert not can_retry(failure, "同源归档金额冲突", "2026-11-04")


def test_targeted_retry_respects_remaining_time_manual_and_dry_run(production):
    registry, _, kw, calls, _ = production
    first = run_index_volume(registry, **kw)
    kw["clock"] = lambda: moment("10:05") - timedelta(seconds=19)
    sleep_fn = Mock()
    for overrides in ({}, {"dry_run":True}, {"input_by":"USER"}):
        assert run_volume_retry(registry, first, **{**kw, **overrides}, sleep_fn=sleep_fn)["status"] == "retry_skipped"
    sleep_fn.assert_not_called()
    assert len(calls) == 4 and not (kw["report_root"] / "targeted-retry").exists()


def test_failed_or_interrupted_claim_is_not_executed_twice(production, monkeypatch):
    from services.index_volume_monitor import service
    registry, _, kw, calls, errors = production
    first = run_index_volume(registry, **kw)
    kw["clock"] = lambda: moment() + timedelta(seconds=5)
    original = service._run_locked
    def crash(**kwargs):
        raise OSError("simulated interruption after claim")
    monkeypatch.setattr(service, "_run_locked", crash)
    assert run_volume_retry(registry, first, **kw)["status"] == "state_error"
    claim, = (kw["report_root"] / "targeted-retry").rglob("*.json")
    assert json.loads(claim.read_text())["status"] == "claimed"
    monkeypatch.setattr(service, "_run_locked", original)
    errors.clear()
    assert run_volume_retry(registry, first, **kw)["status"] == "retry_skipped"
    assert len(calls) == 4


def test_single_request_transport_limit(monkeypatch):
    import requests
    client = Mock()
    client.get.side_effect = requests.ConnectionError()
    provider = EastmoneyProvider()
    from contextlib import nullcontext
    monkeypatch.setattr(provider, "_make_session", lambda: nullcontext(client))
    result = provider.get_index_intraday_bars(CODES[0], "2026-11-03", "2026-11-04", period_minutes=5,
                                              max_attempts=1)
    assert not result.success and client.get.call_count == 1


def test_retry_preserves_0959_scheduled_final_scan():
    assert retry_deadline(moment("09:55"), moment("09:58")) == moment("09:59")
    assert retry_deadline(moment("09:55"), moment("09:59")) == moment("10:00")


def test_elapsed_window_records_requested_code_without_promoting_or_sending(production):
    registry, pusher, kw, calls, errors = production
    first = run_index_volume(registry, **kw)
    errors.clear()
    times = iter([moment() + timedelta(seconds=5)] * 4)
    kw["clock"] = lambda: next(times, moment("10:06"))
    result = run_volume_retry(registry, first, **kw)
    assert result["status"] == "expired_window" and not result["pushed"]
    audit = result["targeted_retry"]
    assert audit["requested_codes"] == [CODES[0]] and not audit["recovered_checks"]
    assert not audit["report_path"] and len(pusher.messages) == 1
    assert calls.count((CODES[0], 1)) == 1


def test_production_order_runs_retry_after_other_monitors(monkeypatch):
    from services import index_volume_monitor, tdx_index_archive
    from services.index_volume_monitor import service as volume_service
    from services.intraday_monitor import market_scan, service as intraday
    order = []
    def run(label, response):
        def call(*args, **kwargs):
            order.append(label)
            return response
        return call
    first = {"status":"partial", "retry_offer":{"window_end":"10:00"}, "events":[], "pushed":False,
             "errors":["partial"], "evaluations":[], "quotes_checked":4, "report_path":"first"}
    extra = {"status":"complete", "targeted_retry":{"requested_codes":[CODES[0]]}, "events":[],
             "pushed":True, "errors":[], "evaluations":[], "quotes_checked":1, "report_path":"second"}
    monkeypatch.setattr(market_scan, "run_market_scan", run("横截面", {"status":"complete"}))
    monkeypatch.setattr(index_volume_monitor, "run_index_volume", run("首查", first))
    monkeypatch.setattr(intraday, "run_check", run("阈值", {"status":"complete"}))
    monkeypatch.setattr(tdx_index_archive, "run_archive", run("通达信", {}))
    monkeypatch.setattr(volume_service, "run_volume_retry", run("补查", extra))
    result = intraday.run_all_checks(object(), input_by="launchd")
    assert order == ["横截面","首查","阈值","通达信","补查"]
    assert result["status"] == "complete" and result["pushed"] and result["quotes_checked"] == 5
    assert result["index_volume_monitor"]["first_pushed"] is False
    assert result["index_volume_monitor"]["retry_pushed"] is True
    first["pushed"] = True
    both = intraday.run_all_checks(object(), input_by="launchd")["index_volume_monitor"]
    assert both["first_pushed"] and both["retry_pushed"]
