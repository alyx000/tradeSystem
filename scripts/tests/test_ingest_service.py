"""L2: 采集底座服务测试。"""
from __future__ import annotations

import json

import pytest

from db.connection import get_connection, get_db
from db.migrate import migrate
from providers.base import DataResult
from services.ingest_service import IngestService


class _FakeProvider:
    name = "fake"

    def __init__(self, supported: set[str], results: dict[str, DataResult]):
        self._supported = supported
        self._results = results

    def supports(self, method_name: str) -> bool:
        return method_name in self._supported


class _FakeRegistry:
    def __init__(self, provider: _FakeProvider):
        self.providers = [provider]
        self._provider = provider

    def call(self, method_name: str, *args, **kwargs) -> DataResult:
        return self._provider._results[method_name]


def test_list_interfaces_returns_registry_entries(tmp_path):
    db_path = tmp_path / "test.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.close()

    service = IngestService(str(db_path))
    interfaces = service.list_interfaces()
    names = {item["interface_name"] for item in interfaces}
    assert "daily_basic" in names
    assert "block_trade" in names
    assert "daily_info" in names
    assert "limit_step" in names
    assert "limit_cpt_list" in names
    assert "moneyflow_ind_ths" in names
    assert "moneyflow_ind_dc" in names
    assert "moneyflow_mkt_dc" in names
    assert "margin_detail" in names
    assert "anns_d" not in names
    assert service.execute_interface("anns_d", "2026-04-04", input_by="USER")["status"] == "not_found"
    assert "macro_china_indicators" in names
    assert {"stk_alert", "stk_shock", "stk_high_shock"} <= names
    assert any(item["enabled_by_default"] is False for item in interfaces)
    daily_basic = next(item for item in interfaces if item["interface_name"] == "daily_basic")
    assert daily_basic["interface_label"] == "盘后核心基础面快照"
    assert daily_basic["stage_label"] == "盘后核心"
    assert daily_basic["enabled_by_default_label"] == "是"


def test_inspect_returns_runs_and_errors(tmp_path):
    db_path = tmp_path / "test.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.execute(
        """
        INSERT INTO ingest_runs
        (run_id, interface_name, provider, stage, biz_date, params_json, status,
         row_count, started_at, triggered_by, input_by)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now'), ?, ?)
        """,
        (
            "run_1",
            "block_trade",
            "tushare",
            "post_extended",
            "2026-04-04",
            json.dumps({"trade_date": "20260404"}, ensure_ascii=False),
            "failed",
            0,
            "cli",
            "cursor",
        ),
    )
    conn.execute(
        """
        INSERT INTO ingest_errors
        (run_id, interface_name, biz_date, stage, error_type, error_message, retryable)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        ("run_1", "block_trade", "2026-04-04", "post_extended", "provider", "rate limit", 1),
    )
    conn.commit()
    conn.close()

    service = IngestService(str(db_path))
    result = service.inspect("2026-04-04")
    assert result["run_count"] == 1
    assert result["error_count"] == 1
    assert result["runs"][0]["interface_name"] == "block_trade"
    assert result["runs"][0]["interface_label"] == "盘后扩展接口"
    assert result["runs"][0]["status_label"] == "失败"
    assert result["runs"][0]["provider_label"] == "Tushare"
    assert result["errors"][0]["error_message"] == "rate limit"
    assert result["errors"][0]["interface_label"] == "盘后扩展接口"
    assert result["errors"][0]["error_type_label"] == "数据源失败"
    assert result["errors"][0]["retryable_label"] == "可重试"
    assert result["errors"][0]["action_hint"] == "先看原始错误，再决定是重试、切换数据源还是修正接口实现。"
    assert result["errors"][0]["restriction_label"] is None


def test_inspect_marks_permission_restricted_errors(tmp_path):
    db_path = tmp_path / "test.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.execute(
        """
        INSERT INTO ingest_runs
        (run_id, interface_name, provider, stage, biz_date, params_json, status,
         row_count, started_at, triggered_by)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now'), ?)
        """,
        (
            "run_anns",
            "anns_d",
            "tushare",
            "post_extended",
            "2026-04-04",
            json.dumps({"trade_date": "20260404"}, ensure_ascii=False),
            "failed",
            0,
            "cli",
        ),
    )
    conn.execute(
        """
        INSERT INTO ingest_errors
        (run_id, interface_name, biz_date, stage, error_type, error_message, retryable)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        ("run_anns", "anns_d", "2026-04-04", "post_extended", "provider", "您的权限不足", 0),
    )
    conn.commit()
    conn.close()

    service = IngestService(str(db_path))
    result = service.inspect("2026-04-04")
    error = result["errors"][0]
    assert error["restriction_label"] == "权限受限"
    assert error["restriction_reason"] == "当前账号对该接口没有调用权限，或积分不足。"
    assert error["retryable_label"] == "不可重试"


def test_bulk_retry_ignores_retired_announcements(tmp_path):
    db_path = tmp_path / "test.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.execute(
        """INSERT INTO ingest_runs
           (run_id, interface_name, provider, stage, biz_date, params_json, status, row_count, started_at, triggered_by)
           VALUES ('old_anns', 'anns_d', 'tushare', 'post_extended', '2026-04-03', '{}', 'failed', 0, datetime('now'), 'cli')"""
    )
    conn.execute(
        """INSERT INTO ingest_errors
           (run_id, interface_name, biz_date, stage, error_type, error_message, retryable)
           VALUES ('old_anns', 'anns_d', '2026-04-03', 'post_extended', 'network', 'timeout', 1)"""
    )
    conn.commit()
    conn.close()

    service = IngestService(str(db_path))
    assert service.retry_unresolved_groups(input_by="USER")["runs"] == []
    assert service.inspect("2026-04-03", interface_name="anns_d")["error_count"] == 1


def test_inspect_and_retry_summary_support_interface_filter(tmp_path):
    db_path = tmp_path / "test.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.execute(
        """
        INSERT INTO ingest_runs
        (run_id, interface_name, provider, stage, biz_date, params_json, status,
         row_count, started_at, triggered_by)
        VALUES
        ('run_margin', 'margin', 'tushare', 'post_extended', '2026-04-04', '{}', 'failed', 0, datetime('now'), 'cli'),
        ('run_block', 'block_trade', 'tushare', 'post_extended', '2026-04-04', '{}', 'failed', 0, datetime('now'), 'cli')
        """
    )
    conn.execute(
        """
        INSERT INTO ingest_errors
        (run_id, interface_name, biz_date, stage, error_type, error_message, retryable)
        VALUES
        ('run_margin', 'margin', '2026-04-04', 'post_extended', 'network', 'timeout', 1),
        ('run_block', 'block_trade', '2026-04-04', 'post_extended', 'provider', 'rate limit', 1)
        """
    )
    conn.commit()
    conn.close()

    service = IngestService(str(db_path))
    inspect_payload = service.inspect("2026-04-04", interface_name="margin")
    retry_payload = service.retry_summary(interface_name="margin")

    assert inspect_payload["interface_name"] == "margin"
    assert inspect_payload["run_count"] == 1
    assert inspect_payload["error_count"] == 1
    assert inspect_payload["runs"][0]["interface_name"] == "margin"
    assert inspect_payload["errors"][0]["interface_name"] == "margin"
    assert retry_payload["interface_name"] == "margin"
    assert retry_payload["retryable_count"] == 1
    assert retry_payload["failed_interface_count"] == 1
    assert retry_payload["status_label"] == "承压"
    assert "当前仍有未解决失败" in retry_payload["status_reason"]
    assert retry_payload["groups"][0]["interface_name"] == "margin"


def test_inspect_and_retry_summary_support_stage_filter(tmp_path):
    db_path = tmp_path / "test.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.execute(
        """
        INSERT INTO ingest_runs
        (run_id, interface_name, provider, stage, biz_date, params_json, status,
         row_count, started_at, triggered_by)
        VALUES
        ('run_core', 'daily_basic', 'tushare', 'post_core', '2026-04-04', '{}', 'failed', 0, datetime('now'), 'cli'),
        ('run_ext', 'margin', 'tushare', 'post_extended', '2026-04-04', '{}', 'failed', 0, datetime('now'), 'cli')
        """
    )
    conn.execute(
        """
        INSERT INTO ingest_errors
        (run_id, interface_name, biz_date, stage, error_type, error_message, retryable)
        VALUES
        ('run_core', 'daily_basic', '2026-04-04', 'post_core', 'network', 'timeout', 1),
        ('run_ext', 'margin', '2026-04-04', 'post_extended', 'provider', 'rate limit', 1)
        """
    )
    conn.commit()
    conn.close()

    service = IngestService(str(db_path))
    inspect_payload = service.inspect("2026-04-04", stage="post_extended")
    retry_payload = service.retry_summary(stage="post_extended")

    assert inspect_payload["stage"] == "post_extended"
    assert inspect_payload["run_count"] == 1
    assert inspect_payload["error_count"] == 1
    assert inspect_payload["runs"][0]["stage"] == "post_extended"
    assert inspect_payload["errors"][0]["stage"] == "post_extended"
    assert retry_payload["stage"] == "post_extended"
    assert retry_payload["retryable_count"] == 1
    assert retry_payload["failed_interface_count"] == 1
    assert retry_payload["status_label"] == "承压"
    assert retry_payload["groups"][0]["stage"] == "post_extended"


