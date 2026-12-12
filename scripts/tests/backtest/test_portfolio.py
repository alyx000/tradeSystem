from dataclasses import replace
from importlib.util import find_spec

import pytest
from backtest.config import Params
from backtest.data.point_in_time import Market, local
from backtest.execution.actions import Action
from backtest.execution.portfolio import simulate
from backtest.registry import Signal

from .conftest import DAYS, A, B, freeze, write_day
from .fixture_board import minute

pytestmark = pytest.mark.skipif(find_spec("rqalpha") is None, reason="独立回测依赖")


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
    write_day(source / "data/reports", DAYS[2], [A, B], price=9.6, high=10.1)
    write_day(source / "data/reports", DAYS[3], [A, B], low=9.1)
    set_price(source, 3, 9.2)
    r = run(source, hold=3, stop_loss=0.03)
    assert r.status == "complete", r.gaps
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


def test_same_window_order_budget_cannot_depend_on_other_fill(source):
    from .conftest import freeze

    signals = [stock(), stock(code=B, strategy="s2")]
    kwargs = {"allocation": "fixed", "weight": 0.75}
    normal = run(source, signals, **kwargs)
    for slot, qty in (("09:32", 10000), ("09:42", 110000)):
        freeze(source / "data/reports", DAYS[2], slot, [B], DAYS[1], volume=qty)
    unavailable = run(source, signals, **kwargs)
    assert normal.orders[0]["filled"] > 0 and unavailable.orders[0]["filled"] == 0
    for key in ("budget", "qty", "filled"):
        assert normal.orders[1][key] == unavailable.orders[1][key]
    assert unavailable.orders[1]["budget"] == 2500


@pytest.mark.parametrize("i,allowed", [(1, False), (2, True)])
def test_st_filter_only_uses_known_previous_status(source, i, allowed):
    import hashlib
    import sqlite3

    with sqlite3.connect(source / "data/trade.db") as db:
        row = db.execute(
            "SELECT payload_json FROM raw_interface_payloads WHERE target_date=?",
            (DAYS[i],),
        ).fetchone()
        raw = row[0].replace("600002.SH", A)
        db.execute(
            "UPDATE raw_interface_payloads SET payload_json=?,payload_hash=? WHERE target_date=?",
            (raw, hashlib.sha256(raw.encode()).hexdigest(), DAYS[i]),
        )
    r = run(source)
    assert bool(r.orders[0]["filled"]) == allowed


def test_closed_lot_is_still_verified_against_market_on_sale_day(source):
    set_price(source, 3, 9.2)
    r = run(source)
    assert len(r.trades) == 2 and r.trades[-1]["closed"]
    assert r.status == "invalid" and r.equity[-1]["nav"] is None
    assert "行情" in str(r.gaps)


@pytest.mark.parametrize("factor", [0, "x"])
@pytest.mark.parametrize("i", [2, 3])
def test_bad_factor_only_blocks_eod_valuation(source, factor, i):
    write_day(source / "data/reports", DAYS[i], [A, B], factor=factor)
    r = run(source)
    assert r.status == "invalid"
    assert r.trades[0]["qty"] == 900
    assert r.equity[-1]["nav"] is None


def test_halt_conflicts_with_positive_volume_on_held_day(source):
    from dataclasses import replace

    with Market(source, DAYS[0], DAYS[-1]) as m:
        status = m.status

        def conflict(day, code):
            result = status(day, code)
            return (
                replace(result, suspended=True)
                if day == DAYS[3] and code == A
                else result
            )

        m.status = conflict
        r = simulate(m, [stock()], setup())
        assert r.orders[1]["reason"] == "全天停牌"
        assert r.status == "invalid" and "停牌" in str(r.gaps)
        assert r.equity[-1]["nav"] is None


def test_unsettled_fractional_bonus_cannot_be_estimated_as_cash(source):
    event = Action(
        code=A,
        record_day=DAYS[2],
        ex_day=DAYS[3],
        pay_day=DAYS[4],
        listing_day=DAYS[4],
        multiplier=1.0001,
        cash_per_share=0,
        known_at=DAYS[1] + "T17:00:00+08:00",
        source="test-issuer",
    )
    result = run(source, actions=(event,))
    assert result.status == "invalid" and "碎股" in str(result.gaps)
    assert result.equity[-1]["nav"] is None
    assert len(result.trades) == 1 and result.trades[0]["side"] == "buy"
    assert not result.rights


def test_late_or_duplicate_corporate_action_is_not_silently_applied(source):
    values = {
        "code": A,
        "record_day": DAYS[2],
        "ex_day": DAYS[3],
        "pay_day": DAYS[4],
        "listing_day": DAYS[4],
        "multiplier": 1,
        "cash_per_share": 0.1,
        "source": "test-issuer",
    }
    with pytest.raises(ValueError, match="权益披露"):
        Action(**values, known_at=DAYS[3] + "T09:16:00+08:00")
    event = Action(**values, known_at=DAYS[3] + "T09:15:00+08:00")
    with pytest.raises(ValueError, match="权益事件重复"):
        run(source, actions=(event, event))
