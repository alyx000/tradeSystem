"""北方稀土单日动态 MA10；仅使用临时库与模拟消息。"""
from datetime import date, datetime, timedelta

import pytest

from services.intraday_monitor.rules import DEFAULT_RULES
from services.intraday_monitor.service import run_check
from tests.test_intraday_monitor_service import _DynamicRegistry, _Pusher, _calendar, TZ


@pytest.mark.parametrize("gap", [False, True])
def test_northern_rare_ma10(tmp_path, gap):
    rule, = (r for r in DEFAULT_RULES if r.code == "600111.SH")
    assert rule.valid_from == rule.valid_until == date(2026, 12, 23)
    assert rule.threshold_window == 10 and rule.threshold_history_mode == "stock_qfq"
    days = [date(2026, 12, 10) + timedelta(days=i) for i in range(15)]
    opens = [str(d) for d in days if d.weekday() < 5]
    db = _calendar(tmp_path, dates=opens, closed_dates=[str(d) for d in days if d.weekday() >= 5])
    reg, sink = _DynamicRegistry(), _Pusher()
    reg.history_dates = opens[:9]
    reg.history_closes = [10.] * 9
    reg.history_factors = [1.] * (8 if gap else 9)
    reg.pre_close = 10.

    def check(day, price, minute=0):
        reg.price = price
        reg.now = datetime(2026, 12, day, 10, minute, tzinfo=TZ)
        return run_check(reg, rules=(rule,), now=reg.now, db_path=db,
                         state_path=tmp_path / "state.json", pusher_factory=lambda: sink)

    assert check(22, 9)["status"] == "no_active_rules"
    first = check(23, 9)
    if gap:
        assert first["status"] == "source_failed" and not sink.messages
        return
    assert first["pushed"] and first["events"][0]["threshold"] == pytest.approx(9.9)
    assert not check(23, 9, 3)["events"]
    assert not check(23, 10, 6)["events"]
    assert check(23, 9, 9)["pushed"]
    assert check(24, 9)["status"] == "no_active_rules" and len(sink.messages) == 2