def test_retry_summary_only_counts_unresolved_retryable_errors(tmp_path):
    db_path = tmp_path / "test.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.execute(
        """
        INSERT INTO ingest_runs
        (run_id, interface_name, provider, stage, biz_date, params_json, status,
         row_count, started_at, triggered_by)
        VALUES ('run_1', 'margin', 'tushare', 'post_extended', '2026-04-04', '{}',
                'failed', 0, datetime('now'), 'cli')
        """
    )
    conn.execute(
        """
        INSERT INTO ingest_errors
        (run_id, interface_name, biz_date, stage, error_type, error_message, retryable)
        VALUES ('run_1', 'margin', '2026-04-04', 'post_extended', 'network', 'timeout', 1)
        """
    )
    conn.execute(
        """
        INSERT INTO ingest_errors
        (run_id, interface_name, biz_date, stage, error_type, error_message, retryable, resolved_at)
        VALUES ('run_1', 'margin', '2026-04-04', 'post_extended', 'provider', 'resolved', 1, datetime('now'))
        """
    )
    conn.commit()
    conn.close()

    service = IngestService(str(db_path))
    summary = service.retry_summary()
    assert summary["retryable_count"] == 1
    assert summary["failed_interface_count"] == 1
    assert summary["status_label"] == "承压"
    assert "当前仍有未解决失败" in summary["status_reason"]
    assert summary["groups"][0]["interface_name"] == "margin"
    assert summary["groups"][0]["interface_label"] == "融资融券数据"
    assert summary["groups"][0]["stage_label"] == "盘后扩展"


def test_retry_summary_counts_distinct_interfaces_across_dates(tmp_path):
    results = {
        method: DataResult(data=None, source="fake", error="network timeout")
        for method in ("get_margin_data", "get_block_trade")
    }
    registry = _FakeRegistry(_FakeProvider(set(results), results))
    service = IngestService(str(tmp_path / "test.db"), registry=registry)
    for day in ("2026-04-02", "2026-04-03", "2026-04-03"):
        service.execute_interface("margin", day, input_by="test")
    service.execute_interface("block_trade", "2026-04-03", input_by="test")

    summary = service.retry_summary()
    assert summary["failed_interface_count"] == 2
    assert summary["retryable_count"] == 4
    assert len(summary["groups"]) == 3

    filtered = service.retry_summary(interface_name="margin", stage="post_extended")
    assert filtered["failed_interface_count"] == 1
    assert filtered["retryable_count"] == 3
    assert [(g["biz_date"], g["error_count"]) for g in filtered["groups"]] == [
        ("2026-04-03", 2), ("2026-04-02", 1)
    ]


def test_retry_unresolved_groups_reruns_and_resolves_errors(tmp_path):
    db_path = tmp_path / "test.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.execute(
        """
        INSERT INTO ingest_runs
        (run_id, interface_name, provider, stage, biz_date, params_json, status,
         row_count, started_at, triggered_by)
        VALUES ('run_retry_1', 'margin', 'tushare', 'post_extended', '2026-04-04', '{}',
                'failed', 0, datetime('now'), 'cli')
        """
    )
    conn.execute(
        """
        INSERT INTO ingest_errors
        (run_id, interface_name, biz_date, stage, error_type, error_message, retryable)
        VALUES ('run_retry_1', 'margin', '2026-04-04', 'post_extended', 'network', 'timeout', 1)
        """
    )
    conn.commit()
    conn.close()

    registry = _FakeRegistry(
        _FakeProvider(
            {"get_margin_data"},
            {
                "get_margin_data": DataResult(
                    data={"trade_date": "2026-04-04", "total_rzye_yi": 100.0, "total_rqye_yi": 10.0, "total_rzrqye_yi": 110.0, "exchanges": []},
                    source="tushare:margin",
                )
            },
        )
    )
    service = IngestService(str(db_path), registry=registry)

    result = service.retry_unresolved_groups(input_by="cursor")

    assert result["requested_groups"] == 1
    assert result["attempted_groups"] == 1
    assert result["resolved_errors"] == 1
    assert result["runs"][0]["interface_name"] == "margin"
    assert result["runs"][0]["status"] == "success"

    conn = get_connection(db_path)
    unresolved = conn.execute(
        """
        SELECT COUNT(*) AS cnt FROM ingest_errors
        WHERE interface_name = 'margin' AND biz_date = '2026-04-04' AND retryable = 1 AND resolved_at IS NULL
        """
    ).fetchone()
    conn.close()
    assert unresolved["cnt"] == 0


def _retry_fixture(tmp_path, *, name="block_trade", day="2026-04-10"):
    from ingest.registry import get_interface

    method = get_interface(name)["provider_method"]
    results = {method: DataResult(None, "stub", error="network timeout")}
    service = IngestService(str(tmp_path / "retry.db"), registry=_FakeRegistry(_FakeProvider({method}, results)))
    error_run = service.execute_interface(name, day, input_by="test")["run"]["run_id"]
    return service, results, method, error_run


def test_batch_retry_empty_keeps_the_original_error(tmp_path):
    service, results, method, key = _retry_fixture(tmp_path, name="adj_factor")
    results[method] = DataResult([], "stub")
    result = service.retry_unresolved_groups(input_by="test")
    assert result["runs"][0]["status"] == "empty"
    assert result["resolved_errors"] == 0
    assert service.retry_summary()["retryable_count"] == 1
    error, = service.inspect("2026-04-10")["errors"]
    assert error["run_id"] == key and error["resolved_at"] is None


