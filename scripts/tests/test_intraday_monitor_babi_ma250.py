"""巴比食品年线：核验历史来源、250 根样本、触及边界和期限。"""
from datetime import date, datetime, timedelta
import hashlib
import json
import sqlite3

import pytest

from providers import adj_factor_evidence as evidence
from providers.base import DataResult
from providers.tushare_provider import TushareProvider
from services.intraday_monitor.guards import previous_open_dates
from services.intraday_monitor.rules import BABI_TOUCH_MA250_20261208_14 as RULE, DEFAULT_RULES
from services.intraday_monitor.service import run_check
from tests.test_intraday_monitor_service import _DynamicRegistry, _Pusher, _calendar, TZ


@pytest.fixture
def market(tmp_path):
    days = [date(2025, 11, 1) + timedelta(days=i) for i in range(410)]
    db = _calendar(tmp_path, dates=[str(d) for d in days if d.weekday() < 5],
                   closed_dates=[str(d) for d in days if d.weekday() >= 5])

    class Registry(_DynamicRegistry):
        duplicate = False

        def call_specific(self, provider, capability, *args, **kwargs):
            assert kwargs == ({"allow_daily_archive": True, "archive_db_path": db}
                              if capability == "get_stock_adj_factor_range" else {})
            result = super().call_specific(provider, capability, *args)
            rows = result.data
            if provider == "sina" and self.duplicate:
                rows = [dict(rows[0], price=12), *rows]
            return DataResult(rows, result.source)

    reg, pusher = Registry(price=10), _Pusher()
    reg.pre_close = 10
    def run(day, *, gap=False, dry_run=False):
        reg.now = datetime(2026, 12, day, 10, tzinfo=TZ)
        reg.history_dates = previous_open_dates(str(reg.now.date()), 249, db_path=db)
        reg.history_closes = [20] * 100 + [10] * 149
        reg.history_factors = [1] * 100 + [2] * (148 if gap else 149)
        return run_check(reg, rules=(RULE,), now=reg.now, db_path=db, state_path=tmp_path / "state.json",
                         pusher_factory=lambda: pusher, dry_run=dry_run)
    return reg, pusher, run


def test_registered_ma250_and_touch(market):
    reg, pusher, run = market
    assert RULE in DEFAULT_RULES
    assert (RULE.code, RULE.instrument_name, RULE.threshold_window) == ("605338.SH", "巴比食品", 250)
    assert (str(RULE.valid_from), str(RULE.valid_until)) == ("2026-12-08", "2026-12-14")
    assert (RULE.provider, RULE.threshold_provider, RULE.threshold_history_mode) == ("sina", "tushare", "stock_qfq")
    reg.price = 10.01
    assert run(8, dry_run=True)["events"] == []
    reg.price = 10
    for day, price in ((8, 10), (14, 9)):
        reg.price = price
        event, = run(day)["events"]
        assert len(event["threshold_basis_dates"]) == 249
        assert event["threshold"] == pytest.approx((249 * 10 + price) / 250)
    assert len(pusher.messages) == 2


@pytest.mark.parametrize("day,status", [(7, "no_active_rules"), (12, "non_trade_day"),
                                       (13, "non_trade_day"), (15, "no_active_rules")])
def test_inactive_window_never_fetches_or_pushes(market, day, status):
    reg, pusher, run = market
    assert run(day)["status"] == status
    assert not reg.history_calls and not reg.requested_codes and not pusher.messages


def test_missing_one_factor_fails_closed(market):
    _, pusher, run = market
    out = run(8, gap=True)
    assert out["status"] == "source_failed" and not out["events"] and not pusher.messages


@pytest.mark.parametrize("fault", ["duplicate", "future", "lunch"])
def test_bad_quote_never_fetches_history_or_pushes(market, fault):
    reg, pusher, run = market
    reg.duplicate = fault == "duplicate"
    if fault != "duplicate":
        reg.quote_overrides[RULE.code] = {"quote_time": "10:00:01" if fault == "future" else "12:00:00"}
    out = run(8)
    assert out["status"] == "source_failed" and not out["events"] and not reg.history_calls and not pusher.messages


@pytest.mark.parametrize("case", ["certified", "hash", "late", "pre_close", "identity", "wrong_day",
                                 "mismatch", "duplicate", "unconfirmed", "multiple_archives"])
def test_daily_archived_factor_opt_in_and_integrity(tmp_path, monkeypatch, case):
    archived_day, code = "2026-06-29", RULE.code
    raw = {"ts_code": code, "trade_date": "20260629", "adj_factor": 1.157}
    row = {**raw, **{"identity": {"ts_code": "600000.SH"}, "wrong_day": {"trade_date": "20260630"},
                     "mismatch": {"adj_factor": 1.18}}.get(case, {})}
    rows = [row, row] if case == "duplicate" else [row]
    blob = json.dumps({"interface_name": "adj_factor", "biz_date": archived_day,
                      "params": {"trade_date": "20260629"}, "provider": "tushare:adj_factor",
                      "rows": rows, "summary": {"row_count": len(rows)}})
    digest = hashlib.sha256(blob.encode()).hexdigest() if case != "hash" else "0" * 64
    path = tmp_path / "archived.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE raw_interface_payloads(interface_name,provider,biz_date,target_date,"
                     "raw_table,stage,status,inserted_at,payload_json,payload_hash,row_count)")
        receipt = ("adj_factor", "tushare:adj_factor", archived_day, archived_day, "raw_adj_factor", "post_core",
                   "partial" if case == "unconfirmed" else "success",
                   {"late": "2026-12-08 12:00:00", "pre_close": "2026-06-29 01:00:00"}.get(
                       case, "2026-06-29 12:21:40"), blob, digest, len(rows))
        conn.executemany("INSERT INTO raw_interface_payloads VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         [receipt] * (2 if case == "multiple_archives" else 1))
    monkeypatch.setattr(evidence, "archived_factors", lambda *a: {})
    def readonly(db_path):
        assert db_path == path
        return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    monkeypatch.setattr(evidence, "get_readonly_connection", readonly)
    p = TushareProvider()
    monkeypatch.setattr(p, "_ensure_pro", lambda _: None)
    monkeypatch.setattr(p, "_query_records", lambda *a, **kw: [raw, dict(raw, adj_factor=1.1569)])
    args = (code, archived_day, "2026-12-06")
    assert p.get_stock_adj_factor_range(*args).error  # 未请求的调用仍保持原口径
    result = p.get_stock_adj_factor_range(*args, allow_daily_archive=True, archive_db_path=path)
    assert result.success is (case == "certified")
    if result.success:
        assert result.data == [{"trade_date": archived_day, "adj_factor": 1.157}]
        assert "raw_interface_payloads/adj_factor" in result.note
