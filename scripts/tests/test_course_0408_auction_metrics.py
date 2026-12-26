"""信号、分钟与结果的口径必须分离。"""

from services import course_0408_auction_metrics as m

SEED = {
    "open": 11,
    "close": 10,
    "vol": 10000,
    "prior_opens": {str(i): 10 for i in range(5)},
    "peer_groups": {"题材": ["甲", "乙", "丙"]},
}
SLOTS = {
    "09:20": {"price": 9.8, "unmatched": -200},
    "09:21": {"price": 9.9, "unmatched": -50},
    "09:24": {"price": 10.1, "unmatched": 30},
}


def test_signal_and_book_require_different_evidence():
    assert m.direction(SLOTS) == {"rising": True, "net_delta": 230, "improving": True}
    missing = {k: v for k, v in SLOTS.items() if k != "09:21"}
    assert m.direction(missing) == {"rising": None, "net_delta": 230, "improving": True}
    assert m.direction({}) == {"rising": None, "net_delta": None, "improving": None}
    assert m.direction(dict(SLOTS, **{"09:21": SLOTS["09:20"]}))["rising"] is False


def test_lots_use_same_unit_and_strict_baseline():
    history = {str(i): {"lots": 100} for i in range(5)}
    assert m.ratios(SEED, {"lots": 150}, history) == {
        "vs_previous_pct": 1.5,
        "vs_five": 1.5,
        "above_mean": True,
    }
    history.pop("0")
    assert m.ratios(SEED, {"lots": 150}, history)["vs_five"] is None
    assert m.ratios(SEED, None, history)["vs_previous_pct"] is None


def test_price_repair_cannot_be_inferred_from_aftermarket_or_dividend():
    info = m.prices(SEED, 11, 10, 11.1, 11.2, 10.9)
    assert (
        info["open_above_previous"]
        and info["body_repaired"]
        and info["continued"]
        and not info["close_above_open"]
    )
    assert m.prices(SEED, 11, 9.9, 11.1, 11.2, None)["body_repaired"] is None
    assert m.prices(SEED, 11, 10, 11.1, None, None)["continued"] is None
    assert m.prices(SEED, None, 10, 11.1, 11.2, None)["open_above_previous"] is None


def test_only_known_frozen_core_peers_and_same_direction():
    evidence = {"乙": {"pre_close": 8, "price": 8.3}, "丙": {"pre_close": 5, "price": 4}}
    r = m.resonance("甲", SEED, {"甲", "乙", "丁"}, evidence, 10.1, 10)
    assert r["synchronous"] is True and r["codes"] == ["乙"]
    assert m.resonance("甲", SEED, {"甲"}, evidence, 10.1, 10)["synchronous"] is None
    assert m.resonance("甲", SEED, {"乙"}, {}, 10.1, 10)["synchronous"] is None
    assert m.resonance("甲", SEED, {"丙"}, evidence, 10.1, 10)["synchronous"] is False


def test_missing_minutes_conflicts_and_strictly_separate_replay():
    observed = {"price_0935": 10, "price_0940": None, "slots": {}}
    minute = {
        "rows": [
            {"time": "2026-12-11 09:35:00", "close": 11, "vol": 200, "amount": 2000},
            {"time": "2026-12-11 09:40:00", "close": 12, "vol": 300, "amount": 3000},
        ]
    }
    out = m.minute_prices(observed, minute)
    assert out["price_0935"] is None and out["price_0940"] == 12 and out["conflicts"] == ["09:35"]
    assert observed["price_0935"] == 10 and observed["price_0940"] is None
    minute["rows"][-1]["vol"] = 0
    assert m.minute_prices(observed, minute)["price_0940"] is None
