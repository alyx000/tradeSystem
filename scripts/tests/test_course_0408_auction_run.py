"""集成校验。所有行情、时间与存档均隔离。"""

from datetime import datetime

import pytest
from services import course_0408_auction as weak
from services import course_0408_auction_quotes as quotes
from services import course_0408_auction_run as runner
from services.intraday_events.evidence import digest
from services.intraday_events.limit_down_book import _read

DAY = "2026-12-11"
PREVIOUS = "2026-12-10"
CODE = "600001.SH"
NOW = datetime.fromisoformat("2026-12-12T01:00:00+08:00")


def seed():
    return {
        "code": CODE,
        "name": "甲",
        "preferred": True,
        "open": 10.2,
        "close": 10,
        "vol": 1000,
        "prior_opens": {},
        "peer_groups": {},
    }


def live():
    return {
        "code": CODE,
        "name": "甲",
        "listed": False,
        "slots": {},
        "open": 10.1,
        "open_pct": 1.0,
        "price_0932": 10.3,
        "price_0935": None,
        "price_0940": None,
        "final_am": None,
        "final_pm": None,
    }


def test_market_data_and_aftermarket_cannot_change_live_flags():
    orig = live()
    evidence = {
        "trade": {"lots": 200},
        "minute_count": 10,
        "checkpoints": {
            "09:20": {"price": 9, "unmatched": 1},
            "09:21": {"price": 10, "unmatched": 1},
            "09:24": {"price": 11, "unmatched": 6},
        },
    }
    row = runner.analyze(
        seed(), orig, {"open": 10.1, "pre_close": 10, "close": 11}, None, {}, set(), {}, evidence, None, {}
    )
    assert row["recorded"]["rising"] is None and row["reconstructed"]["rising"] is True
    assert row["live"] == orig and row["prices"]["close_above_open"] is True
    assert row["ratios"]["vs_previous_pct"] == 20 and row["ratios"]["vs_five"] is None


def test_quote_conflict_not_overwritten():
    row = runner.analyze(
        seed(), live(), {"open": 10.6, "pre_close": 10, "close": 11}, None, {}, set(), {}, None, None, {}
    )
    assert row["gaps"] and row["opening"] is None
    assert row["prices"]["close_above_open"] is None
    assert "冲突" in row["evidence"]["terminal_block"]


def test_absent_open_defers_check_until_close_instead_of_carrying_conflict(tmp_path, monkeypatch):
    stamp = datetime.fromisoformat(DAY + "T09:42:11+08:00")
    cutoff = datetime.fromisoformat(DAY + "T22:45:10+08:00")
    packet = {"previous": PREVIOUS, "candidates": [seed()], "status": "complete"}
    monkeypatch.setattr(runner, "read_core", lambda *a: ("a" * 64, set()))
    monkeypatch.setattr(runner.obs, "_opening", lambda *a: (stamp, {}))
    monkeypatch.setattr(
        runner.obs, "review_weak", lambda *a: {"rows": [dict(live(), open=None, price_0932=None)], "gaps": []}
    )
    matched = {
        "trade_date": DAY,
        "status": "matched",
        "price": 10.1,
        "volume_shares": 2500,
        "amount_cny": 25250,
        "acquired_at": DAY + "T09:32:09+08:00",
        "source": "fixture",
    }
    monkeypatch.setattr(runner, "_official", lambda *a: {"observations": {CODE: matched}})
    monkeypatch.setattr(quotes, "extras", lambda *a, **kw: {"minute": None, "history": {}, "errors": []})
    am = runner._observe_once(tmp_path, DAY, "morning", packet, {}, 0, "launchd", True, lambda: stamp)
    assert am["rows"][0]["trade"] is None
    assert not am["rows"][0]["evidence"].get("terminal_block")
    monkeypatch.setattr(runner, "capture_one", lambda *a: {})
    monkeypatch.setattr(
        quotes,
        "process",
        lambda *a: {
            "trade": {
                "price": 10.1,
                "lots": 25,
                "volume_shares": 2500,
                "amount_cny": 25250,
                "cross_checked": True,
            },
            "minute_count": 10,
            "checkpoints": {},
        },
    )
    close = runner._observe_once(
        tmp_path,
        DAY,
        "close",
        packet,
        {CODE: {"open": 10.1, "pre_close": 10, "close": 11}},
        0,
        "launchd",
        True,
        lambda: cutoff,
    )
    assert close["rows"][0]["trade"]["lots"] == 25 and close["rows"][0]["ratios"]["vs_previous_pct"] == 2.5
    assert runner._cached(runner._cache_path(tmp_path, DAY, "morning", packet, {}), DAY, "morning") == am


