"""时点复算与原版逐票核对。"""

import json
import pickle
import sqlite3
from datetime import date, timedelta

import numpy as np
import pytest
from backtest.data.point_in_time import Market
from backtest.registry import strategy
from utils.qfq import OHLC_PRICE_KEYS, apply_qfq

from .conftest import DAYS, A, B, write_day


def days(n):
    return [
        (date(2025, 1, 1) + timedelta(i)).isoformat()
        for i in range(n * 2)
        if (date(2025, 1, 1) + timedelta(i)).weekday() < 5
    ][:n]


def matrix(n, cols=2):
    data = np.ones((n, cols, 7))
    data[:, :, :4] = 10
    data[:, :, 1] = 10.1
    data[:, :, 2] = 9.9
    return data


def test_reference_breakout_and_ex_rights(monkeypatch, source):
    from backtest.strategies import derived

    sample = matrix(30)
    sample[-1, :] = [10, 10.6, 9.9, 10.5, 1.5, 1, 1]
    sample[-2, 1, 6] = 2
    monkeypatch.setattr(
        derived,
        "window",
        lambda m, d, n: (
            m._stock_st(d)[0],
            days(n - 1) + [d],
            {A: "甲", B: "乙"},
            sample,
        ),
    )
    with Market(source, DAYS[-1], DAYS[-1]) as m:
        write_day(m.base, DAYS[-1], [A, B], 10.5)
        book = strategy("trend-breakout").replay(m)
        assert [(s.code, s.origin) for s in book.signals] == [(A, "recomputed")]
        assert book.batches[0]["evaluated"] == 2
    with Market(source, DAYS[-1], DAYS[-1]) as m:
        sample[-5, 0, 6] = np.nan
        book = strategy("trend-breakout").replay(m)
        assert (
            not book.signals
            and book.batches[0]["status"] == "partial"
            and book.batches[0]["evaluated"] == 1
        )


def test_no_fallback_on_gap_and_week_close(source):
    from backtest.data.history import open_days, week_closed

    with Market(source, DAYS[0], DAYS[-1]) as m:
        assert not week_closed(m, DAYS[0])
        assert week_closed(m, DAYS[1])
        assert week_closed(m, DAYS[-1]) is None
        assert open_days(m, DAYS[-1], 7) == DAYS
        with pytest.raises(ValueError):
            open_days(m, DAYS[-1], 260)
        for name in ["weekly-dip", "trend-breakout"]:
            b = strategy(name).replay(m)
            assert not b.signals and b.batches
            assert all(not r["verified"] and r["reason"] for r in b.batches)
    with sqlite3.connect(source / "data/trade.db") as db:
        db.execute("update trade_calendar set is_open=0 where date='2026-12-11'")
        db.executemany(
            "insert into trade_calendar values (?,0,'SSE')",
            [("2026-12-12",), ("2026-12-13",)],
        )
    with Market(source, DAYS[0], DAYS[-2]) as m:
        assert week_closed(m, DAYS[-2]) is True


def test_window_validates_stock_identity_day_and_dates(source):
    from backtest.data.history import window

    d = DAYS[-1]
    with Market(source, d, d) as m:
        at, ds, names, cube = window(m, d, 7)
        assert at.date().isoformat() == d and ds == DAYS
        assert (
            list(names) == [B, A]
            and np.isfinite(cube[:, 1]).all()
            and np.isnan(cube[0, 0]).all()
        )
    with sqlite3.connect(source / "data/trade.db") as db:
        db.execute(
            "update raw_interface_payloads set inserted_at='2026-12-13 00:00:00'"
        )
    with Market(source, d, d) as m, pytest.raises(ValueError):
        window(m, d, 7)


def test_database_certified_counts_and_time(source):
    from backtest.data.history import window

    with sqlite3.connect(source / "data/trade.db") as db:
        db.executescript("""
        create table weekly_dip_daily_bars(ts_code,trade_date,open,high,low,close,vol,amount,adj_factor,updated_at);
        create table weekly_dip_bar_manifests(trade_date,usable_count,certified_at,status);
        insert into weekly_dip_daily_bars values ('600000.SH','2026-12-02',10,10,9,9,1,1,1,'2026-12-02 12:00:00');
        insert into weekly_dip_bar_manifests values ('2026-12-02',1,'2026-12-02 12:01:00','certified');
        """)
    with Market(source, DAYS[0], DAYS[0]) as m:
        assert window(m, DAYS[0], 2)[-1][0, 0, 3] == 9
    for change in [
        "certified_at='2026-12-03 19:00:00'",
        "usable_count=2,certified_at='2026-12-02 12:01:00'",
        "usable_count=1,status='unknown'",
    ]:
        with sqlite3.connect(source / "data/trade.db") as db:
            db.execute("update weekly_dip_bar_manifests set " + change)
        with Market(source, DAYS[0], DAYS[0]) as m, pytest.raises(ValueError):
            window(m, DAYS[0], 2)


