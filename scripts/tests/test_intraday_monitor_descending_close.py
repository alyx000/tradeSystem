from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal
import json
from types import SimpleNamespace

import pytest

from services.index_volume_monitor.bar_archive import _digest, archive_fetched
from services.intraday_monitor import descending_close
from services.intraday_monitor.rules import STAR50_DESCENDING_CLOSE_20261209_11 as RULE
from services.intraday_monitor.service import rule_status, run_check, run_e2e_test
from services.intraday_monitor.state import empty_state, save_state
from tests.test_intraday_monitor_service import BREACH_RULE, TZ, _Pusher, _calendar


def stamp(day, slot):
    return datetime.fromisoformat(f"2026-12-{day:02}T{slot}:00").replace(tzinfo=TZ)


@pytest.fixture
def system(tmp_path, monkeypatch):
    root, path = tmp_path / "reports", tmp_path / "state.json"
    monkeypatch.setattr(descending_close, "ARCHIVE_ROOT", root)
    db = _calendar(tmp_path, dates=[f"2026-12-{n:02}" for n in (8, 9, 10, 11, 14)], closed_dates=("2026-12-12",))
    pusher = _Pusher()

    def sample(day, slot, close, *, acquisition="monitor_fetch", omit=False):
        end = stamp(day, slot)
        rows = [dict(trade_time=(end-timedelta(minutes=n)).strftime("%Y-%m-%d %H:%M"),
                     ts_code=RULE.code, period_minutes=5, amount_unit="CNY",
                     open=close, close=close, high=1550, low=1200, volume=5, amount=999)
                for n in (25, 20, 15, 10, 5, 0) if not omit or n != 5]
        archive_fetched(root, {RULE.code: (rows, None)}, previous=None, end=end,
                        captured_at=(end+timedelta(seconds=2)).isoformat(), input_by="fixture",
                        origin={"acquisition": acquisition})
        return root / f"{end.date()}.json"

    def run(day, slot, *, delay=3, dry_run=False, rules=(RULE,)):
        return run_check(None, rules=rules, now=stamp(day, slot)+timedelta(minutes=delay), state_path=path,
                         db_path=db, dry_run=dry_run, pusher_factory=lambda: pusher)
    return sample, run, pusher, path


@pytest.mark.parametrize("day,slot,level", [(9,"10:00","1378.88"),(9,"15:00","1371.69"),
                                           (10,"10:00","1370.66"),(11,"15:00","1355.24")])
def test_line_estimate_uses_8_slots_per_open_day(day, slot, level):
    assert descending_close.line_at(RULE, stamp(day, slot)) == Decimal(level)


def test_confirm_close_not_wick_equal_or_continuous_above(system):
    sample, run, pusher, _ = system
    for day, slot, close, expected in [
        (9,"10:00",1378.88,False),  # 影线远高于红线，收盘等于仍不推
        (9,"10:30",1377.86,True),
        (9,"11:00",1400,False),
        (10,"10:00",1400,False),  # 跨日仍在线上，不重复发
        (10,"10:30",1350,False),
        (10,"11:00",1400,True),
    ]:
        sample(day, slot, close)
        result = run(day, slot)
        assert result["status"] == "complete" and result["pushed"] is expected
        if expected:
            event, = result["events"]
            assert event["observation_phase"] == "30m_close" and event["quote_at"] == stamp(day, slot).isoformat()
            assert "截图红线估算" in pusher.messages[-1][1]
    assert len(pusher.messages) == 2
    assert not run(10,"11:00",delay=4)["pushed"]
    assert run(14,"10:00")["status"] == "no_active_rules"


@pytest.mark.parametrize("fault", ["incomplete","backfill","corrupt","conflict","future","end_value"])
def test_invalid_or_replayed_bar_fails_closed(system, fault):
    sample, run, pusher, _ = system
    file = sample(9,"10:00",1400, acquisition="historical_replay" if fault=="backfill" else "monitor_fetch",
                  omit=fault=="incomplete")
    body = json.loads(file.read_text())
    body.pop("sha256")
    block = body["indices"][RULE.code]
    if fault == "conflict":
        block["conflicts"]["09:40"] = block["bars"]["09:40"]
    if fault == "future":
        block["bars"]["10:00"]["captured_at"] = stamp(9,"10:05").isoformat()
    if fault == "end_value":
        block["bars_30m"]["10:00"]["close"] = "1399"
    file.write_text(json.dumps({**body, "sha256": _digest(body) if fault != "corrupt" else "0"*64}))
    out = run(9,"10:00")
    assert out["status"] == "source_failed" and not out["events"] and not pusher.messages


def test_early_late_and_dry_run(system):
    sample, run, pusher, path = system
    sample(9,"10:00",1400)
    for delay in (-1,6):
        assert not run(9,"10:00",delay=delay,dry_run=True)["events"]
    assert len(run(9,"10:00",dry_run=True)["events"]) == 1
    assert not pusher.messages and not path.exists()
    assert run_e2e_test(None, input_by="fixture", confirm_real_push=True, rule=RULE,
                        now=stamp(9,"10:00"))["status"] == "invalid_input"
    row, = rule_status(rules=(RULE,),now=stamp(9,"10:00"),state_path=path)["rules"]
    assert row["threshold"] is None and "估算" in row["condition_text"]


def test_morning_grace_does_not_send_other_rules(system):
    sample, run, pusher, path = system
    other = {"event_id":"other", "rule_id":BREACH_RULE.rule_id,"quote_at":stamp(9,"10:00").isoformat()}
    save_state(path,{**empty_state(),"pending_events":[other]})
    sample(9,"11:30",1400)
    out = run(9,"11:30",rules=(RULE,BREACH_RULE))
    assert out["pushed"] and out["pending_count"] == 1 and len(pusher.messages) == 1
    assert json.loads(path.read_text())["pending_events"] == [other]
    assert run(9,"11:30",delay=7)["status"] == "outside_session"


def test_first_morning_close_with_no_state_still_locks_catalog(system, monkeypatch):
    from services.intraday_monitor import service

    sample, _, pusher, path = system
    sample(9,"11:30",1400)
    held = []

    @contextmanager
    def catalog_lock(p):
        held.append(p.name)
        yield

    monkeypatch.setattr(service, "state_lock", catalog_lock)
    monkeypatch.setattr(service, "read_book", lambda _: SimpleNamespace(enabled=lambda: (RULE,)))
    assert not path.exists()
    result = run_check(None, now=stamp(9,"11:33"), state_path=path, db_path=path.parent / "trade.db",
                       pusher_factory=lambda: pusher)
    assert result["pushed"] and held == ["price-rules.json"]
