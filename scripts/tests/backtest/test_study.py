from dataclasses import replace

import pytest
from backtest.data.point_in_time import Market, local
from backtest.metrics.study import estimate, label, summarize
from backtest.registry import Signal

from .conftest import DAYS, A, B, write_day
from .fixture_board import minute


def stock(day, code=A):
    return Signal(
        code=code,
        name="示例",
        strategy="board-break",
        version="v1",
        day=day,
        cutoff=local(day, "09:35"),
        available_at=local(day, "09:36:30"),
        stage="open-review-5m",
        price=10,
        batch=day,
        evidence="sha",
        reason="样本",
        rank=1,
    )


def test_future_horizons_with_split_and_partial_end(source):
    pytest.importorskip("vectorbt")
    for d in DAYS[1:]:
        write_day(source / "data/reports", d, [A], price=5.5, factor=2)
    with Market(source, DAYS[0], DAYS[-1]) as m:
        records = label(m, [stock(DAYS[0]), stock(DAYS[-1])])
        first, last = records
        assert first["t1"] == pytest.approx(0.1)
        assert first["t5"] == pytest.approx(0.1)
        assert first["t10"] is None and first["m1"] is None
        assert first["mfe5"] == pytest.approx(0.12) and first["mae5"] == pytest.approx(
            0.08
        )
        assert first["next_high_open"] == 0
        assert first["next_limit"] == 0
        assert first["close"] == 0
        assert last["t1"] is None and last["mfe5"] is None
        assert last["t1_end"] is None


def test_only_full_tradable_minutes_after_result_no_skip_gaps(source):
    pytest.importorskip("vectorbt")
    with Market(source, DAYS[0], DAYS[-1]) as m:
        day = DAYS[2]
        block = minute(day, "09:42")
        block["rows"][6].update(open=40, high=40, low=40, close=40, amount=400000)
        block["rows"][7].update(open=10, high=11, low=10, close=11)
        block["rows"][-1].update(open=10, high=11, low=9, close=9.5)
        m.add_minutes(day, A, block, local(day, "09:43"), "later", "09:42")
        r = label(m, [stock(day)])[0]
        assert r["m1"] == pytest.approx(0.1)
        assert r["m5"] == pytest.approx(-0.05)
        assert r["m15"] is None
        assert "09:38" in r["minute_end"]


def test_confidence_requires_dates_and_preserves_sample_counts():
    result = estimate([("d", 0.1), ("d", 0.3)], 101)
    assert result["n"] == 2 and result["days"] == 1
    assert result["mean"] == pytest.approx(0.2)
    assert result["ci"] is None
    full = [(str(i), i / 100) for i in range(8)]
    assert estimate(full, 101)["ci"] == estimate(full, 101)["ci"]
    assert estimate(full, 101)["ci"][0] < 0.035 < estimate(full, 101)["ci"][1]
    assert estimate([], 101)["mean"] is None


def test_fixed_universe_pairs_and_rank_ic(source):
    pytest.importorskip("vectorbt")
    with Market(source, DAYS[0], DAYS[-1]) as m:
        day = DAYS[2]
        stocks = [
            stock(day),
            replace(stock(day, B), rank=2, price=11),
            replace(stock(day, "600001.SH"), rank=3, price=12),
            replace(stock(day), stage="open-review", batch="second", price=11),
        ]
        rows = label(m, stocks)
        rows[2]["t1"] = -0.2
        stats = summarize(stocks, rows, 101)
        assert stats["pairs"]["0935-0940"]["t1"]["n"] == 1
        assert stats["pairs"]["0935-0940"]["t1"]["mean"] == pytest.approx(1 - 10 / 11)
        assert stats["pairs"]["0935-tail"]["t1"]["n"] == 0
        assert stats["rank_ic"]["t1"]["mean"] == pytest.approx(1)
        assert stats["rank_ic"]["t1"]["n"] == 1
        assert any(x["key"] == "pk1" for x in stats["groups"])


def test_no_moving_zero_bar_to_future(source):
    pytest.importorskip("vectorbt")
    with Market(source, DAYS[0], DAYS[-1]) as m:
        day = DAYS[1]
        b = minute(day, "09:40")
        b["rows"][7].update(vol=0.0, amount=0.0)
        m.add_minutes(day, A, b, local(day, "09:41"), "ref", "09:40")
        assert label(m, [stock(day)])[0]["m1"] is None
        b["requested_at"] = day + "T09:39:30+08:00"
        with pytest.raises(ValueError):
            m.add_minutes(day, B, b, local(day, "09:41"), "early", "09:40")


def test_formal_nonobserved_compared_only_with_archived_assessments():
    from backtest.metrics.study import METRICS

    stocks = [
        replace(stock(DAYS[1]), observed=True, ai="观察"),
        replace(stock(DAYS[1], B), observed=False, ai="观察", rank=2),
        replace(stock(DAYS[1], "600001.SH"), observed=None, ai=None, rank=3),
    ]
    rows = [
        {**dict.fromkeys(METRICS), "signal_id": s.key, "t1": i / 100}
        for i, s in enumerate(stocks)
    ]
    stats = summarize(stocks, rows, 10)
    assert next(x for x in stats["groups"] if x["key"] == "not-observed")["count"] == 1
    assert next(x for x in stats["groups"] if x["key"] == "rejected")["count"] == 0
    assert next(x for x in stats["contrasts"] if "非观察" in x["title"])["metrics"][
        "t1"
    ]["mean"] == pytest.approx(-0.01)


def test_rank_ic_averages_ties_without_optional_research_packages(monkeypatch):
    import sys

    from backtest.metrics.study import METRICS

    monkeypatch.setitem(sys.modules, "scipy.stats", None)
    codes = [A, B, "600001.SH", "600002.SH"]
    stocks = [
        replace(stock(DAYS[1], code), rank=rank)
        for code, rank in zip(codes, [1, 1, 3, 4], strict=True)
    ]
    rows = [
        {**dict.fromkeys(METRICS), "signal_id": s.key, "t1": ret}
        for s, ret in zip(stocks, [0.2, 0.1, 0.1, -0.1], strict=True)
    ]
    # 两组平均秩为 [3.5, 3.5, 2, 1] 和 [4, 2.5, 2.5, 1]。
    stats = summarize(stocks, rows, 10)
    assert stats["rank_ic"]["t1"]["mean"] == pytest.approx(3.75 / 4.5)
    assert stats["rank_ic"]["t1"]["n"] == 1
    assert stats["rank_ic"]["t2"]["mean"] is None