@pytest.mark.parametrize("bad", ["20260409", "2026-04-11", None])
def test_retry_rejects_mixed_days_before_replacing_payload(tmp_path, bad):
    service, results, method, key = _retry_fixture(tmp_path)
    day = "2026-04-10"
    rows = [{"trade_date": day}, {"trade_date": bad} if bad else {}]
    results[method] = DataResult(rows, "stub")
    result = service.retry_unresolved_groups(input_by="test")
    assert result["runs"][0]["status"] == "failed"
    assert result["resolved_errors"] == 0
    assert service.retry_summary()["retryable_count"] == 1
    errors = service.inspect(day)["errors"]
    assert any(e["run_id"] == key and not e["resolved_at"] for e in errors)
    assert any(e["error_type"] == "validation" and not e["retryable"] for e in errors)
    with get_connection(service.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM raw_interface_payloads").fetchone()[0] == 0


@pytest.mark.parametrize("mismatch", ["stage", "invalid_day", "target", "interface", "finished_as_success"])
def test_retry_skips_inconsistent_history_before_applying_limit(tmp_path, mismatch):
    day = "2026-04-10"
    service, results, method, first = _retry_fixture(tmp_path)
    service.execute_interface("block_trade", "2026-04-09", input_by="test")
    with get_connection(service.db_path) as conn:
        if mismatch == "stage":
            for table in ("ingest_runs", "ingest_errors"):
                conn.execute(f"UPDATE {table} SET stage='backfill' WHERE run_id=?", (first,))
        elif mismatch == "invalid_day":
            conn.execute("UPDATE ingest_errors SET biz_date='2026-04-31' WHERE run_id=?", (first,))
            conn.execute("UPDATE ingest_runs SET biz_date='2026-04-31', target_date='2026-04-31' WHERE run_id=?", (first,))
        elif mismatch == "target":
            conn.execute("UPDATE ingest_runs SET target_date='2026-04-08' WHERE run_id=?", (first,))
        elif mismatch == "interface":
            conn.execute("UPDATE ingest_runs SET interface_name='margin' WHERE run_id=?", (first,))
        else:
            conn.execute("UPDATE ingest_runs SET status='success' WHERE run_id=?", (first,))
    results[method] = DataResult([{"trade_date": "20260409"}], "stub")
    result = service.retry_unresolved_groups(limit=1, input_by="test")
    assert [run["biz_date"] for run in result["runs"]] == ["2026-04-09"]
    assert result["resolved_errors"] == 1
    with get_connection(service.db_path) as conn:
        assert conn.execute("SELECT resolved_at FROM ingest_errors WHERE run_id=?", (first,)).fetchone()[0] is None
    assert service.retry_unresolved_groups(input_by="test")["attempted_groups"] == 0


def test_retry_does_not_resolve_an_unrelated_error_in_the_same_group(tmp_path):
    service, results, method, old = _retry_fixture(tmp_path)
    service.execute_interface("block_trade", "2026-04-10", input_by="test")
    with get_connection(service.db_path) as conn:
        conn.execute("UPDATE ingest_runs SET target_date='2026-04-08' WHERE run_id=?", (old,))
    results[method] = DataResult([{"trade_date": "20260410"}], "stub")
    assert service.retry_unresolved_groups(input_by="test")["resolved_errors"] == 1
    errors = service.inspect("2026-04-10")["errors"]
    assert [e["run_id"] for e in errors if not e["resolved_at"]] == [old]


@pytest.mark.parametrize("disclosed", ["2026-04-11", "20260431", "2026-W15-2", None])
def test_margin_retry_rejects_future_or_invalid_disclosure_date(tmp_path, disclosed):
    service, results, method, _ = _retry_fixture(tmp_path, name="margin")
    results[method] = DataResult({"trade_date": disclosed, "requested_date": "2026-04-10"}, "stub")
    result = service.retry_unresolved_groups(input_by="test")
    assert result["runs"][0]["status"] == "failed"
    assert result["resolved_errors"] == 0


def test_nonpositive_limit_never_sends_retry_requests(tmp_path):
    service, _, _, _ = _retry_fixture(tmp_path)
    service.execute_interface("block_trade", "2026-04-09", input_by="test")
    for limit in (0, -1):
        assert service.retry_unresolved_groups(limit=limit)["attempted_groups"] == 0


def test_batch_retry_preserves_margin_disclosure_lag(tmp_path):
    service, results, method, _ = _retry_fixture(tmp_path, name="margin")
    results[method] = DataResult({"trade_date": "2026-04-09", "requested_date": "2026-04-10",
                                  "exchanges": [], "total_rzrqye_yi": 1}, "stub")
    result = service.retry_unresolved_groups(input_by="test")
    assert result["runs"][0]["status"] == "success"
    assert result["resolved_errors"] == 1


@pytest.mark.parametrize("source_day,expected", [("20260410", "success"), ("20260409", "failed"), (None, "failed")])
def test_dragon_tiger_retry_uses_provider_trade_date(tmp_path, source_day, expected):
    from unittest.mock import MagicMock

    import pandas as pd
    from providers.tushare_provider import TushareProvider

    service, results, method, _ = _retry_fixture(tmp_path, name="top_inst")
    provider = TushareProvider.__new__(TushareProvider)
    provider.config = {}
    provider.pro = MagicMock()
    row = {"ts_code": "000001.SZ", "name": "测试样本", "l_buy": 10, "l_sell": 2}
    if source_day is not None:
        row["trade_date"] = source_day
    provider.pro.top_list.return_value = pd.DataFrame([row])
    results[method] = provider.get_dragon_tiger("2026-04-10")
    assert results[method].data[0].get("trade_date") == source_day
    retry = service.retry_unresolved_groups(input_by="test")
    assert retry["runs"][0]["status"] == expected
    assert retry["resolved_errors"] == (expected == "success")


@pytest.mark.parametrize("source_day,expected", [("2026-04-10", "success"), ("20260409", "failed")])
def test_share_float_retry_checks_unlock_date_not_announcement(tmp_path, source_day, expected):
    service, results, method, _ = _retry_fixture(tmp_path, name="share_float")
    results[method] = DataResult([{"ann_date": "20260302", "float_date": source_day}], "stub")
    result = service.retry_unresolved_groups(input_by="test")
    assert result["runs"][0]["status"] == expected
    assert result["resolved_errors"] == (expected == "success")


def test_single_retry_wrong_day_keeps_prior_archive_and_pending_error(tmp_path):
    day = "2026-04-10"
    service, results, method, _ = _retry_fixture(tmp_path)
    results[method] = DataResult([{"trade_date": day, "ts_code": "000001.SZ"}], "stub")
    assert service.execute_interface("block_trade", day, input_by="test")["status"] == "success"
    results[method] = DataResult(None, "stub", error="network timeout")
    service.execute_interface("block_trade", day, input_by="test")
    results[method] = DataResult([{"trade_date": "20260409"}], "stub")
    assert service.execute_interface("block_trade", day, input_by="test")["status"] == "failed"
    assert service.retry_summary()["retryable_count"] == 1
    with get_connection(service.db_path) as conn:
        rows = conn.execute("SELECT payload_json FROM raw_interface_payloads").fetchall()
        assert [json.loads(r[0])["rows"][0]["trade_date"] for r in rows] == [day]


def test_retry_does_not_require_trade_date_for_quarterly_disclosures(tmp_path):
    service, results, method, _ = _retry_fixture(tmp_path, name="disclosure_date")
    results[method] = DataResult([{"end_date": "20260331"}], "stub")
    result = service.retry_unresolved_groups(input_by="test")
    assert result["runs"][0]["status"] == "success"
    assert result["resolved_errors"] == 1


def test_retry_leaves_newer_failure_unresolved(tmp_path, monkeypatch):
    db_path = str(tmp_path / "test.db")
    day = "2026-04-02"

    def service(result):
        provider = _FakeProvider({"get_block_trade"}, {"get_block_trade": result})
        return IngestService(db_path, registry=_FakeRegistry(provider))

    failing = service(DataResult(None, "fake", error="network timeout"))
    retry = service(DataResult([{"trade_date": day}], "fake"))
    for _ in range(2):
        failing.execute_interface("block_trade", day, input_by="test")
    execute = retry.execute_interface
    newer = []

    def interleaved(*args, **kwargs):
        result = execute(*args, **kwargs)
        # 请求已成功，关闭旧错误前另一个采集任务记录了同组的新失败。
        run = failing.execute_interface("block_trade", day, input_by="test")["run"]
        newer.append(run["run_id"])
        return result

    monkeypatch.setattr(retry, "execute_interface", interleaved)
    result = retry.retry_unresolved_groups(input_by="test")
    assert result["attempted_groups"] == 1
    assert result["runs"][0]["status"] == "success"
    assert result["resolved_errors"] == 2
    errors = retry.inspect(day)["errors"]
    assert len(errors) == 3
    assert [e["run_id"] for e in errors if e["resolved_at"] is None] == newer
    summary = retry.retry_summary()
    assert summary["retryable_count"] == 1
    assert "max_error_id" not in summary["groups"][0]


def test_health_summary_returns_failure_rank_and_last_success(tmp_path):
    db_path = tmp_path / "test.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.execute(
        """
        INSERT INTO ingest_runs
        (run_id, interface_name, provider, stage, biz_date, params_json, status,
         row_count, started_at, triggered_by)
        VALUES
        ('run_ok_1', 'margin', 'tushare', 'post_extended', '2026-04-01', '{}', 'success', 10, datetime('now'), 'cli'),
        ('run_fail_1', 'margin', 'tushare', 'post_extended', '2026-04-04', '{}', 'failed', 0, datetime('now'), 'cli'),
        ('run_fail_2', 'margin', 'tushare', 'post_extended', '2026-04-05', '{}', 'failed', 0, datetime('now'), 'cli'),
        ('run_fail_3', 'block_trade', 'tushare', 'post_extended', '2026-04-05', '{}', 'failed', 0, datetime('now'), 'cli')
        """
    )
    conn.execute(
        """
        INSERT INTO ingest_errors
        (run_id, interface_name, biz_date, stage, error_type, error_message, retryable)
        VALUES
        ('run_fail_1', 'margin', '2026-04-04', 'post_extended', 'network', 'timeout', 1),
        ('run_fail_2', 'margin', '2026-04-05', 'post_extended', 'provider', 'rate limit', 1),
        ('run_fail_3', 'block_trade', '2026-04-05', 'post_extended', 'provider', 'rate limit', 1)
        """
    )
    conn.commit()
    conn.close()

    service = IngestService(str(db_path))
    summary = service.health_summary(end_date="2026-04-06", days=7)

    assert summary["start_date"] == "2026-03-31"
    assert summary["end_date"] == "2026-04-06"
    assert summary["total_runs"] == 4
    assert summary["total_failures"] == 3
    assert summary["unresolved_failures"] == 3
    assert summary["failed_interface_count"] == 2
    assert summary["never_succeeded_count"] == 1
    assert summary["failure_rate"] == 0.75
    assert summary["status_label"] == "需处理"
    assert "从未成功过的接口" in summary["status_reason"]
    assert summary["top_failed_interfaces"][0]["interface_name"] == "margin"
    assert summary["top_failed_interfaces"][0]["failure_count"] == 2
    assert summary["top_failed_interfaces"][0]["last_success_biz_date"] == "2026-04-01"
    assert summary["top_failed_interfaces"][0]["consecutive_failure_days"] == 2
    assert summary["top_failed_interfaces"][0]["days_since_last_success"] == 5
    assert summary["top_failed_interfaces"][0]["interface_label"] == "融资融券数据"
    assert summary["top_failed_interfaces"][1]["consecutive_failure_days"] == 1
    assert summary["top_failed_interfaces"][1]["days_since_last_success"] is None
    assert summary["daily_failures"][-1]["biz_date"] == "2026-04-05"
    assert summary["daily_failures"][-1]["error_count"] == 2


def test_health_summary_supports_stage_filter(tmp_path):
    db_path = tmp_path / "test.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.execute(
        """
        INSERT INTO ingest_runs
        (run_id, interface_name, provider, stage, biz_date, params_json, status,
         row_count, started_at, triggered_by)
        VALUES
        ('run_core_ok', 'daily_basic', 'tushare', 'post_core', '2026-04-01', '{}', 'success', 10, datetime('now'), 'cli'),
        ('run_core_fail', 'daily_basic', 'tushare', 'post_core', '2026-04-05', '{}', 'failed', 0, datetime('now'), 'cli'),
        ('run_ext_fail', 'margin', 'tushare', 'post_extended', '2026-04-05', '{}', 'failed', 0, datetime('now'), 'cli')
        """
    )
    conn.execute(
        """
        INSERT INTO ingest_errors
        (run_id, interface_name, biz_date, stage, error_type, error_message, retryable)
        VALUES
        ('run_core_fail', 'daily_basic', '2026-04-05', 'post_core', 'network', 'timeout', 1),
        ('run_ext_fail', 'margin', '2026-04-05', 'post_extended', 'provider', 'rate limit', 1)
        """
    )
    conn.commit()
    conn.close()

    service = IngestService(str(db_path))
    summary = service.health_summary(end_date="2026-04-06", days=7, stage="post_core")

    assert summary["stage"] == "post_core"
    assert summary["total_runs"] == 2
    assert summary["total_failures"] == 1
    assert summary["unresolved_failures"] == 1
    assert summary["failed_interface_count"] == 1
    assert summary["never_succeeded_count"] == 0
    assert summary["failure_rate"] == 0.5
    assert summary["status_label"] == "承压"
    assert "当前仍有未解决失败" in summary["status_reason"]
    assert summary["top_failed_interfaces"][0]["interface_name"] == "daily_basic"
    assert summary["top_failed_interfaces"][0]["last_success_biz_date"] == "2026-04-01"
    assert summary["top_failed_interfaces"][0]["consecutive_failure_days"] == 1
    assert summary["top_failed_interfaces"][0]["days_since_last_success"] == 5
    assert summary["daily_failures"] == [{"biz_date": "2026-04-05", "error_count": 1}]


