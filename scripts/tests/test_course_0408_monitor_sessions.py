"""隔离时钟与来源，核验去重、盘后对照与缺口保留。"""

import pytest
from services import course_0408_auction as auction
from services.course_0408_monitor import DIRECTORY, facts, history, observe, sessions
from services.intraday_events.evidence import digest

from .test_course_0408_monitor_facts import CODES, A, B, D, T, at
from .test_course_0408_monitor_observe import conditions, weak


def prepared(root):
    plan, q = conditions()
    plan.update(coverage={}, gaps=[], weak_packet=None)
    doc = {
        "version": sessions.VERSION,
        "trade_date": D,
        "prepared_at": at("19:00", T).isoformat(),
        "signal": plan,
        "input_by": "USER",
        "auction_sha256": None,
    }
    auction.publish(root / DIRECTORY / "prepared" / D / "selection.json", doc)
    return doc, q


def baseline(root, metric=None):
    sample = {"after_count": 21, "after_positive": 14, "after_median": 1.5, "dates": 6}
    sample.update(metric or {})
    grouped = history.statistics.aggregate([])
    for row in grouped.values():
        row["groups"]["condition"] = {
            k: dict(history.statistics.summary([], 1), **sample) for k in ("yes", "no", "unknown")
        }
    data = {
        "days": 20,
        "observed": 20,
        "aggregate": grouped,
        "by_source": {"live": grouped},
        "sessions": [],
        "status": "partial",
    }
    auction.publish(
        root / DIRECTORY / "replay" / T / (digest(data) + ".json"),
        {
            "trade_date": T,
            "version": sessions.VERSION,
            "archived_at": at("20:50", T).isoformat(),
            "report": data,
        },
    )
    return sessions.freeze(root, T, data, D, "USER", lambda: at("21:00", T))


def setup_inputs(root, monkeypatch):
    doc, q = prepared(root)
    matrix = observe.evaluate(doc["signal"], q, q, {A: weak()}, {B}, False)
    monkeypatch.setattr(facts, "calendar", lambda conn, day: {"previous": T, "is_open": True})
    monkeypatch.setattr(
        observe,
        "window",
        lambda *a, **kw: (
            matrix,
            {
                "auction": {"status": "complete"},
                "prior": {"status": "complete"},
                "current": {"status": "complete"},
                "core_sha256": "s",
            },
            {},
        ),
    )
    return matrix


def run(tmp_path, slot="09:42", when=None, save=True, actor="launchd"):
    return sessions.track(None, tmp_path, D, slot, actor, save, lambda: when or at(slot))[0]


def test_first_hits_dedup_not_redispatched_and_original_counts_survive(tmp_path, monkeypatch):
    matrix = setup_inputs(tmp_path, monkeypatch)
    baseline(tmp_path)
    assert not (tmp_path / DIRECTORY / "live").exists()
    assert run(tmp_path, save=False)["matrix"] == matrix
    assert not (tmp_path / DIRECTORY / "live").exists()
    obj = run(tmp_path)
    assert len(obj["alerts"]) == len(obj["first"]) == 3
    assert obj == run(tmp_path)
    next_obj = run(tmp_path, "09:52")
    assert next_obj["alerts"] == next_obj["first"] == []
    assert all(r["condition"] for r in next_obj["matrix"]["string"])
    assert len(sessions.read_slots(tmp_path, D, digest(facts.read_plan(tmp_path, D, T)))) == 2
    with pytest.raises(ValueError):
        run(tmp_path, "09:42", when=at("09:52"))
    with pytest.raises(ValueError):
        run(tmp_path, "09:42", actor="USER")
    path = tmp_path / DIRECTORY / "live" / D / "0942.json"
    path.write_text("{}")
    with pytest.raises((KeyError, ValueError)):
        run(tmp_path, "10:02")


@pytest.mark.parametrize(
    "invalid",
    [{"after_count": 19}, {"dates": 4}, {"after_median": -1}, {"after_positive": 10}, {"after_median": None}],
)
def test_gate_keeps_all_observations_and_blocks_alerts_on_sparse_or_poor_feedback(
    tmp_path, monkeypatch, invalid
):
    setup_inputs(tmp_path, monkeypatch)
    baseline(tmp_path, invalid)
    obj = run(tmp_path)
    assert len(obj["first"]) == 3 and not obj["alerts"]


