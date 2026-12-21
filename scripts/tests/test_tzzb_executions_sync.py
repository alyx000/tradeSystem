"""TZZB 成交流水适配层、清算费用补写、跨源去重与复盘提醒单元测试。"""
from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import sqlite3
import threading

import pytest

from db import queries
from db.connection import get_connection
from db.migrate import migrate
from services.broker_executions import import_executions, normalize_rows, parse_file
from services.broker_executions.models import RawRow
from services.broker_executions.parser import TZZB_SCHEMA_VERSION, detect_format
from scripts.automations.tzzb_executions_sync import (
    build_daily_review_todo,
    fetch_tzzb_bundle,
    maybe_push_reminder,
    render_todo_markdown,
)


def _write_tzzb_snapshot(
    tmp_path: Path,
    name: str,
    records: list[dict],
    *,
    encoding: str = "utf-8",
) -> Path:
    doc = {
        "schema_version": TZZB_SCHEMA_VERSION,
        "fetched_at": "2026-12-09T21:35:00+08:00",
        "fund_key": "59318038",
        "last_sync_time": "2026-12-09 21:06:16",
        "start_date": "2026-12-01",
        "end_date": "2026-12-09",
        "records": records,
    }
    path = tmp_path / name
    path.write_bytes(json.dumps(doc, ensure_ascii=False, indent=2).encode(encoding))
    return path


@pytest.fixture
def db_conn(tmp_path: Path) -> sqlite3.Connection:
    conn = get_connection(tmp_path / "test.db")
    migrate(conn)
    return conn


def test_parse_tzzb_json_utf8_and_utf16_and_filters_non_trade(tmp_path: Path) -> None:
    records = [
        {
            "accountType": "1",
            "stockCode": "688508",
            "stockName": "芯朋微",
            "entryPrice": "86.7700",
            "entryCost": "23861.7500",
            "entryCount": "275",
            "entryMoney": "23861.7500",
            "entryDate": "2026-09-07",
            "opName": "卖出",
            "transferFee": "17.1700",
            "commission": "3.7100",
            "feeTotal": "17.1700",
            "remark": "",
        },
        {
            "accountType": "1",
            "stockCode": "",
            "stockName": "",
            "entryPrice": "0",
            "entryCount": "0",
            "entryMoney": "10000.00",
            "entryDate": "2026-09-07",
            "opName": "银证转账",
            "feeTotal": "0.0",
        },
    ]
    for enc, fname in (("utf-8", "sample_utf8.json"), ("utf-16", "sample_utf16.json")):
        snap = _write_tzzb_snapshot(tmp_path, fname, records, encoding=enc)
        assert detect_format(snap) == "tzzb-json"
        rows, meta = parse_file(snap)
        assert meta["source_format"] == "tzzb-json"
        assert meta["skipped_non_trade"] == 1
        assert len(rows) == 1
        assert rows[0].payload["stockCode"] == "688508"


def test_normalize_rejects_invalid_calendar_date_and_fractional_shares() -> None:
    bad_date = RawRow(
        row_index=1,
        payload={
            "stockCode": "688508",
            "stockName": "芯朋微",
            "entryPrice": "10.00",
            "entryCount": "100",
            "entryMoney": "1000.00",
            "entryDate": "2026-02-31",
            "opName": "买入",
            "feeTotal": "0.0",
        },
    )
    bad_shares = RawRow(
        row_index=2,
        payload={
            "stockCode": "688508",
            "stockName": "芯朋微",
            "entryPrice": "10.00",
            "entryCount": "100.9",
            "entryMoney": "1009.00",
            "entryDate": "2026-02-28",
            "opName": "买入",
            "feeTotal": "0.0",
        },
    )
    norm, errs = normalize_rows([bad_date, bad_shares], source_format="tzzb-json")
    assert len(norm) == 0
    assert [e.reason for e in errs] == ["invalid_date", "invalid_shares"]


def test_normalize_tzzb_uses_fee_total_only_and_handles_equal_splits(tmp_path: Path) -> None:
    snap = _write_tzzb_snapshot(
        tmp_path,
        "splits.json",
        [
            {
                "stockCode": "688508",
                "stockName": "芯朋微",
                "entryPrice": "86.7700",
                "entryCount": "275",
                "entryMoney": "23861.7500",
                "entryDate": "2026-09-07",
                "opName": "卖出",
                "transferFee": "17.1700",
                "commission": "3.7100",
                "feeTotal": "17.1700",
            },
            {
                "stockCode": "688825",
                "stockName": "长鑫科技",
                "entryPrice": "39.750",
                "entryCount": "200",
                "entryMoney": "7950.0",
                "entryDate": "2026-12-09",
                "opName": "买入",
                "transferFee": "0.0",
                "commission": "0",
                "feeTotal": "0.0",
            },
            {
                "stockCode": "688825",
                "stockName": "长鑫科技",
                "entryPrice": "39.750",
                "entryCount": "200",
                "entryMoney": "7950.0",
                "entryDate": "2026-12-09",
                "opName": "买入",
                "transferFee": "0.0",
                "commission": "0",
                "feeTotal": "0.0",
            },
        ],
    )
    raw_rows, meta = parse_file(snap)
    norm, errs = normalize_rows(
        raw_rows,
        account_id="default",
        input_by="tzzb_mcp",
        source_file=str(snap),
        source_format=meta["source_format"],
    )
    assert not errs
    assert len(norm) == 3

    sell_row = norm[0]
    assert sell_row.total_fees == pytest.approx(17.17)
    assert sell_row.other_fees == pytest.approx(17.17)
    assert sell_row.commission == 0.0
    assert sell_row.transfer_fee == 0.0
    assert sell_row.net_amount == pytest.approx(23861.75 - 17.17)
    assert sell_row.broker_trade_no == "TZZB:1"

    assert norm[1].broker_trade_no == "TZZB:1"
    assert norm[2].broker_trade_no == "TZZB:2"
    assert "tzzb_fee_pending=1" in (norm[1].notes or "")


