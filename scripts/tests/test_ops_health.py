"""不访问本机调度、真实行情或业务库。"""
from contextlib import closing
from datetime import datetime
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from api.routes.ingest import router
from db.connection import get_db, get_readonly_connection
from db.migrate import migrate
from ingest import operations as ops
from providers.base import DataResult
from services.ingest_service import IngestService
from tools.ops_health import main

DAY = "2026-12-11"
NOW = datetime(2026, 12, 11, 20, 41, tzinfo=ops.TZ)
JOBS = [dict(name="today-post", check="一致", state="空闲", exit_code=2)]
STEPS = [dict(name="market", exit_code=0, batch_start=DAY+" 20:00:05"),
         dict(name="chinext_weights", exit_code=2, batch_start=DAY+" 20:00:05")]


class Registry:
    def __init__(self):
        self.calls = []
        self.providers = [self]
        self.rows = [{"trade_date": "20261211", "ts_code": "600000.SH", "adj_factor": 1}]

    def supports(self, name):
        return True

    def call(self, name, day):
        self.calls.append((name, day))
        return DataResult(self.rows, "test:adj_factor")


@pytest.fixture
def service(tmp_path, monkeypatch):
    path = tmp_path / "test.db"
    monkeypatch.setattr(ops, "jobs", lambda **kw: JOBS)
    monkeypatch.setattr(ops, "post_steps", lambda day: STEPS)
    monkeypatch.setattr(ops, "clock", lambda: NOW)
    monkeypatch.setattr(ops, "SAFE", {"adj_factor"})
    with get_db(path) as c:
        migrate(c)
        c.execute("INSERT INTO trade_calendar(date,is_open) VALUES (?,1)", (DAY,))
        c.execute("""INSERT INTO ingest_runs(run_id,interface_name,provider,stage,biz_date,target_date,
            params_json,status,started_at,finished_at,triggered_by)
            VALUES ('initial','daily_basic','test','post_core',?,?,'{}','empty',?,?,'system')""",
                  (DAY, DAY, DAY + 'T20:10:00', DAY + 'T20:11:00'))
    return IngestService(str(path), Registry(), repair_only=True)


def failure(service, message="timeout", retryable=1):
    with get_db(service.db_path) as c:
        c.execute("UPDATE ingest_runs SET status='failed',interface_name='adj_factor'")
        c.execute("""INSERT INTO ingest_errors(run_id,interface_name,stage,biz_date,error_type,error_message,retryable)
                  VALUES ('initial','adj_factor','post_core',?,'provider',?,?)""", (DAY, message, retryable))


def test_read_only_routes_and_no_creation(tmp_path, monkeypatch, service):
    from db import connection
    path = tmp_path / "absent.db"
    monkeypatch.setattr(connection, "_DEFAULT_DB_PATH", path)
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as c:
        assert c.get("/api/ingest/operations?date=bad").status_code == 422
        assert c.post("/api/ingest/operations?date=" + DAY).status_code == 405
        assert c.get("/api/ingest/operations?date=" + DAY).json()["coverage"] is None
        assert not path.exists()
        monkeypatch.setattr(connection, "_DEFAULT_DB_PATH", service.db_path)
        data = c.get("/api/ingest/operations?date=" + DAY).json()
        assert data["coverage"]["expected"] > 0 and data["jobs"] == JOBS
    with pytest.raises(SystemExit):
        main(["--date", DAY, "--repair"])


@pytest.mark.parametrize("failed", [True, False])
def test_repair_rechecks_payload_and_never_repeats(service, failed):
    if failed:
        failure(service)
    assert not service.registry.calls
    result = ops.repair(DAY, "codex_automation", service)
    assert result["attempts"] == [dict(name="adj_factor", status="success", row_count=1, verified=True)]
    assert result["after"]["repairs"][0]["status"] == "success"
    assert not ops.repair(DAY, "USER", service)["attempts"]
    assert service.registry.calls == [("get_adj_factor", DAY)]
    with closing(get_readonly_connection(service.db_path)) as c:
        if failed:
            assert c.execute("SELECT resolved_at FROM ingest_errors WHERE run_id='initial'").fetchone()[0]
        assert c.execute("SELECT input_by FROM ingest_runs WHERE interface_name='adj_factor'").fetchall()[-1][0] == "codex_automation"


@pytest.mark.parametrize("message,retry", [("权限不足 timeout", 1), ("bad data", 1), ("timeout", 0)])
def test_denied_or_validation_is_not_retryable(service, message, retry):
    failure(service, message, retry)
    assert not ops.repair(DAY, "USER", service)["attempts"]
    assert not service.registry.calls


@pytest.mark.parametrize("condition", ["holiday", "missing_calendar", "other_date", "early", "late",
                                       "running", "partial", "empty", "post_active", "missing_exit"])