def test_no_baseline_no_alert_and_no_after_the_fact_enabling(tmp_path, monkeypatch):
    setup_inputs(tmp_path, monkeypatch)
    assert not run(tmp_path)["alerts"]
    with pytest.raises(ValueError):
        sessions.freeze(
            tmp_path, T, {"days": 20, "observed": 20, "aggregate": {}}, D, "USER", lambda: at("09:42")
        )
    baseline(tmp_path)
    assert not run(tmp_path, "09:52")["alerts"]


def test_missing_0942_never_becomes_late_alert_or_reconstructed_true(tmp_path, monkeypatch):
    setup_inputs(tmp_path, monkeypatch)
    baseline(tmp_path)
    doc = run(tmp_path, "09:52")
    assert len(doc["first"]) == 3 and doc["alerts"] == []
    today = {
        c: {"trade_date": D, "open": 10, "close": 10.4, "adj_factor": 1, "pre_close": 10, "up_limit": 11}
        for c in CODES
    }
    result = sessions.feedback(tmp_path, D, T, today)
    assert result["sampled"] == ["09:52"] and result["missing"][0] == "09:42"
    assert all(r["flags"]["condition"] is None for r in result["events"])
    assert all(r["outcomes"]["1"]["after"] is None for r in result["events"])
    assert len(result["first"]) == 3
    assert result["first"][0]["after"] == pytest.approx(1.9608)


def test_missing_feedback_does_not_become_a_loss(tmp_path, monkeypatch):
    setup_inputs(tmp_path, monkeypatch)
    baseline(tmp_path)
    run(tmp_path)
    result = sessions.feedback(tmp_path, D, T, {})
    assert result["alert_check"]["status"] == "missing_data"
    assert all(r["after"] is None for r in result["first"])
    assert result["summary"]["volume"]["horizons"]["1"]["missing"] == 1
    assert result["summary"]["volume"]["horizons"]["1"]["positive"] is None


def test_history_preserves_open_day_gap_and_bounds(tmp_path, monkeypatch):
    plan, q = conditions()
    earlier, prior = "2026-12-09", "2026-12-10"
    monkeypatch.setattr(history, "calendar", lambda c, d: {"is_open": True, "history": [earlier, prior, T]})

    def pull(conn, root, d):
        if d == prior:
            raise ValueError()
        return dict(plan, date=d), {
            c: {"trade_date": d, "open": 10, "close": 10.4, "pre_close": 10, "adj_factor": 1} for c in CODES
        }

    monkeypatch.setattr(facts, "signal", pull)
    monkeypatch.setattr(
        observe, "window", lambda *a, **k: (observe.evaluate(plan, q, q, {}, set(), True), {}, {})
    )
    r = history.build(None, tmp_path, D, 3, lambda: at("15:10"))
    assert len(r["sessions"]) == 3 and r["observed"] == 2 and r["sessions"][1]["status"] == "source_failed"
    assert r["events"][0]["outcomes"]["1"]["status"] == "missing_data"
    with pytest.raises(ValueError):
        history.build(None, tmp_path, D, 3, lambda: at("09:42"))


@pytest.mark.parametrize("present", [True, False])
def test_history_prefers_sealed_live_and_never_infers_from_missing_slot(tmp_path, monkeypatch, present):
    setup_inputs(tmp_path, monkeypatch)
    if present:
        run(tmp_path)
    monkeypatch.setattr(history, "calendar", lambda c, d: {"is_open": True, "history": [T]})
    monkeypatch.setattr(observe, "window", lambda *a, **k: pytest.fail("禁止用回放代替实采"))
    today = {c: {"trade_date": D, "open": 10, "close": 10.4, "pre_close": 10, "adj_factor": 1} for c in CODES}
    # 事后重算名单发生变化时，仍按当时封存的对象计。
    monkeypatch.setattr(
        facts, "signal", lambda c, r, d: ({"date": d, "models": {}, "status": "partial"}, today)
    )
    h = history.build(None, tmp_path, D, 1, lambda: at("17:00"))
    assert h["sessions"][0]["source"] == ("live" if present else "missing_live")
    weak_row = next(e for e in h["events"] if e["mode"] == "weak")
    assert weak_row["flags"]["condition"] is (True if present else None)
    assert weak_row["outcomes"]["1"]["positive"]
    assert (weak_row["outcomes"]["1"]["after"] is not None) == present


