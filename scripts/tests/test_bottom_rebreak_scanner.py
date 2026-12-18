"""低位换手再突破 scanner：全市场粗筛、短名单验证与故障语义。"""
from __future__ import annotations

import datetime
import json
import sqlite3
import threading
from types import SimpleNamespace

from db.migrate import migrate

DATE = "2026-08-04"


def _market_row(code: str, date: str, *, bar: dict | None = None,
                pre_close: float | None = None, pct=-1.0, amount=1.0e5,
                vol=1000.0) -> dict:
    if bar is None:
        return {"code": code, "ts_code": f"{code}.SZ", "trade_date": date,
                "open": 10.0, "high": 10.1, "low": 9.8, "close": 9.9,
                "pre_close": 10.0, "pct_chg": pct, "vol": vol, "amount": amount}
    previous = pre_close or float(bar["open"])
    return {"code": code, "ts_code": f"{code}.SZ", "trade_date": date,
            "open": bar["open"], "high": bar["high"], "low": bar["low"],
            "close": bar["close"], "pre_close": previous,
            "pct_chg": (float(bar["close"]) / previous - 1.0) * 100,
            "vol": bar["vol"], "amount": bar["amount"]}


def _history(code: str) -> list[dict]:
    from scripts.tests.test_bottom_rebreak_detectors import _sequence

    bars = _sequence()
    # mock 只关心末根目标日；检测器仍完整走状态链。
    offset = datetime.date.fromisoformat(DATE) - datetime.date.fromisoformat(bars[-1]["trade_date"])
    for bar in bars:
        bar["trade_date"] = (datetime.date.fromisoformat(bar["trade_date"]) + offset).isoformat()
        bar["ts_code"] = f"{code}.SZ"
    return bars


