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
    report = dict(status="partial", previous_slot="09:30", interval={"amount_yi": 123, "amount_coverage_pct": 99,
                  "up_ratio_pct": 60, "median_pct": 1.2, "indices": [],
                  "sectors": {"strongest": [], "weakest": []}}, current_breadth={})
    path = tmp_path / "2026-12-25" / "1000.md"
    path.parent.mkdir()
    path.write_text("fixture")
    monkeypatch.setattr(archive, "parse_report", lambda text, day, slot: report if
                        (day, slot) == ("2026-12-25", "10:00") else None)
    assert _MOD._parse_intraday_slot_summary(path)["interval_yi"] is None
    report["status"] = "complete"
    assert _MOD._parse_intraday_slot_summary(path)["interval_yi"] == 123


def test_midday_preserves_verified_context_without_spanning_gaps(tmp_path, monkeypatch):
    from services.intraday_summary import archive

    path = tmp_path / "2026-12-25" / "1030.md"
    path.parent.mkdir()
    path.write_text("**[判断·机械口径] 区间走强。**\n")
    rows = [dict(name=name, median_pct=1, up_ratio_pct=70) for name in ("甲", "乙")]
    now = dict(status="complete", previous_slot="10:00", current_breadth={},
               interval=dict(amount_yi=123, amount_coverage_pct=99, up_ratio_pct=60, median_pct=1.2,
                             indices=[dict(code="000001.SH", interval_pct=0.3, daily_pct=-0.2)],
                             sectors=dict(strongest=rows, weakest=[])))
    prev = dict(status="complete", interval=dict(amount_yi=101, amount_coverage_pct=95,
                                                  sectors=dict(strongest=rows[:1], weakest=[])))
    monkeypatch.setattr(archive, "parse_report", lambda *a, **k: now)
    monkeypatch.setattr(archive, "read_previous_report", lambda root, day, slot: prev if
                        (day, slot) == ("2026-12-25", "10:00") else None)
    info = _MOD._parse_intraday_slot_summary(path)
    assert "区间走强" in info["judgement"] and "当日 -0.2%" in info["indices"][0]
    assert "连续两期" in info["top5"][0] and "本期新入" in info["top5"][1]
    assert info["streaks"] == ["前五：甲"]
    prev["interval"]["amount_coverage_pct"] = 94
    assert not _MOD._parse_intraday_slot_summary(path)["streaks"]
    prev["status"] = "partial"
    path.write_text(path.read_text() * 2)
    result = _MOD._parse_intraday_slot_summary(path)
    now["interval"]["amount_yi"] = -1
    assert _MOD._parse_intraday_slot_summary(path)["interval_yi"] is None
    assert "区间走强" not in result["judgement"]
    assert not result["streaks"] and all("未计算" in row for row in result["top5"])