@pytest.mark.parametrize(
    "when,expected", [("09:41:59", False), ("09:42:00", True), ("09:44:59", True), ("09:45:00", False)]
)
def test_morning_window(when, expected):
    stamp = datetime.fromisoformat(DAY + "T" + when + "+08:00")
    assert runner.in_morning(DAY, stamp) == expected


def test_backfill_never_uses_future_or_non_session(monkeypatch, tmp_path):
    monkeypatch.setattr(runner, "calendar", lambda c, d: {"is_open": False})
    with pytest.raises(ValueError):
        runner.replay(None, tmp_path, DAY, 5, "USER", True, lambda: NOW)
    with pytest.raises(ValueError):
        runner.replay(None, tmp_path, "2026-12-14", 5, "USER", True, lambda: NOW)


def test_no_write_no_network_preview_and_saved_reuse(tmp_path, monkeypatch):
    monkeypatch.setattr(
        runner,
        "calendar",
        lambda c, d: {
            "is_open": True,
            "history": [PREVIOUS],
            "previous": PREVIOUS,
            "dates": {DAY: 1, PREVIOUS: 1},
        },
    )

    def scan(c, root, d, **kw):
        return {
            "date": d,
            "sources": {},
            "weak": {"status": "complete", "hits": [seed()], "evaluated": 1, "expected": 1, "unknown": {}},
        }, {}

    monkeypatch.setattr(runner, "scan_day", scan)
    called = []

    def run(root, day, stage, packet, today, age, actor, fetch, now):
        called.append(fetch)
        return {
            "schema": runner.SCHEMA,
            "trade_date": day,
            "stage": stage,
            "status": "partial",
            "input_by": actor,
            "packet": packet,
            "recorded_at": NOW.isoformat(),
            "rows": [],
            "gaps": ["未核"],
        }

    monkeypatch.setattr(runner, "day_observations", run)
    runner.replay(None, tmp_path, DAY, 1, "USER", False, lambda: NOW)
    assert called == [False] and not list(tmp_path.iterdir())
    a = runner.replay(None, tmp_path, DAY, 1, "USER", True, lambda: NOW)
    b = runner.replay(None, tmp_path, DAY, 1, "USER", True, lambda: NOW)
    c = runner.replay(None, tmp_path, DAY, 1, None, False, lambda: NOW)
    assert a == b == c and called == [False, True]
    assert not (tmp_path / "course-opening-auction").exists()
    assert not (tmp_path / weak.DIRECTORY / "live").exists()
    # 原名单没变，但竞价日档有新证据，不能复用上一次分析。
    orig = tmp_path / "course-opening-auction" / (DAY + ".json")
    orig.parent.mkdir()
    orig.write_text("新版本")
    runner.replay(None, tmp_path, DAY, 1, "USER", True, lambda: NOW)
    assert called == [False, True, True]
    assert len(list((tmp_path / weak.DIRECTORY / "replay" / DAY).glob("*.json"))) == 2


