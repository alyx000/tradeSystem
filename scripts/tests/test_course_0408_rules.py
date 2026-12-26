"""0408 只用截至信号日可得的量价。"""

from datetime import date, timedelta

import pytest
from services import course_0408_rules as rules


def series(n=26):
    return [
        {
            "trade_date": (date(2026, 1, 1) + timedelta(days=i)).isoformat(),
            "open": 10,
            "high": 10.5,
            "low": 9.5,
            "close": 10,
            "pre_close": 10,
            "vol": 100,
            "amount": 100,
            "adj_factor": 1,
            "pct_chg": 0,
            "up_limit": 11,
            "down_limit": 9,
        }
        for i in range(n)
    ]


def test_crossover_requires_yesterdays_mean_and_today_above_both():
    bars = series(14)
    assert rules.volume_cross(bars) is None
    bars[-1].update(vol=200, amount=1)
    hit = rules.volume_cross(bars)
    assert hit["vma5"] == 120 and hit["strong"] and hit["trend"] is None
    assert hit["ratio"] == pytest.approx(200 / 120, abs=1e-4)
    bars[-2]["vol"] = 120
    assert rules.volume_cross(bars) is None
    bars[-2]["vol"] = 100
    bars[-1]["vol"] = 105
    assert rules.volume_cross(bars)["strong"] is False
    bars[0]["vol"] = 1000
    bars[-2]["vol"] = 200
    bars[-1]["vol"] = 99
    assert rules.volume_cross(bars) is None


@pytest.mark.parametrize("key", ["missing", "split", "zero", "nan", "reference"])
def test_volume_bad_windows_unknown(key):
    bars = series(14)
    bars[-1]["vol"] = 500
    if key == "missing":
        bars[1] = None
    elif key == "split":
        bars[5]["adj_factor"] = 1.001
    elif key == "reference":
        bars[-1]["pre_close"] = 9.9
    else:
        bars[-2]["vol"] = 0 if key == "zero" else float("nan")
    with pytest.raises(rules.Gap):
        rules.volume_cross(bars)


def weak():
    bars = series()
    bars[-3].update(open=11, high=11, close=11, low=11)
    bars[-2].update(open=12.1, high=12.1, close=12.1, low=12.1, pre_close=11, up_limit=12.1)
    bars[-1].update(
        open=12.6,
        high=12.7,
        low=12.1,
        close=12.3,
        pre_close=12.1,
        vol=200,
        down_limit=10.89,
        up_limit=13.31,
    )
    return bars


def test_weak_false_yin_intersection_and_preference():
    bars = weak()
    hit = rules.weak_seed(bars)
    assert hit["preferred"] and hit["false_yin"] and hit["no_gap"] and hit["one_word"]
    bars[-1]["low"] = 12.11
    assert not rules.weak_seed(bars)["preferred"]
    bars[-1].update(low=11, close=11.2)
    hit = rules.weak_seed(bars)
    assert not hit["preferred"] and hit["no_gap"]


@pytest.mark.parametrize("key", ["one", "shrink", "floor", "not_yin"])
def test_weak_exclusions(key):
    bars = weak()
    if key == "one":
        bars[-3]["up_limit"] = 11.1
    if key == "shrink":
        bars[-1]["vol"] = 100
    if key == "floor":
        bars[-1].update(low=10.89, close=10.89)
    if key == "not_yin":
        bars[-1]["open"] = bars[-1]["close"]
    assert rules.weak_seed(bars) is None


def test_price_limit_cannot_be_inferred_from_percent():
    bars = weak()
    bars[-2]["up_limit"] = None
    with pytest.raises(rules.Gap):
        rules.weak_seed(bars)


def string_bars():
    bars = series()
    for i in range(6):
        bars[-7 + i].update(
            open=10 + i / 10,
            close=10.1 + i / 10,
            pre_close=10 + i / 10,
            low=10 + i / 10,
            high=10.7,
            vol=100,
            pct_chg=1,
        )
    bars[-7].update(vol=170, pct_chg=7)
    bars[-1].update(open=10.6, high=10.8, low=10, close=10.4, pre_close=10.6, vol=160)
    return bars


