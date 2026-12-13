"""逐日信号成绩核算。只用易于手算的复权价格和明确的日历。"""

from types import SimpleNamespace

import pytest
from backtest.data.calendar import local
from backtest.data.point_in_time import Market
from backtest.scorecard.metrics import aggregate, compare, daily, feedback, slice_stats

from .conftest import DAYS, A, B, write_day


def test_forward_reference_is_close_not_intraday_or_fill(source):
    d = DAYS[1]
    with Market(source, DAYS[0], DAYS[-1]) as m:
        write_day(m.base, DAYS[2], [A, B], 5.5, 2)
        write_day(m.base, DAYS[3], [A, B], 6, 2)
        write_day(m.base, DAYS[4], [A, B], 4, 2)
        s = SimpleNamespace(day=d, code=A, price=12)
        r = feedback(m, s, local(DAYS[-1], "23:00"))
        assert r["base"] == [10, 1]
        assert r["returns"]["1"] == pytest.approx(0.10)
        assert r["returns"]["3"] == pytest.approx(-0.20)
        assert r["returns"]["5"] == 0 and r["ends"]["1"] == DAYS[2]
        assert r["closes"]["3"] == [4, 2]
        assert feedback(
            m, SimpleNamespace(day=DAYS[-1], code=A), local(DAYS[-1], "23:00")
        )["states"] == dict.fromkeys(("1", "3", "5"), "pending")


@pytest.mark.parametrize("failure", ["suspension", "factor", "late"])
def test_missing_intermediate_not_compressed(source, failure):
    with Market(source, DAYS[0], DAYS[-1]) as m:
        if failure == "suspension":
            write_day(m.base, DAYS[3], [A, B], suspended=[A])
        if failure == "factor":
            write_day(m.base, DAYS[3], [A, B], factor=0)
        if failure == "late":
            from dataclasses import replace

            bar = m.daily(DAYS[3], A)
            m._cache[("_daily", DAYS[3], A)] = replace(
                bar, available=local(DAYS[-1], "19:00")
            )
        result = feedback(
            m, SimpleNamespace(day=DAYS[1], code=A), local(DAYS[-1], "23:00")
        )
        assert result["states"] == {"1": "ok", "3": "missing_data", "5": "missing_data"}
        assert result["returns"] == {"1": 0, "3": None, "5": None}
        assert result["gap_day"] == DAYS[3]
        assert (result["gap_reason"] == "全天停牌") == (failure == "suspension")


def row(i, *values, state="complete", pending=False, benchmark=None):
    return {
        "day": f"2026-01-{i:02}",
        "state": state,
        "n": len(values),
        "horizons": {"1": daily(values, pending, benchmark)},
    }


def test_compounding_one_vote_per_signal_day_with_flat_and_loss():
    days = [
        row(1, 0.10),
        row(2, -0.20, -0.10, 0, benchmark=0.01),
        row(3, -0.10),
        row(4, 0),
        row(5, -0.05),
        row(6, None, pending=True),
    ]
    s = aggregate(days, "1")
    assert s["n"] == 7 and s["days"] == 5 and s["wins"] == 1
    assert s["rate"] == pytest.approx(1 / 7)
    assert s["mean"] == pytest.approx(-0.35 / 7)
    assert s["mean_daily"] == pytest.approx(-0.15 / 5)
    assert s["index_days"] == 1 and s["excess"] == pytest.approx(-0.11)
    assert s["compounded"] == pytest.approx(1.1 * 0.9 * 0.9 * 0.95 - 1)
    assert s["drawdown"] == pytest.approx(0.9 * 0.9 * 0.95 - 1)
    assert s["loss_run"] == 1 and s["max_loss_run"] == 2
    assert s["last"] == "2026-01-05" and s["pending_n"] == 1


