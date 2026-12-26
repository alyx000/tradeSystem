"""周线形态按固定样本和事前压力位试算。"""

from datetime import date, timedelta

import pytest
from services.course_0323 import weekly_rules as w


def daily(final=11, high=11.2):
    rows = []
    for i in range(52):
        d = date(2025, 12, 15) + timedelta(weeks=i)
        for j in range(2):
            close = final if i == 51 and j == 1 else 8
            h = high if i == 51 and j == 1 else 9
            if i in (12, 13, 32):
                h = 10 if i == 12 else 9.7
            if i == 46:
                h = 9.5
            rows.append(
                {
                    "trade_date": (d + timedelta(days=j)).isoformat(),
                    "open": 8.0,
                    "high": h,
                    "low": min(7.0, close),
                    "close": close,
                    "vol": 50.0,
                    "amount": 300.0,
                }
            )
    return rows


def test_double_closed_fixed_levels_and_momentum():
    rows = daily()
    rows[-1].update(vol=60)
    x = w.signal(rows)
    assert x["status"] == "double" and x["passed_both"] and x["platform"]
    assert x["near_high"] == 9.5 and x["far_high"] == 10
    assert len(x["touches"]) == 2 and x["spread_pct"] == pytest.approx(3)
    assert x["volume"]["cross"] and x["volume"]["above"] and not x["amount"]["cross"]
    assert x["macd"]["ready"] and x["macd"]["above_zero"]
    assert x["first_close"] == rows[-1]["trade_date"]
    assert x["weeks"][-1]["volume"] == 110 and x["weeks"][-1]["amount"] == 600


@pytest.mark.parametrize(
    "price,high,status", [(10, 10, "near"), (9.5, 9.5, "below"), (9.7, 10.3, "lost"), (11, 12, "double")]
)
def test_equality_not_break_and_intraday_loss(price, high, status):
    assert w.signal(daily(price, high))["status"] == status


def test_far_already_closed_or_no_platform():
    rows = daily()
    rows[64]["high"] = rows[65]["high"] = 9.699
    assert w.signal(rows)["status"] == "no_platform"
    rows = daily()
    rows[95].update(high=10.6, close=10.1)
    assert w.signal(rows)["status"] == "repeat"
    rows[-1].update(close=10.2, high=10.5)
    assert w.signal(rows)["status"] == "far"


def test_ordered_drawdown_and_close_after_touch():
    rows = daily()
    rows[-18]["low"] = 2
    rows[-2]["high"] = 12
    x = w.signal(rows)
    assert x["first_high"] == rows[-2]["trade_date"] and x["first_close"] == rows[-1]["trade_date"]
    assert x["drawdown_pct"] == pytest.approx(100 * (1 - 7 / 9.5))
    assert x["near_high"] == 9.5


def test_prior_levels_and_actual_session_not_week_label():
    rows = daily()
    rows[25]["high"] = 9.9
    rows[93]["high"] = 9.4
    rows[-2].update(high=10.6, close=9.8)
    x = w.signal(rows)
    assert x["far_day"] == rows[24]["trade_date"] and x["near_day"] == rows[92]["trade_date"]
    assert x["first_over_near"] == rows[-2]["trade_date"]
    assert x["first_over_far"] == rows[-1]["trade_date"]
    assert x["first_high_close"] == 9.8 and x["first_high_price"] == 10.6
    assert x["status"] == "double"


def test_prior_cross_held_is_not_new():
    rows = daily()
    rows[-3]["vol"] += 50
    line = w.signal(rows)["volume"]
    assert line["short_above"] and not line["cross"]
    assert line["last_cross"] == rows[-3]["trade_date"]


def test_explicit_52_weeks_and_sorted_daily_rows():
    with pytest.raises(ValueError):
        w.signal(daily()[2:])
    with pytest.raises(ValueError):
        w.signal(daily()[::-1])
    with pytest.raises(ValueError):
        w.signal(daily() + daily()[-1:])


def test_peers_ties_and_exclusions():
    stocks = []
    for i, d in enumerate(("2026-12-07", "2026-12-07", "2026-12-09", None, None)):
        x = {"drawdown_pct": 2 + i, "first_close": d, "status": "double" if d else "below"}
        stocks.append({"code": str(i), "industry": "同业" if i < 4 else "未分类", "signal": x})
    stocks.extend(
        [
            {"industry": "同业", "code": "5", "signal": None},
            {"industry": "单样本", "code": "6", "signal": stocks[0]["signal"].copy()},
        ]
    )
    w.compare(stocks)
    assert [s["peer"]["order"] for s in stocks[:4]] == [1, 1, 3, None]
    assert stocks[0]["peer"]["tied"] == 2 and stocks[3]["peer"]["drawdown_rank"] == 4
    assert stocks[0]["peer"]["size"] == 4 and stocks[0]["peer"]["listed"] == 5
    assert all(s["peer"] is None for s in stocks[4:])
