"""指数分歧和有研新材 MA5：走正式编排，行情、状态和推送均隔离。"""
from datetime import date, datetime, timedelta

import pytest

from services.intraday_monitor.rules import (
    DEFAULT_RULES, GRINM_MATERIALS_BELOW_MA5 as MA,
    NANJIGUANG_BELOW_MA5_20261130_1204 as NANJI,
    SHANGHAI_BREADTH_DIVERGENCE as DIV, MonitorRule,
)
from services.intraday_monitor.service import rule_status, run_check, run_e2e_test
from services.intraday_monitor.formatter import render_alert
from services.intraday_monitor import service
from tests.test_intraday_monitor_service import TZ, _DynamicRegistry, _Registry, _Pusher, _calendar


AVG, MICRO = "880003.TDX", "880823.TDX"
DAY = datetime(2026, 11, 30, 10, tzinfo=TZ)


def setup_combo(tmp_path):
    db = _calendar(tmp_path, dates=("2026-11-30", "2026-12-01"))
    reg, push = _Registry(), _Pusher()

    def check(anchor, avg, micro, *, now=DAY, overrides=None, rules=(DIV,)):
        reg.now = now
        reg.quote_overrides = {c: {"price": p, **(overrides or {}).get(c, {})}
                               for c, p in [(DIV.code, anchor), (AVG, avg), (MICRO, micro)]}
        return run_check(reg, rules=rules, now=now, db_path=db, state_path=tmp_path / "state.json",
                         pusher_factory=lambda: push)
    return check, reg, push


@pytest.mark.parametrize("anchor,avg,micro,expect,status", [
    (3544.431, 21.169, 5580.56, True, "complete"),
    (3544.431, None, 5580.55, True, "complete"),
    (3544.431, 21.17, 5580.56, False, "complete"),
    (3544.4309, 21, 5500, False, "complete"),
    (None, 21, 5500, False, "source_failed"),
    (None, 21.17, 5580.56, False, "complete"),
    (3544.431, None, 5580.56, False, "source_failed"),
    (3544.431, True, 5580.56, False, "source_failed"),
])
def test_truth_table(tmp_path, anchor, avg, micro, expect, status):
    check, _, push = setup_combo(tmp_path)
    out = check(anchor, avg, micro)
    assert out["status"] == status and bool(out["events"]) == expect
    assert len(push.messages) == int(expect)
    if expect:
        msg = push.messages[0][1]
        assert "指数微妙分歧" in msg and "守住 3544.431" in msg and "跌破" in msg
        if avg is None:
            assert "未参与判定：平均股价" in msg and "微盘股" in msg


def test_gap_does_not_rearm_and_expires(tmp_path):
    check, reg, push = setup_combo(tmp_path)
    counts = []
    for i, prices in enumerate([(21, 5500), (None, 5580.56), (21, 5500), (21.17, 5580.56), (21, 5500)]):
        out = check(3550, *prices, now=DAY + timedelta(minutes=3*i))
        counts.append(len(out["events"]))
    assert counts == [1, 0, 0, 0, 1]
    assert len(push.messages) == 2
    n = reg.call_count
    assert check(3550, 21, 5500, now=DAY + timedelta(days=1))["status"] == "no_active_rules"
    assert reg.call_count == n and len(push.messages) == 2


@pytest.mark.parametrize("overrides", [
    {DIV.code: {"quote_time": "09:56:59"}}, {AVG: {"quote_time": "10:01:00"}},
    {AVG: {"quote_time": "09:56:59"}}, {AVG: {"quote_date": "2026-11-27"}},
])
def test_not_this_batch(tmp_path, overrides):
    check, _, _ = setup_combo(tmp_path)
    assert check(3550, 21, None, overrides=overrides)["status"] == "source_failed"


def test_shared_fetches_and_same_anchor_second_cross(tmp_path):
    check, reg, push = setup_combo(tmp_path)
    single = MonitorRule("sample-avg", "平均股价", AVG, 1, provider="tdx")
    events = []
    for second, price in ((0, 21), (20, 22), (40, 21)):
        out = check(3550, price, 6000, now=DAY+timedelta(seconds=second),
                    overrides={DIV.code: {"quote_time": "10:00:00"}}, rules=(single, DIV))
        events.extend(out["events"])
    assert len({e["event_id"] for e in events}) == len(push.messages) == 2
    assert reg.requested_codes.count([AVG, MICRO]) == 3
    assert reg.requested_codes.count([DIV.code]) == 3
    injected = run_e2e_test(None, input_by="test", confirm_real_push=True, rule=DIV, now=DAY)
    assert injected["status"] == "invalid_input" and injected["pushed"] is False
    rows = rule_status(rules=(DIV, MA), now=DAY, state_path=tmp_path/"state.json")["rules"]
    assert "微盘股" in rows[0]["condition_text"] and rows[1]["valid_until"] == "2026-12-04"


