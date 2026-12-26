"""指数五分钟线、题材十分钟快照与盘后排名的独立时点契约。"""

from datetime import datetime

import pytest
from services.course_0812 import market
from services.index_volume_monitor.bar_archive import ENDS

DAY = "2026-12-11"
CODE = "000001.SH"


def entry():
    return {
        "conflicts": {},
        "name": "上证指数",
        "bars": {
            t: {
                "open": 100,
                "high": 102,
                "low": 99,
                "close": 100,
                "captured_at": DAY + "T" + t + ":10+08:00",
                "volume": 1,
                "amount": 100,
            }
            for t in ENDS
        },
    }


def index(item, cutoff="15:00", as_of=None):
    return market.index_window(item, CODE, DAY, cutoff, 100, as_of)


def test_first_hour_strict_low_and_next_hour():
    v = entry()
    a = index(v)
    assert a["first_hour"]["new_low"] is False and a["first_hour"]["low_at"] == "09:35"
    v["bars"]["10:30"]["low"] = 98
    v["bars"]["11:05"]["low"] = 97
    assert index(v)["first_hour"]["next_lower_at"] == "11:05"
    assert index(v, "10:25")["first_hour"] is None
    assert index(v, "10:30")["first_hour"]["next_lower_at"] is None
    assert index(v, "10:30")["first_hour"]["new_low"] is True
    assert index(v, "11:00")["first_hour"]["next_complete"] is False


def test_late_bar_not_live_and_historical_clearly_marked():
    v = entry()
    v["bars"]["10:30"]["captured_at"] = DAY + "T11:07:00+08:00"
    hist = index(v)
    assert hist["first_hour"]["available_at"].startswith(DAY + "T11:07")
    assert not hist["first_hour"]["timely"]
    live = index(v, "10:30", datetime.fromisoformat(DAY + "T10:31:00+08:00"))
    assert live["first_hour"] is None and live["missing"] == ["10:30"]


def test_no_recovery_from_first_high_or_future_bars():
    v = entry()
    v["bars"]["09:35"]["close"] = 101
    v["bars"]["10:05"]["close"] = 99
    v["bars"]["10:10"]["close"] = 100
    v["bars"]["10:15"]["close"] = 101
    assert index(v, "10:10")["recovery"] is None
    assert index(v)["recovery"]["at"] == "10:15"
    del v["bars"]["09:55"]
    assert index(v)["recovery"] is None and index(v)["first_hour"] is None


@pytest.mark.parametrize("defect", ["date", "conflict", "impossible", "early"])
def test_incomplete_index(defect):
    v = entry()
    if defect == "conflict":
        v["conflicts"] = {"09:40": ["abc"]}
    else:
        v["bars"]["09:40"].update(
            {
                "date": {"captured_at": "2026-12-10T09:40:00+08:00"},
                "impossible": {"open": 0},
                "early": {"captured_at": DAY + "T09:39:59+08:00"},
            }[defect]
        )
    assert index(v)["missing"] == ["09:40"]


@pytest.mark.parametrize(
    "t,slot",
    [
        ("09:35", "09:32"),
        ("10:30", "10:22"),
        ("11:30", "11:22"),
        ("13:05", "13:02"),
        ("15:00", "14:52"),
    ],
)
def test_preceding_snapshot(t, slot):
    assert market.theme_slot(t) == slot


def test_ranking_ties_and_sources():
    rows = [{"name": name, "change_pct": v} for name, v in zip("甲乙丙戊", [3.5, -1, 3, 3])]
    result = market.close_rank({"data": rows, "_source": "tushare:ths_daily"}, "sector_concept", DAY)
    assert len(result["leaders"]) == 3 and len(result["above_three"]) == 1
    for block in (
        {"error": "未取得", "data": rows},
        {"data": rows + rows, "_source": "tushare:ths_daily"},
        {"data": rows, "_source": "tushare:ths_daily", "date": "1999-01-01"},
        {"data": [dict(rows[0], trade_date="19990101")], "_source": "tushare:ths_daily"},
        {"data": []},
        {},
    ):
        with pytest.raises(ValueError):
            market.close_rank(block, "sector_concept", DAY)


