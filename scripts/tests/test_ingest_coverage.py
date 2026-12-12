from db.connection import get_db
from db.migrate import migrate
from services.ingest_service import IngestService

DAY = "2025-12-08"


def test_no_runs_calendar_and_missing_evidence(tmp_path):
    path = tmp_path / "audit.db"
    svc = IngestService(str(path))

    def health(name="daily_basic"):
        return svc.health_summary(end_date=DAY, days=1, interface_name=name)

    assert health()["total_runs"] is None
    assert not path.exists()
    path.touch()
    assert health()["status_label"] == "未核验"
    with get_db(path) as c:
        migrate(c)
    assert health()["status_label"] == "未核验"
    with get_db(path) as c:
        c.execute("INSERT INTO trade_calendar(date,is_open) VALUES (?,0)", (DAY,))
    assert health()["status_label"] == "休市"
    with get_db(path) as c:
        c.execute("UPDATE trade_calendar SET is_open=1")
    assert health()["status_label"] == "未执行"
    assert health()["failure_rate"] is None
    with get_db(path) as c:
        c.execute("""INSERT INTO ingest_runs
            (run_id,interface_name,provider,stage,biz_date,target_date,params_json,status,started_at,triggered_by)
            VALUES ('one','daily_basic','test','post_core',?,?,'{}','success',?,'cli')""",(DAY, DAY, DAY))
    assert health()["coverage"]["issues"][0]["reason"] == "缺原始回包"
    with get_db(path) as c:
        c.execute("UPDATE ingest_runs SET status='failed'")
    assert health()["status_label"] == "采集失败"
    with get_db(path) as c:
        c.execute("UPDATE ingest_runs SET status='partial'")
    assert health()["status_label"] == "部分完成"
    assert health()["coverage"]["issues"][0]["reason"] == "缺原始回包"


def test_payload_integrity_and_retained_value(tmp_path):
    path = tmp_path / "health.db"
    svc = IngestService(str(path))
    with get_db(path) as c:
        migrate(c)
        c.execute("INSERT INTO trade_calendar(date,is_open) VALUES (?,1)", (DAY,))
        c.execute("""INSERT INTO ingest_runs
            (run_id,interface_name,provider,stage,biz_date,target_date,params_json,status,row_count,started_at,triggered_by)
            VALUES ('one','margin_detail','test','post_extended',?,?,'{}','success',1,?,'cli')""",(DAY, DAY, DAY))

    def state():
        return svc.health_summary(end_date=DAY, days=1, interface_name='margin_detail')["coverage"]
    with get_db(path) as c:
        import json, hashlib
        data = dict(biz_date=DAY, interface_name='margin_detail', provider='test', rows=[{}], summary=dict(row_count=1))
        raw = json.dumps(data)
        c.execute("""INSERT INTO raw_interface_payloads
            (interface_name,provider,stage,biz_date,target_date,raw_table,dedupe_key,payload_json,payload_hash,
            row_count,status,params_json) VALUES ('margin_detail','test','post_extended',?,?,'test','one',?,?,1,'success','{}')""",
            (DAY, DAY, raw, hashlib.sha256(raw.encode()).hexdigest()))
    assert state()["verified"] == 1
    with get_db(path) as c:
        c.execute("UPDATE ingest_runs SET status='empty',row_count=0")
    assert '保留' in state()['issues'][0]['reason']
    with get_db(path) as c:
        c.execute("UPDATE ingest_runs SET status='partial',row_count=1")
    assert '保留' in state()['issues'][0]['reason']
    with get_db(path) as c:
        c.execute("UPDATE raw_interface_payloads SET payload_hash='bad'")
    assert state()["verified"] == 0
    assert state()["issues"][0]["reason"] == "原始回包校验失败"
    with get_db(path) as c:
        c.execute("UPDATE ingest_runs SET target_date='2025-12-09'")
    assert state()['issues'][0]['reason'] == '运行日期错位'
