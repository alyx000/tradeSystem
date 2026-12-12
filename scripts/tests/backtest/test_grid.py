import copy

import pytest
from backtest.config import Params
from backtest.data.point_in_time import Market
from backtest.optimization.grid import Grid, optimize, purge

from .conftest import DAYS
from .fixture_board import make_tail
from .test_portfolio import stock


def test_purge_only_before_horizon_and_grid_size_limits():
    pool = [stock(i) for i in range(len(DAYS))]
    params = Params(hold=2, entry="next-window")
    eligible, excluded = purge(pool, DAYS[:5], params)
    assert [s.day for s in eligible] == DAYS[:2]
    assert excluded == 3
    with pytest.raises(ValueError):
        Grid(axes={"command": [1]})
    with pytest.raises(ValueError):
        Grid(axes={"hold": [1, 1]})
    with pytest.raises(ValueError):
        Grid(axes={"hold": [1, 2, 3, 5], "top_k": list(range(1, 100))})
    with pytest.raises(ValueError):
        Grid(axes={"hold": [0]})
    with pytest.raises(ValueError):
        Grid(axes={"stop_loss": [float("nan")]})


def test_oos_never_influences_selected_training_model(source):
    pytest.importorskip("vectorbt")
    pytest.importorskip("rqalpha")
    from backtest.metrics.study import label
    from backtest.registry import strategy

    for i in [1, 2, 3, 4, 5]:
        make_tail(source, i)
    with Market(source, DAYS[0], DAYS[-1]) as market:
        s = strategy("board-break").replay(market).signals
        assert len(s) == 10
        rows = label(market, s)
        args = Grid(axes={"hold": [1, 2], "top_k": [1, 3]}, train_days=4, test_days=3)
        out = optimize(market, s, rows, Params(), args)
        assert len(out["trials"]) == 4
        assert len(out["folds"]) == 1
        assert len(out["sensitivity"]) == 2
        assert len(out["folds"][0]["training"]) == 4
        for t in out["folds"][0]["training"]:
            assert t["last_exit"] is None or t["last_exit"] <= DAYS[3]
        changed = copy.deepcopy(rows)
        for row in changed:
            for i in (1, 2, 3, 5):
                if row[f"t{i}_end"] and row[f"t{i}_end"] > DAYS[3]:
                    row[f"t{i}"] = 99.0
        prior = market.daily
        from dataclasses import replace

        def altered(day, code):
            bar = prior(day, code)
            return replace(bar, close=bar.close * 3) if bar and day > DAYS[3] else bar

        market.daily = altered
        after = optimize(market, s, changed, Params(), args)
        assert after["folds"][0]["training"] == out["folds"][0]["training"]
        assert after["folds"][0]["selected"] == out["folds"][0]["selected"]
        assert after["folds"][0]["validation"] != out["folds"][0]["validation"]
        assert not out["stable_regions"]
        assert len(out["warnings"]) >= 2


def test_consistent_comparison_requires_all_folds_and_explicit_reasons():
    from backtest.optimization.grid import _aggregate, _ineligible

    grid = Grid(axes={"top_k": [1, 2]})
    sample = {"eligible_return": 0.05, "excess": 0.01, "round_trips": 12, "fees": 2}
    folds = [
        {"validation": [sample, sample]},
        {"validation": [sample, {**sample, "excess": None}]},
    ]
    results, _, stable = _aggregate(grid, grid.variants(Params()), folds)
    assert [r["paired_folds"] for r in results] == [2, 1]
    assert not stable
    assert _ineligible({"status": "partial"}) == "evidence_gap"
    assert _ineligible({"status": "complete", "selected": 0}) == "no_signal"
    assert _ineligible({"status": "complete", "selected": 3, "trades": 0}) == "no_fill"
