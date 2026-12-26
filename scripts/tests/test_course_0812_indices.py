"""盘中只读同源指数查询，已归档的五分钟量价不可覆盖。"""

from copy import deepcopy
from datetime import timedelta

import pytest
from providers.base import DataResult
from services.course_0812 import market, service
from services.index_volume_monitor.bar_archive import EASTMONEY, _merge_day

DAY = "2026-12-14"
PRIOR = "2026-12-11"
CODE = "000001.SH"
NOW = market.stamp(DAY, "09:40:30")


def rows(code=CODE):
    return [
        {
            "trade_time": f"{DAY} {t}",
            "ts_code": code,
            "period_minutes": 5,
            "amount_unit": "CNY",
            "low": 97,
            "high": 104,
            "open": 100,
            "close": close,
            "amount": "2300",
            "volume": 23,
        }
        for t, close in [("09:35", 99), ("09:40", 102), ("09:45", 103)]
    ]


def archive(cutoff="09:35"):
    return _merge_day(
        {},
        DAY,
        cutoff,
        {CODE: (rows(), None)},
        f"{DAY}T{cutoff}:05+08:00",
        "launchd",
        {},
        EASTMONEY,
        {},
        False,
    )


def inspect(tmp_path, monkeypatch, local, response, *, live=True, now=NOW):
    from providers.eastmoney_provider import EastmoneyProvider

    previous = {
        "indices": {
            "上证": {"code": CODE, "_source": "tushare:index_daily", "trade_date": PRIOR, "close": 100}
        }
    }
    calls = []

    def fetch(self, code, start, end, *, period_minutes, max_attempts):
        calls.append((code, start, end, period_minutes, max_attempts))
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(EastmoneyProvider, "get_index_intraday_bars", fetch)
    monkeypatch.setattr(market, "load_archive", lambda *a: local)
    part = market.inspect(
        tmp_path, DAY, PRIOR, "09:40", previous, None, set(), now if live else None, lambda: now
    )
    return part, calls


@pytest.mark.parametrize("existing", [True, False])
def test_direct_fills_only_missing_closed_prices_without_writing(tmp_path, monkeypatch, existing):
    local = archive() if existing else {}
    previous = deepcopy(local)
    part, calls = inspect(tmp_path, monkeypatch, local, DataResult(rows(), EASTMONEY.source))
    assert calls == [(CODE, DAY, DAY, 5, 1)] and local == previous
    assert not list(tmp_path.iterdir())
    idx = part["indices"][CODE]
    assert idx["observed"] == 2 and idx["missing"] == []
    assert sorted(idx["bars"]) == ["09:35", "09:40"]
    assert idx["bars"]["09:40"]["captured_at"] == NOW.isoformat()
    if existing:
        assert idx["bars"]["09:35"]["captured_at"][11:19] == "09:35:05"
    assert idx["recovery"]["at"] == "09:40" and idx["recovery"]["timely"]
    assert market.fresh_events(part, "09:40")[0]["event"] == "recovery"
    assert part["live_index_queries"][CODE]["source"] == EASTMONEY.source
    assert part["live_index_queries"][CODE]["status"] == "complete"


@pytest.mark.parametrize(
    "bad", ["code", "date", "amount", "grid", "provider", "conflict", "failed", "empty", "secret"]
)
def test_query_failure_or_mismatch_does_not_confirm_recovery(tmp_path, monkeypatch, bad):
    data = rows()
    source = EASTMONEY.source
    if bad == "code":
        data[1]["ts_code"] = "399001.SZ"
    elif bad == "date":
        data[1]["trade_time"] = PRIOR + " 09:40"
    elif bad == "amount":
        data[1]["amount_unit"] = "万元"
    elif bad == "grid":
        data[1]["period_minutes"] = 15
    elif bad == "provider":
        source = "other"
    elif bad == "conflict":
        data[0]["close"] = 98
    elif bad == "empty":
        data = []
    response = (
        RuntimeError("SECRET")
        if bad == "secret"
        else DataResult(data, source, error="SECRET" if bad == "failed" else "")
    )
    part, calls = inspect(tmp_path, monkeypatch, archive(), response)
    assert len(calls) == 1 and "SECRET" not in str(part)
    assert not market.fresh_events(part, "09:40")
    assert part["indices"][CODE]["missing"]
    assert part["live_index_queries"][CODE]["status"] != "complete"


def test_offline_complete_or_expired_never_queries(tmp_path, monkeypatch):
    full = archive("09:40")
    for local, live, now in [
        (archive(), False, NOW),
        (full, True, NOW),
        (archive(), True, NOW + timedelta(minutes=3)),
    ]:
        _, calls = inspect(tmp_path, monkeypatch, local, RuntimeError("不可访问"), live=live, now=now)
        assert calls == []


def test_conflicting_source_revision_blocks_affected_index_only(tmp_path, monkeypatch):
    local = archive()
    part, _ = inspect(tmp_path, monkeypatch, local, DataResult(rows(), EASTMONEY.source))
    (tmp_path / "0935").mkdir()
    old = {
        "origins": {},
        "stocks": {},
        "market": {
            "indices": {CODE: {"pre_close": 100, "bars": {"09:35": {"close": 99, "captured_at": "early"}}}}
        },
    }
    row = part["indices"][CODE]["bars"]["09:35"]
    old["market"]["indices"][CODE]["bars"]["09:35"] = dict(row, captured_at="early")
    monkeypatch.setattr(service, "_read", lambda *a: old)
    r = {"origins": {}, "stocks": {}, "market": part, "date": DAY, "slot": "0940", "cutoff": "09:40"}
    assert len(service._guard(tmp_path, r)[1]) == 1
    row["close"] = 98
    _, events, issues = service._guard(tmp_path, r)
    assert events == [] and CODE in issues[0]


def test_first_seen_time_survives_later_same_source_fetch(tmp_path, monkeypatch):
    part, _ = inspect(tmp_path, monkeypatch, {}, DataResult(rows(), EASTMONEY.source))
    old = {"origins": {}, "stocks": {}, "market": part}
    (tmp_path / "0940").mkdir()
    monkeypatch.setattr(service, "_read", lambda *a: old)
    item = archive("09:45")["indices"][CODE]
    later = market.index_window(item, CODE, DAY, "09:45", 100, NOW + timedelta(minutes=5))
    assert not later["recovery"]["timely"]
    r = {
        "origins": {},
        "stocks": {},
        "market": {"indices": {CODE: later}},
        "date": DAY,
        "slot": "0945",
        "cutoff": "09:45",
    }
    _, events, issues = service._guard(tmp_path, r)
    assert not events and not issues
    assert later["recovery"]["timely"] and later["recovery"]["available_at"] == NOW.isoformat()
    assert later["bars"]["09:40"]["captured_at"] == NOW.isoformat()


def test_corrupt_other_index_does_not_break_same_source_query():
    from services.course_0812.live_indices import supplement

    local = archive("09:40")["indices"]
    del local["399001.SZ"]["conflicts"]
    out, queries = supplement(local, [CODE, "399001.SZ"], market.stamp(DAY, "09:40"), lambda: NOW)
    assert not queries and out[CODE] == local[CODE]