def test_board_revision_reuses_ticks_but_refreshes_closed_minute(monkeypatch, tmp_path):
    packet = {"previous": PREVIOUS, "candidates": [seed()], "status": "complete"}
    source = tmp_path / "board-break-intraday" / "live" / DAY / "open-review" / "one" / "manifest.json"
    monkeypatch.setattr(runner, "read_core", lambda *a: (None, set()))
    monkeypatch.setattr(runner.obs, "_opening", lambda *a: (NOW, {CODE: {"open": 10.1, "pre_close": 10}}))
    monkeypatch.setattr(
        runner.obs,
        "review_weak",
        lambda *a: {
            "gaps": [],
            "rows": [
                dict(
                    live(), price_0935=10.2, price_0940=float(source.read_text()) if source.exists() else 10.4
                )
            ],
        },
    )
    calls = []

    def capture(day, code):
        calls.append(code)
        return {
            "trade_date": day,
            "code": code,
            "points": [],
            "source": "tdx:dated_auction_series",
            "acquired_at": NOW.isoformat(),
            "received_at": NOW.isoformat(),
            "trade": {"time": "09:25", "lots": 25, "price": 10.1, "source": "tdx:history_transaction"},
        }

    monkeypatch.setattr(runner, "capture_one", capture)

    def observe():
        return runner._observe_once(tmp_path, DAY, "replay", packet, {}, 0, "USER", True, lambda: NOW)

    a = observe()
    source.parent.mkdir(parents=True)
    source.write_text("10.5")
    b = observe()
    source.write_text("10.6")
    c = observe()
    assert [r["rows"][0]["intraday"]["price_0940"] for r in [a, b, c]] == [10.4, 10.5, 10.6]
    assert calls == [CODE] and a["rows"][0]["trade"] == c["rows"][0]["trade"]
    assert len(list((tmp_path / weak.DIRECTORY / "replay" / DAY).glob("*.json"))) == 3


@pytest.mark.parametrize("stage", ["close", "morning", "replay"])
@pytest.mark.parametrize(
    "kind,usable",
    [
        ("auction_source_conflicts", False),
        ("reference_conflicts", False),
        ("no_match", False),
        ("invalid", False),
        ("mismatch", False),
        ("absent", True),
        ("other_code", True),
    ],
)
def test_final_conflict_never_falls_through_to_other_source(tmp_path, monkeypatch, stage, kind, usable):
    official = {
        "status": "matched",
        "trade_date": DAY,
        "price": 10.1,
        "volume_shares": 2500,
        "amount_cny": 25250,
        "source": "fixture",
        "acquired_at": DAY + "T09:32:01+08:00",
    }
    doc = {
        "observations": {CODE: official},
        "auction_process": {CODE: {"received_at": DAY + "T09:32:02+08:00"}},
    }
    if kind in ("auction_source_conflicts", "reference_conflicts"):
        doc[kind] = {CODE: "两来源不一致"}
    elif kind == "no_match":
        official.update(status="no_match", price=None, volume_shares=0, amount_cny=0)
    elif kind == "invalid":
        official.update(amount_cny=-1)
    elif kind == "absent":
        doc["observations"] = {}
    elif kind == "mismatch":
        official.update(volume_shares=2000, amount_cny=20200)
    else:
        doc["reference_conflicts"] = {"600999.SH": "其他证券"}
    process = {
        "minute_count": 10,
        "checkpoints": {},
        "trade": {
            "price": 10.1,
            "lots": 25,
            "volume_shares": 2500,
            "amount_cny": 25250,
            "cross_checked": True,
        },
    }
    stamp = datetime.fromisoformat(DAY + ("T09:42:01+08:00" if stage == "morning" else "T20:00:00+08:00"))
    monkeypatch.setattr(runner, "_official", lambda *a: doc)
    monkeypatch.setattr(runner, "read_core", lambda *a: ("ok", set()))
    monkeypatch.setattr(runner.obs, "_opening", lambda *a: (stamp, {CODE: {"open": 10.1, "pre_close": 10}}))
    monkeypatch.setattr(
        runner.obs,
        "review_weak",
        lambda *a: {"rows": [dict(live(), final_am=10.1, price_0935=10.2, price_0940=10.5)], "gaps": []},
    )
    monkeypatch.setattr(runner, "capture_one", lambda *a: {})
    monkeypatch.setattr(quotes, "process", lambda *a: process)
    packet = {"previous": PREVIOUS, "candidates": [seed()], "status": "complete"}
    result = runner.day_observations(tmp_path, DAY, stage, packet, {}, 0, "USER", True, lambda: stamp)
    item = result["rows"][0]
    assert (item["trade"] is not None) == usable
    assert (item["ratios"]["vs_previous_pct"] is not None) == usable
    assert item["auction"]["trade"]["lots"] == 25
    if not usable:
        assert item["live"]["final_am"] is None
        assert any("冲突" in m or "未成交" in m or "未核准" in m for m in item["gaps"])


