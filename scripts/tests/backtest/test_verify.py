from decimal import Decimal

import pytest
from tools.backtest_verify import match_price_and_cost, verify

from .fixture_board import make_tail
from .test_service import job, optional


def test_confirm_first_trade_arithmetic():
    # 两次原始快照之差为 55,549,000 股、217,877,252 元。
    raw = Decimal(217877252) / Decimal(55549000)
    result = match_price_and_cost(
        raw,
        67800,
        "buy",
        "2026-12-01",
        {"slippage_bps": 5, "commission_bps": 3, "minimum_fee": 5},
    )
    assert result == tuple(map(Decimal, ["3.93", "266454", "79.94", "0", "2.66"]))


def test_check_reference_prices_and_all_nav(source, tmp_path):
    optional()
    from backtest.service import execute

    make_tail(source)
    output = tmp_path / "local"
    info = execute(
        source,
        output,
        job(engine="rqalpha", params={"hold": 1, "initial_cash": 10000}),
        "test",
    )
    record = verify(source, output, info["run_id"])
    assert record["checked_trades"] == 4
    assert record["t1"] == 2
    assert record["final_equity"] == info["final_equity"]
    evidence = next(
        (source / "data/reports/board-break-intraday/live").glob("*/*/*/report.json")
    )
    evidence.write_bytes(b"tamper")
    with pytest.raises(ValueError, match="原排名"):
        verify(source, output, info["run_id"])
