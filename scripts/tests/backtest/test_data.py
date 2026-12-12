import sqlite3
from datetime import datetime

import pytest
from backtest.data.point_in_time import Market, stamp

from .conftest import DAYS, A, B, write_day


def test_calendar_strict_and_business_database_read_only(source):
    with Market(source, DAYS[0], DAYS[-1]) as m:
        assert m.days == DAYS
        assert m.shift(DAYS[2], -1) == DAYS[1]
        assert m.shift(DAYS[-1], 1) is None
        with pytest.raises(sqlite3.OperationalError):
            m.db.execute("DELETE FROM daily_market")
    with sqlite3.connect(source / "data/trade.db") as db:
        db.execute("DELETE FROM trade_calendar WHERE date='2026-12-06'")
    with pytest.raises(ValueError, match="日历"), Market(source, DAYS[0], DAYS[-1]):
        pass


def test_knowledge_boundaries_members_and_ohlcv(source):
    with Market(source, DAYS[0], DAYS[-1]) as m:
        d = DAYS[0]
        with pytest.raises(ValueError):
            m.asof(datetime(2026, 12, 3))
        before = m.asof(stamp(d + "T09:32:02+08:00"))
        assert before.industry(d, A) is None
        assert before.universe(d) is None
        assert before.market(d) is None
        assert before.daily(d, A) is None
        at = m.asof(stamp(d + "T09:35:00+08:00"))
        assert at.industry(d, A) == ("银行", "银行Ⅱ")
        assert at.industry(d, B) is None
        assert at.theme(d, "T.TI") is None
        post = m.asof(stamp(d + "T20:05:00+08:00"))
        assert post.market(d)["advance_share"] == 0.6
        assert post.theme(d, "T.TI") == {A}
        assert post.status(d, A) is None
        assert post.universe(d) is None
        assert post.daily(d, A) is None
        late = m.asof(stamp(DAYS[1] + "T23:00:00+08:00"))
        assert late.universe(d) == {A}
        assert late.universe(DAYS[1]) == {A, B}
        assert late.theme(DAYS[1], "T.TI") == {A, B}
        assert late.daily(d, A).volume == 1000000
        assert late.daily(d, A).amount == 10000000
        assert late.status(d, A).st is False
        assert late.status(d, A).up == 11
        assert late.status(d, B) is None
        assert late.daily(DAYS[2], A) is None


def test_point_in_time_factor_adjustment_never_replaces_actual(source):
    write_day(source / "data/reports", DAYS[1], [A], price=5, factor=2)
    write_day(source / "data/reports", DAYS[2], [A], price=1, factor=10)
    with Market(source, DAYS[0], DAYS[-1]) as m:
        v = m.asof(stamp(DAYS[1] + "T23:00:00+08:00"))
        assert v.adjusted(A, DAYS[0], 1)[0]["close"] == 10
        assert [r["open"] for r in v.adjusted(A, DAYS[1], 2)] == [5, 5]
        assert v.adjusted(A, DAYS[2], 2) is None
        assert v.daily(DAYS[0], A).close == 10
        assert v.adjusted(B, DAYS[1], 2) is None


def test_receipt_corruption_no_fallback(source):
    d = DAYS[1]
    (source / f"data/reports/volume-buildup/runs/{d}/cache/market.pkl").write_bytes(
        b"bad"
    )
    with Market(source, DAYS[0], DAYS[-1]) as m:
        assert m.daily(d, A) is None
        assert any(d in k for k in m.gaps)


@pytest.mark.parametrize("invalid", ["time", "source", "pages"])
def test_bad_membership_isolated_and_stale_aggregates_excluded(source, invalid):
    import json

    day = DAYS[1]
    with sqlite3.connect(source / "data/trade.db") as db:
        env = json.loads(
            db.execute(
                "SELECT raw_data FROM daily_market WHERE date=?", (day,)
            ).fetchone()[0]
        )
        raw = env["raw_data"]
        raw["indices"]["shanghai"]["status"] = "source_failed"
        raw["total_volume"]["shanghai_billion"] = 1
        raw["breadth"]["errors"] = ["bad"]
        ev = raw["theme_launch"]["evidence"]
        if invalid == "time":
            ev["membership"]["fetched_at"] = DAYS[2] + "T18:35:00+08:00"
        if invalid == "source":
            ev["membership_source"] = "unknown"
        if invalid == "pages":
            ev["membership"]["themes"]["T.TI"]["pages"] = [3]
        db.execute(
            "UPDATE daily_market SET raw_data=? WHERE date=?", (json.dumps(env), day)
        )
    with Market(source, DAYS[0], DAYS[-1]) as m:
        view = m.asof(stamp(DAYS[-1] + "T22:59:59+08:00"))
        assert view.market(day) == {}
        assert view.theme(day, "T.TI") is None
        assert view.theme(DAYS[0], "T.TI") == {A}
        assert m.benchmark(day) is None


@pytest.mark.parametrize("mode", ["small", "conflicting"])
def test_production_minimum_breadth_and_explicit_dates(source, mode):
    import json

    day = DAYS[1]
    with sqlite3.connect(source / "data/trade.db") as db:
        envelope = json.loads(
            db.execute(
                "SELECT raw_data FROM daily_market WHERE date=?", (day,)
            ).fetchone()[0]
        )
        raw = envelope["raw_data"]
        if mode == "small":
            raw["breadth"].update(advance=2, decline=1, flat=0, total=3)
        else:
            for key in ("breadth", "total_volume", "indices"):
                raw[key]["date"] = DAYS[2]
        db.execute(
            "UPDATE daily_market SET raw_data=? WHERE date=?",
            (json.dumps(envelope), day),
        )
    with Market(source, DAYS[0], DAYS[-1]) as m:
        v = m.asof(stamp(DAYS[2] + "T09:35:00+08:00")).market(day)
        assert "advance_share" not in v
        if mode == "conflicting":
            assert not v


def test_historical_universe_includes_then_listed_and_excludes_delisted():
    from backtest.data.daily import _listed

    record = {"list_status": "D", "list_date": DAYS[1], "delist_date": DAYS[4]}
    assert not _listed(DAYS[0], record)
    assert _listed(DAYS[1], record) and _listed(DAYS[3], record)
    assert not _listed(DAYS[4], record)
    assert not _listed(DAYS[2], {**record, "list_status": "P"})
    with pytest.raises(ValueError, match="上市状态"):
        _listed(DAYS[2], {**record, "delist_date": None})