def test_import_tzzb_t0_to_t1_fee_settlement_precision_and_conflict(
    db_conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    archive_root = tmp_path / "imports"
    report_root = tmp_path / "reports"

    # 测试 0 -> 0.005 亚分精度也能触发受控补费，且已作废行不会被补费
    t0_records = [
        {
            "stockCode": "688535",
            "stockName": "华海诚科",
            "entryPrice": "107.310",
            "entryCount": "200",
            "entryMoney": "21462.0",
            "entryDate": "2026-12-09",
            "opName": "买入",
            "feeTotal": "0.0",
        },
    ]
    snap_t0 = _write_tzzb_snapshot(tmp_path, "t0.json", t0_records)
    raw0, meta0 = parse_file(snap_t0)
    norm0, errs0 = normalize_rows(raw0, source_file=str(snap_t0), source_format=meta0["source_format"])
    assert not errs0

    rep0 = import_executions(
        db_conn,
        norm0,
        source_file=str(snap_t0),
        source_format=meta0["source_format"],
        input_by="launchd",
        account_id="default",
        report_root=report_root,
        archive_root=archive_root,
        enforce_strict_thesis=True,
        allow_orphan_buy=True,
    )
    assert len(rep0.inserted) == 1

    # T+1：0 -> 0.005 亚分清算费用也能正常补写
    t1_records = [dict(t0_records[0], feeTotal="0.0050", transferFee="0.0050")]
    snap_t1 = _write_tzzb_snapshot(tmp_path, "t1.json", t1_records)
    raw1, meta1 = parse_file(snap_t1)
    norm1, _ = normalize_rows(raw1, source_file=str(snap_t1), source_format=meta1["source_format"])
    rep1 = import_executions(
        db_conn,
        norm1,
        source_file=str(snap_t1),
        source_format=meta1["source_format"],
        input_by="launchd",
        account_id="default",
        report_root=report_root,
        archive_root=archive_root,
        enforce_strict_thesis=True,
        allow_orphan_buy=True,
    )
    assert len(rep1.updated) == 1
    assert len(rep1.conflicts) == 0

    row = db_conn.execute(
        "SELECT total_fees, net_amount, notes FROM broker_executions WHERE stock_code='688535'"
    ).fetchone()
    assert row["total_fees"] == pytest.approx(0.005)
    assert row["net_amount"] == pytest.approx(-(21462.0 + 0.005))
    assert "settled_run=" in (row["notes"] or "")

    # 非零费用再次变动必须进入 conflicts 保护老值
    t2_records = [dict(t0_records[0], feeTotal="5.2100")]
    snap_t2 = _write_tzzb_snapshot(tmp_path, "t2.json", t2_records)
    raw2, meta2 = parse_file(snap_t2)
    norm2, _ = normalize_rows(raw2, source_file=str(snap_t2), source_format=meta2["source_format"])
    rep2 = import_executions(
        db_conn,
        norm2,
        source_file=str(snap_t2),
        source_format=meta2["source_format"],
        input_by="launchd",
        account_id="default",
        report_root=report_root,
        archive_root=archive_root,
        enforce_strict_thesis=True,
        allow_orphan_buy=True,
    )
    assert len(rep2.updated) == 0
    assert len(rep2.conflicts) == 1


def test_equal_split_reordering_does_not_double_settle_fees(
    db_conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    """Codex 严重 #2 回归：两笔等量拆单返回顺序反转时禁止自动补费，防止两笔都计费。"""
    base = {
        "stockCode": "688825",
        "stockName": "长鑫科技",
        "entryPrice": "39.750",
        "entryCount": "100",
        "entryMoney": "3975.0",
        "entryDate": "2026-12-09",
        "opName": "买入",
    }
    snap1 = _write_tzzb_snapshot(
        tmp_path, "order1.json", [dict(base, feeTotal="0.0"), dict(base, feeTotal="5.00")],
    )
    raw1, meta1 = parse_file(snap1)
    norm1, _ = normalize_rows(raw1, source_file=str(snap1), source_format=meta1["source_format"])
    rep1 = import_executions(
        db_conn, norm1, source_file=str(snap1), source_format=meta1["source_format"],
        input_by="launchd", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    assert len(rep1.inserted) == 2

    # 顺序反转 [5.00, 0.0]
    snap2 = _write_tzzb_snapshot(
        tmp_path, "order2.json", [dict(base, feeTotal="5.00"), dict(base, feeTotal="0.0")],
    )
    raw2, meta2 = parse_file(snap2)
    norm2, _ = normalize_rows(raw2, source_file=str(snap2), source_format=meta2["source_format"])
    rep2 = import_executions(
        db_conn, norm2, source_file=str(snap2), source_format=meta2["source_format"],
        input_by="launchd", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    assert len(rep2.updated) == 0
    assert len(rep2.conflicts) == 2
    fees = sorted(
        r["total_fees"]
        for r in db_conn.execute("SELECT total_fees FROM broker_executions WHERE COALESCE(is_void,0)=0").fetchall()
    )
    assert fees == [0.0, 5.0]


def test_cross_source_quota_bidirectional_and_ambiguity(
    db_conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    """Codex 严重 #1 回归：跨源 1:1 配额消耗、反向 TSV 精确替代与拆单/汇总歧义拦截。"""
    # Case A: TSV 已有 1 笔 100 股，TZZB 返回 2 笔 100 股 -> 跳过 1 笔、入库 1 笔
    queries.insert_broker_execution(
        db_conn,
        account_id="default",
        biz_date="2026-09-09",
        exec_time="09:34:35",
        stock_code_raw="601869",
        stock_code="601869",
        stock_name="长飞光纤",
        market="SH",
        direction="buy",
        direction_raw="买入",
        shares=100,
        price=447.0,
        amount=44700.0,
        net_amount=-44705.45,
        balance_after=100,
        total_fees=5.45,
        broker_contract_no="C1",
        broker_trade_no="T1",
        raw_payload_json="{}",
        source_file="old.tsv",
        source_format="tsv-gbk",
        input_by="alyx",
        import_run_id="r0",
    )
    # Case B: TSV 已有 1 笔 200 股汇总，TZZB 返回 2 笔 100 股拆单 -> 标 conflict 不双记
    queries.insert_broker_execution(
        db_conn,
        account_id="default",
        biz_date="2026-09-09",
        exec_time="10:00:00",
        stock_code_raw="688508",
        stock_code="688508",
        stock_name="芯朋微",
        market="SH",
        direction="buy",
        direction_raw="买入",
        shares=200,
        price=80.0,
        amount=16000.0,
        net_amount=-16005.0,
        balance_after=200,
        total_fees=5.0,
        broker_contract_no="C2",
        broker_trade_no="T2",
        raw_payload_json="{}",
        source_file="old.tsv",
        source_format="tsv-gbk",
        input_by="alyx",
        import_run_id="r0",
    )
    db_conn.commit()

    snap = _write_tzzb_snapshot(
        tmp_path,
        "cross.json",
        [
            {"stockCode": "601869", "stockName": "长飞光纤", "entryPrice": "447.0", "entryCount": "100", "entryMoney": "44700.0", "entryDate": "2026-09-09", "opName": "买入", "feeTotal": "5.45"},
            {"stockCode": "601869", "stockName": "长飞光纤", "entryPrice": "447.0", "entryCount": "100", "entryMoney": "44700.0", "entryDate": "2026-09-09", "opName": "买入", "feeTotal": "5.45"},
            {"stockCode": "688508", "stockName": "芯朋微", "entryPrice": "80.0", "entryCount": "100", "entryMoney": "8000.0", "entryDate": "2026-09-09", "opName": "买入", "feeTotal": "2.50"},
            {"stockCode": "688508", "stockName": "芯朋微", "entryPrice": "80.0", "entryCount": "100", "entryMoney": "8000.0", "entryDate": "2026-09-09", "opName": "买入", "feeTotal": "2.50"},
        ],
    )
    raw, meta = parse_file(snap)
    norm, _ = normalize_rows(raw, source_file=str(snap), source_format=meta["source_format"])
    rep = import_executions(
        db_conn, norm, source_file=str(snap), source_format=meta["source_format"],
        input_by="launchd", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    assert len(rep.skipped) == 1
    assert len(rep.inserted) == 1
    assert len(rep.conflicts) == 2

    # Case C: 先导 TZZB 两笔 100 股，后导无 exec_time 的 TSV 1 笔 100 股 -> 仅精确作废 1 条 TZZB，保留另 1 条
    snap_c = _write_tzzb_snapshot(
        tmp_path,
        "tzzb_first.json",
        [
            {"stockCode": "300750", "stockName": "宁德时代", "entryPrice": "200.0", "entryCount": "100", "entryMoney": "20000.0", "entryDate": "2026-12-09", "opName": "买入", "feeTotal": "5.0"},
            {"stockCode": "300750", "stockName": "宁德时代", "entryPrice": "200.0", "entryCount": "100", "entryMoney": "20000.0", "entryDate": "2026-12-09", "opName": "买入", "feeTotal": "5.0"},
        ],
    )
    rc, mc = parse_file(snap_c)
    nc, _ = normalize_rows(rc, source_file=str(snap_c), source_format=mc["source_format"])
    import_executions(
        db_conn, nc, source_file=str(snap_c), source_format=mc["source_format"],
        input_by="launchd", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    tsv_row = RawRow(
        row_index=1,
        payload={
            "成交日期": "20261209",
            "成交时间": "",
            "证券代码": "300750",
            "证券名称": "宁德时代",
            "操作": "买入",
            "成交数量": "100",
            "成交均价": "200.0",
            "成交金额": "20000.0",
            "股票余额": "100",
            "合同编号": "C99",
            "成交编号": "T99",
            "净佣金": "5.0",
            "发生金额": "-20005.0",
        },
    )
    ntsv, errs = normalize_rows([tsv_row], source_file="late.tsv", source_format="tsv-gbk")
    assert not errs
    rep_tsv = import_executions(
        db_conn, ntsv, source_file="late.tsv", source_format="tsv-gbk",
        input_by="broker_export", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    assert len(rep_tsv.inserted) == 1
    assert rep_tsv.voided_execution_rows == 1
    active_300750 = db_conn.execute(
        "SELECT source_format FROM broker_executions WHERE stock_code='300750' AND COALESCE(is_void,0)=0 ORDER BY source_format"
    ).fetchall()
    assert [r["source_format"] for r in active_300750] == ["tsv-gbk", "tzzb-json"]


def test_fetch_tzzb_multi_account_guard_and_pagination_errors() -> None:
    """Codex 严重 #3 + 分页完整性回归：多账户未指定 fund_key 必须拒收；分页异常不能报 ok。"""
    def _multi_acct_query(tool: str, arguments: dict) -> dict:
        if tool == "promptAccountSelection":
            return {
                "fund_key": [
                    {"id": "11111", "name": "A", "param": "fundKey", "lastSyncTime": "2026-12-09 21:00:00"},
                    {"id": "22222", "name": "B", "param": "fundKey", "lastSyncTime": "2026-12-09 21:00:00"},
                ],
                "rzrq_fund_key": [],
                "manual_id": [],
                "fund_id": [],
                "cust_id": [],
            }
        raise AssertionError("should not query history when accounts are ambiguous")

    res_ambig = fetch_tzzb_bundle(date(2026, 12, 1), date(2026, 12, 9), query_fn=_multi_acct_query)
    assert res_ambig["status"] == "ambiguous_multiple_accounts"

    def _bad_page_query(tool: str, arguments: dict) -> dict:
        if tool == "promptAccountSelection":
            return {
                "fund_key": [{"id": "59318038", "name": "A", "param": "fundKey", "lastSyncTime": "2026-12-09 21:00:00"}],
                "rzrq_fund_key": [],
                "manual_id": [],
                "fund_id": [],
                "cust_id": [],
            }
        if tool == "queryMoneyHistory":
            return {
                "page": arguments["page"],
                "maxPage": "999",
                "list": [{"stockCode": f"600{int(arguments['page']):03d}"}],
            }
        return {}

    res_trunc = fetch_tzzb_bundle(date(2026, 12, 1), date(2026, 12, 9), query_fn=_bad_page_query)
    assert res_trunc["status"] == "pagination_truncated"


def test_todo_positions_failure_and_closed_orphan_exclusion(tmp_path: Path) -> None:
    """持仓查询失败不得误报实盘零持仓；窗口内买后已全卖清仓的孤儿买单不再列待开仓。"""
    db_path = tmp_path / "trade.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.execute("INSERT OR REPLACE INTO trade_calendar (date, is_open) VALUES ('2026-12-08', 1)")
    conn.execute("INSERT OR REPLACE INTO trade_calendar (date, is_open) VALUES ('2026-12-09', 1)")
    conn.execute(
        "INSERT INTO holdings (stock_code, stock_name, shares, status, input_by) VALUES ('688535', '华海诚科', 200, 'active', 'test')"
    )
    # 买入后次日全卖出，窗口内净买入=0
    queries.insert_broker_execution(
        conn, account_id="default", biz_date="2026-12-08", stock_code_raw="000062", stock_code="000062",
        stock_name="深圳华强", market="SZ", direction="buy", direction_raw="买入",
        shares=900, price=26.86, amount=24174.0, net_amount=-24179.0, total_fees=5.0,
        broker_trade_no="TZZB:1", raw_payload_json="{}", source_file="a.json",
        source_format="tzzb-json", input_by="launchd", import_run_id="r1",
    )
    queries.insert_broker_execution(
        conn, account_id="default", biz_date="2026-12-09", stock_code_raw="000062", stock_code="000062",
        stock_name="深圳华强", market="SZ", direction="sell", direction_raw="卖出",
        shares=900, price=28.76, amount=25884.0, net_amount=25866.0, total_fees=18.0,
        broker_trade_no="TZZB:1", raw_payload_json="{}", source_file="a.json",
        source_format="tzzb-json", input_by="launchd", import_run_id="r1",
    )
    conn.commit()
    conn.close()

    bundle_failed_pos = {
        "fund_key": "59318038",
        "last_sync_time": "2026-12-09 21:06:16",
        "positions_status": "source_failed",
        "positions": {},
        "day_profit": {},
    }
    todo = build_daily_review_todo(
        as_of=date(2026, 12, 9), account_id="default", bundle=bundle_failed_pos, db_path=db_path,
    )
    assert todo["positions_status"] == "source_failed"
    assert todo["live_holding_count"] is None
    assert todo["reconciliation_diffs"] == []
    # 持仓接口失败时保守保留待补开仓，避免把「先卖旧仓、后新买」误判为已清仓
    assert len(todo["pending_thesis_open"]) == 1

    # 当持仓接口健康且明确显示当前未持有时，窗口内买后已全卖的孤儿买单才被排除
    bundle_ok_empty = {
        "fund_key": "59318038",
        "last_sync_time": "2026-12-09 21:06:16",
        "positions_status": "ok",
        "positions": {"totalAsset": "100000", "positionRatio": "0.0", "holdings": []},
        "day_profit": {},
    }
    todo_ok = build_daily_review_todo(
        as_of=date(2026, 12, 9), account_id="default", bundle=bundle_ok_empty, db_path=db_path,
    )
    assert todo_ok["pending_thesis_open"] == []


def test_reminder_privacy_redaction_and_concurrent_lock(tmp_path: Path) -> None:
    """Codex 严重 #4 + 并发双发回归：钉钉正文不可反推总资产/不含原思路自由文本；并发只发一次。"""
    db_path = tmp_path / "trade.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.execute("INSERT OR REPLACE INTO trade_calendar (date, is_open) VALUES ('2026-12-08', 1)")
    conn.execute("INSERT OR REPLACE INTO trade_calendar (date, is_open) VALUES ('2026-12-09', 1)")
    queries.insert_broker_execution(
        conn, account_id="default", biz_date="2026-12-09", stock_code_raw="688535", stock_code="688535",
        stock_name="华海诚科", market="SH", direction="buy", direction_raw="买入",
        shares=200, price=107.31, amount=21462.0, net_amount=-21462.0, total_fees=0.0,
        broker_trade_no="TZZB:1", raw_payload_json="{}", source_file="t0.json",
        source_format="tzzb-json", input_by="launchd", import_run_id="r1",
    )
    conn.execute(
        """
        INSERT INTO trade_thesis (
            stock_code, stock_name, account_id, opened_at, closed_at, status,
            entry_reason, failure_condition, trade_mode, market_region, sector,
            planned_position_pct, input_by
        ) VALUES (
            '000062', '深圳华强', 'default', '2026-12-08', '2026-12-09', 'closed',
            'SENSITIVE_SECRET_TOKEN_999 账户笔记', '破5日线', 'dip', 'a-share', '电子', 0.15, 'USER'
        )
        """
    )
    conn.commit()
    conn.close()

    bundle = {
        "fund_key": "59318038",
        "last_sync_time": "2026-12-09 21:06:16",
        "positions_status": "ok",
        "positions": {
            "totalAsset": "161926.7500",
            "positionRatio": "0.4374",
            "holdings": [
                {"stockCode": "688535", "stockName": "华海诚科", "holdQuantity": "200", "holdDays": "1", "currentPrice": "107.12"},
            ],
        },
        "day_profit": {
            "profitlossCode": {
                "columns": ["market", "profitloss_rate", "code", "name", "profitloss", "type"],
                "rows": [["2", -0.002, "688535", "华海诚科", -42.55, "stock"]],
            }
        },
    }
    todo = build_daily_review_todo(
        as_of=date(2026, 12, 9), account_id="default", bundle=bundle, db_path=db_path,
    )
    assert len(todo["pending_thesis_open"]) == 1
    assert len(todo["pending_thesis_review"]) == 1

    sent_messages: list[tuple[str, str]] = []
    send_lock = threading.Lock()
    barrier = threading.Barrier(2)

    class _FakePusher:
        def send_markdown(self, title: str, content: str) -> bool:
            with send_lock:
                sent_messages.append((title, content))
            return True

    results: list[dict] = []

    def _worker() -> None:
        barrier.wait(timeout=3)
        results.append(maybe_push_reminder(todo, out_dir=tmp_path, pusher=_FakePusher()))

    threads = [threading.Thread(target=_worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(sent_messages) == 1
    assert sorted(r["reason"] for r in results) == ["duplicate_fingerprint", "sent"]

    # 直接断言实际发送给钉钉的正文不包含任何可反推总资产的数字或原思路自由文本
    _, pushed_body = sent_messages[0]
    assert "华海诚科（688535）" in pushed_body
    assert "深圳华强（000062）" in pushed_body
    for forbidden in ("59318038", "161926", "107.31", "200 股", "13.3%", "43.7%", "-42.55", "SENSITIVE_SECRET_TOKEN_999"):
        assert forbidden not in pushed_body, f"敏感信息泄漏到钉钉正文: {forbidden}"

    # 本地完整版仍保留分析所需明细
    local_md = render_todo_markdown(todo, redact_money=False)
    assert "107.31" in local_md
    assert "SENSITIVE_SECRET_TOKEN_999" in local_md

    # A -> B -> A 指纹变化后回到 A，不应再次重复发送 A
    todo_b = dict(todo, pending_thesis_review=[])
    r_b = maybe_push_reminder(todo_b, out_dir=tmp_path, pusher=_FakePusher())
    assert r_b["pushed"] is True
    r_a_again = maybe_push_reminder(todo, out_dir=tmp_path, pusher=_FakePusher())
    assert r_a_again["pushed"] is False
    assert r_a_again["reason"] == "duplicate_fingerprint"
    assert len(sent_messages) == 2


def test_round2_cross_source_rerun_fee_match_account_binding_and_dup_page(
    db_conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    """Codex 第 2 轮回归：连续跨源重跑不漏单、异费精准替代、跨批次账户绑定、重复页拦截。"""
    # 1. 连续跨源重跑：TSV1(100) -> TZZB2(2x100) -> TSV2(100) -> TZZB3(3x100) => 精确 3 笔有效
    queries.insert_broker_execution(
        db_conn, account_id="default", biz_date="2026-12-09", exec_time="09:30:01",
        stock_code_raw="600206", stock_code="600206", stock_name="有研新材", market="SH",
        direction="buy", direction_raw="买入", shares=100, price=42.0, amount=4200.0,
        net_amount=-4205.0, balance_after=100, total_fees=5.0,
        broker_contract_no="C1", broker_trade_no="T1", raw_payload_json="{}",
        source_file="tsv1.tsv", source_format="tsv-gbk", input_by="alyx", import_run_id="r1",
    )
    db_conn.commit()
    item_42 = {"stockCode": "600206", "stockName": "有研新材", "entryPrice": "42.0", "entryCount": "100", "entryMoney": "4200.0", "entryDate": "2026-12-09", "opName": "买入", "feeTotal": "5.0"}
    s2 = _write_tzzb_snapshot(tmp_path, "s2.json", [item_42, item_42])
    r2, m2 = parse_file(s2)
    n2, _ = normalize_rows(r2, source_file=str(s2), source_format=m2["source_format"])
    import_executions(
        db_conn, n2, source_file=str(s2), source_format=m2["source_format"],
        input_by="launchd", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    tsv2 = RawRow(1, {
        "成交日期": "20261209", "成交时间": "09:35:00", "证券代码": "600206", "证券名称": "有研新材",
        "操作": "买入", "成交数量": "100", "成交均价": "42.0", "成交金额": "4200.0", "股票余额": "200",
        "合同编号": "C2", "成交编号": "T2", "净佣金": "5.0", "发生金额": "-4205.0",
    })
    ntsv2, _ = normalize_rows([tsv2], source_file="tsv2.tsv", source_format="tsv-gbk")
    import_executions(
        db_conn, ntsv2, source_file="tsv2.tsv", source_format="tsv-gbk",
        input_by="broker_export", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    s3 = _write_tzzb_snapshot(tmp_path, "s3.json", [item_42, item_42, item_42])
    r3, m3 = parse_file(s3)
    n3, _ = normalize_rows(r3, source_file=str(s3), source_format=m3["source_format"])
    rep3 = import_executions(
        db_conn, n3, source_file=str(s3), source_format=m3["source_format"],
        input_by="launchd", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    assert len(rep3.inserted) == 1
    active_cnt = db_conn.execute(
        "SELECT COUNT(*) FROM broker_executions WHERE stock_code='600206' AND COALESCE(is_void,0)=0"
    ).fetchone()[0]
    assert active_cnt == 3

    # 2. 异费精准替代：TZZB 1元 + 5元，TSV 补录 5元 -> 精确作废 5元行，有效总费仍为 6元
    sfee = _write_tzzb_snapshot(
        tmp_path, "sfee.json",
        [
            {"stockCode": "688535", "stockName": "华海诚科", "entryPrice": "100.0", "entryCount": "100", "entryMoney": "10000.0", "entryDate": "2026-12-09", "opName": "买入", "feeTotal": "1.0"},
            {"stockCode": "688535", "stockName": "华海诚科", "entryPrice": "100.0", "entryCount": "100", "entryMoney": "10000.0", "entryDate": "2026-12-09", "opName": "买入", "feeTotal": "5.0"},
        ],
    )
    rf, mf = parse_file(sfee)
    nf, _ = normalize_rows(rf, source_file=str(sfee), source_format=mf["source_format"])
    import_executions(
        db_conn, nf, source_file=str(sfee), source_format=mf["source_format"],
        input_by="launchd", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    tsv_fee5 = RawRow(1, {
        "成交日期": "20261209", "成交时间": "10:00:00", "证券代码": "688535", "证券名称": "华海诚科",
        "操作": "买入", "成交数量": "100", "成交均价": "100.0", "成交金额": "10000.0", "股票余额": "200",
        "合同编号": "CF5", "成交编号": "TF5", "净佣金": "5.0", "发生金额": "-10005.0",
    })
    nf5, _ = normalize_rows([tsv_fee5], source_file="fee5.tsv", source_format="tsv-gbk")
    import_executions(
        db_conn, nf5, source_file="fee5.tsv", source_format="tsv-gbk",
        input_by="broker_export", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    total_fee_sum = db_conn.execute(
        "SELECT SUM(total_fees) FROM broker_executions WHERE stock_code='688535' AND COALESCE(is_void,0)=0"
    ).fetchone()[0]
    assert total_fee_sum == pytest.approx(6.0)

    # 3. 跨批次账户绑定：default 已绑定 59318038，换另一 fund_key 99999999 必须整批拒收
    other_acct = tmp_path / "other_acct.json"
    other_acct.write_text(
        json.dumps({
            "schema_version": TZZB_SCHEMA_VERSION,
            "fetched_at": "2026-12-09T22:00:00+08:00",
            "fund_key": "99999999",
            "records": [item_42],
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    ro, mo = parse_file(other_acct)
    no, _ = normalize_rows(ro, source_file=str(other_acct), source_format=mo["source_format"])
    rep_other = import_executions(
        db_conn, no, source_file=str(other_acct), source_format=mo["source_format"],
        input_by="launchd", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    assert len(rep_other.inserted) == 0
    assert any("account_fund_key_mismatch" in e.reason for e in rep_other.errors)

    # 4. 分页重复页与 maxPage=0 非空均拦截
    def _dup_page_query(tool: str, arguments: dict) -> dict:
        if tool == "promptAccountSelection":
            return {
                "fund_key": [{"id": "59318038", "name": "A", "param": "fundKey", "lastSyncTime": "2026-12-09 21:00:00"}],
                "rzrq_fund_key": [], "manual_id": [], "fund_id": [], "cust_id": [],
            }
        if tool == "queryMoneyHistory":
            return {"page": arguments["page"], "maxPage": "2", "list": [item_42]}
        return {}

    res_dup = fetch_tzzb_bundle(date(2026, 12, 1), date(2026, 12, 9), query_fn=_dup_page_query)
    assert res_dup["status"] == "pagination_duplicate_page"


def _import_price_sample(conn, tmp_path, name, trades, *, dry_run=False):
    records = [
        {
            "stockCode": "000001", "stockName": "测试股", "opName": "卖出",
            "entryDate": "2026-12-02", "entryPrice": price, "entryCount": str(shares),
            "entryMoney": f"{float(price) * shares:.4f}", "feeTotal": str(fees),
        }
        for price, shares, fees in trades
    ]
    path = _write_tzzb_snapshot(tmp_path, name, records)
    raw, meta = parse_file(path)
    rows, errors = normalize_rows(raw, source_file=str(path), source_format=meta["source_format"])
    assert not errors and len(rows) == len(records)
    return import_executions(
        conn, rows, source_file=str(path), source_format=meta["source_format"],
        input_by="test", account_id="default", dry_run=dry_run,
        report_root=tmp_path / "reports", archive_root=tmp_path / "archives",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )


@pytest.mark.parametrize("first, second, expected_voids", [
    ("10.0000", "10.0000", 0),
    ("10.0002", "10.0002", 0),
    ("10.0000", "10.0002", 0),
    ("10.0001", "10.0001", 2),
    ("10.00009", "10.00011", 2),
])
def test_tzzb_price_slot_guards_split_replacement(db_conn, tmp_path, first, second, expected_voids):
    pending = [(first, 100, 0), (second, 200, 0)]
    settled = [("10.0001", 300, 1)]
    assert len(_import_price_sample(db_conn, tmp_path, "pending.json", pending).inserted) == 2
    db_conn.execute("UPDATE broker_executions SET thesis_id = 17")
    db_conn.commit()

    preview = _import_price_sample(db_conn, tmp_path, "preview.json", settled, dry_run=True)
    assert preview.voided_execution_rows == expected_voids
    assert db_conn.execute("SELECT COUNT(*) FROM broker_executions WHERE is_void = 0").fetchone()[0] == 2
    applied = _import_price_sample(db_conn, tmp_path, "settled.json", settled)
    assert applied.voided_execution_rows == expected_voids
    again = _import_price_sample(db_conn, tmp_path, "again.json", settled)
    assert not again.inserted and again.voided_execution_rows == 0
    rows = db_conn.execute("SELECT is_void, thesis_id FROM broker_executions ORDER BY id").fetchall()
    assert len(rows) == 3 and sum(row["is_void"] for row in rows) == expected_voids
    assert rows[-1]["is_void"] == 0 and rows[-1]["thesis_id"] == (17 if expected_voids else None)


def test_tzzb_price_slot_keeps_adjacent_fee_buckets_unique(db_conn, tmp_path):
    pending = [("10.0000", 100, 0), ("10.0001", 100, 0)]
    assert len(_import_price_sample(db_conn, tmp_path, "pending.json", pending).inserted) == 2
    result = _import_price_sample(db_conn, tmp_path, "fees.json", [("10.0001", 100, 1)])
    assert len(result.updated) == 1 and not result.conflicts
    rows = db_conn.execute("SELECT total_fees FROM broker_executions ORDER BY price").fetchall()
    assert [row[0] for row in rows] == [0, 1]


def test_tzzb_price_slot_excludes_neighbor_from_thesis_inheritance(db_conn, tmp_path):
    pending = [("10.0001", 100, 0), ("10.0001", 200, 0), ("10.0002", 400, 0)]
    assert len(_import_price_sample(db_conn, tmp_path, "pending.json", pending).inserted) == 3
    db_conn.execute("UPDATE broker_executions SET thesis_id = CASE shares WHEN 400 THEN 23 ELSE 17 END")
    db_conn.commit()
    result = _import_price_sample(db_conn, tmp_path, "settled.json", [("10.0001", 300, 1)])
    assert result.voided_execution_rows == 2
    active = db_conn.execute("SELECT shares, thesis_id FROM broker_executions WHERE is_void = 0 ORDER BY shares")
    assert [tuple(row) for row in active] == [(300, 17), (400, 23)]


def test_tzzb_pending_splits_superseded_by_settled_aggregate(
    db_conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    """T+0 未清算拆单（139+61）在 T+1 合并为已清算汇总单（200）时受控作废并继承唯一 thesis_id。"""
    split_1 = {
        "stockCode": "688030",
        "stockName": "山石网科",
        "entryPrice": "20.290",
        "entryCount": "139",
        "entryMoney": "2820.31",
        "entryDate": "2026-12-18",
        "opName": "卖出",
        "feeTotal": "0.00",
    }
    split_2 = dict(split_1, entryCount="61", entryMoney="1237.69")
    agg_settled = dict(split_1, entryCount="200", entryMoney="4058.00", feeTotal="7.07")

    snap_t0 = _write_tzzb_snapshot(tmp_path, "t0_splits.json", [split_1, split_2])
    r0, m0 = parse_file(snap_t0)
    n0, _ = normalize_rows(r0, source_file=str(snap_t0), source_format=m0["source_format"])
    rep0 = import_executions(
        db_conn, n0, source_file=str(snap_t0), source_format=m0["source_format"],
        input_by="launchd", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    assert len(rep0.inserted) == 2
    db_conn.execute("UPDATE broker_executions SET thesis_id = 72 WHERE stock_code = '688030'")
    db_conn.commit()

    # dry-run 必须预演报告作废 2 行且完整回滚
    snap_t1 = _write_tzzb_snapshot(tmp_path, "t1_agg.json", [agg_settled])
    r1, m1 = parse_file(snap_t1)
    n1, _ = normalize_rows(r1, source_file=str(snap_t1), source_format=m1["source_format"])
    rep_dry = import_executions(
        db_conn, n1, source_file=str(snap_t1), source_format=m1["source_format"],
        input_by="USER", account_id="default", dry_run=True,
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    assert rep_dry.voided_execution_rows == 2
    active_after_dry = db_conn.execute(
        "SELECT COUNT(*) FROM broker_executions WHERE stock_code='688030' AND COALESCE(is_void,0)=0"
    ).fetchone()[0]
    assert active_after_dry == 2

    # 实写：插入 200 汇总单，作废 139/61 拆单，继承 thesis_id=72
    n1_real, _ = normalize_rows(r1, source_file=str(snap_t1), source_format=m1["source_format"])
    rep_real = import_executions(
        db_conn, n1_real, source_file=str(snap_t1), source_format=m1["source_format"],
        input_by="USER", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    assert len(rep_real.inserted) == 1
    assert rep_real.voided_execution_rows == 2
    active_rows = db_conn.execute(
        "SELECT shares, total_fees, thesis_id FROM broker_executions WHERE stock_code='688030' AND COALESCE(is_void,0)=0"
    ).fetchall()
    assert [(r["shares"], r["total_fees"], r["thesis_id"]) for r in active_rows] == [(200, 7.07, 72)]
    voided_reasons = [
        r["void_reason"]
        for r in db_conn.execute(
            "SELECT void_reason FROM broker_executions WHERE stock_code='688030' AND COALESCE(is_void,0)=1"
        ).fetchall()
    ]
    assert voided_reasons == ["superseded_by_tzzb_settled_aggregate"] * 2

    # 重复导入完全幂等
    n1_again, _ = normalize_rows(r1, source_file=str(snap_t1), source_format=m1["source_format"])
    rep_again = import_executions(
        db_conn, n1_again, source_file=str(snap_t1), source_format=m1["source_format"],
        input_by="USER", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    assert len(rep_again.inserted) == 0
    assert rep_again.voided_execution_rows == 0


def test_tzzb_existing_settled_aggregate_reconciles_old_splits_and_guards(
    db_conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    """已并存的 T+0 拆单 + T+1 汇总单重导时可补作废并继承 thesis_id；异常边界一律拒作废。"""
    base = {
        "stockCode": "688030",
        "stockName": "山石网科",
        "entryPrice": "20.290",
        "entryDate": "2026-12-18",
        "opName": "卖出",
    }
    split_1 = dict(base, entryCount="139", entryMoney="2820.31", feeTotal="0.00")
    split_2 = dict(base, entryCount="61", entryMoney="1237.69", feeTotal="0.00")
    agg = dict(base, entryCount="200", entryMoney="4058.00", feeTotal="7.07")

    # 模拟旧版 importer 已将 139、61、200 全部写入且 200.thesis_id IS NULL
    snap_old_all = _write_tzzb_snapshot(tmp_path, "all_three.json", [split_1, split_2, agg])
    ro, mo = parse_file(snap_old_all)
    no, _ = normalize_rows(ro, source_file=str(snap_old_all), source_format=mo["source_format"])
    rep_old = import_executions(
        db_conn, no, source_file=str(snap_old_all), source_format=mo["source_format"],
        input_by="USER", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    # 拆单仍出现在同一批内 -> 必须拒绝作废
    assert len(rep_old.inserted) == 3
    assert rep_old.voided_execution_rows == 0
    db_conn.execute("UPDATE broker_executions SET thesis_id = 72 WHERE shares IN (139, 61)")
    db_conn.commit()

    # 仅包含已清算汇总单的快照重导：dry-run 必须回滚作废与 thesis_id 继承
    snap_agg = _write_tzzb_snapshot(tmp_path, "agg_only.json", [agg])
    ra, ma = parse_file(snap_agg)
    na_dry, _ = normalize_rows(ra, source_file=str(snap_agg), source_format=ma["source_format"])
    rep_dry = import_executions(
        db_conn, na_dry, source_file=str(snap_agg), source_format=ma["source_format"],
        input_by="USER", account_id="default", dry_run=True,
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    assert rep_dry.voided_execution_rows == 2
    assert db_conn.execute(
        "SELECT COUNT(*) FROM broker_executions WHERE stock_code='688030' AND COALESCE(is_void,0)=0"
    ).fetchone()[0] == 3
    assert db_conn.execute(
        "SELECT thesis_id FROM broker_executions WHERE stock_code='688030' AND shares=200"
    ).fetchone()[0] is None

    # 仅包含已清算汇总单的快照实写重导 -> 补作废 139/61 并为 200 继承 thesis_id=72
    na, _ = normalize_rows(ra, source_file=str(snap_agg), source_format=ma["source_format"])
    rep_fix = import_executions(
        db_conn, na, source_file=str(snap_agg), source_format=ma["source_format"],
        input_by="USER", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    assert len(rep_fix.skipped) == 1
    assert rep_fix.voided_execution_rows == 2
    active = db_conn.execute(
        "SELECT shares, total_fees, thesis_id FROM broker_executions WHERE stock_code='688030' AND COALESCE(is_void,0)=0"
    ).fetchall()
    assert [(r["shares"], r["total_fees"], r["thesis_id"]) for r in active] == [(200, 7.07, 72)]


def test_tzzb_split_supersede_refuses_mismatch_extra_pending_and_conflicting_thesis(
    db_conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    """负向边界：股数不等、额外 pending/非 pending、双 settled、现有 thesis_id 不被覆盖、冲突时跳过 open thesis 自动绑定。"""
    base = {
        "stockCode": "688111",
        "stockName": "测试股A",
        "entryPrice": "10.000",
        "entryDate": "2026-12-18",
        "opName": "卖出",
    }
    # Case 1: 139 + 60 != 200 -> 不作废
    snap1 = _write_tzzb_snapshot(
        tmp_path, "mismatch.json",
        [dict(base, entryCount="139", entryMoney="1390", feeTotal="0"),
         dict(base, entryCount="60", entryMoney="600", feeTotal="0")],
    )
    r1, m1 = parse_file(snap1)
    n1, _ = normalize_rows(r1, source_file=str(snap1), source_format=m1["source_format"])
    import_executions(
        db_conn, n1, source_file=str(snap1), source_format=m1["source_format"],
        input_by="launchd", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    snap1_agg = _write_tzzb_snapshot(
        tmp_path, "mismatch_agg.json",
        [dict(base, entryCount="200", entryMoney="2000", feeTotal="5.0")],
    )
    r1a, m1a = parse_file(snap1_agg)
    n1a, _ = normalize_rows(r1a, source_file=str(snap1_agg), source_format=m1a["source_format"])
    rep1 = import_executions(
        db_conn, n1a, source_file=str(snap1_agg), source_format=m1a["source_format"],
        input_by="USER", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    assert rep1.voided_execution_rows == 0

    # Case 2: 股数相等但拆分行 thesis_id 冲突 (11 vs 12)，且存在 open trade_thesis -> 作废拆单但汇总单 thesis_id 仍保持 NULL
    base2 = dict(base, stockCode="688222", stockName="测试股B")
    db_conn.execute(
        """
        INSERT INTO trade_thesis (
            stock_code, stock_name, account_id, opened_at, status,
            entry_reason, failure_condition, trade_mode, market_region,
            sector, planned_position_pct, input_by
        ) VALUES ('688222', '测试股B', 'default', '2026-12-18', 'open',
                  'reason', 'fail', 'trend', 'a-share', '半导体', 0.1, 'USER')
        """
    )
    db_conn.commit()
    snap2 = _write_tzzb_snapshot(
        tmp_path, "conflict_thesis.json",
        [dict(base2, entryCount="100", entryMoney="1000", feeTotal="0"),
         dict(base2, entryCount="50", entryMoney="500", feeTotal="0")],
    )
    r2, m2 = parse_file(snap2)
    n2, _ = normalize_rows(r2, source_file=str(snap2), source_format=m2["source_format"])
    import_executions(
        db_conn, n2, source_file=str(snap2), source_format=m2["source_format"],
        input_by="launchd", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    ids = [
        r[0]
        for r in db_conn.execute(
            "SELECT id FROM broker_executions WHERE stock_code='688222' ORDER BY id ASC"
        ).fetchall()
    ]
    db_conn.execute("UPDATE broker_executions SET thesis_id = 11 WHERE id = ?", (ids[0],))
    db_conn.execute("UPDATE broker_executions SET thesis_id = 12 WHERE id = ?", (ids[1],))
    db_conn.commit()
    snap2_agg = _write_tzzb_snapshot(
        tmp_path, "conflict_thesis_agg.json",
        [dict(base2, entryCount="150", entryMoney="1500", feeTotal="5.0")],
    )
    r2a, m2a = parse_file(snap2_agg)
    n2a, _ = normalize_rows(r2a, source_file=str(snap2_agg), source_format=m2a["source_format"])
    rep2 = import_executions(
        db_conn, n2a, source_file=str(snap2_agg), source_format=m2a["source_format"],
        input_by="USER", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    assert rep2.voided_execution_rows == 2
    row_agg = db_conn.execute(
        "SELECT shares, thesis_id FROM broker_executions WHERE stock_code='688222' AND COALESCE(is_void,0)=0"
    ).fetchone()
    assert (row_agg["shares"], row_agg["thesis_id"]) == (150, None)

    # Case 3: 同槽位多出 1 笔 pending (100+100+50) -> 拒作废；同批出现 2 笔 settled 汇总候选 -> 拒作废
    base3 = dict(base, stockCode="688333", stockName="测试股C")
    snap3 = _write_tzzb_snapshot(
        tmp_path, "extra_pending.json",
        [dict(base3, entryCount="100", entryMoney="1000", feeTotal="0"),
         dict(base3, entryCount="100", entryMoney="1000", feeTotal="0"),
         dict(base3, entryCount="50", entryMoney="500", feeTotal="0")],
    )
    r3, m3 = parse_file(snap3)
    n3, _ = normalize_rows(r3, source_file=str(snap3), source_format=m3["source_format"])
    import_executions(
        db_conn, n3, source_file=str(snap3), source_format=m3["source_format"],
        input_by="launchd", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    snap3_two_settled = _write_tzzb_snapshot(
        tmp_path, "two_settled.json",
        [dict(base3, entryCount="200", entryMoney="2000", feeTotal="5.0"),
         dict(base3, entryCount="50", entryMoney="500", feeTotal="2.0")],
    )
    r3s, m3s = parse_file(snap3_two_settled)
    n3s, _ = normalize_rows(r3s, source_file=str(snap3_two_settled), source_format=m3s["source_format"])
    rep3 = import_executions(
        db_conn, n3s, source_file=str(snap3_two_settled), source_format=m3s["source_format"],
        input_by="USER", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    assert rep3.voided_execution_rows == 0

    # Case 4: 重导已并存汇总单且已有非空 thesis_id=99 -> 不覆盖原 thesis_id，仍补作废拆单
    base4 = dict(base, stockCode="688444", stockName="测试股D")
    snap4_all = _write_tzzb_snapshot(
        tmp_path, "keep_thesis_all.json",
        [dict(base4, entryCount="100", entryMoney="1000", feeTotal="0"),
         dict(base4, entryCount="50", entryMoney="500", feeTotal="0"),
         dict(base4, entryCount="150", entryMoney="1500", feeTotal="5.0")],
    )
    r4, m4 = parse_file(snap4_all)
    n4, _ = normalize_rows(r4, source_file=str(snap4_all), source_format=m4["source_format"])
    import_executions(
        db_conn, n4, source_file=str(snap4_all), source_format=m4["source_format"],
        input_by="launchd", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    db_conn.execute("UPDATE broker_executions SET thesis_id = 72 WHERE stock_code='688444' AND shares IN (100, 50)")
    db_conn.execute("UPDATE broker_executions SET thesis_id = 99 WHERE stock_code='688444' AND shares = 150")
    db_conn.commit()
    snap4_agg = _write_tzzb_snapshot(
        tmp_path, "keep_thesis_agg.json",
        [dict(base4, entryCount="150", entryMoney="1500", feeTotal="5.0")],
    )
    r4a, m4a = parse_file(snap4_agg)
    n4a, _ = normalize_rows(r4a, source_file=str(snap4_agg), source_format=m4a["source_format"])
    rep4 = import_executions(
        db_conn, n4a, source_file=str(snap4_agg), source_format=m4a["source_format"],
        input_by="USER", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    assert rep4.voided_execution_rows == 2
    row4 = db_conn.execute(
        "SELECT thesis_id FROM broker_executions WHERE stock_code='688444' AND COALESCE(is_void,0)=0"
    ).fetchone()
    assert row4["thesis_id"] == 99

    # Case 5: 仅有 1 笔 pending 拆单时（len < 2）不触发拆单替代
    base5 = dict(base, stockCode="688555", stockName="测试股E")
    snap5 = _write_tzzb_snapshot(
        tmp_path, "single_pending.json",
        [dict(base5, entryCount="100", entryMoney="1000", feeTotal="0")],
    )
    r5, m5 = parse_file(snap5)
    n5, _ = normalize_rows(r5, source_file=str(snap5), source_format=m5["source_format"])
    import_executions(
        db_conn, n5, source_file=str(snap5), source_format=m5["source_format"],
        input_by="launchd", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    snap5_agg = _write_tzzb_snapshot(
        tmp_path, "single_pending_agg.json",
        [dict(base5, entryCount="100", entryMoney="1000", feeTotal="5.0")],
    )
    r5a, m5a = parse_file(snap5_agg)
    n5a, _ = normalize_rows(r5a, source_file=str(snap5_agg), source_format=m5a["source_format"])
    rep5 = import_executions(
        db_conn, n5a, source_file=str(snap5_agg), source_format=m5a["source_format"],
        input_by="USER", account_id="default",
        report_root=tmp_path / "r", archive_root=tmp_path / "a",
        enforce_strict_thesis=True, allow_orphan_buy=True,
    )
    assert rep5.voided_execution_rows == 0
    assert len(rep5.updated) == 1
