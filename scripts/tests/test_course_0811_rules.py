"""0811 原始量价边界。测试仅使用本地构造的日线与分钟线。"""

from datetime import date, timedelta

import pytest
from services import course_0811_rules as rules


def bar(i, o, c, v, *, low=None, factor=1):
    return {
        "trade_date": (date(2025, 1, 1) + timedelta(days=i)).isoformat(),
        "open": o,
        "high": max(o, c) + 0.1,
        "low": low or min(o, c) - 0.1,
        "close": c,
        "vol": v,
        "adj_factor": factor,
    }


def setup():
    return [
        bar(i, *v)
        for i, v in enumerate([(8, 9, 100), (9, 10, 200), (10, 11, 300), (11, 10.6, 250), (10.7, 10.3, 110)])
    ]


def test_shrinking_yin_and_structural_low():
    rows = setup()
    hit = rules.ladder(rows)
    assert (hit["yin"], hit["line"], hit["floor"]) == (2, 11, 9.9)
    assert not hit["broken"]
    rows[-1]["low"] = 9.9
    assert not rules.ladder(rows)["broken"]
    rows[-1]["low"] = 9.89
    assert rules.ladder(rows)["broken"]
    assert rules.ladder(rows[1:] + [bar(6, 11, 10, 50)]) is None


def test_one_yin_or_more_than_three_yang():
    rows = [bar(-1, 7, 8, 90)] + setup()[:-1]
    hit = rules.ladder(rows)
    assert hit["yin"] == 1 and hit["line"] == 11
    assert hit["floor"] == rows[-2]["low"]


@pytest.mark.parametrize(
    "index,field,value",
    [
        (0, "vol", 200),
        (2, "vol", 200),
        (3, "vol", 300),
        (4, "vol", 250),
        (4, "close", 10.7),
        (2, "close", 10),
        (1, "open", 6),
    ],
)
def test_ladder_strict(index, field, value):
    rows = setup()
    rows[index][field] = value
    assert rules.ladder(rows) is None


def test_factor_change_unknown():
    rows = setup()
    rows[0]["adj_factor"] = 0.98
    with pytest.raises(ValueError):
        rules.ladder(rows)


def test_wave_reclaim_after_pullback_only():
    series = [bar(i, 10, 10, 100) for i in range(245)]
    series[-2] = bar(243, 10, 9.9, 100)
    series[-1] = bar(244, 10, 10.5, 150)
    days = [b["trade_date"] for b in series]
    signal = rules.wave(series, days, days[-7])
    assert signal["restart"] and signal["near"] == [144, 233]
    assert signal["days_since_peak"] >= 0
    assert not rules.wave(series, days, days[-1])["restart"]
    series[-1]["vol"] = 149
    assert not rules.wave(series, days, days[-7])["restart"]
    series[-1]["vol"] = 150
    series[-3]["low"] = 9.1
    series[-3]["close"] = 9.1
    assert not rules.wave(series, days, days[-7])["restart"]


def test_wave_missing_date_and_factor():
    series = [bar(i, 10, 10, 100) for i in range(245)]
    days = [b["trade_date"] for b in series]
    assert rules.wave(series[50:], days, days[-5])["missing_ma"] == [233]
    broken_window = rules.wave(series[-15:], days, days[-16])
    assert (
        broken_window["peak_date"]
        is broken_window["days_since_peak"]
        is broken_window["drawdown_pct"]
        is None
    )
    with pytest.raises(ValueError):
        rules.wave(series[:-1], days, days[-5])
    series[-3]["adj_factor"] = 2
    assert rules.wave(series, days, days[-5])["restart"] is None


def test_minute_order_gap_and_down_ladder():
    rows = [
        {
            "time": f"2026-12-10 09:3{i}:00",
            "open": o,
            "high": max(o, c),
            "low": min(o, c),
            "close": c,
            "vol": v,
            "amount": v * c,
        }
        for i, (o, c, v) in enumerate(
            [
                (10, 10.3, 100),
                (10.3, 10.5, 200),
                (10.5, 11.3, 300),
                (11.3, 11.1, 100),
                (11.1, 10, 200),
                (10, 9.7, 400),
            ],
            1,
        )
    ]
    state = rules.intraday(rows, 10, 1, rules.ladder(setup()))
    assert state["breakout"] == "09:33" and state["breach"] == "09:36"
    assert state["attack"] == "09:33" and state["reverse"] == "09:36"
    assert state["red_minutes"] == state["green_minutes"] == 3
    assert state["order"] == "先越线后破位"
    assert rules.intraday(rows, 11.2, 1, rules.ladder(setup()))["gap_open"]
    rows[2]["low"] = 9
    assert rules.intraday(rows, 10, 1, rules.ladder(setup()))["order"] == "同分钟先后待核"
    assert rules.intraday(rows, 10, 1.2, rules.ladder(setup()))["breakout"] is None
