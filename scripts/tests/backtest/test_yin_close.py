"""课程三纯公式、严格的同日归档与逐个开放日状态。"""

import hashlib
import json
import sqlite3
from contextlib import contextmanager

import pytest
from backtest.data.calendar import local
from backtest.data.point_in_time import Market
from backtest.registry import strategy

from .conftest import DAYS, A, B, write_day

T0, T1, T2, T3, T4, T5, T6 = DAYS
BASE = {
    "open": 10.0,
    "high": 10.0,
    "low": 10.0,
    "close": 10.0,
    "pre_close": 9.1,
    "vol": 100,
}
YIN = {
    "open": 10.0,
    "high": 10.1,
    "low": 9.1,
    "close": 9.2,
    "pre_close": 10.0,
    "vol": 240,
}
BRK = {
    "open": 9.3,
    "high": 10.4,
    "low": 9.28,
    "close": 10.12,
    "pre_close": 9.2,
    "vol": 300,
}
DOJI = {
    "open": 10.01,
    "high": 10.25,
    "low": 9.9,
    "close": 10.03,
    "pre_close": 10.12,
    "vol": 180,
}


def test_original_volume_basis_body_and_first_cross():
    from utils.course_models import evaluate_yin_bar_entry as enter
    from utils.course_models import evaluate_yin_breakout as breakout

    kw = {"prev_limit_times": 1, "total_mv_billion": 200}
    entered = enter(BASE, YIN, **kw)
    assert entered["passed"] and entered["prev_was_one_word"]
    assert not enter(BASE, YIN, **{**kw, "prev_limit_times": 4})["passed"]
    assert not enter(BASE, YIN, **{**kw, "total_mv_billion": 200.001})["passed"]
    assert not enter(BASE, {**YIN, "close": 9.701}, **kw)["passed"]
    assert not enter(BASE, YIN, prev_turnover_f=5, yin_turnover_f=8, **kw)["passed"]
    assert (
        enter(
            BASE, YIN, prev_turnover_f=5, yin_turnover_t=18, cross_ex_date=True, **kw
        )["state"]
        == "invalid"
    )
    assert enter(
        BASE, YIN, prev_turnover_t=5, yin_turnover_t=10, cross_ex_date=True, **kw
    )["passed"]
    assert breakout(BRK, 10.1, 240)["passed"]
    assert not breakout({**BRK, "close": 10.1}, 10.1, 240)["passed"]
    assert not breakout(BRK, 10.1, 240, adj_ratio=1.01)["passed"]
    assert breakout({**BRK, "open": 10.13}, 10.1, 240)["above_yin_high"]
    assert not breakout({**BRK, "open": 10.13}, 10.1, 240)["passed"]


def test_doji_and_one_word_variant_use_different_anchors():
    from utils.course_models import evaluate_yin_pullback_doji as doji
    from utils.course_models import evaluate_yin_variant_next_day as variant

    assert doji(DOJI, 10.1, 9.2, 300, breakout_close=10.12)["passed"]
    assert not doji({**DOJI, "vol": 227}, 10.1, 9.2, 300, breakout_close=10.12)[
        "passed"
    ]
    assert not doji(DOJI, 10.1, 9.2, 300, breakout_close=9.89)["passed"]
    assert (
        doji(DOJI, 10.1, 9.2, 300, breakout_close=10.12, breakout_adj_ratio=0.5)[
            "state"
        ]
        == "invalid"
    )
    assert variant(BRK, 10.1, prev_was_one_word=True)["passed"]
    assert not variant(BRK, 10.1, prev_was_one_word=False)["passed"]
    wick = variant({**BRK, "close": 9.8}, 10.1, prev_was_one_word=True)
    assert wick["passed"] and not wick["closed_above"]


