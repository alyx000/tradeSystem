"""逐日信号成绩核算。只用易于手算的复权价格和明确的日历。"""

from types import SimpleNamespace

import pytest
from backtest.data.calendar import local
from backtest.data.point_in_time import Market
from backtest.scorecard.metrics import (
    aggregate,
    compare,
    daily,
    feedback,
    recent_trend,
    slice_stats,
    trend_options,
)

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


def test_trend_two_distinct_five_session_windows_measure_wins_and_mean():
    rows = [
        row(1, *([0.9] * 20)),
        *[row(i, 0.01, -0.02, -0.03, -0.04) for i in range(2, 7)],
        *[row(i, 0.03, -0.01, 0.05, 0.01) for i in range(7, 12)],
        row(12, None, pending=True),
    ]
    value = recent_trend(rows, period=5)
    assert value["direction"] == "走强"
    assert value["before"]["wins"] == 5 and value["recent"]["wins"] == 15
    assert value["before"]["rate_pct"] == 25.0 and value["recent"]["rate_pct"] == 75.0
    assert value["before"]["mean_pct"] == -2.0
    assert value["recent"]["mean_pct"] == 2.0
    assert value["recent"]["days"] == 5 and value["recent"]["n"] == 20
    assert "5" not in trend_options(rows[2:])["windows"]


def test_trend_filters_do_not_move_windows_and_unverified_breaks_streak():
    rows = [
        *[row(i, 0.05, 0.06, 0.09, -0.02) for i in range(1, 6)],
        row(6, *[-0.03] * 4, state="partial"),
        row(7, *[-0.03] * 4, state="partial"),
        row(8, *[-0.03] * 4, state="partial"),
        row(9, 0.2, None),
        row(10, -0.02),
        row(11, None, pending=True),
    ]
    value = recent_trend(rows)
    assert value["direction"] == "走弱"
    assert value["recent"]["days"] == 4 and value["recent"]["n"] == 13
    assert value["recent"]["partial_days"] == 3
    assert value["recent"]["excluded_n"] == 2
    assert value["loss_run"] == 1
    strict = recent_trend(rows, scope="strict")
    assert strict["recent"]["n"] == 1 and strict["direction"] == "样本不足"
    partial = recent_trend(rows, scope="partial")
    assert partial["recent"]["n"] == 12 and partial["before"]["mean_pct"] is None
    assert partial["loss_run"] is None and partial["direction"] == "样本不足"


def test_trend_no_data_keeps_gaps_and_minimum_count_in_each_period():
    rows = [row(i, state="unarchived") for i in range(1, 12)]
    empty = recent_trend(rows)
    assert empty["loss_run"] is None and empty["recent"]["rate_pct"] is None
    assert empty["direction"] == "样本不足"
    for i in (0, 1, 2, 5, 6, 7):
        rows[i] = row(i + 1, 0.03, 0.01, -0.01)
    assert recent_trend(rows)["direction"] == "样本不足"
    rows[2] = row(3, 0.02, 0.03, -0.01, 0.04)
    rows[7] = row(8, 0.02, 0.03, -0.01, 0.04)
    assert recent_trend(rows)["direction"] == "持平"


def test_trend_rounding_is_shared_and_ties_do_not_create_negative_zero():
    rows = [row(i, 0.00015, *[-0.00001] * 15) for i in range(1, 11)]
    stats = recent_trend([*rows, row(11, None, pending=True)])
    assert stats["before"]["rate_pct"] == 6.2
    assert stats["recent"]["mean_pct"] == 0.0
    assert stats["direction"] == "持平"


@pytest.mark.parametrize(
    ("picks", "span"),
    [(4, 3), (2, 5), (1, 10)],
)
def test_adaptive_trend_uses_shortest_pair_by_counts_only(picks, span):
    rows = [row(i, *([0.01] * picks)) for i in range(1, 31)]
    rows.append(row(31, *([1.0] * 100), pending=True))
    options = trend_options(rows)
    assert options["auto"] == span
    assert list(options["windows"]) == ["3", "5", "10", "15"]
    chosen = recent_trend(rows)
    assert chosen["period"] == span
    assert chosen["before"]["n"] == chosen["recent"]["n"] == span * picks
    assert chosen["direction"] == "持平" and chosen["recent"]["mean_pct"] == 1
    # 改变涨跌和方向不改变选窗。最后一天再多新信号也不在分母里。
    rows[-2] = row(30, *([-0.08] * picks))
    assert recent_trend(rows)["period"] == span
    assert recent_trend(rows)["direction"] == "走弱"


def test_adaptive_trend_scope_and_manual_period_are_independent():
    rows = [
        row(i, *([0.02] * 5), state="partial" if i in (8, 9) else "complete")
        for i in range(1, 11)
    ] + [row(11, pending=True)]
    assert recent_trend(rows)["period"] == 3
    assert recent_trend(rows, scope="strict")["period"] == 5
    fixed = recent_trend(rows, period=3, scope="strict")
    assert fixed["direction"] == "样本不足"
    assert fixed["recent"]["days"] == 1
    assert recent_trend(rows, period=5)["recent"]["n"] == 25
    with pytest.raises(ValueError):
        recent_trend(rows, period=10)


def test_adaptive_trend_can_extend_to_fifteen_and_twenty_without_compressing_gaps():
    for width in (15, 20):
        rows = [row(i, state="unarchived") for i in range(1, 2 * width + 1)]
        for start in (0, width):
            for i in (start, start + 1, start + 2):
                rows[i] = row(i + 1, *([0.02] * 4))
        pending = row(len(rows) + 1, pending=True)
        chosen = recent_trend([*rows, pending])
        assert chosen["period"] == width and chosen["before"]["n"] == 12
        assert chosen["recent"]["days"] == 3 and chosen["direction"] == "持平"
        assert str(width) not in trend_options([*rows[1:], pending])["windows"]
        rows[-width] = row(1, 0.01, None)
        chosen = recent_trend([*rows, pending])
        assert chosen["period"] == width and chosen["direction"] == "样本不足"
        assert chosen["recent"]["excluded_n"] == 2


def test_adaptive_too_short_cannot_make_up_a_pair():
    for length in (0, 1, 4, 5):
        observations = [row(i, *([0.01] * 12)) for i in range(1, length + 1)]
        result = recent_trend([*observations, row(length + 1, pending=True)])
        assert result["period"] == 3 and result["direction"] == "样本不足"
        assert result["before"]["n"] + result["recent"]["n"] == length * 12