def test_health_summary_supports_interface_filter(tmp_path):
    db_path = tmp_path / "test.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.execute(
        """
        INSERT INTO ingest_runs
        (run_id, interface_name, provider, stage, biz_date, params_json, status,
         row_count, started_at, triggered_by)
        VALUES
        ('run_margin_fail', 'margin', 'tushare', 'post_extended', '2026-04-05', '{}', 'failed', 0, datetime('now'), 'cli'),
        ('run_block_ok', 'block_trade', 'tushare', 'post_extended', '2026-04-01', '{}', 'success', 10, datetime('now'), 'cli'),
        ('run_block_fail', 'block_trade', 'tushare', 'post_extended', '2026-04-05', '{}', 'failed', 0, datetime('now'), 'cli')
        """
    )
    conn.execute(
        """
        INSERT INTO ingest_errors
        (run_id, interface_name, biz_date, stage, error_type, error_message, retryable)
        VALUES
        ('run_margin_fail', 'margin', '2026-04-05', 'post_extended', 'network', 'timeout', 1),
        ('run_block_fail', 'block_trade', '2026-04-05', 'post_extended', 'provider', 'rate limit', 1)
        """
    )
    conn.commit()
    conn.close()

    service = IngestService(str(db_path))
    summary = service.health_summary(
        end_date="2026-04-06",
        days=7,
        stage="post_extended",
        interface_name="margin",
    )

    assert summary["stage"] == "post_extended"
    assert summary["interface_name"] == "margin"
    assert summary["total_runs"] == 1
    assert summary["total_failures"] == 1
    assert summary["failed_interface_count"] == 1
    assert summary["status_label"] == "需处理"
    assert summary["top_failed_interfaces"][0]["interface_name"] == "margin"


def test_execute_stage_records_runs(tmp_path):
    db_path = tmp_path / "test.db"
    # moneyflow_hsgt 已退出 post_core；改用仍在 post_core 的 adj_factor 作为成功样例，
    # daily_basic 等仍因 provider 不支持而进 errors（对照失败路径）。
    registry = _FakeRegistry(
        _FakeProvider(
            {"get_adj_factor"},
            {
                "get_adj_factor": DataResult(
                    data=[{"ts_code": "000001.SZ", "adj_factor": 1.23}],
                    source="fake:get_adj_factor",
                )
            },
        )
    )
    service = IngestService(str(db_path), registry=registry)

    result = service.execute_stage("post_core", "2026-04-04", input_by="cursor")
    assert result["status"] == "ok"
    assert result["recorded_runs"] >= 1

    conn = get_connection(db_path)
    rows = conn.execute(
        "SELECT interface_name, status, input_by FROM ingest_runs WHERE biz_date = ? ORDER BY interface_name",
        ("2026-04-04",),
    ).fetchall()
    payloads = conn.execute(
        "SELECT interface_name, status, row_count FROM raw_interface_payloads ORDER BY interface_name"
    ).fetchall()
    snapshots = conn.execute(
        "SELECT fact_type, subject_type, subject_code, facts_json FROM market_fact_snapshots ORDER BY fact_type"
    ).fetchall()
    errors = conn.execute(
        "SELECT interface_name, error_message FROM ingest_errors ORDER BY interface_name"
    ).fetchall()
    conn.close()

    assert len(rows) == result["recorded_runs"]
    assert any(row["status"] == "success" for row in rows)
    assert rows[0]["input_by"] == "cursor"
    # 北向净额下线（口径存疑）：moneyflow_hsgt 默认退出 post_core，不再自动采集/归档，
    # 也不派生 capital_flow 事实，避免对已停用源持续调用污染核心 ingest 健康。
    assert not any(item["interface_name"] == "moneyflow_hsgt" for item in payloads)
    assert not any(item["fact_type"] == "capital_flow" for item in snapshots)
    assert any(item["interface_name"] == "daily_basic" for item in errors)


def test_moneyflow_hsgt_not_scheduled_in_post_core(tmp_path):
    """北向净额下线（口径存疑）：moneyflow_hsgt 不在默认 post_core 调度集合内，
    其失败也不进核心盘后 ingest 健康/重试统计。"""
    db_path = tmp_path / "test.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.close()

    service = IngestService(str(db_path))
    post_core = {item["interface_name"] for item in service._interfaces_for_stage("post_core")}
    assert "moneyflow_hsgt" not in post_core
    # daily_basic 仍是默认 post_core 成员（对照组，确认过滤器未误伤）。
    assert "daily_basic" in post_core


def test_execute_interface_records_single_run(tmp_path):
    db_path = tmp_path / "test.db"
    service = IngestService(str(db_path))

    result = service.execute_interface("block_trade", "2026-04-04", input_by="openclaw")
    assert result["status"] == "failed"
    assert result["run"]["interface_name"] == "block_trade"

    conn = get_connection(db_path)
    row = conn.execute(
        "SELECT interface_name, stage, input_by, status FROM ingest_runs WHERE run_id = ?",
        (result["run"]["run_id"],),
    ).fetchone()
    error = conn.execute(
        "SELECT error_message FROM ingest_errors WHERE run_id = ?",
        (result["run"]["run_id"],),
    ).fetchone()
    conn.close()

    assert row["interface_name"] == "block_trade"
    assert row["stage"] == "post_extended"
    assert row["input_by"] == "openclaw"
    assert row["status"] == "failed"
    assert "provider" in error["error_message"] or "未实现" in error["error_message"]


def test_execute_interface_marks_permission_error_non_retryable(tmp_path):
    db_path = tmp_path / "test.db"
    registry = _FakeRegistry(
        _FakeProvider(
            {"get_block_trade"},
            {
                "get_block_trade": DataResult(
                    data=None,
                    source="registry",
                    error="所有数据源均失败: tushare: 您的权限不足",
                )
            },
        )
    )
    service = IngestService(str(db_path), registry=registry)

    result = service.execute_interface("block_trade", "2026-04-04", input_by="cursor")

    assert result["status"] == "failed"
    conn = get_connection(db_path)
    error = conn.execute(
        "SELECT error_type, retryable FROM ingest_errors WHERE run_id = ?",
        (result["run"]["run_id"],),
    ).fetchone()
    conn.close()

    assert error["error_type"] == "provider"
    assert error["retryable"] == 0


@pytest.mark.parametrize("race", ["finished", "second_cleanup", "new_start"])
def test_reconcile_rechecks_running_identity_before_writing(tmp_path, monkeypatch, race):
    from datetime import datetime, timedelta

    from ingest.registry import get_interface
    from services import ingest_service

    service = IngestService(str(tmp_path / "cleanup.db"))
    day = "2026-04-10"
    old = datetime.now() - timedelta(hours=2)

    class Earlier(datetime):
        @classmethod
        def now(cls):
            return old

    with monkeypatch.context() as patch:
        patch.setattr(ingest_service, "datetime", Earlier)
        key, stamp, *_ = service._begin_run(
            get_interface("block_trade"), day, triggered_by="cli", input_by="test", notes="started",
        )

    class Interleaved(datetime):
        fired = False

        @classmethod
        def fromisoformat(cls, value):
            if value == stamp and not cls.fired:
                cls.fired = True
                # 已取出候选行，但尚未 UPDATE。另一连接完成采集、清理或更新启动时间。
                if race == "finished":
                    with get_db(service.db_path) as conn:
                        service._finalize_run(conn, key, provider="stub", status="success", row_count=5,
                                              notes="finished", started_at=stamp)
                elif race == "second_cleanup":
                    assert service.reconcile_stale_runs()["reconciled_count"] == 1
                else:
                    with get_connection(service.db_path) as conn:
                        conn.execute("UPDATE ingest_runs SET started_at = ? WHERE run_id = ?",
                                     (datetime.now().isoformat(), key))
            return datetime.fromisoformat(value)

    monkeypatch.setattr(ingest_service, "datetime", Interleaved)
    result = service.reconcile_stale_runs()
    assert Interleaved.fired and result["runs"] == [] and result["reconciled_count"] == 0
    check = service.inspect(day)
    run, = check["runs"]
    if race == "finished":
        assert run["status"] == "success" and run["row_count"] == 5 and run["notes"] == "finished"
    elif race == "second_cleanup":
        assert run["status"] == "failed"
    else:
        assert run["status"] == "running" and run["finished_at"] is None
    assert len(check["errors"]) == (1 if race == "second_cleanup" else 0)
    assert service.reconcile_stale_runs()["reconciled_count"] == 0


