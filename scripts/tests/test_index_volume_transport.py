import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from providers import eastmoney_provider as em
from services.index_volume_monitor.service import run_index_volume
from .test_index_volume_monitor import CODE, INDEX_NAMES, bars, calendar, envelope, moment, setup


def test_verified_response_after_direct_timeout_reaches_normal_outbox(setup, monkeypatch):
    registry, pusher, options = setup
    provider = em.EastmoneyProvider()
    calls = []

    class Session(requests.Session):
        def get(self, url, *, params, timeout):
            assert url == (em.INDEX_KLINE_BACKUP_URL if self.proxies else em.INDEX_KLINE_URL)
            assert timeout == (2, 3)
            code = next(c for c, (secid, _) in em.INTRADAY_INSTRUMENTS.items() if params["secid"] == secid)
            calls.append((code, dict(self.proxies), dict(params)))
            if not self.proxies:
                raise requests.Timeout()
            assert self.max_redirects == 0
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: envelope(code))

    monkeypatch.setattr(provider, "_make_session", Session)
    monkeypatch.setattr(em, "_configured_kline_proxy", lambda url: "https://route.invalid")
    registry.call_specific = lambda _, method, *args, **kw: getattr(provider, method)(*args, **kw)
    result = run_index_volume(registry, **options)
    assert result["pushed"] and len(pusher.messages) == 1 and len(result["events"]) == 4
    receipt = json.loads(Path(result["report_path"]).read_bytes())
    for code in INDEX_NAMES:
        (first, second) = [entry for entry in calls if entry[0] == code]
        assert first[1] == {} and second[1] == {"https": "https://route.invalid"} and first[2] == second[2]
        assert receipt["kline_transport"][code] == [{"route":"direct", "outcome":"timeout"},
                                                   {"route":"configured_proxy", "endpoint":"eastmoney_7",
                                                    "outcome":"valid_bars"}]
    assert "route.invalid" not in json.dumps(receipt)
    assert not run_index_volume(registry, **options)["pushed"] and len(pusher.messages) == 1


@pytest.mark.parametrize("case", ["429", "403", "tls", "malformed", "single", "no_proxy"])
def test_transport_respects_source_restrictions_and_request_budget(monkeypatch, case):
    provider = em.EastmoneyProvider()
    routes = []
    urls = []
    class Session(requests.Session):
        def get(self, url, **kwargs):
            urls.append(url)
            routes.append(dict(self.proxies))
            if case in ("429", "403"):
                response = requests.Response()
                response.status_code = int(case)
                raise requests.HTTPError(response=response)
            if case == "tls":
                raise requests.exceptions.SSLError()
            if case == "malformed":
                return SimpleNamespace(raise_for_status=lambda: None, json=lambda: envelope("399001.SZ"))
            raise requests.ConnectionError()
    monkeypatch.setattr(provider, "_make_session", Session)
    def configured(url):
        assert case == "no_proxy"
        assert url == em.INDEX_KLINE_BACKUP_URL
        return None
    monkeypatch.setattr(em, "_configured_kline_proxy", configured)
    result = provider.get_index_intraday_bars(CODE, "2026-11-03", "2026-11-04", period_minutes=5,
                                               max_attempts=1 if case == "single" else 2)
    assert not result.success
    assert routes == ([{}] if case in ("single", "malformed") else [{}, {}])
    if case != "no_proxy":
        assert set(urls) == {em.INDEX_KLINE_URL}


def test_environment_proxy_respects_no_proxy(monkeypatch):
    monkeypatch.setenv("https_proxy", "http://configured.invalid")
    monkeypatch.setenv("no_proxy", "push2his.eastmoney.com")
    assert em._configured_kline_proxy() is None


@pytest.mark.parametrize("port", ["bad", "65536", "0"])
def test_invalid_proxy_port_preserves_direct_retry(monkeypatch, port):
    monkeypatch.setattr(requests.utils, "get_environ_proxies",
                        lambda url: {"https": f"http://configured.invalid:{port}"})
    provider = em.EastmoneyProvider()
    class Session(requests.Session):
        def get(self, url, **kwargs):
            assert not self.proxies
            raise requests.Timeout()
    monkeypatch.setattr(provider, "_make_session", Session)
    result = provider.get_index_intraday_bars(CODE, "2026-11-03", "2026-11-04", period_minutes=5)
    assert result.transport_attempts == ({"route": "direct", "outcome": "timeout"},
                                         {"route": "direct", "endpoint": "eastmoney_7", "outcome": "timeout"})


