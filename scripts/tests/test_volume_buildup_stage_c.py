from datetime import date, timedelta

import pytest
from tools.volume_buildup import stage_c as c


def sample():
    days = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(29)]
    rows = {
        d: {"vol": 100, "open": 10, "low": 9, "high": 12, "close": 10, "adj_factor": 1}
        for d in days
    }
    for d, vol in zip(days[-6:], [130, 200, 180, 220, 160, 140]):
        rows[d]["vol"] = vol
    rows[days[-6]]["close"] = 11
    rows[days[-2]]["close"] = 10.5
    rows[days[-1]]["close"] = 9.5
    return days, rows, {d: 11 for d in days[-9:]}


def test_boundary_and_moderate_dip():
    days, rows, up = sample()
    state, event = c.classify(days, rows, up, 9)
    assert state == "matched"
    assert event["volume_ratio"] == 2 and event["today_ratio"] == 0.7
    assert event["limit_date"] == days[-6] and event["pullback_bars"] == 2
    rows[days[-4]]["vol"] = 160
    rows[days[-3]]["vol"] = 240
    assert c.classify(days, rows, up, 9)[0] == "matched"


@pytest.mark.parametrize(
    "index,key,value,reason",
    [
        (-4, "vol", 159, "high_volume_failed"),
        (-3, "vol", 219.9, "high_volume_failed"),
        (-2, "vol", 140, "contraction_failed"),
        (-1, "vol", 140.1, "contraction_failed"),
        (-1, "close", 10, "contraction_failed"),
        (-1, "close", 11, "latest_limit_too_recent"),
        (-4, "low", 8.99, "broken"),
        (-2, "adj_factor", 0.99, "broken"),
        (-8, "vol", 0, "missing_data"),
        (-2, "adj_factor", None, "missing_data"),
        (-3, "low", float("nan"), "missing_data"),
        (-1, "close", 11.3, "missing_limit"),
    ],
)
def test_failures(index, key, value, reason):
    days, rows, up = sample()
    rows[days[index]][key] = value
    assert c.classify(days, rows, up, 9) == (reason, None)


def test_price_adjustment_and_limit_reset():
    days, rows, up = sample()
    rows[days[-2]].update(low=5, high=6, open=5, close=5.25, adj_factor=2)
    assert c.classify(days, rows, up, 9)[0] == "matched"
    assert c.classify(days, rows, up, 9.5)[0] == "limit_down"
    assert c.classify(days, rows, up, None)[0] == "missing_limit"
    del up[days[-2]]
    assert c.classify(days, rows, up, 9)[0] == "missing_limit"
    del rows[days[-2]]
    assert c.classify(days, rows, up, 9)[0] == "missing_data"


def test_expiry_and_holes():
    days, rows, up = sample()
    rows[days[-3]]["close"] = 10.8
    rows[days[-1]]["close"] = 10.7
    for i, vol in enumerate([130, 120, 100, 90]):
        d = (date.fromisoformat(days[-1]) + timedelta(days=1)).isoformat()
        rows[d] = dict(rows[days[-1]], vol=vol, close=10.7)
        up[d] = 11
        days.append(d)
        state, event = c.classify(days, rows, up, 9)
        if i < 3:
            assert event["pullback_bars"] == 3 + i
        else:
            assert state == "no_limit"
    days, rows, up = sample()
    del rows[days[-25]]
    assert c.classify(days, rows, up, 9)[0] == "missing_data"


def test_history_and_coverage():
    days, rows, up = sample()
    _, e = c.classify(days, rows, up, 9)
    codes = ["600001.SH", "600002.SH", "600003.SH", "600004.SH"]
    before = {k: dict(e, date=days[-2], code=k, name="样本") for k in codes}
    today = {codes[0]: dict(e, code=codes[0], name="当日")}
    scans = {
        days[-2]: (dict.fromkeys(codes, "matched"), before),
        days[-1]: (
            dict(zip(codes, ["matched", "no_limit", "missing_data", "limit_down"])),
            today,
        ),
    }
    group = c.summarize(days[-5:], scans)
    assert c.current(group) == today
    assert group["counts"] == {
        "current": 1,
        "union": 2,
        "pending": 1,
        "excluded": 1,
        "verified_days": 2,
        "unknown": 1,
        "total": 4,
    }
    assert group["status"] == "partial"
    assert "历史资格待核1只" in c.summary(group)
    assert "仅历史" in c.report(group) and "来源失败" in c.report(group)
    featured = {}
    c.highlight(group, featured)
    assert list(featured) == [codes[0]]
    group["rows"].append(group["rows"][0])
    with pytest.raises(ValueError):
        c.current(group)