@contextmanager
def example(
    source, *, overrides=None, failure=None, start=T0, end=T6, board=1, successor=False
):
    bars = {
        T0: BASE,
        T1: YIN,
        T2: BRK,
        T3: DOJI,
        T4: BRK,
        T5: DOJI,
        T6: BRK,
        **(overrides or {}),
    }
    with sqlite3.connect(source / "data/trade.db") as db:
        db.execute(
            "delete from raw_interface_payloads where interface_name='daily_basic'"
        )
        for d in DAYS:
            bar = bars[d]
            write_day(
                source / "data/reports", d, [A, B], suspended=[A] if not bar else []
            )
            raw = db.execute(
                "select raw_data from daily_market where date=?", (d,)
            ).fetchone()[0]
            env = json.loads(raw)
            a = d == T0 or (d == T2 and successor)
            env["raw_data"]["limit_up"] = {
                "_source": "tushare:limit_list_d",
                "count": 1,
                "stocks": [
                    {
                        "code": A if a else B,
                        "name": "甲" if a else "乙",
                        "close": bar["close"] if a else 10,
                        "limit_times": board if a else 5,
                        "limit_times_verified": True,
                    }
                ],
            }
            db.execute(
                "update daily_market set raw_data=? where date=?", (json.dumps(env), d)
            )
            rows = [
                {
                    "ts_code": c,
                    "trade_date": d.replace("-", ""),
                    "total_mv": 1100000,
                    "turnover_rate": 4,
                    "turnover_rate_f": tr,
                    "close": bar["close"] if c == A and bar else 10,
                }
                for c, tr in [(A, bar["vol"] / 100 if bar else 1), (B, 3)]
            ]
            if failure == "unknown_mv" and d == T3:
                rows[0]["total_mv"] = None
            if failure == "duplicate" and d == T1:
                rows.append(rows[0])
            if failure == "wrong" and d == T1:
                rows[0]["trade_date"] = "20200101"
            if failure == "price" and d == T1:
                rows[0]["close"] = 12.55
            if failure == "missing" and d == T1:
                continue
            if failure == "gap" and d == T2:
                continue
            meta = {
                "biz_date": d,
                "interface_name": "daily_basic",
                "provider": "tushare:daily_basic",
                "params": {"trade_date": d.replace("-", "")},
                "rows": rows,
                "summary": {"row_count": len(rows)},
            }
            raw = json.dumps(meta)
            db.execute(
                "insert into raw_interface_payloads values (?,?,?,?,?,?,?,?,?)",
                (
                    "daily_basic",
                    d,
                    raw,
                    hashlib.sha256(raw.encode()).hexdigest()
                    if not (failure == "hash" and d == T1)
                    else "bad",
                    d + (" 16:00:00" if failure == "late" and d == T1 else " 12:30:00"),
                    "success",
                    "tushare:daily_basic",
                    len(rows),
                    d,
                ),
            )
    with Market(source, start, end) as m:
        for d in DAYS:
            if d > end:
                continue
            if bars[d]:
                m._packet(d, "daily")[1][A].update(bars[d])
            for c in [A, B]:
                m._packet(d, "stk_limit")[1][c] = (10 if d == T0 or c == B else 11, 8)
        if successor:
            m._packet(T2, "stk_limit")[1][A] = (10.12, 8.28)
        yield m


def matches(m, name="course-yin-close"):
    return [(s.day, s.stage, s.code) for s in strategy(name).replay(m).signals]


def test_yin_pool_and_close_still_recompute_for_cross_check_only(source, monkeypatch):
    from backtest.reports import archive
    from backtest.signals import build, playback
    from backtest.strategies.selection import RULE

    monkeypatch.setattr(archive, "ROOT", source.parent)
    pool, close = "course-yin-pool", "course-yin-close"
    with example(source) as m:
        books = playback.load(m, [pool, close])
        assert m.signal_source == "legacy_archives"
        batches = [
            b
            for name in (pool, close)
            for b in build.project(m, strategy(name), books[name], local(T6, "23:20"))
            if b["n"]
        ]
        assert [(b["day"], b["stage"], b["origin"]) for b in batches] == [
            (T1, "yin-pool", "monitor"),
            (T2, "yin-first", "monitor"),
            (T2, "yin-variant", "monitor"),
            (T3, "yin-doji", "monitor"),
        ]
        assert batches[0]["state"] == "complete" and batches[0]["rows"][0]["code"] == A
        assert all(RULE in b["rule"] for b in batches)
        assert [b["state"] for b in batches[1:]] == ["partial", "complete", "partial"]
        assert "前置观察日" in batches[1]["reason"]
        assert "前置观察日" in batches[3]["reason"]


def test_t0_to_t3_no_repeated_first_or_unavailable_archive(source):
    with example(source) as m:
        assert matches(m, "course-yin-pool") == [(T1, "yin-pool", A)]
        assert matches(m) == [
            (T2, "yin-first", A),
            (T2, "yin-variant", A),
            (T3, "yin-doji", A),
        ]
        assert not matches(m, "course-yin-break")
        assert "sqlite:daily_basic:" + T1 in m.inputs
        assert all(
            s.status == ("complete" if s.stage == "yin-variant" else "partial")
            for s in strategy("course-yin-close").replay(m).signals
        )
        assert all(
            s.available_at.date().isoformat() == s.day
            for s in strategy("course-yin-close").replay(m).signals
        )
    with example(source, start=T3, end=T3) as m:
        assert matches(m) == [(T3, "yin-doji", A)]
        assert all(T4 not in k and T5 not in k for k in m.inputs)
    with example(source, start=T1, end=T1) as m:
        assert not matches(m)


def test_first_close_consumed_on_red_or_subthreshold_move_and_actual_halt(source):
    with example(
        source, overrides={T2: {**BRK, "pre_close": 10, "open": 9.8, "low": 9.75}}
    ) as m:
        assert matches(m) == [(T2, "yin-variant", A)]
    with example(source, overrides={T2: None}) as m:
        assert matches(m) == [(T4, "yin-first", A), (T5, "yin-doji", A)]
    with example(source, overrides={T0: {**BASE, "low": 9.5}}) as m:
        assert matches(m) == [(T2, "yin-first", A), (T3, "yin-doji", A)]