def test_prior_night_missing_auction_only_linked_during_preopen_without_reselect(tmp_path, monkeypatch):
    plan, _ = conditions()
    packet = {
        "previous": T,
        "source_sha256": "abc",
        "candidates": plan["models"]["weak"],
        "status": "partial",
    }
    plan["weak_packet"] = packet
    monkeypatch.setattr(facts, "calendar", lambda conn, day: {"previous": T, "is_open": True})
    record = facts.prepare(None, tmp_path, D, "launchd", True, lambda: at("22:49", T), prior_plan=plan)
    assert record["auction_sha256"] is None
    path = tmp_path / DIRECTORY / "prepared" / D / "selection.json"
    original = path.read_bytes()
    valid = dict(packet, trade_date=D, prepared_at=at("07:01").isoformat())
    monkeypatch.setattr(auction, "read_packet", lambda *a: dict(valid, source_sha256="wrong"))
    assert facts.prepare(None, tmp_path, D, "launchd", True, lambda: at("07:03"))["auction_sha256"] is None
    monkeypatch.setattr(auction, "read_packet", lambda *a: valid)
    data = facts.prepare(None, tmp_path, D, "launchd", True, lambda: at("07:05"))
    assert data["auction_sha256"] == digest(valid) and facts.read_plan(tmp_path, D, T) == data
    assert path.read_bytes() == original
    with pytest.raises(ValueError):
        facts.prepare(None, tmp_path, D, "launchd", True, lambda: at("09:15"))


def test_alert_comparison_uses_only_original_alerts_and_common_later_prices():
    from services.course_0408_monitor import display

    c, extra = CODES[2:4]
    first = {
        "trade_date": D,
        "alerts": [{"code": stock, "mode": "volume"} for stock in (A, B, c)],
    }
    later = {
        "trade_date": D,
        "matrix": {
            "volume": [
                {"code": A, "condition": True, "price": 10.0},
                {"code": B, "condition": False, "price": 20.0},
                {"code": c, "condition": None, "price": 30.0},
                {"code": extra, "condition": True, "price": 10.0},
            ]
        },
    }
    slots = {"09:42": first, "09:52": later, "10:02": {"alerts": []}}
    snapshot = digest(slots)
    assert sessions.alert_check({"09:52": later})["status"] == "missing_data"
    assert sessions.alert_check({"09:42": first}, as_of=at("09:51"))["status"] == "pending"
    assert sessions.alert_check({"09:42": first, "10:02": later})["status"] == "missing_data"
    assert sessions.alert_check({"09:42": dict(first, alerts=[])})["modes"] == {}
    live = sessions.alert_check(slots)
    tracked = live["modes"]["volume"]
    assert tracked["all"]["count"] == 3 and tracked["all"]["known"] is None
    assert all(tracked[k]["count"] == 1 for k in ("kept", "dropped", "unknown"))
    closes = {
        ("volume", A): {"status": "complete", "price": 11.0},
        ("volume", B): {"status": "complete", "price": 19.0},
        ("volume", c): {"status": "missing_data"},
    }
    review = sessions.alert_check(slots, outcomes=closes, today={})
    assert review["status"] == "partial" and digest(slots) == snapshot
    checked = review["modes"]["volume"]
    assert checked["all"] == {"count": 3, "known": 2, "positive": 1, "median": 2.5}
    assert checked["kept"]["median"] == 10.0 and checked["dropped"]["median"] == -5.0
    assert checked["unknown"]["known"] == 0 and checked["unknown"]["positive"] is None
    assert "仍满足" in display._alert_check(live) and "09:52 至收盘" in display._alert_check(review)
    with pytest.raises(ValueError):
        sessions.alert_check({**slots, "09:52": dict(later, trade_date=T)})


def test_alert_followup_includes_multiple_modes_but_not_new_hits(tmp_path, monkeypatch):
    matrix = setup_inputs(tmp_path, monkeypatch)
    baseline(tmp_path)
    run(tmp_path)
    matrix["volume"][0]["condition"] = False
    matrix["weak"][0]["condition"] = None
    run(tmp_path, "09:52")
    data = sessions.feedback(tmp_path, D, T, {})["alert_check"]
    assert data["modes"]["weak"]["unknown"]["count"] == 1
    assert data["modes"]["volume"]["dropped"]["count"] == 1
    assert data["modes"]["string"]["kept"]["count"] == 1
    assert data["modes"]["string"]["kept"]["median"] is None


def test_threshold_corruption_stops_alerts_but_not_tracking(tmp_path, monkeypatch):
    setup_inputs(tmp_path, monkeypatch)
    frozen = baseline(tmp_path)
    src = tmp_path / DIRECTORY / "replay" / T / (frozen["replay_sha256"] + ".json")
    src.write_text("{}")
    data = run(tmp_path)
    assert data["threshold_status"] == "source_failed" and data["first"] and not data["alerts"]
    assert data["status"] == "partial"
