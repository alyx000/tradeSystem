"""立高食品：同一行情下的 10 日线与半年线独立判定。"""
from datetime import date, datetime, timedelta

import pytest

from services.intraday_monitor.guards import previous_open_dates
from services.intraday_monitor.rules import DEFAULT_RULES
from services.intraday_monitor.service import run_check
from tests.test_intraday_monitor_service import _DynamicRegistry, _Pusher, _calendar, TZ


@pytest.fixture
def market(tmp_path):
    rules = tuple(r for r in DEFAULT_RULES if r.code == "300973.SZ" and r.is_effective_on(date(2026, 12, 17)))
    assert sorted(r.threshold_window for r in rules) == [10, 120]
    days = [date(2026, 6, 1) + timedelta(days=i) for i in range(210)]
    db = _calendar(tmp_path, dates=[str(d) for d in days if d.weekday() < 5],
                   closed_dates=[str(d) for d in days if d.weekday() >= 5])

    class Registry(_DynamicRegistry):
        def call_specific(self, provider, capability, *args):
            if provider == "tushare":
                code, start, end = args
                assert code == "300973.SZ"
                history = previous_open_dates(str(self.now.date()), 119, db_path=db)
                self.history_dates = [d for d in history if start <= d <= end]
                self.history_closes = [10 if d in history[-9:] else 8 for d in self.history_dates]
                self.history_factors = [1] * len(self.history_dates)
            return super().call_specific(provider, capability, *args)

    reg, pusher = Registry(), _Pusher()
    reg.pre_close = 10

    def tick(day, price, *, quote_time=None):
        reg.quote_overrides = {rules[0].code: {'quote_time': quote_time}} if quote_time else {}
        reg.price = price
        reg.now = datetime(2026, 12, day, 10, reg.call_count * 3, tzinfo=TZ)
        return run_check(reg, rules=rules, now=reg.now, db_path=db, state_path=tmp_path / "state.json",
                         pusher_factory=lambda: pusher)

    return rules, tick


def test_independent_reentry(market):
    rules, tick = market
    windows = {rule.rule_id: rule.threshold_window for rule in rules}
    for price, expected in [(10, [10]), (9, []), (8, [120]), (10.01, []), (9, [10])]:
        out = tick(17, price)
        assert out["status"] == "complete"
        assert [windows[e["rule_id"]] for e in out["events"]] == expected
        if expected == [10]:
            event, = out["events"]
            assert len(event["threshold_basis_dates"]) == 9
            assert event["threshold"] == pytest.approx((90 + price) / 10)


def test_five_sessions_and_expiry(market):
    rules, tick = market
    rule, = (r for r in rules if r.threshold_window == 10)
    assert (rule.valid_from, rule.valid_until) == (date(2026, 12, 17), date(2026, 12, 23))
    assert not tick(16, 10)["events"]
    for day in (17, 18, 21, 22, 23):
        event, = tick(day, 10)["events"]
        assert event["rule_id"] == rule.rule_id
    assert tick(24, 9)["status"] == "no_active_rules"


def test_out_of_order_quote_cannot_rearm_moving_averages(market):
    rules, tick = market
    expected = {r.rule_id for r in rules}
    assert {e["rule_id"] for e in tick(17, 8)["events"]} == expected
    # 10:03 收到 09:59 的旧报价，仍在新鲜度窗口内，但不能解除 10:00 的触发状态。
    old = tick(17, 11, quote_time="09:59:00")
    assert old["status"] == "source_failed" and not old["pushed"]
    assert not tick(17, 8)["events"]
    assert not tick(17, 11)["events"]
    assert {e["rule_id"] for e in tick(17, 8)["events"]} == expected
