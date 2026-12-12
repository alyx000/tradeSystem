import math

import pytest
from backtest.config import Params
from backtest.data.point_in_time import Market
from backtest.execution.portfolio import Result
from backtest.metrics.performance import evaluate

from .conftest import DAYS


def example(days):
    nav = 1000.0
    peak = nav
    r = Result()
    for i, d in enumerate(days):
        daily = [-0.1, 0.2, 0.0][i % 3]
        nav *= 1 + daily
        peak = max(nav, peak)
        r.equity.append(
            {
                "day": d,
                "nav": nav,
                "return": daily,
                "cash": nav * 0.6,
                "market_value": nav * 0.4,
                "drawdown": nav / peak - 1,
                "exposure": 0.4,
            }
        )
    for i, pnl in enumerate([-25, -5, 110]):
        r.trades.append(
            {
                "day": days[1],
                "side": "sell",
                "signal_id": str(i),
                "amount": 300.0,
                "hold": i + 1,
                "cost": 3,
                "commission": 2,
                "tax": 1,
                "transfer": 0,
                "closed": True,
                "realized": pnl,
                "slippage": 1.0,
            }
        )
    r.orders = [
        {"filled": 0, "status": "rejected"},
        {"filled": 100, "status": "filled"},
    ]
    return r


def test_manual_ratios_and_relative_and_periods(source):
    with Market(source, DAYS[0], DAYS[-1]) as m:
        r = example(DAYS[1:4])
        metrics = evaluate(m, r, Params(initial_cash=1000))
        assert metrics["total_return"] == pytest.approx(0.08)
        assert (
            metrics["annualized"] is None
            and metrics["sharpe"] is None
            and metrics["sortino"] is None
        )
        assert metrics["max_drawdown"] == pytest.approx(-0.1)
        assert metrics["win_rate"] == pytest.approx(1 / 3)
        assert metrics["profit_factor"] == pytest.approx(110 / 30)
        assert metrics["payoff"] == pytest.approx(110 / 15)
        assert metrics["max_losing_streak"] == 2
        assert metrics["fees"] == 9 and metrics["avg_hold"] == 2
        assert metrics["failure_rate"] == 0.5 and metrics[
            "utilization"
        ] == pytest.approx(0.4)
        assert metrics["benchmark_return"] == pytest.approx(3003 / 3000 - 1)
        assert metrics["excess"] == pytest.approx(0.08 - 0.001)
        for name in ("months", "quarters", "years"):
            assert metrics[name][0]["return"] == pytest.approx(0.08)


def test_empty_and_broken_are_distinct(source):
    with Market(source, DAYS[0], DAYS[-1]) as m:
        params = Params(initial_cash=1000)
        r = Result(
            equity=[
                {
                    "nav": 1000,
                    "cash": 1000,
                    "day": DAYS[1],
                    "drawdown": 0,
                    "exposure": 0,
                    "return": 0,
                }
            ]
        )
        metrics = evaluate(m, r, params)
        assert (
            metrics["win_rate"] is None
            and metrics["profit_factor"] is None
            and metrics["failure_rate"] is None
        )
        assert (
            metrics["trades"] == 0
            and metrics["total_return"] is None
            and metrics["final_equity"] == 1000
        )
        r = example(DAYS[1:4])
        r.status = "invalid"
        r.equity[-1]["nav"] = None
        bad = evaluate(m, r, params)
        assert (
            bad["final_equity"] is None
            and bad["total_return"] is None
            and bad["max_drawdown"] is None
        )


def test_longer_samples_and_constant_denominators():
    import datetime
    from types import SimpleNamespace

    market = SimpleNamespace(benchmark=lambda d: None, shift=lambda *_: None)
    d = [str(datetime.date(2025, 12, 1) + datetime.timedelta(i)) for i in range(150)]
    r = example(d)
    metrics = evaluate(market, r, Params(initial_cash=1000))
    assert metrics["annualized"] == pytest.approx((1.08**50) ** (242 / 150) - 1)
    assert metrics["calmar"] == pytest.approx(metrics["annualized"] / 0.1)
    assert math.isfinite(metrics["sortino"]) and math.isfinite(metrics["sharpe"])
    assert len(metrics["quarters"]) == 3 and len(metrics["years"]) == 2
    assert metrics["benchmark_return"] is None


def test_negative_only_profit_factor_is_zero(source):
    with Market(source, DAYS[0], DAYS[-1]) as market:
        result = example(DAYS[1:4])
        result.trades.pop()
        assert evaluate(market, result, Params(initial_cash=1000))["profit_factor"] == 0
