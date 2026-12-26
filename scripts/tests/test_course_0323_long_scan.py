"""六模式中两个低频模式的相对覆盖、部分缺失、同比与行业对照。"""

from types import SimpleNamespace

import pytest
from services.course_0323 import long_scan as scan

from .test_course_0323_long_rules import facts, months
from .test_course_0323_sources import C


@pytest.fixture
def sample(monkeypatch):
    d = "2026-12-11"
    codes = [C, "000001.SZ", "920001.BJ", "600002.SH"]
    bars = months()
    grouped = {c: bars[:] for c in codes}
    by = {c: {"name": c[:6], "sw_l2": "设备"} for c in codes}
    data = {c: {"close": 22, "amount": 500, "vol": 100, "pct_chg": 1} for c in codes}
    at = {c: {"date": d, "close": 22, "factor": 1, "volume": 500} for c in codes}
    prices = dict(at)
    daily = {c: facts() for c in codes}
    for c in codes:
        for p, row in daily[c].items():
            row.update(ann=p, visible=p, sha256="f" * 64)
    monkeypatch.setattr(scan.sources, "daily", lambda root, day: (data, {"sha256": day}))
    monkeypatch.setattr(scan.sources, "industries", lambda root, day: (by, {"sha256": "m"}))
    monkeypatch.setattr(
        scan.ls, "completed", lambda *a: (grouped, [b["date"] for b in bars], {"through": bars[-1]["date"]})
    )
    monkeypatch.setattr(scan.ls, "current", lambda *a: (at, prices, {"dates": [d]}))
    monkeypatch.setattr(
        scan.ff,
        "local",
        lambda *a: (daily, {"codes": 4, "invalid": 0, "latest_observed_at": "2026-12-01T07:50:00Z"}),
    )
    return SimpleNamespace(d=d, codes=codes, bars=grouped, sw=by, prices=prices, at=at, data=daily)


def run(x, **kw):
    return scan.run(None, None, x.d, "2026-12-10", **kw)


def test_historical_no_external_and_per_code_intersection(sample, monkeypatch):
    x = sample
    monkeypatch.setattr(scan.ff, "refresh", lambda *a: pytest.fail("历史禁止联网"))
    del x.at[C]
    x.bars[C].pop(0)
    del x.data["000001.SZ"]["2025-03-31"]
    x.data["920001.BJ"]["2025-12-31"]["margin"] = 35
    del x.prices["600002.SH"]
    month, fin, sources = run(x)
    assert month["evaluated"] == 3 and month["preview_evaluated"] == 3
    assert month["status"] == "partial" and month["hits"] == []
    assert fin["evaluated"] == 2 and fin["financial_count"] == 3 and fin["price_count"] == 3
    assert fin["status"] == "partial" and [x["code"] for x in fin["hits"]] == ["600001.SH", "920001.BJ"]
    assert fin["hits"][0]["peer_count"] == 3 and fin["hits"][0]["peer_pct"] < 100
    assert len(fin["hits"][0]["evidence"]) == 9 and sources["refresh"] is None


def test_preview_never_becomes_confirmation(sample, monkeypatch):
    x = sample
    monkeypatch.setattr(
        scan.r,
        "monthly",
        lambda bars: {
            "date": bars[-1]["date"],
            "hit": bars[-1]["date"] == x.d,
            "aligned": True,
            "dead": "2026-05-30",
            "expanded": False,
        },
    )
    month, fin, _ = run(x)
    assert month["hits"] == [] and len(month["preview_hits"]) == 4 and month["expanded"] == 0
    assert fin["evaluated"] == 4


def test_finance_outage_does_not_mask_month_or_emit_alert(sample, monkeypatch):
    monkeypatch.setattr(scan.ff, "refresh", lambda *a: {"status": "source_failed"})
    month, fin, _ = run(sample, provider_factory=object)
    assert month["status"] == "complete"
    assert fin["status"] == "partial" and not fin["comparable"] and fin["gaps"]


def test_prices_unavailable_only_completed_month(sample, monkeypatch):
    def fail(*a):
        raise ValueError("sensitive")

    monkeypatch.setattr(scan.ls, "current", fail)
    month, fin, _ = run(sample)
    assert month["status"] == "partial" and month["evaluated"] == 4 and not month["preview_evaluated"]
    assert fin["status"] == "source_failed" and fin["hits"] is None
    assert "sensitive" not in str((month, fin))


def test_missing_sector_never_synthetic_peer_rank(sample):
    sample.sw.clear()
    month, fin, _ = run(sample)
    assert month["status"] == fin["status"] == "partial"
    assert all(s["peer_pct"] is None for s in fin["hits"])


def test_missing_monthly_still_tries_same_day_finance(sample, monkeypatch):
    called = []

    def fail(*a):
        raise ValueError("broken")

    monkeypatch.setattr(scan.ls, "completed", fail)
    monkeypatch.setattr(scan.ff, "refresh", lambda *a: called.append(True) or {"status": "source_failed"})
    month, fin, _ = run(sample, provider_factory=object)
    assert called and month["status"] == fin["status"] == "source_failed"
    assert month["hits"] is None and fin["hits"] is None


def test_missing_old_months_keep_valid_36_month_price_range(sample, monkeypatch):
    def narrow(conn, day, codes, n=48):
        if n != 36:
            raise ValueError("旧月份缺失")
        return sample.bars, [b["date"] for b in sample.bars[C]][-36:], {"months": 36}

    monkeypatch.setattr(scan.ls, "completed", narrow)
    m, fin, receipts = run(sample)
    assert m["status"] == "source_failed" and fin["evaluated"] == 4 and fin["status"] == "complete"
    assert receipts["price_history"]["months"] == 36
