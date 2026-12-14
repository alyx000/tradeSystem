"""立高食品与君亭酒店回踩均线：动态前复权、触及、重入及独立有效期。"""
from datetime import date, datetime, timedelta

import pytest

from services.intraday_monitor.guards import previous_open_dates
from services.intraday_monitor.rules import DEFAULT_RULES
from services.intraday_monitor.service import run_check
from tests.test_intraday_monitor_service import _DynamicRegistry, _Pusher, _calendar, TZ


@pytest.fixture(params=[("300973.SZ", "立高食品", 120, 17), ("301073.SZ", "君亭酒店", 5, 21)])
def market(tmp_path, request):
    code, name, window, last = request.param
    rule, = (r for r in DEFAULT_RULES if r.code == code and r.valid_from == date(2026, 12, 15))
    assert (rule.instrument_name, rule.threshold_mode, rule.threshold_window) == (name, "intraday_ma", window)
    assert rule.valid_until == date(2026, 12, last)
    days = [date(2026, 6, 1) + timedelta(days=i) for i in range(205)]
    db = _calendar(tmp_path, dates=[str(d) for d in days if d.weekday() < 5],
                   closed_dates=[str(d) for d in days if d.weekday() >= 5])
    reg, pusher = _DynamicRegistry(), _Pusher()
    reg.pre_close = 10

    def tick(day, price, *, gap=False):
        reg.price = price
        reg.now = datetime(2026, 12, day, 10, reg.call_count * 3, tzinfo=TZ)
        reg.history_dates = previous_open_dates(str(reg.now.date()), window - 1, db_path=db)
        reg.history_closes = [20] + [10] * (window - 2)
        reg.history_factors = [1] + [2] * (window - 2 - int(gap))
        return run_check(reg, rules=(rule,), now=reg.now, db_path=db, state_path=tmp_path / "state.json",
                         pusher_factory=lambda: pusher)

    return reg, pusher, tick, window, last


def test_touch_recovery_and_expiry(market):
    reg, pusher, tick, window, last = market
    assert tick(14, 10)["status"] == "no_active_rules"
    assert not reg.requested_codes
    for day, price, count in [(15, 10, 1), (15, 9, 0), (15, 10.01, 0), (15, 9, 1),
                              (16, 10.01, 0), (last, 9, 1)]:
        out = tick(day, price)
        assert out["status"] == "complete" and len(out["events"]) == count
        if count:
            event, = out["events"]
            assert len(event["threshold_basis_dates"]) == window - 1
            assert event["threshold"] == pytest.approx(((window - 1) * 10 + price) / window)
    assert tick(last + 1, 9)["status"] == "no_active_rules"
    assert reg.call_count == 6 and len(pusher.messages) == 3


def test_incomplete_factors_do_not_alert(market):
    _, pusher, tick, _, _ = market
    out = tick(15, 9, gap=True)
    assert out["status"] == "source_failed" and not out["events"] and not pusher.messages
