"""同日整表扫描。模拟镜像回卷，禁止测试联网。"""

from unittest.mock import Mock

import pandas as pd
import pytest
from providers.tushare_provider import TushareProvider

DAY = "20261218"


def row(n):
    return {"ts_code": f"{n:06}.SZ", "trade_date": DAY, "close": 10.0}


@pytest.fixture(params=["daily", "daily_basic"])
def snapshot(request, monkeypatch):
    monkeypatch.setattr(TushareProvider, "_check_market_members", lambda *_: None)
    tp = TushareProvider({})
    tp.pro = Mock()
    api = request.param
    calls = []

    def run(source, *, timeout=30):
        tp.pro._timeout = timeout
        def page(*args, **kw):
            assert kw["trade_date"] == DAY
            assert 0 < kw["_request_timeout"] <= timeout
            calls.append(kw.get("offset", 0))
            return pd.DataFrame(source(calls[-1], kw.get("limit", 6000)))

        tp.pro.query.side_effect = tp.pro.daily.side_effect = page
        method = tp.get_market_daily_quotes if api == "daily" else tp.get_daily_basic
        return method("2026-12-18")

    return run, calls


def test_duplicate_rows_do_not_hide_market_tail(snapshot):
    run, calls = snapshot
    data = [row(i) for i in range(1, 5579) for _ in range(2)]
    result = run(lambda offset, size: data[offset:offset + min(size, 3333)])
    assert result.success and len(result.data) == 5578
    assert calls == [0, 3333, 6666, 9999, 11156]
    assert result.data[-1]["ts_code"] == "005578.SZ"
    assert "5578" in result.note


@pytest.mark.parametrize("issue", ["offset", "conflict", "wrong_day", "identity", "truncated"])
def test_incomplete_or_conflicting_pages_fail_closed(snapshot, issue):
    run, calls = snapshot

    def page(offset, size):
        if issue == "truncated":
            data = [row(i) for i in range(3000) for _ in range(2)]
            return data[offset:offset + size]
        if not offset or issue == "offset":
            return [row(1), row(2)]
        if offset == 2:
            bad = row(1)
            if issue == "conflict":
                bad["close"] = 11
            elif issue == "wrong_day":
                bad["trade_date"] = "20261217"
            elif issue == "identity":
                bad["code"] = "000003.SZ"
            return [bad, row(3)]
        return []

    result = run(page)
    assert not result.success and result.data is None
    assert 1 < len(calls) <= 6


@pytest.mark.parametrize("second", [0, 3000, 5000, 5578, "changed"])
def test_repage_requires_complete_consistent_evidence(snapshot, second):
    run, calls = snapshot
    limits = []

    def page(offset, size):
        limits.append(size)
        if size == 6000:
            data = [row(i) for i in range(3000) for _ in range(2)]
        else:
            data = [row(i) for i in range(5578 if second == "changed" else second)]
            if second == "changed":
                data[0]["close"] = 11
        return data[offset:offset + size]

    result = run(page)
    assert list(zip(limits, calls))[:3] == [(6000, 0), (6000, 6000), (5000, 0)]
    assert result.success is (second == 5578)
    if result.success:
        assert calls == [0, 6000, 0, 5000, 5578] and len(result.data) == 5578


def test_full_duplicate_page_above_floor_also_needs_confirmation(snapshot):
    run, calls = snapshot
    data = [row(i) for i in range(5578)]
    result = run(lambda offset, size: (data[:5000] + data[:1000] if size == 6000 else data)[offset:offset + size])
    assert result.success and len(result.data) == 5578
    assert calls == [0, 6000, 0, 5000, 5578]


def test_timeout_does_not_publish_a_partial_page(snapshot, monkeypatch):
    run, calls = snapshot
    monkeypatch.setattr("providers.tushare_provider.monotonic", Mock(side_effect=[0, 1, 31]))
    assert not run(lambda *_: [row(1)]).success
    assert calls == [0]


def test_second_batch_still_suspicious_and_transport_deadline(snapshot):
    run, calls = snapshot
    def page(offset, size):
        count = 3000 if size == 6000 else 5000
        data = [row(i) for i in range(count) for _ in range(2)]
        return data[offset:offset + size]

    assert not run(page).success
    assert calls == [0, 6000, 0, 5000, 10000]
    assert run(lambda *_: [], timeout=8).success


def test_factor_pages_stop_at_supplement_deadline(monkeypatch):
    tp = TushareProvider({})
    tp.pro = Mock(_timeout=30)
    tp._initialized = True
    tp.pro.query.return_value = pd.DataFrame([dict(row(1), adj_factor=1.1)])
    monkeypatch.setattr("providers.tushare_provider.monotonic", Mock(side_effect=[98, 101]))
    result = tp.get_adj_factor(DAY, deadline=100)
    assert not result.success and result.data is None and "超时" in result.error
    assert tp.pro.query.call_count == 1
    assert tp.pro.query.call_args.kwargs["_request_timeout"] == 2
