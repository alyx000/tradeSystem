"""课程 0323 月线与财报试算。构造独立的交叉、报告期和披露边界。"""

import pytest
from services.course_0323 import long_rules as r


def months():
    return [
        {
            "date": f"{2022 + i // 12}-{1 + i % 12:02d}-28",
            "close": 10 + i,
            "factor": 1,
            "volume": 100 if i < 47 else 120,
        }
        for i in range(48)
    ]


def state(difs, dea=1.0):
    return [
        {
            "date": str(i),
            "dif": v,
            "dea": dea,
            "ready": i != 0,
            "above_zero": v > 0 and dea > 0,
            "golden_cross": i > 0 and v > dea >= difs[i - 1],
        }
        for i, v in enumerate(difs)
    ]


@pytest.mark.parametrize(
    "difs,expected",
    [
        ([2, 2, 0.5, 0.9, 1.5], "2"),
        ([2, 2, 0.5, 1, 1.5], "2"),
        ([2, 2, 0.5, 0, 1.5], None),
        ([2, 2, -0.5, 0.5, 1.5], None),
        ([2, 2, 0.5, 1.3, 1.5], None),
        ([2, 0.5, 0.5, 1.5], None),
        ([2, 2, 0.5, 1.5, 1, 1.6], None),
        ([2, 2, 0.5, 0.5, 0.6], None),
    ],
)
def test_zero_sequence(difs, expected):
    assert r.dead_before_gold(state(difs)) == expected


def test_restart_requires_order_and_volume_separate(monkeypatch):
    bars = months()

    def signals(closes, dates):
        assert len(closes) == 48 and dates[-1] == bars[-1]["date"]
        return state([2, 2, 0.5, 1.5])

    monkeypatch.setattr(r, "macd_state_series", signals)
    result = r.monthly(bars)
    assert result["hit"] and result["expanded"] and result["ma5"] > result["ma10"] > result["ma20"]
    bars[-1]["volume"] = 100
    result = r.monthly(bars)
    assert result["hit"] and not result["expanded"]
    bars[-1]["close"] = 1
    assert not r.monthly(bars)["hit"]


def test_low_adjustment_and_flat_price():
    bars = months()
    local = r.position(bars, 28.5, 2)
    assert local["pct"] == 100 and local["high"] == 28.5 and local["low"] == 11
    assert r.position(bars, 10, 2)["pct"] < 0
    with pytest.raises(ValueError):
        r.position(bars[:35], 10, 1)
    with pytest.raises(ValueError):
        r.position([{**b, "close": 1} for b in bars], 1, 1)


def facts():
    annual = {str(y) + "-12-31": {"margin": n} for y, n in [(2023, 31), (2024, 36), (2025, 32)]}
    incomes = {
        "2026-09-30": 53,
        "2026-06-30": 22,
        "2026-03-31": 12,
        "2025-09-30": 45,
        "2025-06-30": 25,
        "2025-03-31": 10,
    }
    return {**annual, **{k: {"profit": v} for k, v in incomes.items()}}


def test_yoy_turn_with_flat_margin_boundary():
    m = r.earnings(facts(), "2026-12-11")
    assert m["stable"] and m["spread_pp"] == 5
    assert m["profit"] == 31 and m["prior_year"] == 20 and m["previous"] == 10
    assert m["previous_year"] == 15 and m["sequential_change"] == 21
    assert m["turn"] == "同比转增"
    assert r.low_hit(m, 25) and not r.low_hit(m, 25.01)
    raw = facts()
    raw["2025-09-30"]["profit"] = 25
    z = r.earnings(raw, "2026-12-11")
    assert z["turn"] == "由零转正" and z["yoy_pct"] is None
    raw["2025-09-30"]["profit"] = 20
    raw["2024-12-31"]["margin"] = 36.1
    z = r.earnings(raw, "2026-12-11")
    assert z["turn"] == "同比扭亏" and not r.low_hit(z, 1)
    raw["2026-09-30"]["profit"] = 20
    assert not r.earnings(raw, "2026-12-11")["turn"]


def test_already_growing_is_not_a_turn():
    raw = facts()
    raw["2026-03-31"]["profit"] = 3
    assert not r.earnings(raw, "2026-12-11")["turn"]


@pytest.mark.parametrize("bad", ["2023-12-31", "2025-06-30", "2026-03-31", "2026-09-30"])
def test_missing_no_offset_or_backfill(bad):
    raw = facts()
    del raw[bad]
    with pytest.raises(ValueError):
        r.earnings(raw, "2026-12-11")


def test_q1_and_q4_are_not_cross_year_cumulative():
    raw = facts()
    raw["2026-12-31"] = {"margin": 31, "profit": 80}
    raw["2025-12-31"]["profit"] = 70
    raw["2027-03-31"] = {"profit": 25}
    q = r.earnings(raw, "2027-04-25")
    assert q["period"] == "2027-03-31" and q["profit"] == 25 and q["previous"] == 27
    assert q["prior_year"] == 12 and q["previous_year"] == 25 and q["years"][0] == "2024-12-31"
    assert r.earnings(raw, "2026-12-11")["period"] == "2026-09-30"
    assert r.single(raw, "2026-12-31") == 27
    raw["2027-03-31"]["profit"] = float("nan")
    with pytest.raises(ValueError):
        r.earnings(raw, "2027-04-25")