def test_repair_fails_closed(service, monkeypatch, condition):
    with get_db(service.db_path) as c:
        if condition == "holiday":
            c.execute("UPDATE trade_calendar SET is_open=0")
        if condition == "missing_calendar":
            c.execute("DELETE FROM trade_calendar")
        if condition in ("partial", "running", "empty"):
            c.execute("UPDATE ingest_runs SET status=?,interface_name='adj_factor'", (condition,))
    if condition in ("early", "late", "other_date"):
        monkeypatch.setattr(ops, "clock", lambda: {"early": NOW.replace(minute=39), "late": NOW.replace(hour=22),
                                                  "other_date": NOW.replace(day=12)}[condition])
    if condition == "post_active":
        monkeypatch.setattr(ops, "jobs", lambda **kw: [{**JOBS[0], "state": "运行中"}])
    if condition == "missing_exit":
        monkeypatch.setattr(ops, "post_steps", lambda day: STEPS[:1])
    assert not ops.repair(DAY, "USER", service)["attempts"]
    assert not service.registry.calls


def test_bad_payload_date_and_preexisting_response(service):
    service.registry.rows[0]["trade_date"] = "20261210"
    attempt, = ops.repair(DAY, "USER", service)["attempts"]
    assert not attempt["verified"] and attempt["status"] == "failed"
    assert not ops.repair(DAY, "USER", service)["attempts"]
    with closing(get_readonly_connection(service.db_path)) as c:
        assert not c.execute("SELECT 1 FROM raw_interface_payloads").fetchall()


def test_racing_payload_protected(service, monkeypatch):
    def arrive(name, day):
        normal = IngestService(service.db_path, Registry())
        normal.registry.rows[0]["adj_factor"] = 2
        normal.execute_interface("adj_factor", day)
        return DataResult(service.registry.rows, "test:adj_factor")

    monkeypatch.setattr(service.registry, "call", arrive)
    assert not ops.repair(DAY, "USER", service)["attempts"][0]["verified"]
    with closing(get_readonly_connection(service.db_path)) as c:
        row, = c.execute("SELECT payload_json FROM raw_interface_payloads").fetchall()
        assert json.loads(row[0])["rows"][0]["adj_factor"] == 2


def test_only_latest_dated_batch(tmp_path):
    log = tmp_path / "log"
    start = f"===== {DAY} 20:00:05 today post start =====\n"
    log.write_text(start + f"[post] date={DAY} step=market exit=0\n[post] date={DAY} step=chinext_weights exit=2\n")
    assert ops.post_steps(DAY, log) == STEPS
    with log.open("a") as out:
        out.write(start + "[post] date=2026-12-10 step=market exit=0\n")
    assert not ops.post_steps(DAY, log)


def test_late_start_clears_previous_markers(tmp_path):
    log = tmp_path / "log"
    log.write_text(f"===== {DAY} 20:00:05 today post start =====\n[post] date={DAY} step=market exit=0\n"
                   f"[post] date={DAY} step=chinext_weights exit=0\n===== {DAY} 21:00:01 today post start =====\n")
    assert not ops.post_steps(DAY, log)


@pytest.mark.parametrize("stamp", ["19:59:59", "20:00:04", "21:01:00", "invalid"])
def test_must_bind_ingest_to_current_batch(service, stamp):
    with get_db(service.db_path) as c:
        c.execute("UPDATE ingest_runs SET started_at=?", (DAY + "T" + stamp,))
    assert ops.repair(DAY, "USER", service)["status"] == "blocked"
    assert not service.registry.calls


def test_projection_repair_keeps_raw_without_half_written_facts(service, monkeypatch):
    monkeypatch.setattr(ops, "SAFE", {"limit_cpt_list"})
    service.registry.rows = [{"trade_date": DAY, "name": "甲"}]
    with get_db(service.db_path) as conn:
        conn.execute("""CREATE TRIGGER fail BEFORE INSERT ON fact_entities
                        BEGIN SELECT RAISE(ABORT, 'private-detail'); END""")
    run = service.execute_interface("limit_cpt_list", DAY, input_by="test")["run"]
    assert run["status"] == "partial" and run["row_count"] == 1
    assert run["snapshot_ids"] == [] and run["entity_count"] == 0
    assert not ops.verify_attempt(service.db_path, DAY, run)
    with closing(get_readonly_connection(service.db_path)) as conn:
        assert conn.execute("SELECT row_count FROM raw_interface_payloads").fetchone()[0] == 1
        assert not conn.execute("SELECT 1 FROM market_fact_snapshots").fetchall()
        assert not conn.execute("SELECT 1 FROM fact_entities").fetchall()
        assert not conn.execute("SELECT 1 FROM ingest_runs WHERE status='running'").fetchall()
    with pytest.raises(ops.Blocked):
        service.execute_interface("limit_cpt_list", DAY, input_by="test")
    assert len(service.registry.calls) == 1


