"""双节点故障时的通达信备源，全程模拟网络和推送。"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from providers.eastmoney_provider import IndexBarResult
from providers.tdx_provider import TdxProvider
from services.index_volume_monitor.service import run_index_volume
from services.index_volume_monitor.fallback_coverage import slot_observation
from .test_index_volume_monitor import bars, calendar, moment, setup


def raw(code):
    return [dict(datetime=b["trade_time"], amount=float(b["amount"]), open=10., high=11.,
                 low=9., close=10., vol=800.) for b in bars(code)]


@pytest.fixture
def backup(setup, monkeypatch):
    registry, sink, options = setup
    tdx = TdxProvider()
    calls = []
    def connect(period, count, code, transform, *, market, **kwargs):
        assert period == 0 and market == (0 if code.startswith("399") else 1)
        calls.append(code)
        return SimpleNamespace(disconnect=lambda: None), transform(raw(code)), ""
    monkeypatch.setattr(tdx, "_connect", connect)
    get = registry.get_provider
    registry.get_provider = lambda name: tdx if name == "tdx" else get(name)
    registry.failure = "connection_error"
    def fetch(name, method, *args, **kwargs):
        if name == "tdx":
            return getattr(tdx, method)(*args, **kwargs)
        return IndexBarResult(None, "eastmoney:index_5min",
                              error="指数K线请求失败：connection_error → " + registry.failure,
                              transport_attempts=({"route":"direct","outcome":"connection_error"},
                                                  {"endpoint":"eastmoney_7","outcome":registry.failure}))
    registry.call_specific = fetch
    return registry, sink, options, calls


def test_tdx_fallback_identified_and_isolated(backup):
    registry, sink, options, calls = backup
    result = run_index_volume(registry, **options)
    assert result["status"] == "complete" and len(result["events"]) == 8
    assert len(calls) == 4 and "通达信" in sink.messages[0]["content"]
    receipt = json.loads(Path(result["report_path"]).read_bytes())
    assert receipt["opening_environment"]["status"] == "source_failed"
    for event in receipt["evaluations"]:
        assert event["source"] == "tdx:index_5min" and event["kline_endpoint"] == "tdx"
        assert event["growth_pct"] == "50.0" and "data_origin" not in event
        assert event["window_price"]["source"] == event["source"]
    assert not list(options["report_root"].glob("ohlcv-5m*/*.json"))
    assert slot_observation([(moment(), "complete", receipt)], "complete", moment("10:00"),
                            "2026-11-03")["status"] != "invalid_evidence"
    assert not run_index_volume(registry, **options)["pushed"] and len(calls) == 4


def test_tdx_pending_and_dry_run(backup):
    registry, sink, options, calls = backup
    assert run_index_volume(registry, **options, dry_run=True)["data_status"] == "complete"
    assert not sink.messages and not options["state_path"].exists()
    sink.ok = False
    assert run_index_volume(registry, **options)["status"] == "push_failed"
    sink.ok = True
    assert run_index_volume(registry, **options)["pushed"] and len(calls) == 8


@pytest.mark.parametrize("outcome", ["http_403","http_429","tls_error","payload_invalid"])
def test_no_fallback_on_restricted_or_malformed(backup, outcome):
    registry, sink, options, calls = backup
    registry.failure = outcome
    assert run_index_volume(registry, **options)["status"] == "source_failed"
    assert not calls and not sink.messages


@pytest.mark.parametrize("bad", ["code", "market", "missing", "duplicate", "amount", "nan", "ohlc", "stale"])
def test_reject_bad_tdx_bars(backup, monkeypatch, bad):
    registry, sink, options, _ = backup
    def connect(period, count, code, transform, **kwargs):
        rows = raw(code)
        if bad == "missing":
            rows.pop(0)
        elif bad == "duplicate":
            rows.insert(0, rows[0])
        elif bad == "stale":
            rows = rows[:48]
        else:
            rows[0].update({"code":{"code":"999999"}, "market":{"market":False},
                            "amount":{"amount":0}, "nan":{"amount":float("nan")}, "ohlc":{"high":5}}[bad])
        return SimpleNamespace(disconnect=lambda: None), transform(rows), ""
    monkeypatch.setattr(registry.get_provider("tdx"), "_connect", connect)
    assert run_index_volume(registry, **options)["status"] == "source_failed"
    assert not sink.messages


@pytest.mark.parametrize("switch", ["to_tdx", "from_tdx", "same_tdx"])
def test_no_trend_across_sources(backup, switch):
    registry, sink, options, _ = backup
    from .test_index_volume_monitor import Registry
    primary = Registry()
    first = primary if switch == "to_tdx" else registry
    second = primary if switch == "from_tdx" else registry
    assert run_index_volume(first, **{**options, "clock": lambda: moment("09:38")})["pushed"]
    assert run_index_volume(second, **{**options, "clock": lambda: moment("09:43")})["pushed"]
    assert ("继续达标" in sink.messages[-1]["content"]) == (switch == "same_tdx")


def test_partial_transport_keeps_primary_and_no_archive_leak(backup):
    registry, sink, options, calls = backup
    from .test_index_volume_monitor import Registry
    primary = Registry()
    failed = registry.call_specific
    primary.dirty["000001.SH"] = [
        dict(row, open=100, close=100, low=99, high=101, volume=8) for row in bars()]

    def fetch(name, method, code, *args, **kwargs):
        if code == "399006.SZ":
            return failed(name, method, code, *args, **kwargs)
        return primary.call_specific(name, method, code, *args, **kwargs)

    registry.call_specific = fetch
    result = run_index_volume(registry, **options)
    assert result["status"] == "complete" and calls == ["399006"]
    assert len(result["events"]) == 8 and len(sink.messages) == 1
    assert "通达信备源：创业板指" in sink.messages[0]["content"]
    for event in result["events"]:
        assert (event["source"] == "tdx:index_5min") == (event["code"] == "399006.SZ")
    archive = options["report_root"] / "ohlcv-5m" / "2026-11-04.json"
    indices = json.loads(archive.read_text())["indices"]
    assert indices["000001.SH"]["bars"] and not indices["399006.SZ"]["bars"]


def test_no_tdx_when_single_attempt_requested(backup):
    from services.index_volume_monitor.service import _fetch
    registry, _, _, calls = backup
    (data, error), _ = _fetch(registry, "000001.SH", "2026-11-03", "2026-11-04", True, "10:00")
    assert data is None and error and not calls