def test_midday_ratio_does_not_skip_missing_duplicate_or_invalid_calendar_days(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing

    monkeypatch.setattr(_MOD, "REPO_ROOT", tmp_path)
    (tmp_path / "data/reports/intraday-summary").mkdir(parents=True)
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.executescript("CREATE TABLE trade_calendar(date, is_open, exchange);"
                           "CREATE TABLE daily_market(date, total_amount);"
                           "INSERT INTO trade_calendar VALUES ('2026-12-21',1,'SSE'),('2026-12-23',1,'SSE');")
        for flags in ([], [2], [1, 0], [1, 1]):
            conn.execute("DELETE FROM trade_calendar WHERE date='2026-12-22'")
            conn.executemany("INSERT INTO trade_calendar VALUES ('2026-12-22',?,'SSE')", [(v,) for v in flags])
            result = _MOD._compute_local_20d_midday_ratio(conn, "2026-12-24", 2)
            assert result["ok"] is False and "日历" in result["reason"]
            assert result["sample_days"] is None
        conn.execute("DELETE FROM trade_calendar WHERE date='2026-12-22'")
        conn.execute("INSERT INTO trade_calendar VALUES ('2026-12-22',0,'SSE')")
        assert _MOD._midday_open_days(conn, "2026-12-24", 2) == ["2026-12-23", "2026-12-21"]
        conn.execute("INSERT INTO trade_calendar VALUES ('2026-12-20',1,'SSE')")
        assert _MOD._midday_open_days(conn, "2026-12-24", 3) is None


def _sample_macro_report(
    as_of: str = "2026-12-25",
    *,
    status: str = "ok",
    ashare_status: str = "ok",
    lookback_years: int = 6,
    ashare_latest_date: str | None = None,
) -> dict:
    return {
        "status": status,
        "as_of_date": as_of,
        "lookback_years": lookback_years,
        "generated_at": "2026-12-27T08:30:00+08:00",
        "errors": [],
        "dxy": {
            "status": "ok",
            "latest_date": as_of,
            "latest_close": 106.12,
            "daily_change_pct": 0.01,
            "returns_pct": {"20d": 2.0, "60d": 4.11, "120d": 5.11, "250d": 7.04},
            "percentiles": {
                "3y": {"available": True, "percentile": 89.2},
                "5y": {"available": True, "percentile": 84.1},
                "10y": {"available": True, "percentile": 92.1},
            },
            "reference_levels": [
                {"level": 106.0, "diff_points": 0.12},
                {"level": 108.0, "diff_points": -1.88},
                {"level": 110.0, "diff_points": -3.88},
            ],
        },
        "rates": {
            "status": "ok",
            "cn": {
                "status": "ok",
                "latest_date": as_of,
                "y2_pct": 1.12,
                "y10_pct": 1.55,
                "y30_pct": 1.96,
                "y10_percentiles": {"5y": {"available": True, "percentile": 1.2}},
            },
            "us": {
                "status": "ok",
                "latest_date": "2026-12-24",
                "y2_pct": 4.85,
                "y10_pct": 5.04,
                "y30_pct": 5.43,
                "y10_percentiles": {"5y": {"available": True, "percentile": 97.7}},
            },
            "spread_10y_cn_minus_us": {
                "status": "ok",
                "latest_common_date": "2026-12-24",
                "spread_bp": -350.3,
                "changes_bp": {"20d": -24.5, "60d": -17.5},
                "percentiles": {"5y": {"available": True, "percentile": 1.2}},
                "date_mismatch_note": "中美休市错位：中国最新 2026-12-25、美国最新 2026-12-24",
            },
        },
        "china_macro": {
            "status": "ok",
            "money_supply": {
                "status": "ok",
                "latest_month": "2026-11",
                "m2_trillion_cny": 361.04,
                "m2_yoy_pct": 7.1,
                "m1_yoy_pct": 4.2,
                "m1_minus_m2_pp": -2.9,
                "scissors_change_1m_pp": -0.2,
                "scissors_change_3m_pp": 0.5,
                "percentiles": {"5y": {"available": True, "percentile": 91.7}},
            },
            "cpi": {"status": "ok", "latest_month": "2026-11", "cpi_yoy_pct": 0.6},
            "ppi": {
                "status": "ok",
                "latest_month": "2026-11",
                "ppi_yoy_pct": 5.3,
                "ppi_mp_yoy_pct": 6.8,
                "ppi_cg_yoy_pct": -0.4,
            },
            "historical_truncation_note": None,
        },
        "commodities": {
            "status": "ok",
            "items": [
                {
                    "key": "gold",
                    "name": "COMEX 黄金",
                    "status": "ok",
                    "latest_date": "2026-12-24",
                    "latest_close": 3651.0,
                    "returns_pct": {"60d": -13.22},
                    "percentiles": {"5y": {"available": True, "percentile": 74.7}},
                },
            ],
        },
        "ashare_transmission": (
            {"status": "skipped"}
            if ashare_status == "skipped"
            else {
                "status": ashare_status,
                "latest_date": ashare_latest_date or as_of,
                "relative_spreads_pp": {
                    "resources_minus_consumption": {"60d": -8.76, "250d": 15.87},
                    "resources_minus_pro_cyclical": {"60d": 9.73},
                    "dividend_minus_tech": {"60d": 30.45, "250d": 16.62},
                },
                "groups": [
                    {
                        "name": "商品资源（美元回落首波映射）",
                        "avg_returns_pct": {"60d": -9.88},
                        "total_share_pct": 5.30,
                    },
                    {
                        "name": "红利防御",
                        "avg_returns_pct": {"60d": 1.93},
                        "total_share_pct": 3.97,
                    },
                ],
            }
        ),
    }


def test_resolve_macro_cycle_dates_prevents_future_leakage():
    resolve = _MOD._resolve_macro_cycle_dates
    assert resolve(mode="post", target_iso="2026-12-25", now_date="2026-12-25") == ("2026-12-25", "2026-12-25")
    assert resolve(mode="post", target_iso="2026-06-05", now_date="2026-12-27") == ("2026-06-05", "2026-12-27")
    assert resolve(mode="pre", target_iso="2026-12-28", now_date="2026-12-28") == ("2026-12-27", "2026-12-27")
    assert resolve(mode="pre", target_iso="2026-12-28", now_date="2026-12-26") == ("2026-12-26", "2026-12-26")
    assert resolve(mode="pre", target_iso="2026-06-05", now_date="2026-12-27") == ("2026-06-04", "2026-12-27")
    assert resolve(mode="pre", target_iso="2026-07-01", now_date="2026-12-27") == ("2026-06-30", "2026-12-27")


def test_print_macro_cycle_anchor_rejects_stale_or_short_lookback_or_corrupt_archive(tmp_path, capsys):
    import sqlite3

    print_anchor = _MOD._print_macro_cycle_anchor
    db = tmp_path / "trade.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE sector_crowding_daily (date TEXT PRIMARY KEY, sectors_json TEXT)")
    conn.execute("INSERT INTO sector_crowding_daily VALUES ('2026-12-25', '[]')")
    conn.commit()
    conn.close()

    collect_calls = 0

    def _stub_collector(**kw):
        nonlocal collect_calls
        collect_calls += 1
        return {
            "as_of_date": kw["as_of_date"],
            "fetched_at": "2026-12-27T08:30:00+08:00",
            "lookback_years": 6,
            "sources": {},
            "errors": [],
            "dxy_bars": [],
            "cn_yields": [],
            "us_yields": [],
            "money_supply": [],
            "cpi_series": [],
            "ppi_series": [],
            "commodities": {},
            "ashare_history": None,
        }

    print_anchor(
        mode="post",
        target_iso="2026-12-25",
        pro=None,
        db_path=db,
        now_date="2026-12-27",
        archive_root=tmp_path,
        loader=lambda d, archive_root: {"report": _sample_macro_report(d, ashare_latest_date="2026-12-24")},
        collector=_stub_collector,
    )
    out = capsys.readouterr().out
    assert collect_calls == 1 and "实时只读拉取" in out

    print_anchor(
        mode="post",
        target_iso="2026-12-25",
        pro=None,
        db_path=db,
        now_date="2026-12-27",
        archive_root=tmp_path,
        loader=lambda d, archive_root: {"report": _sample_macro_report(d, lookback_years=3, ashare_latest_date="2026-12-25")},
        collector=_stub_collector,
    )
    out = capsys.readouterr().out
    assert collect_calls == 2 and "实时只读拉取" in out

    print_anchor(
        mode="post",
        target_iso="2026-12-25",
        pro=None,
        db_path=db,
        now_date="2026-12-27",
        archive_root=tmp_path,
        loader=lambda d, archive_root: (_ for _ in ()).throw(RuntimeError("SHA256 mismatch")),
        collector=_stub_collector,
    )
    out = capsys.readouterr().out
    assert collect_calls == 3 and "实时只读拉取" in out