def test_derived_failure_retains_receipt_without_false_success(service, monkeypatch):
    import sqlite3

    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError("unavailable")
    monkeypatch.setattr(service, "_derive_snapshots", unavailable)
    failure(service)
    result = ops.repair(DAY, "USER", service)
    assert result["attempts"][0]["status"] == "partial" and not result["attempts"][0]["verified"]
    with closing(get_readonly_connection(service.db_path)) as conn:
        assert conn.execute("SELECT count(*) FROM raw_interface_payloads").fetchone()[0] == 1
        assert not conn.execute("SELECT 1 FROM ingest_runs WHERE status='running'").fetchall()
        assert conn.execute("SELECT resolved_at FROM ingest_errors").fetchone()[0] is None


def test_prior_deny_cannot_be_hidden_by_recent_timeout(service):
    failure(service, "权限不足")
    with get_db(service.db_path) as c:
        c.execute("""INSERT INTO ingest_runs(run_id,interface_name,provider,stage,biz_date,target_date,
                    params_json,status,started_at,finished_at,triggered_by)
                    SELECT 'recent',interface_name,provider,stage,biz_date,target_date,params_json,
                    status,started_at,finished_at,triggered_by FROM ingest_runs""")
        c.execute("""INSERT INTO ingest_errors(run_id,interface_name,stage,biz_date,error_type,error_message)
                     VALUES ('recent','adj_factor','post_core',?,'provider','timeout')""", (DAY,))
    assert not ops.repair(DAY, "USER", service)["attempts"]
    assert not service.registry.calls


def test_diagnostics_hide_provider_secrets_and_keep_last_success(service):
    failure(service, "token=private timeout")
    with get_db(service.db_path) as c:
        c.execute("""INSERT INTO ingest_runs(run_id,interface_name,provider,stage,biz_date,target_date,
                 params_json,status,started_at,finished_at,triggered_by,row_count)
                 VALUES ('old','adj_factor','test','post_core','2026-12-10','2026-12-10',
                 '{}','success','2026-12-10T20:11:00','2026-12-10T20:12:00','system',3)""")
    view = ops.overview(DAY, service.db_path)
    issue = next(i for i in view["coverage"]["issues"] if i["interface"] == "adj_factor")
    assert issue["last_success"] == "2026-12-10T20:12:00"
    assert issue["success_date"] == "2026-12-10"
    assert "权限" in issue["detail"] and "private" not in json.dumps(view)


def test_recheck_before_start_does_not_race_already_running(service, monkeypatch):
    def changed(*args, **kwargs):
        with get_db(service.db_path) as c:
            c.execute("UPDATE ingest_runs SET status='running',finished_at=NULL")
        return JOBS

    monkeypatch.setattr(ops, "jobs", changed)
    with pytest.raises(ops.Blocked):
        service.execute_interface("adj_factor", DAY, input_by="USER")
    assert not service.registry.calls


