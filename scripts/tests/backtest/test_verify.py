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


def test_shortening_history_preserves_decisions_and_mature_labels(source, tmp_path):
    optional()
    from backtest.service import execute
    from tools.backtest_verify import verify_prefix

    from .conftest import DAYS

    out = tmp_path / "history"

    def run(end):
        return execute(
            source,
            out,
            job(engine="rqalpha", end=end, params={"hold": 1, "initial_cash": 10000}),
            "test",
        )["run_id"]

    make_tail(source, 2)
    a = run(DAYS[4])
    make_tail(source, 5)
    b = run(DAYS[-1])
    checked = verify_prefix(out, a, b)
    assert checked["signals"] == 2 and checked["trades"] == 4
    assert checked["equity"] == 5 and checked["mature_t1"] == 2
    with pytest.raises(ValueError, match="区间"):
        verify_prefix(out, b, a)


def test_verify_single_held_out_day_from_raw_volume_and_price(source, tmp_path):
    optional()
    from backtest.service import execute
    from tools.backtest_verify import verify_short_oos

    from .conftest import DAYS

    for i in range(1, 6):
        make_tail(source, i)
    out = tmp_path / "oos"
    j = job(
        start=DAYS[1],
        operation="optimize",
        grid={"train_days": 3, "test_days": 3, "axes": {"top_k": [3], "hold": [1]}},
        params={
            "stages": ["tail"],
            "allocation": "fixed",
            "weight": 0.05,
            "initial_cash": 100000,
        },
    )
    rid = execute(source, out, j, "test")["run_id"]
    evidence = verify_short_oos(source, out, rid)
    assert evidence["verified_round_trips"] == 2
    assert evidence["signal_day"] == DAYS[4]
    assert evidence["net"] == evidence["baseline_net"] < 0
