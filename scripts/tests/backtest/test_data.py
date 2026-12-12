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