def test_cli_preview_and_guarded_write(service, monkeypatch, capsys):
    from db import connection
    import main as entry
    monkeypatch.setattr(connection, "_DEFAULT_DB_PATH", service.db_path)
    monkeypatch.setattr(entry, "load_config", lambda: {})
    monkeypatch.setattr(entry, "setup_providers", lambda config: service.registry)
    monkeypatch.setattr(service.registry, "initialize_all", lambda: None, raising=False)
    assert main(["--date", DAY]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert not preview["repairs"] and not service.registry.calls
    args = ["--date", DAY, "--repair", "--input-by", "codex_automation"]
    # 其余接口仍有缺口，整体不能声称成功。
    assert main(args) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["attempts"][0]["verified"] and result["status"] == "partial"
    assert main(args) == 2
    assert not json.loads(capsys.readouterr().out)["attempts"]
    assert len(service.registry.calls) == 1


def test_interleaved_running_batch_cannot_overwrite(service, monkeypatch):
    def arrive(name, day):
        with get_db(service.db_path) as conn:
            conn.execute("UPDATE ingest_runs SET status='running' WHERE run_id='initial'")
        return DataResult(service.registry.rows, "test:adj_factor")
    monkeypatch.setattr(service.registry, "call", arrive)
    result = ops.repair(DAY, "USER", service)
    assert result["attempts"][0]["status"] == "failed"
    with closing(get_readonly_connection(service.db_path)) as c:
        assert not c.execute("SELECT 1 FROM raw_interface_payloads").fetchall()


@pytest.mark.parametrize("name", ["adj_factor", "regulatory_suspend"])
@pytest.mark.parametrize("bad", [
    {"trade_date": "20261210"}, {"trade_date": None}, {"ts_code": None}, {"ts_code": "invalid"},
])
def test_health_rejects_unverified_market_rows_without_repair(service, name, bad):
    registry = Registry()
    row = dict(ts_code="600000.SH", trade_date=DAY)
    if name == "adj_factor":
        row.update(adj_factor=1)
    else:
        row.update(suspend_type="S", suspend_timing=None)
    registry.rows = [row, {**row, "ts_code": "000001.SZ", **bad}]
    normal = IngestService(service.db_path, registry)
    run = normal.execute_interface(name, DAY, triggered_by="system", input_by="test")
    assert run["status"] == "success"  # 外层回执、条数和哈希都一致。
    health = normal.health_summary(end_date=DAY, days=1, interface_name=name)["coverage"]
    assert health["verified"] == 0
    assert health["issues"][0]["reason"] == "原始回包校验失败"
    view = ops.overview(DAY, service.db_path)
    issue = next(i for i in view["coverage"]["issues"] if i["interface"] == name)
    assert issue["reason"] == "原始回包校验失败" and issue["hold"]
    assert not ops.verify_attempt(service.db_path, DAY, run["run"])
    if name == "adj_factor":
        assert not ops.repair(DAY, "test", service)["attempts"]
        assert not service.registry.calls


@pytest.mark.parametrize("latest_id, expected", [(1, 0), (2, 1)])
def test_health_uses_last_write_before_payload_id(service, latest_id, expected):
    # 不同去重键可共存。同键更新保留原 ID，只刷新写入时间。
    registry = Registry()
    normal = IngestService(service.db_path, registry)
    normal.execute_interface("adj_factor", DAY, triggered_by="system", input_by="test")
    with get_db(service.db_path) as c:
        c.execute("""INSERT INTO raw_interface_payloads
            (interface_name,provider,stage,biz_date,target_date,raw_table,dedupe_key,
             payload_json,payload_hash,row_count,status,params_json,inserted_at)
            SELECT interface_name,provider,stage,biz_date,target_date,raw_table,'another',
             payload_json,payload_hash,row_count,status,params_json,'2026-12-11 12:00:00'
            FROM raw_interface_payloads WHERE interface_name='adj_factor'""")
        c.execute("""UPDATE raw_interface_payloads SET payload_hash='corrupt',inserted_at=?
            WHERE interface_name='adj_factor' AND dedupe_key!='another'""",
                  ("2026-12-11 12:01:00" if latest_id == 1 else "2026-12-11 12:00:00",))
    coverage = normal.health_summary(end_date=DAY, days=1, interface_name="adj_factor")["coverage"]
    assert coverage["verified"] == expected
    if expected == 0:
        assert coverage["issues"][0]["reason"] == "原始回包校验失败"


@pytest.mark.parametrize("target", ["2026-12-10", None])
@pytest.mark.parametrize("second_write,verified", [
    ("2026-12-11 11:59:59", 1),
    ("2026-12-11 12:00:00", 0),
    ("2026-12-11 12:00:01", 0),
])
def test_health_checks_target_only_after_ranking(service, target, second_write, verified):
    normal = IngestService(service.db_path, Registry())
    run = normal.execute_interface("adj_factor", DAY, triggered_by="system", input_by="test")
    assert run["status"] == "success"
    with get_db(service.db_path) as conn:
        conn.execute("UPDATE raw_interface_payloads SET inserted_at='2026-12-11 12:00:00'")
        conn.execute("""INSERT INTO raw_interface_payloads
            (interface_name,provider,stage,biz_date,target_date,raw_table,dedupe_key,
             payload_json,payload_hash,row_count,status,params_json,inserted_at)
            SELECT interface_name,provider,stage,biz_date,?,raw_table,'other',
             payload_json,payload_hash,row_count,status,params_json,?
            FROM raw_interface_payloads WHERE interface_name='adj_factor'""", (target, second_write))

    health = normal.health_summary(end_date=DAY, days=1, interface_name="adj_factor")
    assert health["coverage"]["verified"] == verified
    if verified:
        assert health["status_label"] == "稳定"
        return

    assert health["status_label"] == "部分完成"
    assert health["coverage"]["issues"][0]["reason"] == "原始回包校验失败"
    issue = next(i for i in ops.overview(DAY, service.db_path)["coverage"]["issues"]
                 if i["interface"] == "adj_factor")
    assert issue["reason"] == "原始回包校验失败" and issue["hold"]
    assert not ops.verify_attempt(service.db_path, DAY, run["run"])
    assert not ops.repair(DAY, "test", service)["attempts"]
    assert not service.registry.calls