def test_string_compare_whole_run_and_only_first_yin():
    bars = string_bars()
    hit = rules.string_yin(bars)
    assert hit["length"] == 6 and hit["over_last"] and not hit["over_max"]
    assert hit["trend"] == "多头"
    bars[-1].update(vol=171, amount=1)
    assert rules.string_yin(bars)["over_max"]
    bars[-2]["open"] = 10.6
    assert rules.string_yin(bars) is None


@pytest.mark.parametrize("key", ["prior_limit", "too_large", "too_short"])
def test_string_all_bulls_must_pass(key):
    bars = string_bars()
    if key == "prior_limit":
        bars[-7]["up_limit"] = bars[-7]["close"]
    if key == "too_large":
        bars[-7]["pct_chg"] = 7.01
    if key == "too_short":
        bars[-6]["open"] = bars[-6]["close"]
    assert rules.string_yin(bars) is None


def test_unknown_run_start_and_missing_limit_are_not_passes():
    bars = string_bars()
    with pytest.raises(rules.Gap):
        rules.string_yin(bars[-7:])
    bars[-7]["up_limit"] = None
    with pytest.raises(rules.Gap):
        rules.string_yin(bars)


def test_theme_counts_and_capacities_have_exact_boundaries():
    codes = {str(i) for i in range(30)}
    rows = {k: {"close": 11, "pre_close": 10, "up_limit": 11, "amount": 2_000_000} for k in codes}
    rows["0"].update(close=12, up_limit=12)
    limits = {str(i) for i in range(10)}
    members = {str(i) for i in range(21)}
    a = rules.breadth(members, codes, limits, rows)
    assert a["top_count"] == 21 and not a["concentrated"] and a["mixed"] and a["at_least_ten"]
    assert not a["over_ten"] and not a["capacity"]
    rows["1"]["amount"] += 1
    b = rules.breadth(members | {"21"}, codes, limits | {"10"}, rows)
    assert b["concentrated"] and b["over_ten"] and b["capacity"] == ["1"]
    assert rules.breadth(members, None, limits, rows)["concentrated"] is None


def test_reexpansion_requires_cross_then_shrinking_yin_then_fresh_volume():
    bars = series()
    bars[-3]["vol"] = 200
    bars[-2].update(open=10.1, vol=90)
    bars[-1].update(open=9.9, vol=215)
    assert rules.reexpand(bars)["start"] == bars[-3]["trade_date"]
    bars[-1]["vol"] = 91
    assert rules.reexpand(bars) is None
    bars[-1]["vol"] = 215
    bars[-2]["open"] = 9.9
    assert rules.reexpand(bars) is None


def test_precision_change_is_only_a_raw_observation():
    bars = series()
    bars[-1]["vol"] = 500
    bars[-3]["adj_factor"] = 1.0002
    with pytest.raises(rules.Gap):
        rules.volume_cross(bars)
    assert rules.unconfirmed_cross(bars) is True
    bars[-4] = None
    assert rules.unconfirmed_cross(bars) is False


@pytest.mark.parametrize(
    ("known", "unknown", "at_least", "over"),
    [
        (0, 10, None, False),
        (9, 1, None, False),
        (10, 1, True, None),
        (11, 2, True, True),
        (8, 1, False, False),
    ],
)
def test_overlapping_unverified_limits_cannot_be_decided(known, unknown, at_least, over):
    codes = {str(i) for i in range(known + unknown)}
    confirmed = {str(i) for i in range(known)}
    quotes = {k: {"close": 11, "pre_close": 10, "up_limit": 11, "amount": 100} for k in codes}
    info = rules.breadth(codes, None, confirmed, quotes, codes - confirmed)
    assert info["at_least_ten"] is at_least and info["over_ten"] is over
    assert info["mixed"] is None
    if not known:
        assert info["n10"] is None and info["n20"] is None