def test_day_scan_and_source_integrity(tmp_path):
    import pandas as pd

    days, rows, up = sample()
    code = "600001.SH"
    states = [{"code": code, "name": "样本"}, {"code": "920001.BJ", "name": "北交"}]
    daily = pd.DataFrame(
        [dict(row, ts_code=code, trade_date=d) for d, row in rows.items()]
    )
    limits = {
        d: [{"ts_code": code, "trade_date": d, "up_limit": u, "down_limit": 9}]
        for d, u in up.items()
    }
    assert c.scan_day(days, daily, states, limits)[0] == {code: "matched"}
    with pytest.raises(ValueError, match="重复"):
        c.scan_day(days, pd.concat([daily, daily]), states, limits)
    with pytest.raises(ValueError, match="重复"):
        c.scan_day(days, daily, states * 2, limits)
    limits[days[-1]][0]["trade_date"] = days[-2]
    with pytest.raises(ValueError, match="错日"):
        c.scan_day(days, daily, states, limits)
    with pytest.raises(ValueError, match="绑定"):
        c.build(
            tmp_path / days[-1],
            list(range(4)) + days,
            {"sources": {}, "days": days[-5:], "verified_dates": days[-5:]},
            {},
        )


@pytest.mark.parametrize(
    "previous, today, expected",
    [
        (10, 9.5, "below_ma5_twice"),
        (10.25, 9.5, "matched"),  # previous close equals its own MA5
        (10.5, 9.5, "matched"),   # first day below
        (9.8, 9.95, "matched"),   # today equals its own MA5
        (9.8, 9.96, "matched"),   # back above
        (9.8, 9.9499, "below_ma5_twice"),
    ],
)
def test_last_two_closes_vs_each_own_ma5(previous, today, expected):
    days, rows, up = sample()
    rows[days[-2]]["close"] = previous
    rows[days[-1]]["close"] = today
    state, event = c.classify(days, rows, up, 9)
    assert state == expected
    if event:
        assert [r["date"] for r in event["ma5_checks"]] == days[-2:]
        assert [r["ma5"] for r in event["ma5_checks"]] == pytest.approx(
            [(41 + previous) / 5, (30 + previous + today) / 5]
        )
    else:
        assert event is None


def test_ma5_uses_adjusted_closes_across_weekend():
    days, rows, up = sample()
    fri, mon = "2026-12-11", "2026-12-14"
    rows[fri] = dict(rows.pop(days[-2]), low=5, open=5, high=6, close=5.125, adj_factor=2)
    rows[mon] = rows.pop(days[-1])
    days[-2:] = [fri, mon]
    up.update({fri: 6, mon: 11})
    state, event = c.classify(days, rows, up, 9)
    assert state == "matched" and event["ma5_checks"][0]["below"] is False
    rows[fri]["close"] = 5
    assert c.classify(days, rows, up, 9) == ("below_ma5_twice", None)
    rows[fri]["adj_factor"] = None
    assert c.classify(days, rows, up, 9) == ("missing_data", None)


def test_archived_only_before_ma5_cutover():
    group = c.summarize(["2026-12-14"], {"2026-12-14": ({"000001.SZ": "no_limit"}, {})})
    group["version"] = c.LEGACY_VERSION
    assert c.current(group, archived=True) == {}
    with pytest.raises(ValueError, match="版本"):
        c.current(group)
    group["date"] = "2026-12-15"
    with pytest.raises(ValueError, match="版本"):
        c.current(group, archived=True)


@pytest.mark.parametrize("case", ["valid", "missing", "wrong_day", "twice", "inconsistent", "negative"])
def test_current_requires_ma5_proof_after_cutover(case):
    days = ["2026-12-14", "2026-12-15"]
    event = dict(code="600001.SH", date=days[1], close=9.8,
                 ma5_checks=[dict(date=days[0], close=10, ma5=10, below=False),
                             dict(date=days[1], close=9.8, ma5=10, below=True)])
    checks = event["ma5_checks"]
    if case == "missing":
        del event["ma5_checks"]
    if case == "wrong_day":
        checks[0]["date"] = "2026-12-11"
    if case == "twice":
        checks[0].update(close=9.7, below=True)
    if case == "inconsistent":
        checks[1]["below"] = False
    if case == "negative":
        checks[0]["ma5"] = -1
    book = c.summarize(days, {days[1]: ({"600001.SH": "matched"}, {"600001.SH": event})})
    if case == "valid":
        assert c.current(book, archived=True)["600001.SH"] == event
    else:
        with pytest.raises(ValueError):
            c.current(book, archived=True)