@pytest.mark.parametrize("case", ["agree", "conflict", "no_print", "blocked", "verified", "primary"])
def test_snapshot_final_keeps_independent_verification(tmp_path, monkeypatch, case):
    stamp = datetime.fromisoformat(DAY + "T09:42:11+08:00")
    packet = {"previous": PREVIOUS, "candidates": [seed()], "status": "complete"}
    matched = {
        "trade_date": DAY,
        "status": "matched",
        "price": 10.1,
        "volume_shares": 2500,
        "amount_cny": 25250,
        "acquired_at": DAY + "T09:32:09+08:00",
        "source": runner.existing.SOURCE if case == "primary" else runner.existing.HITHINK_SOURCE,
    }
    doc = {"observations": {CODE: matched}}
    lots = 26 if case == "conflict" else 25
    trade = {
        "price": 10.1,
        "lots": lots,
        "volume_shares": lots * 100,
        "amount_cny": lots * 1010,
        "cross_checked": True,
    }
    if case == "blocked":
        doc["reference_conflicts"] = {CODE: "参考价冲突"}
    if case == "verified":
        doc["auction_process"] = {CODE: {"received_at": DAY + "T09:32:06+08:00"}}
        monkeypatch.setattr(
            quotes, "process", lambda *a: {"trade": trade, "checkpoints": {}, "minute_count": 10}
        )
    monkeypatch.setattr(runner, "_official", lambda *a: doc)
    monkeypatch.setattr(runner, "read_core", lambda *a: ("a" * 64, set()))
    monkeypatch.setattr(runner.obs, "_opening", lambda *a: (stamp, {CODE: {"open": 10.1, "pre_close": 10}}))
    monkeypatch.setattr(
        runner.obs,
        "review_weak",
        lambda *a: {"rows": [dict(live(), final_am=10.1, price_0935=10.2, price_0940=10.5)], "gaps": []},
    )
    calls = []

    def fake(code, opens, *, day, verify_open, deadline, **kwargs):
        calls.append((code, day, verify_open, deadline.strftime("%H:%M")))
        extra = None if case == "no_print" else {"trade": trade}
        return {"minute": None, "history": {}, "early_print": extra, "errors": []}

    monkeypatch.setattr(quotes, "extras", fake)
    for _ in range(2):
        data = runner._observe_once(tmp_path, DAY, "morning", packet, {}, 0, "launchd", True, lambda: stamp)
    row = data["rows"][0]
    assert calls == ([(CODE, DAY, 10.1, "09:45")] if case in ("agree", "conflict", "no_print") else [])
    if case in ("blocked", "conflict"):
        assert row["trade"] is None and row["evidence"].get("terminal_block")
        assert row["live"]["final_am"] is None and row["ratios"]["vs_previous_pct"] is None
    else:
        assert row["trade"]["cross_checked"] == (case in ("agree", "verified"))
        assert row["trade"]["lots"] == 25 and row["live"]["final_am"] == 10.1
    if case == "conflict":
        assert row["official"]["volume_shares"] == 2500
        assert row["evidence"]["early_print"]["trade"]["volume_shares"] == 2600
    if case == "no_print":
        assert any("量额互证" in reason for reason in row["gaps"])