def test_rsi_prefilter_exact_and_weekly_original(monkeypatch, source):
    from backtest.data.history import FIELDS
    from backtest.strategies import derived
    from services.weekly_dip.conditions import evaluate_stock

    rng = np.random.default_rng(443)
    ds = days(260)
    ds = [
        (
            date.fromisoformat(x)
            + (date.fromisoformat(DAYS[-1]) - date.fromisoformat(ds[-1]))
        ).isoformat()
        for x in ds
    ]
    samples = matrix(260, 220)
    prices = 20 + np.cumsum(rng.normal(-0.035, 0.18, size=(260, 220)), axis=0)
    prices = np.maximum(prices, 0.5)
    samples[:, :, :4] = prices[:, :, None]
    samples[:, :, 1] += 0.10
    samples[:, :, 2] -= 0.10
    samples[:90, :, 6] = 0.97
    got = derived.low_rsi(ds, samples)
    hits = []
    for i in range(len(got)):
        raw = [
            dict(zip(FIELDS, row), trade_date=d)
            for d, row in zip(ds, samples[:, i].tolist())
        ]
        known = evaluate_stock(
            apply_qfq(raw, raw, keys=OHLC_PRICE_KEYS), ds[-1], current_week_closed=False
        )
        assert known["state"] == "ok" and got[i] == known["rsi"]["below_threshold"]
        if known["weekly_hit"]:
            hits.append((i, known))
    assert hits
    i, item = hits[0]
    sample = samples[:, [i]]
    monkeypatch.setattr(
        derived, "window", lambda m, d, n: (m._stock_st(d)[0], ds, {A: "甲"}, sample)
    )
    monkeypatch.setattr(derived, "week_closed", lambda m, d: False)
    with Market(source, DAYS[-1], DAYS[-1]) as m:
        book = strategy("weekly-dip").replay(m)
        assert len(book.signals) == 1
        assert book.signals[0].stage == (
            "weekly-closed" if item["week_complete"] else "weekly-forming"
        )
        assert item["signal_week"] in book.signals[0].reason


def test_amp_close_uses_yesterday_and_excludes_one_word(source):
    code = "300001.SZ"
    p, d = DAYS[-2:]

    def prev(hi):
        write_day(source / "data/reports", p, [code], 10, high=hi, low=10)
        with Market(source, d, d) as m:
            return strategy("course-amp-close").replay(m)

    with sqlite3.connect(source / "data/trade.db") as db:
        env = json.loads(
            db.execute(
                "select raw_data from daily_market where date=?", (p,)
            ).fetchone()[0]
        )
        env["raw_data"]["limit_up"] = {
            "_source": "tushare:limit_list_d",
            "count": 1,
            "stocks": [{"code": code, "name": "甲", "close": 10}],
        }
        db.execute(
            "update daily_market set raw_data=? where date=?", (json.dumps(env), p)
        )
    write_day(source / "data/reports", d, [code], 10, high=10.6, low=9.6)
    assert len(prev(10.2).signals) == 1
    with Market(source, d, d) as m:
        m._packet(d, "stk_limit")[1][code] = (11, 9.8)
        assert not strategy("course-amp-close").replay(m).signals
    b = prev(10)
    assert not b.signals and b.batches[0]["verified"]
    with sqlite3.connect(source / "data/trade.db") as db:
        db.execute("update daily_market set created_at='2026-12-12 00:00:00'")
    assert not prev(10.2).batches[0]["verified"]


def test_untrusted_rolling_cache_never_executes(tmp_path):
    from backtest.data.rollup import project

    dest = tmp_path / "marker"

    class Trap:
        def __reduce__(self):
            return (open, (str(dest), "w"))

    with pytest.raises(ValueError):
        project(pickle.dumps(Trap()))
    assert not dest.exists()


def test_certified_utc_and_explicit_zone_do_not_sort_as_text(source):
    from backtest.data.history import window

    with sqlite3.connect(source / "data/trade.db") as db:
        db.executescript("""
        create table weekly_dip_daily_bars(ts_code,trade_date,open,high,low,close,vol,amount,adj_factor,updated_at);
        create table weekly_dip_bar_manifests(trade_date,usable_count,certified_at,status);
        insert into weekly_dip_daily_bars values ('600000.SH','2026-12-02',10,10,9,9,1,1,1,'2026-12-03 16:00:00');
        insert into weekly_dip_daily_bars values ('000001.SZ','2026-12-02',10,10,9,9,1,1,1,'2026-12-03T12:00:00+08:00');
        insert into weekly_dip_bar_manifests values ('2026-12-02',2,'2026-12-02 12:01:00','certified');
        """)
    with Market(source, DAYS[0], DAYS[0]) as m, pytest.raises(ValueError):
        window(m, DAYS[0], 2)


def test_market_identity_gap_downgraded(monkeypatch, source):
    from backtest.strategies import derived

    d = DAYS[-1]
    monkeypatch.setattr(
        derived,
        "window",
        lambda m, d, n: (
            m._stock_st(d)[0],
            days(n - 1) + [d],
            {A: "甲", B: "乙"},
            matrix(30),
        ),
    )
    with Market(source, d, d) as m:
        m._packet(d, "daily")[1]["000005.SZ"] = {"ts_code": "000005.SZ"}
        book = strategy("trend-breakout").replay(m)
        assert book.batches[0]["status"] == "partial" and "身份" in str(
            book.batches[0]["source_gaps"]
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [("low", "broken"), ("vol", "bad"), ("vol", True), ("vol", float("inf"))],
)
def test_amp_partial_bad_number_does_not_discard_sibling(source, field, value):
    codes = ["300001.SZ", "300002.SZ"]
    p, d = DAYS[-2:]
    write_day(source / "data/reports", p, codes, 10, high=10.2, low=10)
    write_day(source / "data/reports", d, codes, 10, high=10.6, low=9.6)
    with sqlite3.connect(source / "data/trade.db") as db:
        env = json.loads(
            db.execute(
                "select raw_data from daily_market where date=?", (p,)
            ).fetchone()[0]
        )
        env["raw_data"]["limit_up"] = {
            "_source": "tushare:limit_list_d",
            "count": 2,
            "stocks": [{"code": code, "name": "甲", "close": 10} for code in codes],
        }
        db.execute(
            "update daily_market set raw_data=? where date=?", (json.dumps(env), p)
        )
    with Market(source, d, d) as m:
        m._packet(d, "daily")[1][codes[0]][field] = value
        b = strategy("course-amp-close").replay(m)
        assert [(s.code, s.status) for s in b.signals] == [(codes[1], "partial")]