def test_rank_only_complete_prices_and_reject_shifted_roster(tmp_path):
    from services.board_break_intraday import data
    from services.intraday_events.limit_down_book import _write

    groups = {
        "complete": {"name": "完整", "kind": "prior_named_table", "members": {"a": "甲"}},
        "partial": {"name": "缺失", "kind": "prior_named_table", "members": {"b": "乙", "c": "丙"}},
    }
    dayroot = tmp_path / "theme-intraday-breadth"
    base = {
        "schema": market.THEME_SCHEMA,
        "previous_date": "2026-12-10",
        "trade_date": DAY,
        "status": "partial",
    }
    roster = dict(base, groups=groups, prepared_at=DAY + "T09:15:05+08:00")
    _write(dayroot / "rosters" / (DAY + ".json"), roster)
    at = DAY + "T10:22:15+08:00"
    batch = {"batch": "one", "slot": "10:22", "captured_at": at}
    live = dict(base, roster_sha256=data.digest(roster), batches=[batch], groups={})
    for key, g in groups.items():
        code = next(iter(g["members"]))
        change = 2 if key == "complete" else 9
        p = {
            "price_valid": 1,
            "expected": len(g["members"]),
            "up": 1,
            "median_pct": change,
            "verified_full_day_halts": [],
            "conflicting_halt": [],
            "captured_at": at,
            "batch": "one",
            "pct_chg_by_code": {code: change},
            "price_status": key,
            "board_width_status": "partial",
            "amount_delta_by_code_yuan": {},
            "amount_valid": 0,
            "observed_amount_delta_yuan": None,
            "board_width": {},
        }
        live["groups"][key] = dict(g, series=[p])
    target = dayroot / "live" / DAY / "1022.json"
    _write(target, live)
    res = market.snapshot(tmp_path, DAY, "2026-12-10", "10:30", {"a", "b"})
    assert [r["name"] for r in res["leaders"]] == ["完整"]
    assert res["leaders"][0]["memberships"][0]["rank"] == 1
    assert next(row for row in res["rows"] if row["name"] == "缺失")["memberships"][0]["rank"] is None
    assert res["status"] == "partial" and res["ranked_groups"] == 1
    live["roster_sha256"] = "bad"
    _write(target, live)
    with pytest.raises(ValueError):
        market.snapshot(tmp_path, DAY, "2026-12-10", "10:30", set())


def test_same_minute_quote_not_available_at_start():
    assert market.theme_slot("10:32") == "10:22"
    assert market.theme_slot("10:33") == "10:32"
    for stamp in ("09:31", "13:01", "13:02"):
        with pytest.raises(ValueError):
            market.theme_slot(stamp)


def test_index_event_is_timely_and_only_at_the_target():
    rec = {"at": "10:30", "timely": True, "theme_slot": "10:22", "leaders": ["甲"], "coverage": "3/5"}
    hour = {"timely": True, "new_low": True}
    part = {"indices": {CODE: {"name": "上证指数", "recovery": rec, "first_hour": hour}}}
    hits = market.fresh_events(part, "10:30")
    assert [h["event"] for h in hits] == ["recovery", "hour_low"]
    assert not market.fresh_events(part, "10:35")
    rec["timely"] = False
    hour["timely"] = False
    assert not market.fresh_events(part, "10:30")


def test_recross_group_evidence(tmp_path, monkeypatch):
    def snapshot(folder, day, prior, at, codes):
        assert at == "13:37" and codes == {"a"}
        return {
            "status": "partial",
            "slot": "13:32",
            "sha256": "verified",
            "captured_at": "13:32:10",
            "rows": [
                {
                    "name": "<点名>",
                    "kind": "prior_named_table",
                    "valid": 2,
                    "expected": 2,
                    "prices_complete": True,
                    "memberships": [{"code": "a", "rank": 1, "change_pct": 3}],
                }
            ],
        }

    monkeypatch.setattr(market, "snapshot", snapshot)
    rows = market.event_groups(
        tmp_path,
        DAY,
        "2026-12-10",
        [{"code": "a", "path": {"recross": {"at": "13:37"}}}, {"code": "b", "path": {"recross": None}}],
    )
    assert list(rows) == ["a"] and rows["a"]["rows"][0]["rank"] == 1
    assert rows["a"]["rows"][0]["kind"] == "prior_named_table"


def test_group_comparison_needs_identical_symbols_and_full_width():
    row = {
        "prices_complete": True,
        "scope": "first",
        "up": 3,
        "amount_yuan": 1800,
        "valid": 4,
        "amount_valid": 4,
        "boards": {"10": {"verified": 4, "expected": 4, "at_limit": ["a", "c"]}},
    }
    prev = {
        **row,
        "up": 2,
        "amount_yuan": 1200,
        "boards": {"10": {"verified": 4, "expected": 4, "at_limit": ["a", "b"]}},
    }
    change = market.changes(row, prev)
    assert change["up_delta"] == 1 and change["amount_pct"] == 50
    assert change["10"] == {"added": ["c"], "removed": ["b"]}
    assert not market.changes(row, {**prev, "scope": "other"})
    assert not market.changes(row, {**prev, "prices_complete": False})
    prev["boards"]["10"]["verified"] = 3
    prev["amount_valid"] = 3
    change = market.changes(row, prev)
    assert "10" not in change and "amount_pct" not in change
    prev.update(amount_yuan=0, amount_valid=4)
    assert "amount_pct" not in market.changes(row, prev)