def test_frozen_before_execution_not_fabricated_after_cutoff(tmp_path, monkeypatch):
    import services.course_0408 as scan
    import services.intraday_events.evidence as ev

    monkeypatch.setattr(ev, "calendar", lambda *a: {"is_open": True, "previous": PREVIOUS})
    monkeypatch.setattr(
        scan,
        "scan_day",
        lambda *a, **kw: (
            {
                "date": PREVIOUS,
                "sources": {},
                "weak": {
                    "status": "complete",
                    "hits": [seed()],
                    "evaluated": 1,
                    "expected": 1,
                    "unknown": {},
                },
            },
            {},
        ),
    )
    calls = []
    monkeypatch.setattr(quotes, "benchmarks", lambda *a, **kw: calls.append(1))
    now = lambda: datetime.fromisoformat(PREVIOUS + "T22:50:00+08:00")
    a = weak.prepare(None, tmp_path, DAY, "USER", save=True, now=now)
    b = weak.prepare(None, tmp_path, DAY, "launchd", save=True, now=now)
    assert a == b and calls == [1] and digest(a) == digest(_read(weak.roster_path(tmp_path, DAY), DAY))
    with pytest.raises(ValueError):
        weak.prepare(None, tmp_path, DAY, "USER", save=True, now=lambda: NOW)


def test_morning_receipt_reused_at_close_and_disagreement_keeps_both_raw(tmp_path, monkeypatch):
    stamp = datetime.fromisoformat(DAY + "T09:42:11+08:00")
    close_at = datetime.fromisoformat(DAY + "T22:45:10+08:00")
    packet = {"previous": PREVIOUS, "candidates": [seed()], "status": "complete"}
    monkeypatch.setattr(runner, "read_core", lambda *a: ("a" * 64, set()))
    monkeypatch.setattr(runner.obs, "_opening", lambda *a: (stamp, {CODE: {"open": 10.1, "pre_close": 10}}))
    monkeypatch.setattr(runner.obs, "review_weak", lambda *a: {"rows": [live()], "gaps": []})
    monkeypatch.setattr(runner, "_official", lambda *a: {})
    early = {
        "trade": {
            "price": 10.1,
            "lots": 25,
            "volume_shares": 2500,
            "amount_cny": 25250,
            "cross_checked": True,
        },
        "code": CODE,
        "trade_date": DAY,
        "received_at": stamp.isoformat(),
    }
    bars = {
        "code": CODE,
        "trade_date": DAY,
        "received_at": stamp.isoformat(),
        "rows": [
            {"time": DAY + " " + s + ":00", "close": 10.5, "vol": 1, "amount": 10.5}
            for s in ("09:35", "09:40")
        ],
    }
    bars["sha256"] = digest(bars["rows"])
    calls = []

    def fake(code, opens, *, day, verify_open, **kwargs):
        calls.append(verify_open)
        return {"history": {}, "minute": bars, "early_print": early, "errors": []}

    monkeypatch.setattr(quotes, "extras", fake)
    init = runner._observe_once(tmp_path, DAY, "morning", packet, {}, 0, "launchd", True, lambda: stamp)
    assert init["rows"][0]["trade"]["lots"] == 25
    assert not init["rows"][0]["live"]["final_am"]
    assert init["rows"][0]["close"] is None
    monkeypatch.setattr(runner, "capture_one", lambda *args: {})
    monkeypatch.setattr(
        quotes,
        "process",
        lambda *a: {
            "trade": {"price": 10.1, "lots": 26},
            "minute_count": 10,
            "points": [],
            "checkpoints": {},
        },
    )
    later = runner._observe_once(
        tmp_path, DAY, "close", packet, {CODE: {"close": 11}}, 0, "launchd", True, lambda: close_at
    )
    assert calls == [10.1]
    final = later["rows"][0]
    assert final["trade"] is None and final["ratios"]["vs_previous_pct"] is None
    assert final["auction"]["trade"]["lots"] == 26 and final["evidence"]["early_print"] == early
    assert final["intraday"]["price_0940"] == 10.5 and "冲突" in final["evidence"]["terminal_block"]
