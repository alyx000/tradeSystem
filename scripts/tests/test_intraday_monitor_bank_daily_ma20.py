from datetime import date, datetime, timedelta

import pytest

from providers.base import DataResult
from providers.tdx_provider import BANK_CODE
from services.intraday_monitor.rules import BANK_BELOW_DAILY_MA20_20261130_1202 as RULE, DEFAULT_RULES
from services.intraday_monitor.service import run_check
from services.intraday_monitor.formatter import render_alert
from tests.test_intraday_monitor_service import TZ, _Pusher, _calendar


@pytest.mark.parametrize(("price","line","left","right"), [
    (1994.626,1994.6268,"1994.62600","1994.62680"),
    (1994.626,1994.62600009,"1994.6260000","1994.6260001"),
])
def test_close_to_line_message_keeps_strict_direction(price,line,left,right):
    text = render_alert([dict(rule_id=RULE.rule_id, code=RULE.code, instrument_name=RULE.instrument_name,
                              price=price, threshold=line, threshold_mode="intraday_ma", action_text="跌破",
                              value_unit="点", quote_at="10:00", source="tdx")])
    assert f"**{left}**点" in text and f"**{right}**点" in text and float(left)<float(right)


@pytest.mark.parametrize("day", [date(2026,11,30), date(2026,12,1), date(2026,12,2), date(2026,12,3)])
def test_bank_daily_ma20(tmp_path, day):
    assert RULE in DEFAULT_RULES and RULE.code == BANK_CODE == "881385.TDX"
    assert (RULE.valid_from,RULE.valid_until) == (date(2026,11,30),date(2026,12,2))
    assert RULE.threshold_history_mode == "index" and RULE.threshold_period == "day"
    dates = [day-timedelta(days=i) for i in reversed(range(35))]
    db = _calendar(tmp_path, dates=[str(d) for d in dates if d.weekday()<5],
                   closed_dates=[str(d) for d in dates if d.weekday()>=5])
    history = [d for d in dates[:-1] if d.weekday()<5][-19:]
    now = datetime.combine(day,datetime.min.time(),tzinfo=TZ)+timedelta(hours=10)
    observed, push = [], _Pusher()

    class Quotes:
        def get_provider(self, name):
            assert name == "tdx"
            return self
        def supports(self, cap):
            return cap in ("get_realtime_quotes", "get_index_daily_range")
        def initialize(self):
            return True
        def call_specific(self, name, cap, *args):
            observed.append((cap,args))
            if cap == "get_realtime_quotes":
                assert args == ([BANK_CODE],)
                return DataResult([dict(code=BANK_CODE, price=price, quote_date=str(day),
                                        quote_time=stamp.time().isoformat())],"tdx:881385_1min")
            assert cap == "get_index_daily_range" and args == (BANK_CODE,str(history[0]),str(history[-1]))
            return DataResult([dict(ts_code=BANK_CODE, trade_date=str(d), close=100) for d in history],
                              "tdx:881385_daily")

    for i, (price, lag) in enumerate(((100,0),(99,0),(98,0),(101,5),(100,0),(99,0))):
        check = now+timedelta(minutes=3*i)
        stamp = check-timedelta(minutes=lag)
        result = run_check(Quotes(), rules=(RULE,), now=check, db_path=db, state_path=tmp_path/"state.json",
                           pusher_factory=lambda: push)
        if day > RULE.valid_until:
            assert result["status"] == "no_active_rules" and not observed and not push.messages
            continue
        assert result["status"] == ("source_failed" if lag else "complete")
        assert len(result["events"]) == int(i in (1,5))
        if result["events"]:
            event = result["events"][0]
            assert event["threshold"] == pytest.approx((1900+price)/20)
            assert event["threshold_basis_dates"] == list(map(str,history))
            assert event["threshold_anchor_pre_close"] is None and event["threshold_source"] == "tdx:881385_daily"
            assert "动态20日均线" in push.messages[-1][1]
