"""0812 课堂边界。测试只使用虚构行情。"""

import pytest
from services.course_0812 import rules


def bar(time, close, high=None, vol=100, mean=None):
    return {
        "time": "2026-12-11 " + time + ":00",
        "close": close,
        "high": high or close,
        "low": min(close, mean or close),
        "open": close,
        "vol": vol,
        "amount": (mean or close) * vol,
    }


@pytest.mark.parametrize(
    "price,up,down,expected",
    [
        (10.60, False, False, "eligible"),
        (10.61, False, False, "above"),
        (9, False, True, "limit_down"),
        (11, True, False, "resealed"),
        (10.59, True, True, "invalid"),
    ],
)
def test_break_day(price, up, down, expected):
    assert rules.break_day(price, 10, up, down) == expected


def test_only_high_strictly_over_unrounded_line_counts():
    path = rules.path([bar("09:31", 10.6), bar("09:32", 10.59, 10.6)], 10)
    assert path["first"] is None and path["recross"] is None
    assert path["first_half_hour"] is None
    assert rules.path([bar("09:31", 49.96, 49.97)], 47.14)["first"] is not None


def test_separate_closed_minutes_and_vwap():
    minute = [
        bar("13:28", 10.55, vol=50),
        bar("13:29", 10.63, vol=200),
        bar("13:30", 10.6, 10.7, 60),
        bar("13:31", 10.4, vol=40),
        bar("13:32", 10.55, vol=50),
        bar("13:33", 10.78, vol=240),
    ]
    path = rules.path(minute, 10)
    assert [path[k]["at"] for k in ("first", "pullback", "recross")] == [
        "13:29",
        "13:30",
        "13:33",
    ]
    assert path["pullback"]["close_pct"] == 6.0
    assert path["pullback_mean_vol"] == 50
    assert path["first_expanded"] and path["contracted"] and path["reexpanded"]
    assert not path["held_vwap"] and path["reclaimed_at"] == "13:33"


def test_no_intrabar_order_inference_or_synthetic_trades():
    path = rules.path(
        [
            bar("09:31", 10.4, 10.8),
            bar("09:32", 10.7, 10.8, 0),
            bar("09:33", 10.5, 10.8),
        ],
        10,
    )
    assert path["first"]["at"] == "09:31"
    assert path["pullback"]["at"] == "09:33" and path["recross"] is None
    assert path["first_expanded"] is None and path["reexpanded"] is None
    assert path["intrabar_uncertain"] is True


def test_gap_open_and_lunch_are_separate():
    result = rules.path([bar("09:31", 10.7), bar("09:32", 10.6), bar("09:33", 10.71)], 10)
    assert result["open_above"] is True and result["first"]["at"] == "09:31"
    path = rules.path([bar("11:30", 10.3), bar("13:01", 10.7)], 10)
    assert path["first_expanded"] is None


def test_first_half_hour_fixed_even_after_later_high():
    rows = [bar(f"09:{t:02}", 10.1) for t in range(31, 60)] + [
        bar("10:00", 10.3),
        bar("10:01", 11),
    ]
    p = rules.path(rows, 10)
    assert p["first_half_hour"]["high_pct"] == 3.0 and p["first"]["at"] == "10:01"


def test_vwap_touch_is_not_a_break_and_recovery_must_be_strict():
    result = rules.path(
        [
            bar("09:31", 10.7),
            bar("09:32", 10.5),
            bar("09:33", 10.6),
            bar("09:34", 10.7),
        ],
        10,
    )
    assert not result["held_vwap"] and result["reclaimed_at"] == "09:34"


def test_ties_at_second_and_nonpositive_leaders():
    rows = [{"name": k, "change_pct": v} for k, v in zip("abcd", (3, 4, 3, -2))]
    assert {r["name"] for r in rules.leaders(rows)} == set("abc")
    assert rules.leaders([{"name": "x", "change_pct": 0}]) == []


def test_contradictory_limit_labels():
    assert rules.break_day(10.1, 10, False, True) == "invalid"
    assert rules.break_day(9, 10, True, False) == "invalid"


def test_broken_turnover_does_not_invalidate_price_or_invent_vwap():
    rows = [bar("09:31", 10.61), bar("09:32", 10.41), bar("09:33", 10.7)]
    rows[1]["amount"] = 100000
    result = rules.path(rows, 10)
    assert result["recross"]["at"] == "09:33"
    assert result["vwap_gaps"] == ["09:32"]
    assert result["held_vwap"] is None and result["recross"]["vwap"] is None
    assert result["first"]["vwap"] == 10.61


def test_price_precision_tolerance():
    rows = [bar("09:31", 10.61)]
    rows[0]["amount"] = 1062
    assert rules.path(rows, 10)["vwap_gaps"] == []
