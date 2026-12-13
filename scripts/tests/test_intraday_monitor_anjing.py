"""安井食品：周线与月线分别触发，互不占用对方的提醒状态。"""
import sqlite3
from datetime import date, datetime, timedelta

from services.intraday_monitor.rules import DEFAULT_RULES
from services.intraday_monitor.service import run_check
from tests.test_intraday_monitor_service import TZ, _calendar, _DynamicRegistry, _Pusher


def test_anjing_three_calendar_months():
    rules = [r for r in DEFAULT_RULES if r.code == "603345.SH"]
    assert len(rules) == 2 and len({r.rule_id for r in rules}) == 2
    assert {r.threshold_period for r in rules} == {"week", "month"}
    for rule in rules:
        assert rule.instrument_name == "安井食品"
        assert (rule.threshold_mode, rule.threshold_window) == ("intraday_ma", 5)
        assert not rule.is_effective_on(date(2026, 12, 13))
        assert rule.is_effective_on(date(2026, 12, 14))
        assert rule.is_effective_on(date(2027, 1, 15))
        assert rule.is_effective_on(date(2027, 3, 13))
        assert not rule.is_effective_on(date(2027, 3, 14))


def test_anjing_touch_and_rearm_separately(tmp_path):
    rules = tuple(r for r in DEFAULT_RULES if r.code == "603345.SH")
    days = [date(2026, 8, 1) + timedelta(days=i) for i in range(136)]
    opened = [d.isoformat() for d in days if d.weekday() < 5]
    db = _calendar(tmp_path, dates=opened, closed_dates=[d.isoformat() for d in days if d.weekday() >= 5])
    with sqlite3.connect(db) as conn:
        conn.execute("ALTER TABLE trade_calendar ADD COLUMN exchange TEXT DEFAULT 'SSE'")

    class Registry(_DynamicRegistry):
        def call_specific(self, provider, capability, *args):
            if provider == "tushare":
                _, start, end = args
                self.history_dates = [d for d in opened if start <= d <= end]
                week_ends = {"2026-11-20", "2026-11-27", "2026-12-04", "2026-12-11"}
                self.history_closes = [12 if d in week_ends else 10 for d in self.history_dates]
                self.history_factors = [1] * len(self.history_dates)
            return super().call_specific(provider, capability, *args)

    registry, pusher = Registry(), _Pusher()
    registry.pre_close = 12
    registry.now = datetime(2026, 12, 14, 10, tzinfo=TZ)
    for price, expected in [(12, ["week"]), (10, ["month"]), (9, []), (11, []),
                            (9, ["month"]), (13, []), (9, ["week", "month"])]:
        registry.price = price
        result = run_check(registry, rules=rules, now=registry.now, db_path=db,
                           state_path=tmp_path / "state.json", pusher_factory=lambda: pusher)
        assert result["status"] == "complete"
        assert [e["threshold_period"] for e in result["events"]] == expected
        registry.now += timedelta(minutes=3)
