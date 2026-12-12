from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from providers.base import DataResult
from services.intraday_monitor.rules import SIX_OPEN_DECEMBER as RULE
from services.intraday_monitor.service import run_check, rule_status
from tests.test_intraday_monitor_service import TZ, _Pusher, _calendar


CODES = tuple(dict(RULE.members))
DAYS = ("2026-12-02", "2026-12-03", "2026-12-04")


class Market:
    def __init__(self):
        self.ts = datetime(2026, 12, 2, 9, 30, tzinfo=TZ)
        self.opened, self.modify, self.limits, self.calls = set(), lambda q: None, lambda rows: rows, []

    def get_provider(self, name):
        return SimpleNamespace(initialize=lambda: True)

    def call_specific(self, provider, method, arg):
        self.calls.append((provider, method, arg))
        day = self.ts.date().isoformat()
        if provider == "tushare":
            assert method == "get_stock_limit_prices" and arg == day
            rows = [dict(ts_code=c, trade_date=day.replace("-", ""), up_limit=11, down_limit=9) for c in CODES]
            return DataResult(self.limits(rows), "tushare:stk_limit")
        assert provider == "sina" and method == "get_realtime_quotes" and set(arg) <= set(CODES)
        rows = []
        for i, code in enumerate(arg):
            low = 10.99 if code in self.opened else 11
            q = dict(code=code, quote_date=day, quote_time=self.ts.strftime("%H:%M:%S"),
                     open=low if i % 2 == 0 else 11, low=low, price=11, high=11, volume=100)
            self.modify(q)
            rows.append(q)
        return DataResult(rows, "sina")


@pytest.fixture
def scenario(tmp_path):
    m, p, path = Market(), _Pusher(), tmp_path / "state.json"
    db = _calendar(tmp_path, dates=DAYS)
    def run(**kwargs):
        return run_check(m, rules=(RULE,), state_path=path, db_path=db, now=m.ts,
                         pusher_factory=lambda: p, **kwargs)
    def status():
        return rule_status(rules=(RULE,), state_path=path, now=m.ts, include_inactive=True)["rules"][0]
    return m, p, path, run, status


def test_six_only_and_cumulative_reseal_restart(scenario):
    m, p, path, run, status = scenario
    assert CODES == ("000158.SZ", "002197.SZ", "603373.SH", "000766.SZ", "603739.SH", "603608.SH")
    assert (str(RULE.valid_from), str(RULE.valid_until)) == (DAYS[0], DAYS[-1])
    for i in range(3):
        m.opened = set(CODES[2*i:2*i+2])
        out = run()
        assert out["status"] == "complete" and out["pushed"] == (i == 2)
        assert len(status()["opened"]) == 2 * (i+1)
        assert status()["remaining"] == [name for _, name in RULE.members[2*i+2:]]
        assert path.exists()
        m.ts += timedelta(days=1)
    assert len(p.messages) == 1
    content = p.messages[0][1]
    assert all(c in content and n in content for c, n in RULE.members) and "丽尚国潮" not in content
    assert "开盘未封" in content and "盘中开板" in content and "首次确认" in content
    assert not run()["events"] and not status()["effective_on_date"]


def test_pending_retry_next_day_no_duplicate_or_new_quotes(scenario, capsys):
    m, p, _, run, status = scenario
    m.opened, p.succeed = set(CODES), False
    assert run()["status"] == "push_failed"
    p.succeed = True
    m.ts += timedelta(days=1)
    assert run()["pushed"] and status()["delivered_at"]
    from cli.intraday_rule_management import display
    display([status()])
    assert "组合提醒已送达：2026-12-03" in capsys.readouterr().out
    m.ts += timedelta(minutes=3)
    assert not run()["pushed"] and len(p.messages) == 2 and len(m.calls) == 2


def test_expired_pending_does_not_send_or_fetch(scenario, capsys):
    m, p, _, run, status = scenario
    m.ts += timedelta(days=2)
    m.opened, p.succeed = set(CODES), False
    assert run()["pending_count"] == 1
    m.ts += timedelta(days=1)
    assert run()["retired_pending_count"] == 1 and len(p.messages) == 1 and len(m.calls) == 2
    from cli.intraday_rule_management import display
    display([status()])
    assert "已停止重试，未确认送达" in capsys.readouterr().out


