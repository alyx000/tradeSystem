from datetime import datetime
from importlib.util import find_spec
from zoneinfo import ZoneInfo

import pytest
from backtest.execution.rules import Fees, Quote, lot, units


def at(day):
    return datetime(2026, 12, day, 9, 42, tzinfo=ZoneInfo("Asia/Shanghai"))


def test_sell_tax_switch_minimum_and_lots():
    fees = Fees()
    assert fees.calculate("2023-08-25", "sell", 10000) == (5, 10, 0.10)
    assert fees.calculate("2023-08-28", "sell", 10000) == (5, 5, 0.10)
    assert fees.calculate("2026-12-09", "buy", 20000) == (6, 0, 0.20)
    assert units("688001.SH", 199) == 0
    assert units("688001.SH", 201) == 201
    assert units("920001.BJ", 112) == 112
    assert units("300001.SZ", 289) == 200
    with pytest.raises(ValueError):
        lot("510050.SH")
    with pytest.raises(ValueError):
        fees.calculate("2012-04-01", "buy", 10000)


def test_replay_native_cost_liquidity_limits_cash_and_reset():
    if find_spec("rqalpha") is None:
        pytest.skip("可选依赖")
    from backtest.engines.rqalpha_engine import replay
    from rqalpha.environment import Environment

    old = Environment._env
    fills = []

    def on_bar(ts, match):
        for price, side, cash in [
            (10, "buy", 100000),
            (10, "buy", 100000),
            (11, "buy", 100000),
            (9, "sell", 0),
            (10, "buy", 1004),
        ]:
            ticker = (
                "600001.SH"
                if cash == 1004
                else {9: "600002.SH", 11: "600003.SH"}.get(price, "600000.SH")
            )
            fills.append(match(Quote(ticker, price, 20000, 9.0, 11.0), side, 300, cash))

    replay([at(10), at(11)], on_bar, Fees(), 0.01, 0)
    assert Environment._env is old
    assert [x.filled for x in fills] == [200, 0, 0, 0, 0] * 2
    assert fills[0].commission == 5
    assert fills[0].transfer == 0.02
    assert fills[0].tax == 0
    assert fills[0].price == 10
    assert fills[0].reason and fills[2].reason
    with pytest.raises(RuntimeError):
        replay(
            [at(10)],
            lambda *_: (_ for _ in ()).throw(RuntimeError("err")),
            Fees(),
            0.1,
            0,
        )
    assert Environment._env is old


def test_native_execution_tick_and_volume_never_round_up():
    if find_spec("rqalpha") is None:
        pytest.skip("可选依赖")
    from backtest.engines.rqalpha_engine import replay

    results = []

    def submit(ts, match):
        results.extend(
            [
                match(Quote("688001.SH", 10, 20099, 8, 12), "buy", 210, 5000),
                match(Quote("000001.SZ", 10, 9999, 9, 11), "buy", 100, 5000),
                match(Quote("920001.BJ", 10, 20099, 7, 13), "sell", 101, 0),
            ]
        )

    replay([at(10)], submit, Fees(), 0.01, 3)
    assert [(f.filled, f.price) for f in results] == [
        (200, 10.01),
        (0, None),
        (101, 9.99),
    ]
    assert results[-1].tax == 0.50


def test_portfolio_study_matches_two_point_arithmetic():
    pytest.importorskip("vectorbt")
    from backtest.engines.vectorbt_engine import simultaneous

    assert simultaneous([(10, 11), (2, 1), (3, 3)]) == pytest.approx([0.1, -0.5, 0])
    assert simultaneous([]) == []
    with pytest.raises(ValueError):
        simultaneous([(0, 10)])


def test_engine_import_keeps_caller_decimal_context():
    import subprocess
    from pathlib import Path

    spec = find_spec("rqalpha")
    if not spec:
        pytest.skip("可选依赖")
    root = Path(__file__).resolve().parents[3]
    # project-python -c 默认是标准环境，子进程沿用本次引擎测试已选中的独立依赖。
    code = """
import decimal, sys
sys.path[:0] = ["scripts", sys.argv[1]]
decimal.getcontext().prec = 31
import backtest.engines.rqalpha_engine
assert decimal.getcontext().prec == 31
"""
    subprocess.run(
        [
            str(root / "scripts/project-python"),
            "-B",
            "-c",
            code,
            str(Path(spec.origin).parents[1]),
        ],
        cwd=root,
        check=True,
        timeout=60,
    )


def test_large_fees_independent_of_caller_precision():
    from decimal import localcontext

    from backtest.execution.rules import money

    with localcontext(prec=10) as ctx:
        assert money(100000000000) == 100000000000
        assert Fees().calculate("2026-12-01", "sell", 12345678901.99) == (
            3703703.67,
            6172839.45,
            123456.79,
        )
        assert ctx.prec == 10
