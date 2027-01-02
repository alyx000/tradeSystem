import hashlib
import json

import pytest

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
        data = dict(biz_date=DAY, interface_name='margin_detail', provider='test', rows=[dict(trade_date=DAY)], summary=dict(row_count=1))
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


@pytest.mark.parametrize("name,rows", [
    ("block_trade", [{"trade_date": DAY}, {"trade_date": "20251205"}]),
    ("daily_info", [{"trade_date": DAY}, {}]),
    ("top_inst", [{"trade_date": None}]),
    ("moneyflow_ind_dc", [{"name": "A"}]),
    ("stock_st", [None]),
    ("margin_detail", [{"trade_date": "2025-12-09"}]),
    ("margin", [{"trade_date": "20251209", "requested_date": DAY}]),
    ("margin", [{"trade_date": DAY, "requested_date": "20251205"}]),
    ("margin", [{"trade_date": "20250229", "requested_date": DAY}]),
    ("research_report_list", [{"date": "2025-12-05", "trade_date": DAY}]),
])
def test_daily_payload_rejects_each_unverified_row(name, rows):
    assert _status(name, rows) is None


@pytest.mark.parametrize("name,rows", [
    ("block_trade", [{"trade_date": DAY}, {"trade_date": "20251208"}]),
    ("margin", [{"trade_date": "20251205", "requested_date": DAY}]),
    ("margin", [{"trade_date": DAY}]),
    ("research_report_list", [{"date": DAY}]),
    ("disclosure_date", [{"end_date": "20250930"}]),
    ("stk_shock", [{"trade_date": "20251201"}]),
])
def test_daily_payload_preserves_date_policies(name, rows):
    assert _status(name, rows) == ("success", len(rows), "test")


def _status(name, rows, state="success"):
    from ingest.coverage import _payload_status
    from ingest.registry import get_interface

    data = dict(biz_date=DAY, interface_name=name, provider="test", rows=rows, summary=dict(row_count=len(rows)))
    raw = json.dumps(data)
    return _payload_status((DAY, get_interface(name)["stage"], name, state, len(rows), "test",
                            raw, hashlib.sha256(raw.encode()).hexdigest()))


def test_invalid_day_excluded_from_health_without_rewriting_receipt(tmp_path):
    path = tmp_path / "health.db"
    service = IngestService(str(path))
    with get_db(path) as conn:
        migrate(conn)
        conn.execute("INSERT INTO trade_calendar(date,is_open) VALUES (?,1)", (DAY,))
        conn.execute("""INSERT INTO ingest_runs
            (run_id,interface_name,provider,stage,biz_date,target_date,params_json,status,row_count,started_at,triggered_by)
            VALUES ('one','block_trade','test','post_extended',?,?,'{}','success',2,?,'system')""", (DAY, DAY, DAY))
        data = dict(biz_date=DAY, interface_name="block_trade", provider="test", summary=dict(row_count=2),
                    rows=[{"trade_date": DAY}, {"trade_date": "20251205"}])
        raw = json.dumps(data)
        conn.execute("""INSERT INTO raw_interface_payloads
            (interface_name,provider,stage,biz_date,target_date,raw_table,dedupe_key,payload_json,payload_hash,
             row_count,status,params_json) VALUES ('block_trade','test','post_extended',?,?,'test','one',?,?,2,'success','{}')""",
            (DAY, DAY, raw, hashlib.sha256(raw.encode()).hexdigest()))
    before = path.read_bytes()
    health = service.health_summary(end_date=DAY, days=1, interface_name="block_trade")
    assert health["coverage"]["verified"] == 0
    assert health["coverage"]["issues"][0]["reason"] == "原始回包校验失败"
    assert health["total_failures"] == 0 and path.read_bytes() == before
    assert _status("block_trade", [], "empty") == ("empty", 0, "test")
    assert _status("margin_detail", [{"trade_date": DAY}], "partial") == ("partial", 1, "test")
