"""弱转强选样、时槽补取与隔离。只用模拟盘面。"""

import copy
from datetime import datetime

import pytest
from services import course_0408_auction as weak
from services import course_opening_auction as auction
from services.intraday_events.evidence import digest
from services.intraday_events.limit_down_book import _read, _write

DAY = "2026-12-14"
PRIOR = "2026-12-11"
A = "600001.SH"
B = "000002.SZ"


def clock(t):
    return datetime.fromisoformat(DAY + "T" + t + "+08:00")


def packet():
    return {
        "schema": weak.SCHEMA,
        "trade_date": DAY,
        "previous": PRIOR,
        "prepared_at": clock("07:00:16").isoformat(),
        "status": "partial",
        "input_by": "USER",
        "candidates": [
            {"code": A, "name": "甲", "preferred": True},
            {"code": B, "name": "乙", "preferred": False},
        ],
    }


def base():
    old = {
        "trade_date": DAY,
        "as_of_date": PRIOR,
        "cutoff_at": clock("09:15:00").isoformat(),
        "members": [{"code": A, "name": "甲", "core": True, "previous_limit_up": False, "groups": []}],
        "gaps": [],
    }
    return dict(old, sha256=digest(old))


def put(tmp_path, record):
    p = weak.roster_path(tmp_path, DAY)
    p.parent.mkdir(parents=True, exist_ok=True)
    _write(p, record)
    return p


def test_new_group_deduplicates_without_relabelling_cores(tmp_path):
    p = put(tmp_path, packet())
    original = base()
    before = copy.deepcopy(original)
    merged = weak.merge(tmp_path, original, DAY, PRIOR)
    assert original == before and len(merged["members"]) == 2
    both = next(r for r in merged["members"] if r["code"] == A)
    extra = next(r for r in merged["members"] if r["code"] == B)
    assert both["core"] and both["weak_0408"] and not extra["core"] and extra["weak_0408"]
    assert not extra["groups"] and extra["previous_limit_up"] is False
    assert merged["weak_0408"]["sha256"] == digest(_read(p, DAY))
    assert merged["sha256"] == digest({k: v for k, v in merged.items() if k != "sha256"})


@pytest.mark.parametrize(
    "kind", ["late", "old", "wrong", "corrupt", "missing", "duplicate", "identity", "unavailable"]
)
def test_bad_weak_selection_preserves_original(tmp_path, kind):
    obj = packet()
    if kind == "late":
        obj["prepared_at"] = clock("09:15:00").isoformat()
    if kind == "old":
        obj["prepared_at"] = PRIOR + "T14:59:59+08:00"
    if kind == "wrong":
        obj["previous"] = "2026-12-10"
    if kind == "duplicate":
        obj["candidates"].append(obj["candidates"][0])
    if kind == "identity":
        obj["candidates"][0]["name"] = "错误名称"
    if kind == "unavailable":
        obj["status"] = "source_failed"
    if kind != "missing":
        path = put(tmp_path, obj)
        if kind == "corrupt":
            path.write_text("invalid")
    merged = weak.merge(tmp_path, base(), DAY, PRIOR)
    assert merged["members"] == base()["members"] and merged["weak_0408"]["status"] == "source_failed"
    assert merged["gaps"]


def test_immutable_packet(tmp_path):
    p = tmp_path / "file.json"
    obj = packet()
    weak.publish(p, obj)
    first = p.read_bytes()
    weak.publish(p, obj)
    assert p.read_bytes() == first
    with pytest.raises(ValueError):
        weak.publish(p, dict(obj, status="complete"))
    assert p.read_bytes() == first


def sample(t, price=11):
    return {"time": t, "virtual_price": price, "matched_lots": 3, "unmatched_signed_lots": -1}


