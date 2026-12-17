"""燕东微：动态前复权 10 日线、去重和五个交易日时窗。"""
from datetime import date, datetime, timedelta

import pytest

from services.intraday_monitor.guards import previous_open_dates
from services.intraday_monitor.rules import DEFAULT_RULES
from services.intraday_monitor.service import run_check
from tests.test_intraday_monitor_service import _DynamicRegistry, _Pusher, _calendar, TZ


@pytest.fixture
def market(tmp_path):
    rule, = (r for r in DEFAULT_RULES if r.code == "688172.SH" and r.valid_from == date(2026, 12, 17))
    assert (rule.instrument_name, rule.threshold_mode, rule.threshold_window) == ("燕东微", "intraday_ma", 10)
    assert rule.valid_until == date(2026, 12, 23)
    days = [date(2026, 12, 1) + timedelta(days=i) for i in range(24)]
    db = _calendar(tmp_path, dates=[str(d) for d in days if d.weekday() < 5],
                   closed_dates=[str(d) for d in days if d.weekday() >= 5])
    reg, pusher = _DynamicRegistry(), _Pusher()
    reg.pre_close = 10

    def tick(day, price, *, gap=False):
        reg.price = price
        reg.now = datetime(2026, 12, day, 10, reg.call_count * 3, tzinfo=TZ)
        reg.history_dates = previous_open_dates(str(reg.now.date()), 9, db_path=db)
        reg.history_closes = [20] + [10] * 8
        reg.history_factors = [1] + [2] * (7 if gap else 8)
        return run_check(reg, rules=(rule,), now=reg.now, db_path=db, state_path=tmp_path / "state.json",
                         pusher_factory=lambda: pusher)

    return reg, pusher, tick


def test_touch_recovery_and_expiry(market):
    reg, pusher, tick = market
    assert tick(16, 9)["status"] == "no_active_rules"
    for price, count in [(10, 1), (9, 0), (10.01, 0), (9, 1)]:
        out = tick(17, price)
        assert out["status"] == "complete" and len(out["events"]) == count
        if count:
            event, = out["events"]
            assert len(event["threshold_basis_dates"]) == 9
            assert event["threshold"] == pytest.approx((90 + price) / 10)
    for day in (18, 19, 20, 21, 22, 23):
        out = tick(day, 9)
        if day in (19, 20):
            assert out["status"] == "non_trade_day"
        else:
            assert len(out["events"]) == 1
    assert tick(24, 9)["status"] == "no_active_rules"
    assert reg.call_count == 8 and len(pusher.messages) == 6


def test_missing_factor_never_alerts(market):
    _, pusher, tick = market
    out = tick(17, 9, gap=True)
    assert out["status"] == "source_failed" and not out["events"] and not pusher.messages