@pytest.mark.parametrize("failure", ["remote_close", "reset", "dns", "proxy"])
def test_same_feed_failover_and_safe_diagnosis(monkeypatch, failure):
    from http.client import RemoteDisconnected
    from socket import gaierror
    causes = {"remote_close": RemoteDisconnected("SECRET"), "reset": ConnectionResetError("SECRET"),
              "dns": gaierror("SECRET"), "proxy": requests.exceptions.ProxyError("SECRET")}
    calls = []
    class Session(requests.Session):
        def get(self, url, *, params, timeout):
            calls.append((url, dict(params)))
            if url == em.INDEX_KLINE_URL:
                raise requests.ConnectionError("SECRET") from causes[failure]
            assert self.max_redirects == 0 and not self.proxies
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: envelope())
    provider = em.EastmoneyProvider()
    monkeypatch.setattr(provider, "_make_session", Session)
    monkeypatch.setenv("https_proxy", "http://SECRET.invalid")
    monkeypatch.setenv("no_proxy", "7.push2his.eastmoney.com")
    result = provider.get_index_intraday_bars(CODE, "2026-11-03", "2026-11-04", period_minutes=5)
    assert result.success and result.source == "eastmoney:index_5min"
    assert result.source_url == "https://7.push2his.eastmoney.com/api/qt/stock/kline/get"
    assert [r[0] for r in calls] == [em.INDEX_KLINE_URL, result.source_url]
    assert calls[0][1] == calls[1][1]
    assert result.transport_attempts[0]["detail"] == failure
    assert "SECRET" not in repr(result.transport_attempts)


@pytest.mark.parametrize("status", [403, 429, 502, 503, 504])
def test_failover_only_for_transient_gateway_errors(monkeypatch, status):
    urls = []
    class Session(requests.Session):
        def get(self, url, **kwargs):
            urls.append(url)
            if url == em.INDEX_KLINE_URL:
                response = requests.Response()
                response.status_code = status
                raise requests.HTTPError(response=response)
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: envelope("399001.SZ"))
    monkeypatch.setattr(em.EastmoneyProvider, "_make_session", lambda self: Session())
    result = em.EastmoneyProvider().get_index_intraday_bars(CODE, "2026-11-03", "2026-11-04", period_minutes=5)
    assert not result.success
    if status in (403, 429):
        assert set(urls) == {em.INDEX_KLINE_URL}
    else:
        assert urls == [em.INDEX_KLINE_URL, em.INDEX_KLINE_BACKUP_URL]
        assert result.error.startswith("payload_invalid")


@pytest.mark.parametrize("period,end,error", [
    (5, "2026-11-03", requests.ConnectionError),
    (15, "2026-11-04", requests.Timeout),
    (5, "2026-11-04", requests.TooManyRedirects),
    (5, "2026-11-04", requests.exceptions.ContentDecodingError),
])
def test_non_monitor_or_non_network_errors_keep_primary(monkeypatch, period, end, error):
    urls = []
    class Session(requests.Session):
        def get(self, url, **kwargs):
            urls.append(url)
            raise error("SECRET")
    monkeypatch.setattr(em.EastmoneyProvider, "_make_session", lambda self: Session())
    out = em.EastmoneyProvider().get_index_intraday_bars(CODE, "2026-11-03", end, period_minutes=period)
    assert not out.success and "SECRET" not in out.error
    assert urls == [em.INDEX_KLINE_URL] * 2


@pytest.mark.parametrize("missing", [True, False])
def test_backup_never_mixes_with_primary_or_poisons_its_archive(setup, missing):
    from services.index_volume_monitor.bar_archive import archive_fetched
    from services.index_volume_monitor.receipt_baseline import read_slot
    from services.index_volume_monitor.rules import INDEX_VOLUME_GROWTH
    from tools.index_bar_archive import recover_opening

    registry, pusher, options = setup
    root = options["report_root"]
    primary = root / "ohlcv-5m"
    prev, today = "2026-11-03", "2026-11-04"
    def rows(code, amount):
        return [dict(row, open=100, close=100, low=99, high=101, volume=8)
                for row in bars(code, previous=amount)]
    archive_fetched(primary, {CODE: (rows(CODE, "101"), None)}, previous=None,
                    end=moment("15:00", prev), captured_at=moment("15:02", prev).isoformat(), input_by="pytest")
    original = (primary / f"{prev}.json").read_bytes()
    def fetch(_, method, code, *args, **kwargs):
        data = rows(code, "100")
        if missing:
            data = [r for r in data if r["trade_time"] != prev + " 10:00"]
        return em.IndexBarResult(data, "eastmoney:index_5min", transport_attempts=(
            {"route": "direct", "outcome": "connection_error"},
            {"route": "direct", "endpoint": "eastmoney_7", "outcome": "valid_bars"}))
    registry.call_specific = fetch
    out = run_index_volume(registry, **options)
    assert (primary / f"{prev}.json").read_bytes() == original
    assert (root / "ohlcv-5m-eastmoney-7" / f"{today}.json").exists()
    if missing:
        assert out["status"] == "source_failed" and not out["events"] and not pusher.messages
        return
    assert out["status"] == "complete" and len(out["events"]) == 8
    assert all(e["kline_endpoint"] == "eastmoney_7" for e in out["events"])
    for period in (5, 15):
        assert read_slot(root / today, today, "10:00", prev, moment("11:00"), INDEX_VOLUME_GROWTH, period) == ({}, set())
    assert recover_opening(root, today, prev, moment("15:00"), "pytest") == ([], [])
    assert not (primary / f"{today}.json").exists()