def test_cli_no_macro_cycle_flag_only_on_post_and_pre():
    import subprocess
    import sys

    script = str(_SCRIPT_PATH)
    for subcmd in ("post", "pre"):
        res = subprocess.run([sys.executable, script, subcmd, "--help"], capture_output=True, text=True, check=True)
        assert "--no-macro-cycle" in res.stdout
    res_mid = subprocess.run([sys.executable, script, "midday", "--help"], capture_output=True, text=True, check=True)
    assert "--no-macro-cycle" not in res_mid.stdout


def test_print_macro_cycle_anchor_skip_cache_fallback_and_isolation(tmp_path, capsys):
    print_anchor = _MOD._print_macro_cycle_anchor

    called = []
    print_anchor(
        mode="post",
        target_iso="2026-12-25",
        pro=None,
        skip=True,
        loader=lambda *a, **k: called.append("load"),
        collector=lambda **k: called.append("collect"),
    )
    out = capsys.readouterr().out
    assert "[skipped]" in out and not called

    full_rep = _sample_macro_report("2026-12-25")
    print_anchor(
        mode="post",
        target_iso="2026-12-25",
        pro=None,
        now_date="2026-12-27",
        archive_root=tmp_path,
        loader=lambda d, archive_root: {"report": full_rep},
        collector=lambda **k: (_ for _ in ()).throw(AssertionError("should not collect when cache ok")),
    )
    out = capsys.readouterr().out
    assert "本地已验归档" in out
    assert "DXY" in out and "-350.3bp" in out and "中美休市错位" in out and "红利-科技" in out

    seen_kwargs: dict = {}

    def _fake_collector(**kw):
        seen_kwargs.update(kw)
        return {
            "as_of_date": kw["as_of_date"],
            "fetched_at": "2026-12-27T08:30:00+08:00",
            "lookback_years": 6,
            "sources": {},
            "errors": [{"panel": "dxy", "error": "net down"}],
            "dxy_bars": [],
            "cn_yields": [],
            "us_yields": [],
            "money_supply": [],
            "cpi_series": [],
            "ppi_series": [],
            "commodities": {},
            "ashare_history": None,
        }

    print_anchor(
        mode="pre",
        target_iso="2026-06-05",
        pro="FAKE_PRO",
        now_date="2026-12-27",
        archive_root=tmp_path,
        loader=lambda d, archive_root: {"report": _sample_macro_report(d, ashare_status="skipped")},
        collector=_fake_collector,
    )
    out = capsys.readouterr().out
    assert seen_kwargs["as_of_date"] == "2026-06-04"
    assert seen_kwargs["today_date"] == "2026-12-27"
    assert seen_kwargs["tushare_pro"] == "FAKE_PRO"
    assert "实时只读拉取" in out and "[宏观采集缺口]" in out

    print_anchor(
        mode="post",
        target_iso="2026-12-25",
        pro=None,
        now_date="2026-12-27",
        archive_root=tmp_path,
        loader=lambda d, archive_root: (_ for _ in ()).throw(FileNotFoundError("no archive")),
        collector=lambda **k: (_ for _ in ()).throw(RuntimeError("upstream boom")),
    )
    out = capsys.readouterr().out
    assert "[source_failed]" in out and "upstream boom" in out
