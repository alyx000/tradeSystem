"""二次确认、口径与次日效果。正式和历史严格隔离。"""

from services.course_0408_monitor import observe
from services.course_0408_monitor import statistics as stats
from tests.test_course_0408_monitor_facts import CODES, A, B, D, quote, signal


def weak(replay=False):
    return {
        "code": A,
        "trade": {"price": 10.0, "lots": 25},
        "opening": 10.0,
        "reference": 10.0,
        "preferred": True,
        "recorded": {"rising": not replay},
        "reconstructed": {"rising": True},
        "ratios": {"vs_five": 1.5, "vs_previous_pct": 1},
        "prices": {"continued": True, "body_repaired": True},
        "intraday": {"price_0935": 10.2, "price_0940": 10.3},
        "peer": {"synchronous": None},
        "live": {"listed": True, "slots": {s: {} for s in ("09:15", "09:20", "09:21", "09:24")}},
        "auction": {"checkpoints": {s: {} for s in ("09:15", "09:20", "09:21", "09:24")}},
        "history": {},
        "gaps": [],
    }


def conditions():
    s = signal()
    item = s["models"]["weak"][0]
    s["models"]["volume"] = [dict(item, strong=True)]
    s["models"]["string"] = [dict(item, over_max=True)]
    q = {c: quote() for c in CODES}
    return s, q


def test_link_requires_known_independent_data_and_both_prices():
    s, q = conditions()
    result = observe.evaluate(s, q, q, {A: weak()}, {B}, False)
    assert all(result[k][0]["condition"] for k in ("volume", "string", "weak"))
    assert result["mainline"][0]["condition"] is False
    broken = observe.evaluate(s, {**q, A: quote(9.8)}, q, {A: weak()}, {B}, False)
    assert broken["volume"][0]["condition"] is False
    missing = observe.evaluate(s, {}, q, {A: weak()}, {B}, False)
    assert missing["volume"][0]["condition"] is None
    q[A]["pre_close"] = 8
    assert observe.evaluate(s, q, q, {A: weak()}, {B}, False)["string"][0]["condition"] is None


def test_no_cross_use_of_replay_and_live():
    s, q = conditions()
    r = weak(replay=True)
    assert observe.evaluate(s, q, q, {A: r}, set(), False)["weak"][0]["condition"] is False
    assert observe.evaluate(s, q, q, {A: r}, set(), True)["weak"][0]["condition"] is True
    r["auction"]["checkpoints"].pop("09:15")
    assert observe.evaluate(s, q, q, {A: r}, set(), True)["weak"][0]["condition"] is None
    r = weak(replay=True)
    r["trade"] = None
    assert observe.evaluate(s, q, q, {A: r}, set(), True)["weak"][0]["condition"] is None
    assert observe.evaluate(s, q, q, {}, set(), False)["weak"][0]["condition"] is None


def test_effects_keep_unknown_and_immature_separate():
    s, q = conditions()
    matrix = observe.evaluate(s, q, q, {A: weak()}, {B}, False)
    next_day = {
        c: {
            "trade_date": D,
            "open": 10.1,
            "close": 10.5,
            "pre_close": 10,
            "adj_factor": 1,
            "vol": 100,
            "up_limit": 11,
        }
        for c in CODES
    }
    events = stats.measure(s, matrix, [(D, next_day)])
    string = next(r for r in events if r["mode"] == "string")
    assert string["outcomes"]["1"]["positive"] and string["outcomes"]["5"]["status"] == "not_due"
    assert next(r for r in events if r["mode"] == "mainline")["outcomes"]["1"]["ret"] == 5
    missing = stats.measure(s, matrix, [(D, {})])
    rows = [r for r in events + missing if r["mode"] == "string"]
    summ = stats.summary(rows, 1)
    assert (summ["known"], summ["positive"], summ["missing"], summ["pending"]) == (1, 1, 1, 0)
    assert stats.summary(rows, 3)["positive"] is None and stats.summary(rows, 3)["pending"] == 2
    assert stats.summary([], 1)["median"] is None


def test_no_overlapping_group_as_stock_total_or_future_leak():
    s, q = conditions()
    s["models"]["mainline"].append(dict(s["models"]["mainline"][0], code="another", name="另一个"))
    matrix = observe.evaluate(s, q, q, {A: weak()}, {B}, False)
    assert len(matrix["mainline"]) == 2
    assert all("close_return" not in row for rows in matrix.values() for row in rows)
    assert all(r["outcomes"]["1"]["status"] == "not_due" for r in stats.measure(s, matrix, []))