@pytest.mark.parametrize(
    "broken", ["wrong", "missing", "late", "price", "gap", "hash", "duplicate"]
)
def test_break_never_credited_across_a_source_gap(source, broken):
    with example(source, failure=broken) as m:
        assert not matches(m)
        assert not all(
            b["status"] == "complete"
            for b in strategy("course-yin-close").replay(m).batches
        )


@pytest.mark.parametrize("board", [True, 4, 0, "unknown"])
def test_unknown_streak_and_high_boards_never_enter(source, board):
    with example(source, board=board) as m:
        assert not matches(m, "course-yin-pool")
        assert not matches(m)


def test_observation_and_clock_expiry_disallow_old_high_or_late_doji(
    source, monkeypatch
):
    from backtest.strategies import yin_close

    with example(source) as m:
        monkeypatch.setattr(yin_close, "DEFAULT_YIN_WATCH_DAYS", 0)
        assert not matches(m)
    monkeypatch.setattr(yin_close, "DEFAULT_YIN_WATCH_DAYS", 40)
    with example(source) as m:
        monkeypatch.setattr(yin_close, "PULLBACK", 0)
        assert not any(k == "yin-doji" for _, k, _ in matches(m))


@pytest.mark.parametrize(
    "broken", ["ceiling", "floor", "suspended", "absent", "badprice"]
)
def test_unsupported_prices_and_contradictory_halt_remove_anchor(source, broken):
    with example(source) as m:
        if broken == "suspended":
            m._packet(T2, "suspend_d")[1][A] = {
                "suspend_timing": None,
                "suspend_type": "S",
            }
        elif broken == "absent":
            m._packet(T2, "stk_limit")[1].pop(A)
        elif broken == "badprice":
            m._packet(T2, "daily")[1][A]["price"] = True
        else:
            m._packet(T2, "stk_limit")[1][A] = (
                (10, 8) if broken == "ceiling" else (11, 9.31)
            )
        assert matches(m) == []
        b = strategy("course-yin-close").replay(m)
        assert not any(r["day"] == T2 and r["status"] == "complete" for r in b.batches)


def test_partial_suspension_allows_a_real_traded_bar(source):
    with example(source) as m:
        m._packet(T2, "suspend_d")[1][A] = {
            "suspend_timing": "09:30-10:30",
            "suspend_type": "S",
        }
        assert (T2, "yin-first", A) in matches(m)


def test_incomplete_successor_cannot_reuse_the_old_doji_anchor(source):
    from backtest.strategies.yin_close import _yin_frame

    bars = {
        T2: {**BRK, "high": 10.12},
        T3: {
            **YIN,
            "open": 10.12,
            "high": 10.13,
            "close": 9.50,
            "vol": 700,
            "pre_close": 10.12,
        },
        T4: {**BRK, "open": 9.50, "vol": 100, "pre_close": 9.50, "close": 10.20},
    }
    with example(source, overrides=bars, successor=True, failure="unknown_mv") as m:
        assert _yin_frame(m, T3).uncertain == {A}
        assert not any(stage == "yin-doji" for _, stage, _ in matches(m))
    with example(source, overrides=bars) as m:
        assert (T5, "yin-doji", A) in matches(m)
    with example(source, overrides=bars, successor=True) as m:
        assert A in _yin_frame(m, T3).seeds
        assert (T4, "yin-first", A) in matches(m)
        assert (T5, "yin-doji", A) not in matches(m)


def test_unverified_pool_and_verified_empty_are_distinct(source):
    for board, verified in [("unknown", False), (4, True)]:
        with example(source, board=board) as m:
            row = next(
                b
                for b in strategy("course-yin-pool").replay(m).batches
                if b["day"] == T1
            )
            assert row["verified"] == verified
            if verified:
                assert row["status"] == "complete" and row["candidates"] == 0
            else:
                assert row["status"] == "source_failed"


def test_missing_new_candidate_list_still_allows_prior_confirmed_signals(source):
    with example(source) as m:
        m._cache[("_limit_up", T1)] = None
        assert matches(m) == [(T2, "yin-first", A), (T2, "yin-variant", A)]
        assert not next(
            b for b in strategy("course-yin-pool").replay(m).batches if b["day"] == T2
        )["verified"]


@pytest.mark.parametrize("gapday", [T1, T2, T4])
def test_variant_needs_only_preceding_verified_candidates_and_today_prices(
    source, gapday
):
    from backtest.strategies.yin_close import _yin_frame

    with example(source) as m:
        _yin_frame(m, gapday).uncertain.add(B)
        b = strategy("course-yin-close").replay(m)
        row = next(
            t for t in b.batches if t["day"] == T4 and t["stage"] == "yin-variant"
        )
        assert row["status"] == "complete"
        assert row["lookback_start"] == T3