def test_reconcile_stale_runs_marks_old_running_runs_failed(tmp_path):
    db_path = tmp_path / "test.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.execute(
        """
        INSERT INTO ingest_runs
        (run_id, interface_name, provider, stage, biz_date, params_json, status, row_count, started_at, triggered_by, input_by)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "run_stale",
            "ths_member",
            "get_ths_member",
            "backfill",
            "2026-04-03",
            "{}",
            "running",
            0,
            "2026-04-06T00:00:00",
            "cli",
            "cursor",
        ),
    )
    conn.commit()
    conn.close()

    service = IngestService(str(db_path))
    result = service.reconcile_stale_runs(stale_minutes=5)

    assert result["reconciled_count"] == 1
    conn = get_connection(db_path)
    run = conn.execute(
        "SELECT status, finished_at, duration_ms, notes FROM ingest_runs WHERE run_id = 'run_stale'"
    ).fetchone()
    error = conn.execute(
        "SELECT retryable, error_message FROM ingest_errors WHERE run_id = 'run_stale'"
    ).fetchone()
    conn.close()

    assert run["status"] == "failed"
    assert run["finished_at"] is not None
    assert run["duration_ms"] >= 0
    assert "stale running record reconciled" in run["notes"]
    assert error["retryable"] == 0
    assert "stale running record reconciled" in error["error_message"]


def test_successful_margin_run_creates_snapshot(tmp_path):
    db_path = tmp_path / "test.db"
    registry = _FakeRegistry(
        _FakeProvider(
            {"get_margin_data"},
            {
                "get_margin_data": DataResult(
                    data={
                        "trade_date": "2026-04-03",
                        "exchanges": [{"exchange_id": "SSE", "rzrqye_yi": 13149.44}],
                        "total_rzye_yi": 13028.37,
                        "total_rqye_yi": 121.06,
                        "total_rzrqye_yi": 13149.44,
                    },
                    source="fake:margin",
                )
            },
        )
    )
    service = IngestService(str(db_path), registry=registry)

    result = service.execute_interface("margin", "2026-04-03", input_by="cursor")
    assert result["status"] == "success"
    assert result["run"]["snapshot_ids"]

    conn = get_connection(db_path)
    snapshot = conn.execute(
        "SELECT fact_type, subject_type, subject_code, facts_json FROM market_fact_snapshots WHERE biz_date = ?",
        ("2026-04-03",),
    ).fetchone()
    conn.close()

    assert snapshot["fact_type"] == "margin_stats"
    facts = json.loads(snapshot["facts_json"])
    assert facts["total_rzrqye_yi"] == 13149.44


def test_top_inst_run_creates_snapshot_and_fact_entities(tmp_path):
    db_path = tmp_path / "test.db"
    registry = _FakeRegistry(
        _FakeProvider(
            {"get_dragon_tiger"},
            {
                "get_dragon_tiger": DataResult(
                    data=[
                        {
                            "code": "300750.SZ",
                            "name": "宁德时代",
                            "reason": "日涨幅偏离值达7%",
                            "buy_amount": 2.5e8,
                            "sell_amount": 1.1e8,
                            "net_amount": 1.4e8,
                        },
                        {
                            "code": "002594.SZ",
                            "name": "比亚迪",
                            "reason": "连续三个交易日涨幅偏离值累计达20%",
                            "buy_amount": 1.8e8,
                            "sell_amount": 1.6e8,
                            "net_amount": 0.2e8,
                        },
                    ],
                    source="fake:dragon_tiger",
                )
            },
        )
    )
    service = IngestService(str(db_path), registry=registry)

    result = service.execute_interface("top_inst", "2026-04-03", input_by="cursor")
    assert result["status"] == "success"
    assert result["run"]["entity_count"] == 2
    assert result["run"]["snapshot_ids"]

    conn = get_connection(db_path)
    snapshot = conn.execute(
        """
        SELECT fact_type, subject_name, facts_json
        FROM market_fact_snapshots
        WHERE biz_date = ? AND fact_type = 'watchlist_context'
        """,
        ("2026-04-03",),
    ).fetchone()
    entities = conn.execute(
        """
        SELECT entity_type, entity_code, entity_name, role, attributes_json
        FROM fact_entities
        WHERE biz_date = ? AND interface_name = 'top_inst'
        ORDER BY entity_code
        """,
        ("2026-04-03",),
    ).fetchall()
    conn.close()

    assert snapshot["subject_name"] == "龙虎榜机构席位"
    facts = json.loads(snapshot["facts_json"])
    assert facts["record_count"] == 2
    assert facts["positive_net_count"] == 2
    assert len(entities) == 2
    assert entities[0]["entity_type"] == "stock"
    assert entities[0]["role"] == "top_ranked"
    attrs = json.loads(entities[0]["attributes_json"])
    assert "net_amount" in attrs


def test_macro_indicators_run_raw_only_no_snapshot(tmp_path):
    """宏观指标无派生分支：应只落 raw_interface_payloads，snapshot_ids 为空。"""
    db_path = tmp_path / "test.db"
    macro_payload = {
        "pmi": {
            "name": "采购经理人指数 PMI",
            "source": "macro_china_pmi",
            "period_col": "月份",
            "latest": {"月份": "202505", "制造业-指数": 49.5, "period": "202505"},
            "trend": [
                {"月份": "202504", "制造业-指数": 49.0, "period": "202504"},
                {"月份": "202505", "制造业-指数": 49.5, "period": "202505"},
            ],
        }
    }
    registry = _FakeRegistry(
        _FakeProvider(
            {"get_macro_indicators"},
            {"get_macro_indicators": DataResult(data=macro_payload, source="akshare:macro_china_*")},
        )
    )
    service = IngestService(str(db_path), registry=registry)

    result = service.execute_interface("macro_china_indicators", "2026-05-30", input_by="cursor")
    assert result["status"] == "success"
    assert result["run"]["snapshot_ids"] == []  # 无派生快照
    assert result["run"].get("entity_count", 0) == 0

    conn = get_connection(db_path)
    raw = conn.execute(
        "SELECT raw_table, payload_json FROM raw_interface_payloads WHERE interface_name = ?",
        ("macro_china_indicators",),
    ).fetchone()
    snap = conn.execute(
        "SELECT COUNT(*) AS c FROM market_fact_snapshots WHERE biz_date = ?",
        ("2026-05-30",),
    ).fetchone()
    conn.close()

    assert raw is not None
    assert raw["raw_table"] == "raw_macro_china_indicators"
    payload = json.loads(raw["payload_json"])
    assert payload["rows"]  # 整块 dict 作为单行存档
    assert "pmi" in payload["rows"][0]
    assert snap["c"] == 0


def test_macro_indicators_all_fail_marks_failed_no_raw(tmp_path):
    """宏观 provider 全失败：execute_interface 记 failed，且不落 raw_interface_payloads。"""
    db_path = tmp_path / "test.db"
    registry = _FakeRegistry(
        _FakeProvider(
            {"get_macro_indicators"},
            {"get_macro_indicators": DataResult(data=None, source="akshare", error="所有宏观指标获取失败")},
        )
    )
    service = IngestService(str(db_path), registry=registry)

    result = service.execute_interface("macro_china_indicators", "2026-05-30", input_by="cursor")
    assert result["status"] == "failed"

    conn = get_connection(db_path)
    raw = conn.execute(
        "SELECT COUNT(*) AS c FROM raw_interface_payloads WHERE interface_name = ?",
        ("macro_china_indicators",),
    ).fetchone()
    conn.close()
    assert raw["c"] == 0


def test_store_payload_uses_params_in_dedupe_key(tmp_path):
    db_path = tmp_path / "test.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.close()

    service = IngestService(str(db_path))
    interface = {
        "interface_name": "share_float",
        "provider_method": "get_share_float",
        "stage": "backfill",
        "params_policy": "explicit_only",
        "dedupe_keys": ["ts_code", "ann_date", "float_date"],
        "raw_table": "raw_share_float",
        "enabled_by_default": False,
    }

    with get_db(db_path) as conn:
        first_key, _ = service._store_payload(
            conn, interface,
            "2026-04-03",
            provider="fake:share_float",
            params={"ts_code": "300750.SZ", "ann_date": "20260401", "float_date": "20260410"},
            result=DataResult(data=[{"ts_code": "300750.SZ", "float_date": "20260410"}], source="fake"),
        )
        second_key, _ = service._store_payload(
            conn, interface,
            "2026-04-03",
            provider="fake:share_float",
            params={"ts_code": "300750.SZ", "ann_date": "20260402", "float_date": "20260411"},
            result=DataResult(data=[{"ts_code": "300750.SZ", "float_date": "20260411"}], source="fake"),
        )

    conn = get_connection(db_path)
    rows = conn.execute(
        """
        SELECT dedupe_key, payload_json
        FROM raw_interface_payloads
        WHERE interface_name = 'share_float'
        ORDER BY dedupe_key
        """
    ).fetchall()
    conn.close()

    assert first_key != second_key
    assert len(rows) == 2
    payloads = [json.loads(row["payload_json"]) for row in rows]
    assert {payload["params"]["ann_date"] for payload in payloads} == {"20260401", "20260402"}


def _store_then_empty(tmp_path, interface):
    """先写非空 payload，再同键空重跑；返回最终 (row_count, status)。"""
    db_path = tmp_path / "test.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.close()
    service = IngestService(str(db_path))
    with get_db(db_path) as conn:
        service._store_payload(conn, interface, "2026-06-12", provider="t", params={},
                               result=DataResult(data=[{"x": 1}], source="t"))
        service._store_payload(conn, interface, "2026-06-12", provider="t", params={},
                               result=DataResult(data=[], source="t"))
    conn = get_connection(db_path)
    row = conn.execute(
        "SELECT row_count, status FROM raw_interface_payloads WHERE interface_name = ?",
        (interface["interface_name"],),
    ).fetchone()
    conn.close()
    return row["row_count"], row["status"]


def test_store_payload_empty_overwrites_for_non_optin_interface(tmp_path):
    """codex round4 回归：未 opt-in preserve 的普通接口，空重跑应能覆盖——
    保证合法的「非空→空」修正（口径变更/坏导入纠错）不被全局守卫永久挡住。"""
    iface = {"interface_name": "demo_default", "stage": "post_extended",
             "raw_table": "raw_demo", "dedupe_keys": []}  # 无 preserve_nonempty_on_empty
    row_count, status = _store_then_empty(tmp_path, iface)
    assert row_count == 0 and status == "empty"  # 非 opt-in：空可纠正


def test_store_payload_empty_preserved_for_optin_interface(tmp_path):
    """对照：显式 opt-in 的接口（如 earnings）空重跑保留非空 payload（瞬时空窗保护）。"""
    iface = {"interface_name": "demo_keep", "stage": "post_extended",
             "raw_table": "raw_demo", "dedupe_keys": [], "preserve_nonempty_on_empty": True}
    row_count, status = _store_then_empty(tmp_path, iface)
    assert row_count == 1 and status == "success"  # opt-in：保留


@pytest.mark.parametrize(
    ("interface_name", "lookback_days", "end_policy"),
    [
        ("stk_alert", 90, "next_open"),
        ("stk_shock", 60, "target"),
        ("stk_high_shock", 120, "target"),
    ],
)
def test_regulatory_interfaces_use_configured_date_range_snapshot(
    interface_name, lookback_days, end_policy
):
    from ingest.registry import get_interface

    interface = get_interface(interface_name)
    assert interface is not None
    assert interface["stage"] == "post_extended"
    assert interface["enabled_by_default"] is True
    assert interface["params_policy"] == "date_range_snapshot"
    assert interface["lookback_calendar_days"] == lookback_days
    assert interface["end_policy"] == end_policy
    assert interface["preserve_nonempty_on_empty"] is True


@pytest.mark.parametrize(
    ("interface_name", "expected_start", "expected_end"),
    [
        ("stk_alert", "20260424", "20260724"),
        ("stk_shock", "20260524", "20260723"),
        ("stk_high_shock", "20260325", "20260723"),
    ],
)
def test_regulatory_date_range_params_are_derived_from_registry_policy(
    tmp_path, interface_name, expected_start, expected_end
):
    from ingest.registry import get_interface

    db_path = tmp_path / "test.db"
    if interface_name == "stk_alert":
        conn = get_connection(db_path)
        migrate(conn)
        conn.execute(
            """
            INSERT INTO trade_calendar (date, is_open)
            VALUES ('2026-07-24', 1)
            """
        )
        conn.commit()
        conn.close()
    service = IngestService(str(db_path))
    params = service._default_params(get_interface(interface_name), "2026-07-23")

    assert params == {"start_date": expected_start, "end_date": expected_end}


def test_regulatory_empty_rerun_keeps_raw_but_records_latest_empty_run(tmp_path):
    class _SequencedRegistry:
        def __init__(self):
            self.providers = [self]
            self.results = [
                DataResult(
                    data=[
                        {
                            "ts_code": "600664.SH",
                            "start_date": "20260724",
                            "end_date": "20260806",
                        }
                    ],
                    source="tushare:stk_alert",
                ),
                DataResult(data=[], source="tushare:stk_alert"),
            ]

        def supports(self, method_name: str) -> bool:
            return method_name == "get_stk_alert_range"

        def call(self, method_name: str, *args, **kwargs):
            assert method_name == "get_stk_alert_range"
            return self.results.pop(0)

    db_path = tmp_path / "test.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.execute(
        "INSERT INTO trade_calendar (date, is_open) VALUES ('2026-07-24', 1)"
    )
    conn.commit()
    conn.close()
    service = IngestService(str(db_path), registry=_SequencedRegistry())

    first = service.execute_interface(
        "stk_alert",
        "2026-07-23",
        input_by="test",
    )
    second = service.execute_interface(
        "stk_alert",
        "2026-07-23",
        input_by="test",
    )

    assert first["status"] == "success"
    assert second["status"] == "empty"
    conn = get_connection(db_path)
    raw = conn.execute(
        """
        SELECT row_count, status, params_json, source_meta_json
        FROM raw_interface_payloads
        WHERE interface_name = 'stk_alert'
        """
    ).fetchone()
    runs = conn.execute(
        """
        SELECT run_id, status, row_count, params_json
        FROM ingest_runs
        WHERE run_id IN (?, ?)
        """,
        (first["run"]["run_id"], second["run"]["run_id"]),
    ).fetchall()
    conn.close()

    # 瞬时空不抹除最后一次非空原始事实，但本轮 ingest 仍必须忠实记录 empty。
    assert raw["row_count"] == 1
    assert raw["status"] == "success"
    runs_by_id = {row["run_id"]: row for row in runs}
    assert runs_by_id[first["run"]["run_id"]]["status"] == "success"
    assert runs_by_id[first["run"]["run_id"]]["row_count"] == 1
    assert runs_by_id[second["run"]["run_id"]]["status"] == "empty"
    assert runs_by_id[second["run"]["run_id"]]["row_count"] == 0

    params = json.loads(raw["params_json"])
    assert params == {"start_date": "20260424", "end_date": "20260724"}
    source_meta = json.loads(raw["source_meta_json"])
    assert source_meta["query"]["request"] == params
    assert source_meta["query"]["snapshot_date"] == "2026-07-23"
    assert source_meta["query"]["effective_trading_date"] == "2026-07-24"


@pytest.mark.parametrize("name, snapshots, entities", [
    ("limit_cpt_list", 1, 1), ("block_trade", 0, 1), ("daily_info", 1, 0),
    ("top_inst", 1, 1), ("moneyflow_ind_ths", 1, 1), ("margin", 1, 0),
])
def test_projection_empty_rerun_only_removes_owned_facts(tmp_path, name, snapshots, entities):
    from ingest.registry import get_interface

    day, other_day = "2026-04-10", "2026-04-09"
    other = "moneyflow_ind_dc"
    method = get_interface(name)["provider_method"]
    row = {"code": "A", "name": "甲", "net_amount": 1}
    results = {method: DataResult(row if name == "margin" else [row], "stub"),
               get_interface(other)["provider_method"]: DataResult([row], "stub")}
    service = IngestService(str(tmp_path / "test.db"), registry=_FakeRegistry(_FakeProvider(set(results), results)))
    for item, date in [(name, day), (name, other_day), (other, day)]:
        run = service.execute_interface(item, date, input_by="test")["run"]
        if item == name:
            assert (len(run["snapshot_ids"]), run["entity_count"]) == (snapshots, entities)

    results[method] = DataResult([], "stub")
    for _ in range(2):
        assert service.execute_interface(name, day, input_by="test")["status"] == "empty"
    with get_connection(service.db_path) as conn:
        assert conn.execute("SELECT row_count FROM raw_interface_payloads WHERE biz_date=? AND interface_name=?",
                            (day, name)).fetchone()[0] == 0
        assert [r[0] for r in conn.execute("SELECT subject_code FROM market_fact_snapshots WHERE biz_date=?",
                                            (day,))] == ["DC"]
        assert [r[0] for r in conn.execute("SELECT interface_name FROM fact_entities WHERE biz_date=?",
                                            (day,))] == [other]
        assert conn.execute("SELECT count(*) FROM market_fact_snapshots WHERE biz_date=?", (other_day,)).fetchone()[0] == snapshots
        assert conn.execute("SELECT count(*) FROM fact_entities WHERE biz_date=?", (other_day,)).fetchone()[0] == entities


@pytest.mark.parametrize("case", ["unnamed", "protected", "shared", "provider_failure"])
def test_projection_replacement_respects_ownership_and_retained_payload(tmp_path, monkeypatch, case):
    from ingest.registry import get_interface

    name, day = "limit_cpt_list", "2026-04-10"
    method = get_interface(name)["provider_method"]
    results = {method: DataResult([{"name": "甲"}], "stub")}
    service = IngestService(str(tmp_path / "test.db"), registry=_FakeRegistry(_FakeProvider({method}, results)))
    service.execute_interface(name, day, input_by="test")
    if case == "protected":
        monkeypatch.setitem(get_interface(name), "preserve_nonempty_on_empty", True)
    if case == "shared":
        with get_connection(service.db_path) as conn:
            conn.execute("UPDATE market_fact_snapshots SET source_interfaces_json=?", (json.dumps([name, "other"]),))
    results[method] = DataResult([{"rank": 2}] if case == "unnamed" else [], "stub",
                                 error="timeout" if case == "provider_failure" else "")
    result = service.execute_interface(name, day, input_by="test")
    assert result["status"] == {"unnamed": "success", "provider_failure": "failed"}.get(case, "empty")
    retained = case in ("protected", "provider_failure")
    with get_connection(service.db_path) as conn:
        raw = json.loads(conn.execute("SELECT payload_json FROM raw_interface_payloads").fetchone()[0])["rows"]
        snapshot = json.loads(conn.execute("SELECT facts_json FROM market_fact_snapshots").fetchone()[0])
        assert snapshot["top_sectors"] == ([{"rank": 2}] if case == "unnamed" else [{"name": "甲"}])
        assert raw == ([] if case == "shared" else snapshot["top_sectors"])
        assert [r[0] for r in conn.execute("SELECT entity_name FROM fact_entities")] == (["甲"] if retained else [])


@pytest.mark.parametrize("late", ["empty", "rows", "failure", "restarted"])
def test_projection_late_callback_cannot_overwrite_reconciled_run(tmp_path, monkeypatch, late):
    name, method, day = "limit_cpt_list", "get_limit_cpt_list", "2026-04-10"
    rows = [{"name": "甲"}]
    registry = _FakeRegistry(_FakeProvider({method}, {method: DataResult(rows, "stub")}))
    service = IngestService(str(tmp_path / "test.db"), registry=registry)
    service.execute_interface(name, day, input_by="test")

    def late_return(*args):
        if late == "restarted":
            with get_connection(service.db_path) as conn:
                conn.execute("UPDATE ingest_runs SET started_at='2026-04-11T12:00:00' WHERE status='running'")
        else:
            assert service.reconcile_stale_runs(stale_minutes=0)["reconciled_count"] == 1
        if late == "failure":
            return DataResult(None, "stub", error="timeout")
        return DataResult([{"name": "乙"}] if late == "rows" else [], "stub")

    monkeypatch.setattr(registry, "call", late_return)
    run = service.execute_interface(name, day, input_by="test")["run"]
    assert run["status"] == "failed" and run["row_count"] == 0
    with get_connection(service.db_path) as conn:
        assert json.loads(conn.execute("SELECT payload_json FROM raw_interface_payloads").fetchone()[0])["rows"] == rows
        assert json.loads(conn.execute("SELECT facts_json FROM market_fact_snapshots").fetchone()[0])["top_sectors"] == rows
        assert [r[0] for r in conn.execute("SELECT entity_name FROM fact_entities")] == ["甲"]
        saved = conn.execute("SELECT * FROM ingest_runs WHERE run_id=?", (run["run_id"],)).fetchone()
        if late == "restarted":
            assert saved["status"] == "running" and not saved["finished_at"]
            assert not conn.execute("SELECT 1 FROM ingest_errors").fetchall()
        else:
            assert saved["status"] == "failed" and "reconciled" in saved["notes"]
            assert [r[0] for r in conn.execute("SELECT error_message FROM ingest_errors")] == [saved["notes"]]


@pytest.mark.parametrize("bad", [None, {}, [{}], ["unexpected"], [{"name": "乙"}, None]])
@pytest.mark.parametrize("name", ["limit_cpt_list", "block_trade", "margin"])
def test_projection_malformed_rows_cannot_clear_previous_success(tmp_path, name, bad):
    from ingest.registry import get_interface

    method = get_interface(name)["provider_method"]
    day = "2026-04-10"
    row = {"code": "A", "name": "甲", "trade_date": day}
    results = {method: DataResult(row if name == "margin" else [row], "stub")}
    service = IngestService(str(tmp_path / "test.db"), registry=_FakeRegistry(_FakeProvider({method}, results)))
    assert service.execute_interface(name, day, input_by="test")["status"] == "success"
    results[method] = DataResult(bad, "stub")
    assert service.execute_interface(name, day, input_by="test")["status"] == "failed"
    error, = service.inspect(day)["errors"]
    assert error["error_type"] == "validation" and not error["retryable"]
    with get_connection(service.db_path) as conn:
        assert json.loads(conn.execute("SELECT payload_json FROM raw_interface_payloads").fetchone()[0])["rows"] == [row]
        assert conn.execute("SELECT count(*) FROM market_fact_snapshots").fetchone()[0] == (name != "block_trade")
        assert conn.execute("SELECT count(*) FROM fact_entities").fetchone()[0] == (name != "margin")


@pytest.mark.parametrize("failure", ["conversion", "entity_insert", "finalize"])
def test_projection_failure_rolls_back_entire_replacement_and_closes_run(tmp_path, failure):
    name, method, day = "top_inst", "get_dragon_tiger", "2026-04-10"
    row = {"code": "A", "name": "甲", "trade_date": day, "net_amount": 1}
    results = {method: DataResult([row], "stub")}
    service = IngestService(str(tmp_path / "test.db"), registry=_FakeRegistry(_FakeProvider({method}, results)))
    assert service.execute_interface(name, day, input_by="test")["status"] == "success"
    results[method] = DataResult(None, "stub", error="timeout")
    service.execute_interface(name, day, input_by="test")
    with get_connection(service.db_path) as conn:
        if failure == "entity_insert":
            conn.execute("""CREATE TRIGGER fail BEFORE INSERT ON fact_entities
                            BEGIN SELECT RAISE(ABORT, 'private-detail'); END""")
        if failure == "finalize":
            conn.execute("""CREATE TRIGGER fail BEFORE UPDATE ON ingest_runs WHEN NEW.status='success'
                            BEGIN SELECT RAISE(ABORT, 'private-detail'); END""")
    new = dict(row, name="乙", net_amount="private-detail" if failure == "conversion" else 2)
    results[method] = DataResult([new], "stub")
    result = service.retry_unresolved_groups(input_by="test")
    run, = result["runs"]
    assert run["status"] == "failed" and run["row_count"] == result["resolved_errors"] == 0
    assert service.retry_summary()["retryable_count"] == 1
    assert "private-detail" not in str((run, service.inspect(day)))
    with get_connection(service.db_path) as conn:
        assert json.loads(conn.execute("SELECT payload_json FROM raw_interface_payloads").fetchone()[0])["rows"] == [row]
        facts = json.loads(conn.execute("SELECT facts_json FROM market_fact_snapshots").fetchone()[0])
        assert facts["top_positive_stocks"][0]["name"] == "甲"
        assert [r[0] for r in conn.execute("SELECT entity_name FROM fact_entities")] == ["甲"]
        assert not conn.execute("SELECT 1 FROM ingest_runs WHERE status='running' OR finished_at IS NULL").fetchall()
        error = conn.execute("SELECT error_type, retryable FROM ingest_errors WHERE run_id=?", (run["run_id"],)).fetchone()
        assert tuple(error) == ("validation" if failure == "conversion" else "storage", 0)


def test_limit_cpt_list_run_creates_sector_snapshot_and_entities(tmp_path):
    db_path = tmp_path / "test.db"
    registry = _FakeRegistry(
        _FakeProvider(
            {"get_limit_cpt_list"},
            {
                "get_limit_cpt_list": DataResult(
                    data=[
                        {"ts_code": "885001.TI", "name": "AI应用", "up_num": 12, "amount": 52.3},
                        {"ts_code": "885002.TI", "name": "机器人", "up_num": 9, "amount": 38.8},
                    ],
                    source="fake:limit_cpt_list",
                )
            },
        )
    )
    service = IngestService(str(db_path), registry=registry)

    result = service.execute_interface("limit_cpt_list", "2026-04-03", input_by="cursor")
    assert result["status"] == "success"
    assert result["run"]["entity_count"] == 2
    assert result["run"]["snapshot_ids"]

    conn = get_connection(db_path)
    snapshot = conn.execute(
        """
        SELECT fact_type, subject_name, facts_json
        FROM market_fact_snapshots
        WHERE biz_date = ? AND fact_type = 'strongest_sectors'
        """,
        ("2026-04-03",),
    ).fetchone()
    entities = conn.execute(
        """
        SELECT entity_type, entity_code, entity_name, role
        FROM fact_entities
        WHERE biz_date = ? AND interface_name = 'limit_cpt_list'
        ORDER BY entity_code
        """,
        ("2026-04-03",),
    ).fetchall()
    conn.close()

    assert snapshot["subject_name"] == "最强板块统计"
    facts = json.loads(snapshot["facts_json"])
    assert facts["record_count"] == 2
    assert len(facts["top_sectors"]) == 2
    assert len(entities) == 2
    assert entities[0]["entity_type"] == "sector"
    assert entities[0]["role"] == "top_ranked"


@pytest.mark.parametrize("name, fact, source", [
    ("moneyflow_ind_ths", "sector_fund_flow", "THS"),
    ("moneyflow_ind_dc", "sector_fund_flow", "DC"),
    ("moneyflow_cnt_ths", "concept_fund_flow", "THS"),
    ("moneyflow_concept_dc", "concept_fund_flow", "DC"),
])
def test_flow_ingest_preserves_order_and_separate_limits(tmp_path, name, fact, source):
    from unittest.mock import Mock, call
    from ingest.registry import get_interface

    day = "2026-04-03"
    method = get_interface(name)["provider_method"]
    rows = [{"code": str(i), "板块名称": f"板块{i}", "amount": i} for i in range(32)]
    rows[1]["板块名称"] = ""
    result = DataResult(rows, "mock:flow")
    registry = _FakeRegistry(_FakeProvider({method}, {method: result}))
    registry.call = Mock(wraps=registry.call)
    db_path = tmp_path / "test.db"
    service = IngestService(str(db_path), registry=registry)
    for _ in range(2):
        run = service.execute_interface(name, day, input_by="pytest")["run"]
        assert run["status"] == "success" and run["row_count"] == 32
        assert run["snapshot_ids"] == [f"{day}:{fact}:market:{source}"]
        assert run["entity_count"] == 29
    assert registry.call.call_args_list == [call(method, day), call(method, day)]
    conn = get_connection(db_path)
    try:
        snapshot, = conn.execute("SELECT * FROM market_fact_snapshots").fetchall()
        assert json.loads(snapshot["facts_json"]) == {"record_count": 32, "top_rows": rows[:20], "unit": "yi"}
        assert json.loads(snapshot["source_interfaces_json"]) == [name]
        entities = conn.execute("SELECT * FROM fact_entities ORDER BY rowid").fetchall()
        assert [json.loads(e["attributes_json"]) for e in entities] == rows[:1] + rows[2:30]
        assert all(e["role"] == "mentioned" and e["entity_type"] == "sector" for e in entities)
        assert conn.execute("SELECT COUNT(*) FROM raw_interface_payloads").fetchone()[0] == 1
    finally:
        conn.close()


@pytest.mark.parametrize("name, data, expected", [
    ("daily_info", [{"i": i} for i in range(31)], {"record_count": 31, "rows": [{"i": i} for i in range(30)]}),
    ("limit_step", [{"height": "x", "step": 3, "limit_times": 6}, None, {"limit_times": "5"}],
     {"record_count": 2, "highest_board": 5, "rows": [{"height": "x", "step": 3, "limit_times": 6}, {"limit_times": "5"}]}),
    ("moneyflow_mkt_dc", {"amount": 0}, {"amount": 0}),
    ("moneyflow_mkt_dc", [{"n": i} for i in range(12)], {"rows": [{"n": i} for i in range(10)]}),
    ("moneyflow_hsgt", {"north_money": 42}, None),
    ("limit_step", [], None),
])
def test_snapshot_only_writes_supported_nonempty_facts(name, data, expected, monkeypatch):
    from unittest.mock import Mock

    service = IngestService()
    save = Mock(return_value="id")
    monkeypatch.setattr(service, "_upsert_market_fact_snapshot", save)
    ids = service._derive_snapshots(
        Mock(), {"interface_name": name}, target_date="2026-04-03", result=DataResult(data, "mock"),
    )
    if expected is None:
        save.assert_not_called()
        assert ids == []
    else:
        assert ids == ["id"] and save.call_count == 1
        assert save.call_args.kwargs["facts"] == expected


def test_health_streak_breaks_on_calendar_gap_without_truncating_totals(tmp_path):
    from ingest.registry import get_interface

    method = get_interface("margin")["provider_method"]
    registry = _FakeRegistry(_FakeProvider({method}, {method: DataResult(None, "mock", error="timeout")}))
    service = IngestService(str(tmp_path / "test.db"), registry=registry)
    for day in ("2026-04-02", "2026-04-04", "2026-04-05", "2026-04-05"):
        service.execute_interface("margin", day, input_by="pytest")
    result = service.health_summary(end_date="2026-04-06", days=7)
    assert result["total_runs"] == result["total_failures"] == 4
    assert result["top_failed_interfaces"][0]["consecutive_failure_days"] == 2
    hidden = service.health_summary(end_date="2026-04-06", days=7, limit=0)
    assert hidden["top_failed_interfaces"] == [] and hidden["total_failures"] == 4


def test_store_payload_writes_compact_v2_source_meta_without_data(tmp_path):
    db_path = tmp_path / "test.db"
    rows = [{"ts_code": "885001.TI", "name": "AI应用", "up_num": 12, "amount": 52.3}]
    registry = _FakeRegistry(
        _FakeProvider(
            {"get_limit_cpt_list"},
            {"get_limit_cpt_list": DataResult(data=rows, source="fake:limit_cpt_list")},
        )
    )
    service = IngestService(str(db_path), registry=registry)
    res = service.execute_interface("limit_cpt_list", "2026-04-03", input_by="USER")
    assert res["status"] == "success"

    conn = get_connection(db_path)
    raw = conn.execute(
        "SELECT payload_hash, source_meta_json FROM raw_interface_payloads WHERE interface_name='limit_cpt_list'"
    ).fetchone()
    conn.close()

    meta = json.loads(raw["source_meta_json"])
    assert "data" not in meta
    assert meta["meta_version"] == 2
    assert meta["raw_data_type"] == "list"
    assert meta["normalized_rows_equal_raw"] is True
    assert meta["payload_hash"] == raw["payload_hash"]
    assert meta["query"]["snapshot_date"] == "2026-04-03"


def test_preserve_nonempty_on_empty_also_preserves_source_meta_and_inserted_at(tmp_path):
    db_path = tmp_path / "test.db"
    first_provider = _FakeProvider(
        {"get_earnings_forecast"},
        {
            "get_earnings_forecast": DataResult(
                data=[{"ts_code": "000001.SZ", "ann_date": "20260724", "type": "预增"}],
                source="fake:earnings_forecast_v1",
                fetched_at="2026-07-23T20:00:00+08:00",
            )
        },
    )
    IngestService(str(db_path), registry=_FakeRegistry(first_provider)).execute_interface(
        "earnings_forecast", "2026-07-23", input_by="USER"
    )
    conn = get_connection(db_path)
    conn.execute(
        "UPDATE raw_interface_payloads SET inserted_at='2026-07-23 12:00:00' WHERE interface_name='earnings_forecast'"
    )
    before = conn.execute(
        """
        SELECT provider, stage, target_date, raw_table, payload_json, payload_hash, row_count, status, params_json, source_meta_json, inserted_at
        FROM raw_interface_payloads WHERE interface_name='earnings_forecast'
        """
    ).fetchone()
    conn.commit()
    conn.close()

    empty_provider = _FakeProvider(
        {"get_earnings_forecast"},
        {
            "get_earnings_forecast": DataResult(
                data=[],
                source="fake:earnings_forecast_empty",
                fetched_at="2026-07-23T21:00:00+08:00",
            )
        },
    )
    second = IngestService(str(db_path), registry=_FakeRegistry(empty_provider)).execute_interface(
        "earnings_forecast", "2026-07-23", input_by="USER"
    )
    assert second["status"] == "empty"

    conn = get_connection(db_path)
    after = conn.execute(
        """
        SELECT provider, stage, target_date, raw_table, payload_json, payload_hash, row_count, status, params_json, source_meta_json, inserted_at
        FROM raw_interface_payloads WHERE interface_name='earnings_forecast'
        """
    ).fetchone()
    conn.close()
    assert dict(after) == dict(before)


def test_execute_interface_resolves_prior_retryable_errors_on_success(tmp_path):
    db_path = tmp_path / "test.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.execute(
        """
        INSERT INTO trade_calendar(date, is_open, exchange) VALUES ('2026-12-25', 1, 'SSE')
        """
    )
    conn.execute(
        """
        INSERT INTO ingest_runs
        (run_id, interface_name, provider, stage, biz_date, target_date, params_json, status,
         row_count, started_at, finished_at, triggered_by)
        VALUES ('run_fail_adj', 'adj_factor', 'registry', 'post_core', '2026-12-25', '2026-12-25',
                '{}', 'failed', 0, '2026-12-25T20:15:31', '2026-12-25T20:15:32', 'system')
        """
    )
    conn.execute(
        """
        INSERT INTO ingest_errors
        (run_id, interface_name, biz_date, stage, error_type, error_message, retryable)
        VALUES ('run_fail_adj', 'adj_factor', '2026-12-25', 'post_core', 'provider', 'dup', 1)
        """
    )
    conn.commit()
    conn.close()

    provider = _FakeProvider(
        {"get_adj_factor"},
        {
            "get_adj_factor": DataResult(
                data=[{"ts_code": "000001.SZ", "trade_date": "20261225", "adj_factor": 1.25}],
                source="tushare:adj_factor",
                fetched_at="2026-12-26T23:00:00+08:00",
            )
        },
    )
    service = IngestService(str(db_path), registry=_FakeRegistry(provider))
    res = service.execute_interface("adj_factor", "2026-12-25", input_by="USER")
    assert res["status"] == "success"

    summary = service.health_summary(end_date="2026-12-25", days=1, stage="post_core", interface_name="adj_factor")
    assert summary["unresolved_failures"] == 0

    conn = get_connection(db_path)
    resolved_at = conn.execute(
        "SELECT resolved_at FROM ingest_errors WHERE run_id = 'run_fail_adj'"
    ).fetchone()["resolved_at"]
    conn.close()
    assert resolved_at is not None


def test_execute_interface_error_resolution_guards(tmp_path, monkeypatch):
    from ingest import operations as ops

    def seed(db_path, *, retryable=1):
        conn = get_connection(db_path)
        migrate(conn)
        conn.execute("INSERT INTO trade_calendar(date, is_open, exchange) VALUES ('2026-12-25', 1, 'SSE')")
        conn.execute(
            """
            INSERT INTO ingest_runs
            (run_id, interface_name, provider, stage, biz_date, target_date, params_json, status,
             row_count, started_at, finished_at, triggered_by)
            VALUES ('run_fail_adj', 'adj_factor', 'registry', 'post_core', '2026-12-25', '2026-12-25',
                    '{}', 'failed', 0, '2026-12-25T20:15:31', '2026-12-25T20:15:32', 'system')
            """
        )
        conn.execute(
            """
            INSERT INTO ingest_errors
            (run_id, interface_name, biz_date, stage, error_type, error_message, retryable)
            VALUES ('run_fail_adj', 'adj_factor', '2026-12-25', 'post_core', 'provider', 'err', ?)
            """,
            (retryable,),
        )
        conn.commit()
        conn.close()

    def is_resolved(db_path):
        conn = get_connection(db_path)
        val = conn.execute("SELECT resolved_at FROM ingest_errors WHERE run_id='run_fail_adj'").fetchone()["resolved_at"]
        conn.close()
        return val is not None

    ok_provider = _FakeProvider(
        {"get_adj_factor"},
        {
            "get_adj_factor": DataResult(
                data=[{"ts_code": "000001.SZ", "trade_date": "20261225", "adj_factor": 1.25}],
                source="tushare:adj_factor",
                fetched_at="2026-12-26T23:00:00+08:00",
            )
        },
    )

    # 1. repair_only=True 成功后绝不提前关闭 ingest_errors（必须留给 ops.verify_attempt）。
    db_repair = tmp_path / "repair_only.db"
    seed(db_repair, retryable=1)
    monkeypatch.setattr(ops, "claim", lambda *a, **kw: None)
    repair_svc = IngestService(str(db_repair), registry=_FakeRegistry(ok_provider), repair_only=True)
    assert repair_svc.execute_interface("adj_factor", "2026-12-25", input_by="codex_automation")["status"] == "success"
    assert not is_resolved(db_repair)

    # 2. empty 结果不关闭旧可重试错误。
    db_empty = tmp_path / "empty.db"
    seed(db_empty, retryable=1)
    empty_provider = _FakeProvider(
        {"get_adj_factor"},
        {"get_adj_factor": DataResult(data=[], source="tushare:adj_factor", fetched_at="2026-12-26T23:00:00+08:00")},
    )
    empty_svc = IngestService(str(db_empty), registry=_FakeRegistry(empty_provider))
    assert empty_svc.execute_interface("adj_factor", "2026-12-25", input_by="USER")["status"] == "empty"
    assert not is_resolved(db_empty)

    # 3. retryable=0（非可重试错误）不被自动关闭。
    db_nonretry = tmp_path / "nonretry.db"
    seed(db_nonretry, retryable=0)
    nonretry_svc = IngestService(str(db_nonretry), registry=_FakeRegistry(ok_provider))
    assert nonretry_svc.execute_interface("adj_factor", "2026-12-25", input_by="USER")["status"] == "success"
    assert not is_resolved(db_nonretry)

    # 4. execute_stage 成功后同样关闭同日旧可重试错误，与 execute_interface 对称。
    db_stage = tmp_path / "stage.db"
    seed(db_stage, retryable=1)
    stage_svc = IngestService(str(db_stage), registry=_FakeRegistry(ok_provider))
    monkeypatch.setattr(stage_svc, "_interfaces_for_stage", lambda st: [stage_svc._interface_meta("adj_factor")])
    stage_res = stage_svc.execute_stage("post_core", "2026-12-25", input_by="USER")
    assert stage_res["runs"][0]["status"] == "success"
    assert is_resolved(db_stage)

def test_success_closes_only_failures_before_request(tmp_path, monkeypatch):
    db_path = str(tmp_path / "test.db")
    day = "2026-04-02"
    provider = _FakeProvider({"get_block_trade"}, {"get_block_trade": DataResult(None, "fake", error="network timeout")})
    failing = IngestService(db_path, registry=_FakeRegistry(provider))
    failing.execute_interface("block_trade", day, input_by="test")
    service = IngestService(db_path, registry=_FakeRegistry(provider))
    newer = []

    def interleaved(*args, **kwargs):
        newer.append(failing.execute_interface("block_trade", day, input_by="test")["run"]["run_id"])
        return DataResult([{"trade_date": day}], "fake")

    monkeypatch.setattr(service, "_call_registered_interface", interleaved)
    assert service.execute_interface("block_trade", day, input_by="test")["status"] == "success"
    errors = service.inspect(day)["errors"]
    assert len(errors) == 2
    assert [e["run_id"] for e in errors if e["resolved_at"] is None] == newer
