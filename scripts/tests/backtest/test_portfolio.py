from dataclasses import replace

import pytest
from backtest.config import Params
from backtest.data.point_in_time import Market, local
from backtest.execution.actions import Action
from backtest.execution.portfolio import simulate
from backtest.registry import Signal

from .conftest import DAYS, A, B, freeze, write_day
from .fixture_board import minute

pytestmark = pytest.mark.skipif(
    __import__("importlib").util.find_spec("rqalpha") is None, reason="独立回测依赖"
)


def stock(i=1, code=A, strategy="board-break"):
    day = DAYS[i]
    return Signal(
        code=code,
        name="示例",
        strategy=strategy,
        version="v1",
        day=day,
        cutoff=local(day, "14:50"),
        available_at=local(day, "14:51:30"),
        stage="tail",
        price=10,
        batch=day,
        evidence="sha",
        reason="样本",
        rank=1,
    )


def setup(**kwargs):
    return Params(
        **{
            "initial_cash": 10000,
            "max_exposure": 1.0,
            "hold": 1,
            "slippage_bps": 0,
            "participation": 0.1,
            "allocation": "equal",
            **kwargs,
        }
    )


def run(source, signals=None, actions=(), **kwargs):
    with Market(source, DAYS[0], DAYS[-1]) as m:
        return simulate(
            m,
            signals if signals is not None else [stock()],
            setup(**kwargs),
            actions=actions,
        )


def test_t1_and_independent_fees_and_closeout(source):
    r = run(source)
    assert r.status == "complete", r.gaps
    buy, sell = r.trades
    assert buy["day"] == DAYS[2] and sell["day"] == DAYS[3]
    assert buy["qty"] == sell["qty"] == 900
    assert buy["cost"] == 5.09 and sell["cost"] == 9.59
    assert sell["realized"] == pytest.approx(-14.68)
    assert r.equity[-1]["nav"] == pytest.approx(9985.32)
    assert r.equity[2]["market_value"] == 9000
    assert not r.positions
    assert r.equity[2]["sellable"] == 0
    assert r.trades[0]["at"] >= stock().available_at.isoformat()


def test_shared_cash_multi_strategy_and_duplicate_code(source):
    r = run(
        source, [stock(), stock(code=B, strategy="s2")], allocation="fixed", weight=0.75
    )
    assert 0 < sum(t["qty"] for t in r.trades if t["side"] == "buy") <= 900
    assert min(row["cash"] for row in r.equity) >= 0
    assert {t["code"] for t in r.trades} == {A, B}
    assert (
        sum(
            1
            for t in run(source, [stock(), stock(strategy="s2")]).trades
            if t["side"] == "buy"
        )
        == 1
    )
    r = run(source, [stock(), stock(code=B, strategy="s2")])
    assert [t["qty"] for t in r.trades if t["side"] == "buy"] == [400, 400]


def test_missing_window_not_rolled_into_later_trade(source):
    day = DAYS[2]
    path = next(
        (source / "data/reports/intraday-events" / day).glob("0942*/report.json")
    )
    path.write_bytes(b"{}")
    r = run(source)
    assert not r.trades and r.orders[0]["filled"] == 0
    assert r.gaps and r.status == "partial"


def set_price(source, i, price):
    base = source / "data/reports"
    for slot, vol in (("09:32", 10000), ("09:42", 110000)):
        freeze(base, DAYS[i], slot, [A, B], DAYS[i - 1], price=price, volume=vol)


@pytest.mark.parametrize("mode", ["up", "down", "suspended"])
def test_locked_or_suspended_no_fictitious_fill(source, mode):
    if mode == "suspended":
        write_day(source / "data/reports", DAYS[2], [A, B], suspended=[A])
    elif mode == "up":
        set_price(source, 2, 11)
    else:
        set_price(source, 3, 9)
    r = run(source)
    if mode == "down":
        assert r.trades[-1]["day"] == DAYS[4]
        assert r.orders[1]["filled"] == 0
    else:
        assert not r.trades
    assert any(o["reason"] for o in r.orders)


def test_stop_is_prior_close_then_real_fill_not_trigger(source):
    write_day(source / "data/reports", DAYS[2], [A, B], price=9.6)
    set_price(source, 3, 9.2)
    r = run(source, hold=3, stop_loss=0.03)
    assert r.trades[-1]["day"] == DAYS[3]
    assert r.trades[-1]["trigger"] == "stop"
    assert r.trades[-1]["price"] == 9.2


def test_unknown_ex_rights_blocks_valuation(source):
    write_day(source / "data/reports", DAYS[3], [A, B], price=5, factor=2)
    r = run(source)
    assert r.status == "invalid"
    assert r.equity[-1]["nav"] is None
    assert "权益" in str(r.gaps)


def test_cash_and_bonus_timing_unadjusted_trade(source):
    for i in range(3, len(DAYS)):
        write_day(source / "data/reports", DAYS[i], [A, B], price=4.5, factor=2.2222)
        set_price(source, i, 4.5)
    action = Action(
        code=A,
        record_day=DAYS[2],
        ex_day=DAYS[3],
        pay_day=DAYS[5],
        listing_day=DAYS[4],
        multiplier=2,
        cash_per_share=1,
        known_at=DAYS[1] + "T17:00:00+08:00",
        source="test-issuer",
    )
    r = run(source, actions=(action,))
    assert r.status == "complete", r.gaps
    assert r.trades[0]["price"] == 10
    assert r.equity[3]["receivable"] == 900
    assert r.equity[3]["cash"] == 994.91
    assert r.equity[4]["receivable"] == 900
    assert r.equity[5]["receivable"] == 0
    assert r.trades[-1]["day"] == DAYS[4] and r.trades[-1]["price"] == 4.5
    assert sum(t["qty"] for t in r.trades if t["side"] == "sell") == 1800
    assert r.equity[-1]["nav"] == pytest.approx(
        10000 - sum(t["cost"] for t in r.trades)
    )


def test_intraday_entry_t1_and_last_day_mark(source):
    s = replace(
        stock(2),
        stage="open-review-5m",
        cutoff=local(DAYS[2], "09:35"),
        available_at=local(DAYS[2], "09:36:30"),
    )
    with Market(source, DAYS[0], DAYS[-1]) as m:
        m.add_minutes(
            DAYS[2],
            A,
            minute(DAYS[2], "09:40"),
            local(DAYS[2], "09:41"),
            "ref",
            "09:40",
        )
        r = simulate(m, [s], setup(entry="minute"))
        assert "09:38" in r.trades[0]["at"]
        assert r.trades[1]["day"] == DAYS[3]
    r = run(source, [stock(5)])
    assert r.equity[-1]["market_value"] > 0 and r.positions and len(r.trades) == 1
    assert not run(source, [stock(6)]).trades


def test_filter_missing_and_partial_coverage(source):
    assert not run(source, index_ma=5).trades
    assert not run(source, [replace(stock(), status="partial")]).trades
    assert run(
        source, [replace(stock(), status="partial")], include_partial=True
    ).trades
    assert run(
        source,
        [replace(stock(), amount_yi=21000, sector_status="complete", sector_pct=1)],
        min_amount_yi=20000,
        min_sector_pct=0,
    ).trades
    assert not run(
        source, [replace(stock(), amount_yi=19000)], min_amount_yi=20000
    ).trades
