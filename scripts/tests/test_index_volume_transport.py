import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from providers import eastmoney_provider as em
from services.index_volume_monitor.service import run_index_volume
from .test_index_volume_monitor import CODE, INDEX_NAMES, calendar, envelope, setup


def test_verified_response_after_direct_timeout_reaches_normal_outbox(setup, monkeypatch):
    registry, pusher, options = setup
    provider = em.EastmoneyProvider()
    calls = []

    class Session(requests.Session):
        def get(self, url, *, params, timeout):
            assert url == em.INDEX_KLINE_URL and timeout == (2, 3)
            code = next(c for c, (secid, _) in em.INTRADAY_INSTRUMENTS.items() if params["secid"] == secid)
            calls.append((code, dict(self.proxies), dict(params)))
            if not self.proxies:
                raise requests.Timeout()
            assert self.max_redirects == 0
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: envelope(code))

    monkeypatch.setattr(provider, "_make_session", Session)
    monkeypatch.setattr(em, "_configured_kline_proxy", lambda: "https://route.invalid")
    registry.call_specific = lambda _, method, *args, **kw: getattr(provider, method)(*args, **kw)
    result = run_index_volume(registry, **options)
    assert result["pushed"] and len(pusher.messages) == 1 and len(result["events"]) == 4
    receipt = json.loads(Path(result["report_path"]).read_bytes())
    for code in INDEX_NAMES:
        (first, second) = [entry for entry in calls if entry[0] == code]
        assert first[1] == {} and second[1] == {"https": "https://route.invalid"} and first[2] == second[2]
        assert receipt["kline_transport"][code] == [{"route":"direct", "outcome":"timeout"},
                                                   {"route":"configured_proxy", "outcome":"valid_bars"}]
    assert "route.invalid" not in json.dumps(receipt)
    assert not run_index_volume(registry, **options)["pushed"] and len(pusher.messages) == 1


@pytest.mark.parametrize("case", ["429", "403", "tls", "malformed", "single", "no_proxy"])
def test_transport_respects_source_restrictions_and_request_budget(monkeypatch, case):
    provider = em.EastmoneyProvider()
    routes = []
    class Session(requests.Session):
        def get(self, url, **kwargs):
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
    def configured():
        assert case == "no_proxy"
        return None
    monkeypatch.setattr(em, "_configured_kline_proxy", configured)
    result = provider.get_index_intraday_bars(CODE, "2026-11-03", "2026-11-04", period_minutes=5,
                                               max_attempts=1 if case == "single" else 2)
    assert not result.success
    assert routes == ([{}] if case in ("single", "malformed") else [{}, {}])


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
    assert result.transport_attempts == ({"route": "direct", "outcome": "timeout"},) * 2