@pytest.mark.parametrize("bad", [dict(volume=0), dict(low=0), dict(high=11.01), dict(price=9.01, low=9.9),
                                 dict(quote_time="09:29:59"), dict(quote_time="09:30:01"),
                                 dict(quote_date="2026-12-01"), dict(volume=True)])
def test_invalid_final_member_never_counts(scenario, bad):
    m, p, _, run, status = scenario
    m.opened = set(CODES)
    m.modify = lambda q: q.update(bad) if q["code"] == CODES[-1] else None
    assert run()["status"] == "partial"
    assert not p.messages and status()["remaining"] == ["天创股份"]


@pytest.mark.parametrize("mutate", [lambda rows: rows[:-1], lambda rows: rows+[rows[-1]],
    lambda rows: rows[:-1]+[dict(rows[-1], trade_date="20261201")],
    lambda rows: rows[:-1]+[dict(rows[-1], up_limit=0)]])
def test_official_limit_must_be_unique_current_and_retries(scenario, mutate):
    m, p, _, run, status = scenario
    m.opened, m.limits = set(CODES), mutate
    assert run()["status"] == "partial" and not p.messages and status()["remaining"] == ["天创股份"]
    m.ts += timedelta(minutes=3)
    m.limits = lambda rows: rows
    assert run()["pushed"]


def test_no_trade_before_window_dry_run_and_cache(scenario):
    m, p, path, run, status = scenario
    m.ts -= timedelta(days=1)
    assert run()["status"] == "no_active_rules" and not m.calls
    m.ts += timedelta(days=1)
    m.opened = set(CODES)
    assert len(run(dry_run=True)["events"]) == 1 and not path.exists() and not p.messages
    m.opened = set()
    assert run()["status"] == "complete" and not status()["opened"]
    m.ts += timedelta(minutes=3)
    assert run()["status"] == "complete" and not status()["opened"]
    assert len([x for x in m.calls if x[0] == "tushare"]) == 2


def test_conflicting_refetch_cannot_complete_group(scenario):
    m, p, _, run, status = scenario
    m.opened = {CODES[0]}
    m.limits = lambda rows: rows[:-1]
    assert run()["status"] == "partial" and len(status()["opened"]) == 1
    m.ts += timedelta(minutes=3)
    # 错日行位于同代码的当天冲突行之前也不能遮蔽真正的冲突。
    m.limits = lambda rows: [dict(rows[0], trade_date="20261201"), *[dict(row, up_limit=12) for row in rows]]
    assert run()["status"] == "partial"
    assert [leg["code"] for leg in status()["opened"]] == [CODES[-1]] and not p.messages
    m.ts += timedelta(minutes=3)
    assert run()["status"] == "source_failed" and not p.messages
    m.ts += timedelta(days=1)
    assert run()["pushed"]


def test_malformed_irrelevant_limit_row_does_not_break_monitor(scenario):
    m, _, _, run, _ = scenario
    m.opened = set(CODES)
    m.limits = lambda rows: [dict(ts_code=[]), *rows]
    assert run()["pushed"]


def test_slow_tick_does_not_send_after_session_and_retries_during_window(scenario, monkeypatch):
    from services.intraday_monitor import service
    m, p, path, run, _ = scenario
    m.ts = m.ts.replace(hour=11, minute=30)
    after = m.ts.replace(hour=12)
    m.opened = set(CODES)
    clocks = iter([m.ts, after, after])
    monkeypatch.setattr(service, "shanghai_now", lambda explicit=None: explicit or next(clocks))
    out = service._check_rules(m, rules=(RULE,), now=m.ts, state_path=path, db_path=path.parent / "trade.db",
                               pusher_factory=lambda: p, live_clock=True)
    assert out["status"] == "partial" and out["pending_count"] == 1 and not p.messages
    m.ts = m.ts.replace(hour=13, minute=0)
    assert run()["pushed"]