def test_both_peers_recover_without_anchor(tmp_path):
    check, _, push = setup_combo(tmp_path)
    out = [check(anchor, avg, 5600, now=DAY+timedelta(minutes=3*i))
           for i, (anchor, avg) in enumerate([(3550, 21), (None, 22), (3550, 21)])]
    assert [r["status"] for r in out] == ["complete"] * 3
    assert [len(r["events"]) for r in out] == [1, 0, 1] and len(push.messages) == 2


def test_nanjiguang_adjusted_line_near_cent_still_reads_as_below():
    line = NANJI.resolve_threshold({"price": 10}, historical_closes=[10.01/1.0009,10,10,10])
    assert NANJI.is_active(10,threshold=line)
    text = render_alert([dict(rule_id=NANJI.rule_id, code=NANJI.code, instrument_name=NANJI.instrument_name,
                              price=10, threshold=line, threshold_mode="intraday_ma", action_text="跌破",
                              value_unit="元", quote_at="10:00", source="sina")])
    assert "**10.00000**元" in text and "**10.00020**元" in text


def test_live_read_uses_receipt_time(tmp_path, monkeypatch):
    reg, push = _Registry(), _Pusher()
    reg.now = DAY + timedelta(seconds=2)
    reg.quote_overrides = {DIV.code: {"price": 3550}, AVG: {"price": 21}, MICRO: {"price": 5600}}
    monkeypatch.setattr(service, "shanghai_now", lambda v=None: v or (DAY+timedelta(seconds=3) if reg.call_count else DAY))
    result = run_check(reg, rules=(DIV,), db_path=_calendar(tmp_path, dates=("2026-11-30",)),
                       state_path=tmp_path/"state.json", pusher_factory=lambda: push)
    assert result["pushed"] and result["events"][0]["quote_at"] == reg.now.isoformat()


def test_expired_failed_push_is_not_retried(tmp_path):
    check, _, push = setup_combo(tmp_path)
    push.succeed = False
    assert check(3550, 21, 5600)["status"] == "push_failed"
    push.succeed = True
    assert check(3550, 21, 5600, now=DAY+timedelta(days=1))["status"] == "no_active_rules"
    assert len(push.messages) == 1


@pytest.mark.parametrize(("rule","code","name"), [(MA,"600206.SH","有研新材"), (NANJI,"300940.SZ","南极光")])
def test_stock_strict_qfq_and_dates(tmp_path,rule,code,name):
    assert rule in DEFAULT_RULES and DIV in DEFAULT_RULES and (rule.code,rule.instrument_name)==(code,name)
    assert [DAY.date()+timedelta(days=i) for i in range(-1, 8) if rule.is_effective_on(DAY.date()+timedelta(days=i))] == [
        date(2026, 11, 30), *(date(2026, 12, i) for i in range(1, 5))]
    reg, push = _DynamicRegistry(), _Pusher()
    reg.history_dates = ["2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27"]
    db = _calendar(tmp_path, dates=tuple(reg.history_dates)+("2026-11-30",),
                   closed_dates=("2026-11-28", "2026-11-29"))
    reg.history_factors = [1, 1, 2, 2]
    reg.history_closes = [20, 20, 10, 10]
    reg.pre_close = 10
    for i, price in enumerate([10, 9.9, 9.8, 10, 9.99]):
        reg.now, reg.price = DAY+timedelta(minutes=i*3), price
        out = run_check(reg, rules=(rule,), now=reg.now, db_path=db,
                        state_path=tmp_path/"state.json", pusher_factory=lambda: push)
        assert out["status"] == "complete" and len(out["events"]) == int(i in (1,4))
        if out["events"]:
            assert out["events"][0]["threshold"] == pytest.approx((40+price)/5)
            assert out["events"][0]["threshold_basis_dates"] == reg.history_dates
            assert reg.requested_codes[-1] == [code] and name in push.messages[-1][1]
    assert len(push.messages) == 2
    for offset, price, quote_time, status in [
        (15, 10.1, "10:15:00", "complete"), (18, 9.95, "10:11:00", "source_failed"),
        (19, 9.95, "10:15:00", "source_failed"), (21, 9.95, "10:21:00", "complete")]:
        reg.now, reg.price = DAY+timedelta(minutes=offset), price
        reg.quote_overrides[rule.code] = {"quote_time": quote_time}
        out = run_check(reg, rules=(rule,), now=reg.now, db_path=db, state_path=tmp_path/"state.json",
                        pusher_factory=lambda: push)
        assert out["status"] == status and len(out["events"]) == int(offset == 21)