def _factors(bars: list[dict]) -> list[dict]:
    return [{"trade_date": b["trade_date"], "adj_factor": 1.0} for b in bars]


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    migrate(conn)
    bars = _history("301047")
    coarse_bars = bars[-40:]
    for day in (bar["trade_date"] for bar in coarse_bars):
        conn.execute("INSERT OR REPLACE INTO trade_calendar(date,is_open) VALUES (?,1)", (day,))
    for idx, bar in enumerate(coarse_bars):
        date = bar["trade_date"]
        full_idx = len(bars) - len(coarse_bars) + idx
        prior_vols = [float(item["vol"]) for item in bars[max(0, full_idx - 5):full_idx]]
        volume_ratio = float(bar["vol"]) / (sum(prior_vols) / len(prior_vols)) if prior_vols else 1.0
        basic_rows = [
            {"ts_code": "301047.SZ", "trade_date": date.replace("-", ""),
             "close": bar["close"], "volume_ratio": volume_ratio},
            {"ts_code": "600001.SH", "trade_date": date.replace("-", ""),
             "close": 10.0, "volume_ratio": 0.8},
        ]
        factor_rows = [
            {"ts_code": "301047.SZ", "trade_date": date.replace("-", ""), "adj_factor": 1.0},
            {"ts_code": "600001.SH", "trade_date": date.replace("-", ""), "adj_factor": 1.0},
        ]
        for interface, rows in (("daily_basic", basic_rows), ("adj_factor", factor_rows)):
            conn.execute(
                """
                INSERT INTO raw_interface_payloads(
                    interface_name,provider,stage,biz_date,target_date,raw_table,dedupe_key,
                    payload_json,payload_hash,row_count,status,params_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (interface, "pytest", "post", date, date, "raw_interface_payloads",
                 f"{interface}:{date}", json.dumps({"rows": rows}), f"hash:{interface}:{date}",
                 len(rows), "success", "{}"),
            )
    conn.commit()
    return conn


class _Registry:
    def __init__(self, *, factor_fail: set[str] | None = None, quote_fail=False,
                 quote_date: str | None = None, sw_fail: bool = False,
                 quote_pct: float | None = None, quote_amount: float | None = None,
                 quote_fail_once: bool = False, identity_fail_once: bool = False):
        self.factor_fail = factor_fail or set()
        self.quote_fail = quote_fail
        self.quote_date = quote_date
        self.sw_fail = sw_fail
        self.quote_pct = quote_pct
        self.quote_amount = quote_amount
        self.quote_fail_once = quote_fail_once
        self.identity_fail_once = identity_fail_once
        self.quote_attempts: dict[str, int] = {}
        self.identity_attempts = 0
        self.calls: list[tuple[str, str]] = []
        self.lock = threading.Lock()

    def call(self, name: str, *args, **kwargs):
        if name == "get_market_daily_quotes":
            date = args[0]
            self.quote_attempts[date] = self.quote_attempts.get(date, 0) + 1
            if self.quote_fail:
                return SimpleNamespace(success=False, data=None, error="boom")
            if self.quote_fail_once and self.quote_attempts[date] == 1:
                return SimpleNamespace(success=False, data=None, error="transient")
            history = _history("301047")
            index = next(i for i, bar in enumerate(history) if bar["trade_date"] == date)
            bar = history[index]
            previous = float(history[index - 1]["close"])
            row_date = self.quote_date or date
            rows = [_market_row("301047", row_date, bar=bar, pre_close=previous),
                    _market_row("600001", row_date)]
            if self.quote_pct is not None:
                for row in rows:
                    row["pct_chg"] = self.quote_pct
            if self.quote_amount is not None:
                for row in rows:
                    row["amount"] = self.quote_amount
            return SimpleNamespace(success=True, data=rows, source="pytest:daily")
        if name == "get_stock_universe_as_of":
            self.identity_attempts += 1
            if self.identity_fail_once and self.identity_attempts == 1:
                return SimpleNamespace(success=False, data=None, source="pytest:stock_basic", error="transient")
            return SimpleNamespace(success=True, data=[
                {"ts_code": "301047.SZ", "name": "形态样本"},
                {"ts_code": "600001.SH", "name": "普通样本"},
            ], source="pytest:stock_basic")
        if name == "get_stock_sw_industry_map":
            if self.sw_fail:
                return SimpleNamespace(success=False, data=None, source="pytest:sw", error="boom")
            return SimpleNamespace(success=True, data={
                "301047.SZ": {"name": "形态样本", "sw_l2": "生物制品"},
                "600001.SH": {"name": "普通样本", "sw_l2": "银行"},
            }, source="pytest:sw")
        if name == "get_stock_daily_range":
            code = args[0].split(".")[0]
            with self.lock:
                self.calls.append((name, code))
            return SimpleNamespace(success=True, data=_history(code))
        if name == "get_stock_adj_factor_range":
            code = args[0].split(".")[0]
            with self.lock:
                self.calls.append((name, code))
            if code in self.factor_fail:
                return SimpleNamespace(success=False, data=None)
            return SimpleNamespace(success=True, data=_factors(_history(code)))
        raise AssertionError(name)


def test_only_prefilter_shortlist_gets_two_remote_history_calls():
    from services.bottom_rebreak import scanner

    conn = _conn()
    registry = _Registry()
    try:
        result = scanner.run_daily(conn, registry, DATE, min_market_rows=2)
    finally:
        conn.close()

    assert result["status"] == "ok"
    assert result["prefilter_count"] == 1
    assert [c["code"] for c in result["candidates"]] == ["301047"]
    assert registry.calls == [
        ("get_stock_daily_range", "301047"),
        ("get_stock_adj_factor_range", "301047"),
    ]
    assert result["candidates"][0]["sector_breadth"] is not None


def test_default_prefilter_does_not_impose_pct_or_amount_gate():
    from services.bottom_rebreak import scanner

    conn = _conn()
    try:
        result = scanner.run_daily(
            conn, _Registry(quote_pct=0.5, quote_amount=1000.0), DATE,
            min_market_rows=2,
        )
    finally:
        conn.close()
    assert result["status"] == "ok"
    assert [candidate["code"] for candidate in result["candidates"]] == ["301047"]


def test_quote_source_failure_is_not_reported_as_empty_pool():
    from services.bottom_rebreak import scanner

    conn = _conn()
    try:
        result = scanner.run_daily(conn, _Registry(quote_fail=True), DATE, min_market_rows=2)
    finally:
        conn.close()
    assert result["status"] == "source_failed"
    assert result["candidates"] == []
    assert "market_daily_quotes" in result["source_errors"][0]


def test_global_sources_retry_once_and_record_receipt():
    from services.bottom_rebreak import scanner

    registry = _Registry(quote_fail_once=True, identity_fail_once=True)
    conn = _conn()
    try:
        result = scanner.run_daily(conn, registry, DATE, min_market_rows=2)
    finally:
        conn.close()
    assert result["status"] == "ok"
    assert all(attempts == 2 for attempts in registry.quote_attempts.values())
    assert registry.identity_attempts == 2
    assert sum(result["source"]["market_retries"].values()) == 4
    assert result["source"]["identity_retry_count"] == 1


def test_stale_market_snapshot_is_rejected_instead_of_relabelled():
    from services.bottom_rebreak import scanner

    conn = _conn()
    try:
        result = scanner.run_daily(
            conn, _Registry(quote_date="2026-08-01"), DATE, min_market_rows=2,
        )
    finally:
        conn.close()
    assert result["status"] == "source_failed"
    assert "duplicate_or_invalid" in result["source_errors"][0]


def test_internal_join_cannot_hide_missing_half_of_market():
    from services.bottom_rebreak import scanner

    conn = _conn()
    for interface in ("daily_basic", "adj_factor"):
        row = conn.execute(
            "SELECT id,payload_json FROM raw_interface_payloads WHERE interface_name=? AND biz_date=?",
            (interface, DATE),
        ).fetchone()
        payload = json.loads(row["payload_json"])
        payload["rows"] = [item for item in payload["rows"] if item["ts_code"].startswith("301047")]
        conn.execute(
            "UPDATE raw_interface_payloads SET payload_json=?,row_count=1 WHERE id=?",
            (json.dumps(payload), row["id"]),
        )
    conn.commit()
    try:
        result = scanner.run_daily(conn, _Registry(), DATE, min_market_rows=1)
    finally:
        conn.close()
    assert result["status"] == "source_failed"
    assert "coarse_target_universe_coverage" in result["source_errors"][0]


def test_same_code_missing_from_both_older_coarse_sources_is_not_silent_ok():
    from services.bottom_rebreak import scanner

    conn = _conn()
    old_date = conn.execute(
        "SELECT MIN(biz_date) FROM raw_interface_payloads WHERE interface_name='daily_basic'",
    ).fetchone()[0]
    for interface in ("daily_basic", "adj_factor"):
        row = conn.execute(
            "SELECT id,payload_json FROM raw_interface_payloads WHERE interface_name=? AND biz_date=?",
            (interface, old_date),
        ).fetchone()
        payload = json.loads(row["payload_json"])
        payload["rows"] = [item for item in payload["rows"] if item["ts_code"].startswith("600001")]
        conn.execute(
            "UPDATE raw_interface_payloads SET payload_json=?,row_count=1 WHERE id=?",
            (json.dumps(payload), row["id"]),
        )
    conn.commit()
    try:
        result = scanner.run_daily(conn, _Registry(), DATE, min_market_rows=1)
    finally:
        conn.close()
    assert result["status"] == "source_failed"
    assert "coarse_target_universe_coverage" in result["source_errors"][0]


def test_isolated_paired_history_gap_is_sent_to_full_validation(monkeypatch):
    from services.bottom_rebreak import constants as C
    from services.bottom_rebreak import scanner

    # 放宽小型夹具的市场覆盖门，专测逐票逻辑：两个源同日都缺时不能静默漏掉该票。
    monkeypatch.setattr(C, "MIN_CROSS_SOURCE_COVERAGE", 0.0)
    conn = _conn()
    old_date = conn.execute(
        "SELECT MIN(biz_date) FROM raw_interface_payloads WHERE interface_name='daily_basic'",
    ).fetchone()[0]
    for interface in ("daily_basic", "adj_factor"):
        row = conn.execute(
            "SELECT id,payload_json FROM raw_interface_payloads WHERE interface_name=? AND biz_date=?",
            (interface, old_date),
        ).fetchone()
        payload = json.loads(row["payload_json"])
        payload["rows"] = [item for item in payload["rows"] if item["ts_code"].startswith("600001")]
        conn.execute(
            "UPDATE raw_interface_payloads SET payload_json=?,row_count=1 WHERE id=?",
            (json.dumps(payload), row["id"]),
        )
    conn.commit()
    try:
        result = scanner.run_daily(conn, _Registry(), DATE, min_market_rows=1)
    finally:
        conn.close()
    assert result["status"] == "ok"
    assert [candidate["code"] for candidate in result["candidates"]] == ["301047"]


def test_raw_payload_row_count_mismatch_is_rejected():
    from services.bottom_rebreak import scanner

    conn = _conn()
    conn.execute(
        "UPDATE raw_interface_payloads SET row_count=row_count+1 "
        "WHERE interface_name='daily_basic' AND biz_date=?",
        (DATE,),
    )
    conn.commit()
    try:
        result = scanner.run_daily(conn, _Registry(), DATE, min_market_rows=2)
    finally:
        conn.close()
    assert result["status"] == "source_failed"
    assert "row_count_mismatch" in result["source_errors"][0]


def test_qfq_failure_is_counted_and_all_shortlist_failure_marks_source_failed():
    from services.bottom_rebreak import scanner

    conn = _conn()
    try:
        result = scanner.run_daily(conn, _Registry(factor_fail={"301047"}), DATE, min_market_rows=2)
    finally:
        conn.close()
    assert result["status"] == "source_failed"
    assert result["rejects"]["qfq_failed"] == 1


def test_recent_local_fact_gap_fails_before_claiming_empty_pool():
    from services.bottom_rebreak import scanner

    conn = _conn()
    conn.execute(
        "DELETE FROM raw_interface_payloads WHERE interface_name='daily_basic' AND biz_date=?",
        (DATE,),
    )
    conn.commit()
    try:
        result = scanner.run_daily(conn, _Registry(), DATE, min_market_rows=2)
    finally:
        conn.close()
    assert result["status"] == "source_failed"
    assert "daily_basic_recent_date_coverage" in result["source_errors"][0]


def test_one_failed_shortlist_item_marks_partial_without_hiding_valid_candidate(monkeypatch):
    from services.bottom_rebreak import scanner

    target_bar = _history("301047")[-1]
    target_quote = _market_row(
        "301047", DATE, bar=target_bar,
        pre_close=float(_history("301047")[-2]["close"]),
    )
    universe = [
        {"code": code, "name": f"样本{code}", "sw_l2": "生物制品",
         "target_quote": {**target_quote, "code": code, "ts_code": f"{code}.SZ"},
         "coarse_setup_dates": [DATE]}
        for code in ("301047", "600001")
    ]
    monkeypatch.setattr(scanner, "_prefilter", lambda *args, **kwargs: (universe, {}))

    conn = _conn()
    try:
        result = scanner.run_daily(
            conn, _Registry(factor_fail={"301047"}), DATE, min_market_rows=2,
        )
    finally:
        conn.close()
    assert result["status"] == "partial"
    assert [candidate["code"] for candidate in result["candidates"]] == ["600001"]
    assert result["rejects"]["qfq_failed"] == 1


def test_sw_context_failure_does_not_drop_technical_candidate():
    from services.bottom_rebreak import scanner

    conn = _conn()
    try:
        result = scanner.run_daily(conn, _Registry(sw_fail=True), DATE, min_market_rows=2)
    finally:
        conn.close()
    assert result["status"] == "ok"
    assert [candidate["code"] for candidate in result["candidates"]] == ["301047"]
    assert result["candidates"][0]["sector_breadth"] is None
    assert result["context_warnings"] == ["sw_map_unavailable"]


def test_total_budget_timeout_reports_actual_completed_count(monkeypatch):
    from services.bottom_rebreak import scanner

    def timed_out(*_args, **_kwargs):
        if False:
            yield None
        return ["301047"]

    monkeypatch.setattr(scanner, "_iter_fetched_with_budget", timed_out)
    conn = _conn()
    try:
        result = scanner.run_daily(conn, _Registry(), DATE, min_market_rows=2)
    finally:
        conn.close()
    assert result["prefilter_count"] == 1
    assert result["scanned_count"] == 0
    assert result["rejects"]["history_scan_timeout"] == 1
    assert "history_scan_timeout:1/1" in result["source_errors"]


def test_budget_exhausted_before_global_snapshot_fails_closed(monkeypatch):
    from services.bottom_rebreak import constants as C
    from services.bottom_rebreak import scanner

    monkeypatch.setattr(C, "MAX_RUN_SECONDS", 0.0)
    conn = _conn()
    try:
        result = scanner.run_daily(conn, _Registry(), DATE, min_market_rows=2)
    finally:
        conn.close()
    assert result["status"] == "source_failed"
    assert result["prefilter_count"] == 0
    assert "run_budget_exhausted_before_market_snapshot" in result["source_errors"][0]


def test_coarse_duplicate_requires_exact_factor_and_sufficient_unique_count(monkeypatch):
    from services.bottom_rebreak import scanner

    row = dict(ts_code="600001.SH", trade_date=DATE, adj_factor=1.03)
    payload = dict(biz_date=DATE, status="success", rows=[row, row.copy()], row_count=2)
    monkeypatch.setattr(scanner.Q, "get_raw_interface_daily_payloads_for_dates", lambda *a, **kw: [payload])

    def check(n):
        return scanner._raw_snapshot_maps(None, interface_name="adj_factor",
                                          expected_dates=[DATE], min_market_rows=n)

    assert check(1) == ({DATE: {"600001": row}}, None)
    assert check(2)[0] is None
    payload["rows"][1]["adj_factor"] = 1.0301
    assert check(1)[0] is None


def test_coarse_empty_only_allows_earlier_close_recovery():
    from services.bottom_rebreak import scanner

    conn = _conn()
    try:
        days = scanner._recent_trade_dates(conn, DATE, 40)
        conn.execute("UPDATE raw_interface_payloads SET status='empty',row_count=0,payload_json='{}'"
                     " WHERE interface_name='daily_basic' AND biz_date=?", (days[0],))
        result = scanner.run_daily(conn, _Registry(), DATE, min_market_rows=2)
        assert result["source"]["coarse_filled_basic_dates"] == [days[0]]
        conn.execute("UPDATE raw_interface_payloads SET status='empty',row_count=0,payload_json='{}'"
                     " WHERE interface_name='daily_basic' AND biz_date=?", (DATE,))
        result = scanner.run_daily(conn, _Registry(), DATE, min_market_rows=2)
        assert result["status"] == "source_failed"
    finally:
        conn.close()
