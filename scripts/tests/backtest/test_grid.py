import copy
from importlib.util import find_spec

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
    if find_spec("rqalpha") is None:
        pytest.skip("可选依赖")
    from backtest.metrics.study import label
    from backtest.registry import strategy

    for i in [1, 2, 3, 4, 5]:
        make_tail(source, i)
    with Market(source, DAYS[1], DAYS[-1]) as market:
        from backtest.reports.coverage import describe
        from backtest.service import Job

        book = strategy("board-break").replay(market)
        s = book.signals
        scope = {
            "strategies": ("board-break",),
            "slots": describe(market, book, Job(start=DAYS[1], end=DAYS[-1]))[
                "by_slot"
            ],
        }
        assert len(s) == 10
        rows = label(market, s)
        args = Grid(axes={"hold": [1, 2], "top_k": [1, 3]}, train_days=3, test_days=3)
        out = optimize(market, s, rows, Params(stages=("tail",)), args, **scope)
        assert len(out["trials"]) == 4
        assert len(out["folds"]) == 1
        assert out["folds"][0]["selected"] == 1
        assert out["folds"][0]["chosen_oos"]["eligible_return"] is not None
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
        after = optimize(market, s, changed, Params(stages=("tail",)), args, **scope)
        assert after["folds"][0]["training"] == out["folds"][0]["training"]
        assert after["folds"][0]["selected"] == out["folds"][0]["selected"]
        assert after["folds"][0]["validation"] != out["folds"][0]["validation"]
        assert not out["stable_regions"]
        assert len(out["warnings"]) >= 2


def test_consistent_comparison_requires_all_folds_and_explicit_reasons():
    from backtest.optimization.grid import _aggregate, _ineligible

    grid = Grid(axes={"top_k": [1, 2]})
    sample = {"eligible_return": 0.05, "excess": 0.01, "round_trips": 12, "fees": 2}
    sample["trade_sha256"] = "first"
    other = {**sample, "trade_sha256": "second"}
    folds = [
        {"validation": [sample, other]},
        {"validation": [sample, {**other, "excess": None}]},
    ]
    results, _, stable = _aggregate(grid, grid.variants(Params()), folds)
    assert [r["paired_folds"] for r in results] == [2, 1]
    assert not stable
    folds[1]["validation"][1] = other
    assert len(_aggregate(grid, grid.variants(Params()), folds)[2]) == 1
    assert _ineligible({"status": "partial"}) == "evidence_gap"
    assert _ineligible({"status": "complete", "selected": 0}) == "no_signal"
    assert _ineligible({"status": "complete", "selected": 3, "trades": 0}) == "no_fill"


@pytest.mark.parametrize(
    "case",
    ["source_failed", "unarchived", "unverified", "ambiguous", "partial", "skipped"],
)
def test_window_gate_checks_missing_slots_and_preserves_true_empty(source, case):
    pytest.importorskip("vectorbt")
    if find_spec("rqalpha") is None:
        pytest.skip("可选依赖")
    from backtest.metrics.study import label
    from backtest.registry import strategy
    from backtest.reports.coverage import describe
    from backtest.service import Job

    for i in range(1, 6):
        make_tail(source, i)
    with Market(source, DAYS[1], DAYS[-1]) as market:
        book = strategy("board-break").replay(market)
        rows = label(market, book.signals)
        slots = describe(market, book, Job(start=DAYS[1], end=DAYS[-1]))["by_slot"]

        def window(current):
            result = optimize(
                market,
                book.signals,
                rows,
                Params(stages=("tail",)),
                Grid(axes={"hold": [1, 2], "top_k": [3]}, train_days=3, test_days=3),
                slots=current,
                strategies=("board-break",),
            )
            return result["folds"][0]

        ok = window(slots)
        assert ok["selected"] == 0
        assert ok["training"][1]["ineligible"] == "window_too_short"
        assert ok["chosen_oos"]["eligible_return"] is not None

        def changed(day):
            return [
                {**r, "state": case} if r["day"] == day and r["stage"] == "tail" else r
                for r in slots
            ]

        invalid = window(changed(DAYS[1]))
        assert (
            invalid["selected"] is None
            and invalid["training"][0]["ineligible"] == "signal_gap"
        )
        invalid = window(changed(DAYS[4]))
        assert invalid["selected"] == ok["selected"]
        assert invalid["chosen_oos"]["eligible_return"] is None
        assert invalid["chosen_oos"]["signal_gaps"]
        assert window(changed(DAYS[3]))["selected"] == ok["selected"]
        assert window([])["selected"] is None


def test_true_zero_candidate_is_valid_not_missing():
    from backtest.optimization.scope import Scope

    p = Params(hold=1, stages=("tail",))
    r = {
        "strategy": "board-break",
        "day": DAYS[0],
        "stage": "tail",
        "state": "complete",
        "verified": 1,
        "candidates": 0,
    }
    scope = Scope(("board-break",), [r], [])
    assert scope.check(p, DAYS[:3]) == (None, [])
    assert scope.check(Params(hold=1), DAYS[:3])[0] == "signal_gap"
    assert (
        Scope(("board-break",), [{**r, "candidates": 1}], []).check(p, DAYS[:3])[0]
        == "signal_gap"
    )


@pytest.mark.parametrize(
    "options,key,levels",
    [
        ({}, "weight", [0.1, 0.3]),
        ({"cohort": "all"}, "top_k", [1, 3]),
        ({"hold": 1}, "stop_loss", [0.03, 0.07]),
    ],
)
def test_inactive_axis_never_implies_stability(options, key, levels):
    from backtest.optimization.grid import _aggregate

    grid = Grid(axes={key: levels})
    row = {
        "eligible_return": 0.03,
        "excess": 0.01,
        "round_trips": 10,
        "fees": 3,
        "trade_sha256": "a",
    }
    folds = [{"validation": [row, {**row, "trade_sha256": "b"}]}] * 2
    trials, _, stable = _aggregate(grid, grid.variants(Params(**options)), folds)
    assert len(trials) == 2 and trials[1]["equivalent_to"] == 0
    assert key in trials[0]["inactive_axes"] and not stable


def test_stability_needs_actual_effect_and_sufficient_pairs():
    from backtest.optimization.grid import _aggregate

    grid = Grid(axes={"hold": [2, 3]})
    row = {
        "eligible_return": 0.03,
        "excess": 0.01,
        "round_trips": 10,
        "fees": 3,
        "trade_sha256": "a",
    }

    def compute(other):
        return _aggregate(
            grid, grid.variants(Params()), [{"validation": [row, other]}] * 2
        )[2]

    assert not compute(row)
    assert len(compute({**row, "trade_sha256": "b"})) == 1