def test_only_missing_symbols_retried_before_slot_end(tmp_path, monkeypatch):
    put(tmp_path, packet())

    class Conn:
        def close(self):
            pass

    monkeypatch.setattr(auction, "get_readonly_connection", Conn)
    monkeypatch.setattr(auction.data, "calendar", lambda *a: {"is_open": True, "previous": PRIOR})
    monkeypatch.setattr(auction, "select", lambda *a: base())
    traces = []

    def fetch(d, codes, *, process_only):
        traces.append(set(codes))
        ts = "09:20:04" if len(traces) == 1 else "09:20:13"
        return {
            code: {
                "trade_date": d,
                "code": code,
                "received_at": clock(ts).isoformat(),
                "host": "local",
                "points": [sample("09:20:03")] if code == A else [sample("09:20:09")],
            }
            for code in codes
        }

    test_root = tmp_path / "course-opening-auction"
    result = auction.live_process(DAY, "09:20", "USER", root=test_root, now=clock("09:20:01"), loader=fetch)
    assert traces == [{A, B}, {B}] and result["status"] == "complete"
    path = test_root / "live" / DAY / "0920.json"
    receipt = _read(path, DAY)
    assert receipt["attempts"][0]["gaps"][B] and len(receipt["attempts"]) == 2
    assert receipt["observations"][A]["received_at"] == clock("09:20:04").isoformat()
    assert _read(test_root / "live" / DAY / "selection.json", DAY)["selection"]["weak_0408"]["count"] == 2
    auction.live_process(DAY, "09:20", "USER", root=test_root, now=clock("09:20:17"), loader=fetch)
    assert len(traces) == 2


@pytest.mark.parametrize("kind", ["before", "invalid", "order", "repeat", "negative", "non_integer"])
def test_bad_live_evidence_retried_in_slot(tmp_path, monkeypatch, kind):
    class Conn:
        def close(self):
            pass

    monkeypatch.setattr(auction, "get_readonly_connection", Conn)
    monkeypatch.setattr(auction.data, "calendar", lambda *a: {"is_open": True, "previous": PRIOR})
    monkeypatch.setattr(auction, "select", lambda *a: base())
    calls = []

    def fetch(d, codes, *, process_only):
        calls.append(codes)
        points = [sample("09:20:03"), sample("09:20:12")]
        received = "09:20:15"
        if len(calls) == 1:
            if kind == "before":
                received = "09:20:04"
            if kind == "invalid":
                points[0]["virtual_price"] = -1
            if kind == "order":
                points.reverse()
            if kind == "repeat":
                points.append(points[1])
            if kind == "negative":
                points[1]["matched_lots"] = -1
            if kind == "non_integer":
                points[1]["unmatched_signed_lots"] = True
        return {
            A: {
                "trade_date": d,
                "code": A,
                "received_at": clock(received).isoformat(),
                "host": "local",
                "points": points,
            }
        }

    res = auction.live_process(
        DAY, "09:20", "USER", root=tmp_path / "course-opening-auction", now=clock("09:20:14"), loader=fetch
    )
    assert res["status"] == "complete" and calls == [{A}, {A}]


def test_deadline_stops_queued_requests_and_limits_timeout(monkeypatch):
    from services import course_auction_ticks as ticks

    calls = []

    class Clock:
        @staticmethod
        def now(tz):
            return clock("09:20:57" if calls else "09:20:55")

    class Api:
        def __init__(self, **kw):
            pass

        def connect(self, host, port, time_out):
            calls.append(time_out)
            return False

        def disconnect(self):
            pass

    monkeypatch.setattr(ticks, "datetime", Clock)
    monkeypatch.setattr(ticks, "TdxHq_API", Api)
    ticks.capture_one(DAY, A, process_only=True, deadline=clock("09:20:56"))
    assert len(calls) == 1 and 0 < calls[0] <= 1
    assert not ticks.collect(DAY, {A, B}, process_only=True, deadline=clock("09:20:56"))
    assert len(calls) == 1


