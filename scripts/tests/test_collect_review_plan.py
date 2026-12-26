"""review-and-plan 采集脚本龙虎榜 1 日/3 日对齐与去重单元测试。"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pandas as pd

_SCRIPT_PATH = (
    Path(__file__).resolve().parents[2]
    / ".agents"
    / "skills"
    / "review-and-plan"
    / "scripts"
    / "collect_review_plan.py"
)
_SPEC = importlib.util.spec_from_file_location("collect_review_plan", _SCRIPT_PATH)
assert _SPEC and _SPEC.loader
_MOD = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MOD)
_align_top_list_and_inst = _MOD._align_top_list_and_inst


def test_align_top_list_and_inst_does_not_mix_1d_and_3d_seats():
    """同时上 1 日榜与 3 日榜时，优先 1 日榜且绝不把 3 日席位净买混加到 1 日结果中。"""
    tl = pd.DataFrame([
        {
            "ts_code": "002642.SZ",
            "name": "荣联科技",
            "pct_change": 10.04,
            "amount": 36.5e8,
            "net_amount": 1.14e8,
            "reason": "日换手率达到20%的前5只证券",
        },
        {
            "ts_code": "002642.SZ",
            "name": "荣联科技",
            "pct_change": 10.04,
            "amount": 36.5e8,
            "net_amount": 1.14e8,
            "reason": "日涨幅偏离值达到7%的前5只证券",
        },
        {
            "ts_code": "002642.SZ",
            "name": "荣联科技",
            "pct_change": 10.04,
            "amount": 36.5e8,
            "net_amount": 1.43e8,
            "reason": "连续三个交易日内，涨幅偏离值累计达到20%的证券",
        },
    ])
    ti = pd.DataFrame([
        # 1日榜买/卖两侧：两个不同机构席位 + 深股通双边重复出现
        {"ts_code": "002642.SZ", "exalter": "机构专用", "buy": 5.8e7, "sell": 2.9e7, "net_buy": 2.9e7, "reason": "日换手率达到20%的前5只证券"},
        {"ts_code": "002642.SZ", "exalter": "机构专用", "buy": 3.1e7, "sell": 4.2e7, "net_buy": -1.1e7, "reason": "日换手率达到20%的前5只证券"},
        {"ts_code": "002642.SZ", "exalter": "深股通专用", "buy": 1.0e8, "sell": 1.68e8, "net_buy": -6.8e7, "reason": "日换手率达到20%的前5只证券"},
        {"ts_code": "002642.SZ", "exalter": "深股通专用", "buy": 1.0e8, "sell": 1.68e8, "net_buy": -6.8e7, "reason": "日换手率达到20%的前5只证券"},
        # 另一个 1 日 reason 的重复行（若不按单 reason 对齐会重复计算）
        {"ts_code": "002642.SZ", "exalter": "机构专用", "buy": 5.8e7, "sell": 2.9e7, "net_buy": 2.9e7, "reason": "日涨幅偏离值达到7%的前5只证券"},
        # 3 日榜席位（金额不同，旧逻辑会混加进 1 日！）
        {"ts_code": "002642.SZ", "exalter": "机构专用", "buy": 1.2e8, "sell": 9.1e7, "net_buy": 2.9e7, "reason": "连续三个交易日内，涨幅偏离值累计达到20%的证券"},
        {"ts_code": "002642.SZ", "exalter": "深股通专用", "buy": 1.5e8, "sell": 4.0e7, "net_buy": 1.1e8, "reason": "连续三个交易日内，涨幅偏离值累计达到20%的证券"},
    ])

    tl_sel, ti_aligned = _align_top_list_and_inst(tl, ti)
    assert len(tl_sel) == 1
    assert bool(tl_sel.iloc[0]["is_3d"]) is False
    inst_net = ti_aligned[ti_aligned["exalter"] == "机构专用"]["net_buy"].sum()
    north_net = ti_aligned[ti_aligned["exalter"] == "深股通专用"]["net_buy"].sum()
    assert inst_net == 1.8e7
    assert north_net == -6.8e7


def test_align_top_list_and_inst_preserves_3d_only_and_same_horizon_fallback():
    """仅上 3 日榜的股票保留 3 日席位；reason 字面微差时仅在同口径(1日/3日)内回退，绝不跨口径。"""
    tl = pd.DataFrame([
        {
            "ts_code": "600001.SH",
            "name": "三日股",
            "pct_change": 10.0,
            "amount": 10e8,
            "net_amount": 0.5e8,
            "reason": "连续3个交易日内收盘价格涨幅偏离值累计达到20%",
        },
        {
            "ts_code": "000002.SZ",
            "name": "仅三日席位缺一日",
            "pct_change": 10.0,
            "amount": 8e8,
            "net_amount": 0.4e8,
            "reason": "日涨幅偏离值达到7%的前5只证券",
        },
    ])
    ti = pd.DataFrame([
        # reason 措辞略有差异（三个交易日 vs 3个交易日），同属 3 日口径，应命中
        {"ts_code": "600001.SH", "exalter": "机构专用", "buy": 5e7, "sell": 1e7, "net_buy": 4e7, "reason": "连续三个交易日内涨幅偏离值累计达到20%"},
        # 000002.SZ 在 top_list 选中了 1 日，但 top_inst 只有 3 日，绝不能跨口径误取 3 日席位
        {"ts_code": "000002.SZ", "exalter": "机构专用", "buy": 9e7, "sell": 0.0, "net_buy": 9e7, "reason": "连续三个交易日内涨幅偏离值累计达到20%"},
    ])

    tl_sel, ti_aligned = _align_top_list_and_inst(tl, ti)
    assert len(tl_sel) == 2
    sub_600001 = ti_aligned[ti_aligned["ts_code"] == "600001.SH"]
    sub_000002 = ti_aligned[ti_aligned["ts_code"] == "000002.SZ"]
    assert len(sub_600001) == 1
    assert sub_600001.iloc[0]["net_buy"] == 4e7
    assert sub_000002.empty


def test_align_top_list_and_inst_handles_empty_or_none_top_inst():
    tl = pd.DataFrame([
        {"ts_code": "000001.SZ", "name": "平安银行", "pct_change": 1.0, "amount": 5e8, "net_amount": 0.1e8, "reason": "日振幅值达到15%"}
    ])
    tl_sel, ti_aligned = _align_top_list_and_inst(tl, None)
    assert len(tl_sel) == 1
    assert ti_aligned.empty


def test_align_top_list_and_inst_missing_reason_does_not_default_to_1d():
    """top_inst 缺失或为空白 reason 时不默认归为 1 日榜，防止静默混加未知口径。"""
    tl = pd.DataFrame([
        {"ts_code": "000003.SZ", "name": "缺reason股", "pct_change": 10.0, "amount": 5e8, "net_amount": 0.2e8, "reason": "日涨幅偏离值达到7%"}
    ])
    ti_no_col = pd.DataFrame([
        {"ts_code": "000003.SZ", "exalter": "机构专用", "buy": 3e7, "sell": 0.0, "net_buy": 3e7}
    ])
    ti_blank = pd.DataFrame([
        {"ts_code": "000003.SZ", "exalter": "机构专用", "buy": 3e7, "sell": 0.0, "net_buy": 3e7, "reason": ""}
    ])
    _, out1 = _align_top_list_and_inst(tl, ti_no_col)
    _, out2 = _align_top_list_and_inst(tl, ti_blank)
    assert out1.empty
    assert out2.empty


def test_midday_no_cross_gap_or_substitute_close():
    import sqlite3
    db = sqlite3.connect(":memory:")
    db.executescript("CREATE TABLE trade_calendar(date, is_open, exchange);"
                     "CREATE TABLE daily_market(date, total_amount);"
                     "INSERT INTO daily_market VALUES ('2026-12-23', 42);"
                     "INSERT INTO trade_calendar VALUES ('2026-12-23',1,'SSE');")
    assert _MOD._midday_previous(db, "2026-12-25") == ("", None)
    db.execute("INSERT INTO trade_calendar VALUES ('2026-12-24',1,'SSE')")
    assert _MOD._midday_previous(db, "2026-12-25") == ("2026-12-24", None)
    db.close()


def test_midday_receipt_without_matching_evidence_is_not_empty(tmp_path, monkeypatch):
    from services.board_break_intraday import store
    import hashlib
    day = "2026-12-25"
    stage = "open-review"
    receipt = {"status": "sent", "manifest_sha256": hashlib.sha256(b"batch").hexdigest()}
    assert _MOD._midday_candidates(tmp_path, day, stage, receipt) is None
    manifest = tmp_path / "live" / day / stage / "batch/manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_bytes(b"batch")
    data = dict(mode="live", stage=stage, date=day, candidate_coverage=True, status="complete",
                candidates=[], candidate_count=0)
    monkeypatch.setattr(store, "load", lambda p: (data, receipt["manifest_sha256"]))
    assert _MOD._midday_candidates(tmp_path, day, stage, receipt) == []
    data["candidate_coverage"] = False
    assert _MOD._midday_candidates(tmp_path, day, stage, receipt) is None


def test_midday_uses_current_complete_interval(tmp_path, monkeypatch):
    from services.intraday_summary import archive
    report = dict(status="partial", interval={"amount_yi": 123, "amount_coverage_pct": 99,
                  "up_ratio_pct": 60, "median_pct": 1.2, "indices": [],
                  "sectors": {"strongest": [], "weakest": []}}, current_breadth={})
    path = tmp_path / "2026-12-25" / "1000.md"
    monkeypatch.setattr(archive, "read_previous_report", lambda root, day, slot: report if
                        (day, slot) == ("2026-12-25", "10:00") else None)
    assert _MOD._parse_intraday_slot_summary(path)["interval_yi"] is None
    report["status"] = "complete"
    assert _MOD._parse_intraday_slot_summary(path)["interval_yi"] == 123