def test_t1_all_or_none_and_no_counting_matured_unknown_as_zero():
    rows = [
        row(1, -0.12),
        row(2, -0.03),
        row(3, -0.6, None),
        row(4, -0.01, state="partial"),
        row(5, None, pending=True),
    ]
    s = aggregate(rows, "1")
    assert (
        s["n"] == 3 and s["days"] == 3 and s["loss_run"] == 1 and s["max_loss_run"] == 2
    )
    assert s["excluded_n"] == 2 and s["missing_n"] == 1 and s["partial_days"] == 1
    assert s["compounded"] == pytest.approx(0.88 * 0.97 * 0.99 - 1)
    assert aggregate(rows[:3], "1")["loss_run"] is None
    assert aggregate([*rows[:2], row(3)], "1")["loss_run"] == 0
    assert aggregate([*rows[:2], row(3, state="partial")], "1")["loss_run"] is None
    assert aggregate([*rows[:2], row(3, state="unarchived")], "1")["loss_run"] is None
    assert aggregate(rows, "1", scope="strict")["n"] == 2
    assert aggregate(rows, "1", scope="partial")["n"] == 1
    assert aggregate(rows, "1", scope="strict")["loss_run"] is None
    for state in ("unarchived", "source_failed", "skipped", "complete", "partial"):
        s = aggregate([row(1, state=state)], "1")
        assert (
            s["days"] == 0
            and s["rate"] is None
            and s["drawdown"] is None
            and s["loss_run"] is None
        )
        assert s["mean_daily"] is None and s["compounded"] is None


def test_context_contrast_uses_other_known_days_only_and_days_as_clusters():
    rows = (
        [row(i, *([0.02] * 5)) for i in range(1, 6)]
        + [row(i, *([-0.01] * 4)) for i in range(6, 11)]
        + [row(11, 0.99)]
    )
    context = {
        r["day"]: {"volume": "放量" if i < 5 else "缩量" if i < 10 else None}
        for i, r in enumerate(rows)
    }
    observed = slice_stats(rows, context, "volume", "放量")
    assert observed["days"] == 5 and observed["n"] == 25 and observed["enough"]
    assert observed["other_n"] == 20 and observed["delta"] == pytest.approx(0.03)
    assert observed["interval"] == pytest.approx([0.03, 0.03])
    assert slice_stats(rows, context, "volume", None)["delta"] is None
    few = slice_stats(rows[1:], context, "volume", "放量")
    assert not few["enough"] and few["interval"] is None
    assert compare([0.1] * 5, [0.11] * 6) == pytest.approx([-0.01, -0.01])


def test_longer_horizons_never_multiply_overlapping_labels():
    a = row(1, 0.1)
    a["horizons"]["3"] = a["horizons"]["1"]
    r = aggregate([a], "3")
    assert r["mean"] == 0.1 and r["compounded"] is None and r["drawdown"] is None


def test_old_certified_row_timestamps_compared_in_shanghai(source):
    import sqlite3

    d = DAYS[-1]
    (source / "data/reports/volume-buildup/runs" / d).rename(source / "original")
    with sqlite3.connect(source / "data/trade.db") as db:
        db.executescript("""
        create table weekly_dip_daily_bars(ts_code,trade_date,open,high,low,close,vol,amount,adj_factor,updated_at);
        create table weekly_dip_bar_manifests(trade_date,usable_count,certified_at,status);
        insert into weekly_dip_daily_bars values ('600000.SH','2026-12-11',10,10,9,9,1,1,1,'2026-12-11 16:00:00');
        insert into weekly_dip_daily_bars values ('000001.SZ','2026-12-11',10,10,9,9,1,1,1,'2026-12-11T20:00:00+08:00');
        insert into weekly_dip_bar_manifests values ('2026-12-11',2,'2026-12-11 12:01:00','certified');
        """)
    with Market(source, DAYS[0], d) as m:
        result = feedback(m, SimpleNamespace(day=DAYS[-2], code=A), local(d, "23:00"))
        assert (
            result["returns"]["1"] is None and result["states"]["1"] == "missing_data"
        )
        assert m.daily(d, A).available == local("2026-12-12", "00:00")


def test_halt_disclosure_requires_visible_signed_evidence(source):
    d = DAYS[-1]
    base = source / "data/reports"
    write_day(base, d, [A, B], suspended=[A])
    s = SimpleNamespace(day=DAYS[-2], code=A)
    with Market(source, DAYS[0], d) as m:
        assert feedback(m, s, local(d, "20:00"))["gap_reason"] != "全天停牌"
        assert feedback(m, s, local(d, "23:00"))["gap_reason"] == "全天停牌"
    (base / "volume-buildup/runs" / d / f"suspensions-{d}.pkl").write_bytes(b"corrupt")
    with Market(source, DAYS[0], d) as m:
        assert feedback(m, s, local(d, "23:00"))["gap_reason"] != "全天停牌"