def test_frozen_union_through_four_slots_official_receipt_and_morning(tmp_path, monkeypatch):
    from services import course_0408_auction_report as report
    from services import course_0408_auction_run as runner

    class Conn:
        def close(self):
            pass

    calendar = lambda *a: {"is_open": True, "previous": PRIOR}
    monkeypatch.setattr(auction, "get_readonly_connection", lambda *a: Conn())
    monkeypatch.setattr(auction.data, "calendar", calendar)
    monkeypatch.setattr(runner, "calendar", calendar)
    calls = []

    def selection(*a):
        calls.append("roster")
        return base()

    monkeypatch.setattr(auction, "select", selection)
    previous = ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", PRIOR]
    p = dict(packet(), expected=10, evaluated=9)
    for candidate in p["candidates"]:
        candidate.update(
            open=10.1,
            close=10,
            vol=1000,
            prior_opens={d: 10 for d in previous},
            benchmark={d: {"lots": 2} for d in previous},
            peer_groups={"样本题材": [A, B]},
        )
    put(tmp_path, p)
    folder = tmp_path / "course-opening-auction"
    for idx, slot in enumerate(("09:15", "09:20", "09:21", "09:24")):

        def fetch(d, codes, *, process_only, slot=slot, idx=idx):
            assert codes == {A, B} and process_only
            return {
                c: {
                    "host": "fixture",
                    "trade_date": d,
                    "code": c,
                    "received_at": clock(slot + ":06").isoformat(),
                    "points": [sample(slot + ":03", 10 + idx / 10)],
                }
                for c in codes
            }

        res = auction.live_process(DAY, slot, "launchd", root=folder, now=clock(slot + ":01"), loader=fetch)
        assert res["status"] == "complete"
    source = auction.capture(
        DAY,
        "launchd",
        root=folder,
        now=clock("09:32:02"),
        scheduled_at=clock("09:32:00").isoformat(),
        build_selection=selection,
        load_references=lambda *a: {},
        query=lambda d: [
            {
                "ts_code": c,
                "trade_date": d.replace("-", ""),
                "price": 10.2,
                "vol": 400,
                "amount": 4080,
                "pre_close": 10,
            }
            for c in [A, B]
        ],
    )
    assert calls == ["roster"] and source["coverage"]["weak_0408_observed"] == 2
    assert source["coverage"]["core_expected"] == 1 and source["coverage"]["expected"] == 2
    monkeypatch.setattr(
        runner.obs,
        "_opening",
        lambda *a: (clock("09:32:06"), {c: {"price": 10.3, "pre_close": 10, "open": 10.2} for c in [A, B]}),
    )

    def fake_extras(code, opens, **kw):
        assert kw["verify_open"] is None and not opens and kw["day"] == DAY
        rows = [
            {"time": DAY + " " + t + ":00", "close": 10.4, "vol": 1, "amount": 10.4}
            for t in ("09:35", "09:40")
        ]
        return {
            "minute": {
                "rows": rows,
                "sha256": digest(rows),
                "trade_date": DAY,
                "code": code,
                "received_at": clock("09:42:03").isoformat(),
            },
            "history": {},
            "errors": [],
        }

    monkeypatch.setattr(runner.quotes, "extras", fake_extras)
    batches = runner.current_day(None, tmp_path, DAY, "morning", "launchd", True, lambda: clock("09:42:08"))
    assert batches[0]["actual_selection_sha256"] == source["selection"]["sha256"]
    assert batches[0]["auction_receipt_sha256"] == source["sha256"]
    assert report.summary(batches, "morning")["live_four"] == 2
    for item in batches[0]["rows"]:
        assert item["recorded"]["rising"] and item["trade"]["lots"] == 4
        assert item["ratios"]["vs_five"] == 2 and item["prices"]["continued"]
        assert item["live"]["final_am"] == 10.2 and item["close"] is None
    assert next(r for r in batches[0]["rows"] if r["code"] == B)["peer"]["synchronous"]
    assert report.save(tmp_path, batches, "morning", "launchd").exists()
