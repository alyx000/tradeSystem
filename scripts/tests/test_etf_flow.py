"""
ETF 净申购（get_etf_flow）单元测试
"""
import json
from datetime import datetime
from unittest.mock import MagicMock

import pandas as pd
import pytest
import yaml

from providers.akshare_provider import AkshareProvider
from providers.base import DataResult
from providers.tushare_provider import TushareProvider


# =====================================================================
# TushareProvider.get_etf_flow —— 走 fund_share（份额变动），主源
# =====================================================================

class TestTushareEtfFlow:
    def _provider(self):
        p = TushareProvider.__new__(TushareProvider)
        p.config = {}
        p.pro = MagicMock()
        return p

    def _fund_share_df(self, prev_share: float, last_share: float):
        return pd.DataFrame({
            "ts_code": ["510300.SH", "510300.SH"],
            "trade_date": ["20260527", "20260528"],
            "fd_share": [prev_share, last_share],
        })

    def test_share_change_from_fund_share(self):
        """fd_share(万份) 末两日差 → shares_change_billion(亿份)，单位 /1e4"""
        p = self._provider()
        # 同一 df 喂给所有 watchlist code，只验 510300 的数学
        p.pro.fund_share = MagicMock(
            return_value=self._fund_share_df(2789688.77, 2796888.77))
        r = p.get_etf_flow("2026-05-28")
        assert r.success
        assert "tushare" in r.source
        e = next((x for x in r.data if x["code"] == "510300"), None)
        assert e is not None
        assert e["name"]  # 带名称
        assert (e["as_of_date"], e["prev_date"], e["is_lagged"]) == ("2026-05-28", "2026-05-27", False)
        assert e["shares_change_billion"] == pytest.approx((2796888.77 - 2789688.77) / 1e4, abs=0.001)
        assert e["total_shares_billion"] == pytest.approx(2796888.77 / 1e4, abs=0.001)

    def test_net_redemption_negative(self):
        """份额减少 → 净赎回为负"""
        p = self._provider()
        p.pro.fund_share = MagicMock(
            return_value=self._fund_share_df(2796888.77, 2789688.77))
        r = p.get_etf_flow("2026-05-28")
        e = next((x for x in r.data if x["code"] == "510300"), None)
        assert e["shares_change_billion"] < 0

    def test_insufficient_rows_skipped(self):
        """某 ETF 仅 1 行历史 → 跳过该只，不计入结果"""
        p = self._provider()
        p.pro.fund_share = MagicMock(return_value=pd.DataFrame({
            "ts_code": ["510300.SH"], "trade_date": ["20260528"], "fd_share": [2796888.77],
        }))
        r = p.get_etf_flow("2026-05-28")
        # 全部只有 1 行 → 无有效项 → success=False
        assert not r.success

    def test_all_fail_returns_error(self):
        p = self._provider()
        p.pro.fund_share = MagicMock(side_effect=Exception("镜像不支持"))
        r = p.get_etf_flow("2026-05-28")
        assert not r.success

    def test_nan_fd_share_skipped(self):
        """fd_share 为 NaN 时跳过该只，不输出 nan 亿份（提主源健壮性守卫）"""
        import numpy as np
        p = self._provider()
        p.pro.fund_share = MagicMock(return_value=pd.DataFrame({
            "ts_code": ["510300.SH", "510300.SH"],
            "trade_date": ["20260527", "20260528"],
            "fd_share": [np.nan, 2796888.77],
        }))
        r = p.get_etf_flow("2026-05-28")
        # 所有 watchlist 都喂同一含 NaN 的 df → 无有效项 → success=False
        assert not r.success

    def test_inf_fd_share_skipped(self):
        """fd_share 为 inf 时同样被 math.isfinite 守卫剔除"""
        p = self._provider()
        p.pro.fund_share = MagicMock(return_value=pd.DataFrame({
            "ts_code": ["510300.SH", "510300.SH"],
            "trade_date": ["20260527", "20260528"],
            "fd_share": [float("inf"), 2796888.77],
        }))
        r = p.get_etf_flow("2026-05-28")
        assert not r.success

    def test_capability_declared_for_registry_routing(self):
        """tushare 必须在 get_capabilities 声明 get_etf_flow，否则 registry.supports 跳过它→落回坏的 akshare"""
        p = self._provider()
        assert "get_etf_flow" in p.get_capabilities()

    def test_etf_code_exchange_suffix(self):
        """ts_code 后缀映射正确：5xxxxx→.SH，1xxxxx→.SZ"""
        p = self._provider()
        called = []

        def _fs(ts_code, start_date, end_date):
            called.append(ts_code)
            return self._fund_share_df(100.0, 200.0)

        p.pro.fund_share = MagicMock(side_effect=_fs)
        p.get_etf_flow("2026-05-28")
        assert "510300.SH" in called
        assert "159919.SZ" in called

    def test_mixed_disclosure_dates_ignore_future_and_identical_duplicates(self):
        p = self._provider()
        p._ETF_WATCHLIST = {"510300": "沪深300", "159919": "嘉实"}
        lagged = pd.DataFrame({
            "trade_date": ["20260602", "20260529", "20260528", "2026-05-29"],
            "fd_share": [999999, 12000, 10000, 12000],
        })
        current = pd.DataFrame({
            "trade_date": [pd.Timestamp("2026-06-01"), pd.Timestamp("2026-05-29")],
            "fd_share": [16000, 12000],
        })
        p.pro.fund_share.side_effect = [lagged, current]
        result = p.get_etf_flow("2026-06-01")
        assert result.success
        assert p.pro.fund_share.call_args.kwargs["end_date"] == "20260601"
        row = result.data[0]
        assert (row["as_of_date"], row["prev_date"], row["is_lagged"]) == ("2026-05-29", "2026-05-28", True)
        assert row["shares_change_billion"] == pytest.approx(0.2)
        row = result.data[1]
        assert (row["as_of_date"], row["prev_date"], row["is_lagged"]) == ("2026-06-01", "2026-05-29", False)
        assert row["shares_change_billion"] == pytest.approx(0.4)

    def test_conflicting_duplicate_date_is_not_a_comparison(self):
        p = self._provider()
        p.pro.fund_share.return_value = pd.DataFrame({
            "trade_date": ["20260527", "20260528", "20260528"],
            "fd_share": [10000, 20000, 30000],
        })
        assert not p.get_etf_flow("2026-05-28").success


def _make_provider():
    p = AkshareProvider()
    p._initialized = True
    p.ak = MagicMock()
    return p


def _make_etf_df(shares_last: float, shares_prev: float, size: float = 500.0) -> pd.DataFrame:
    """构造两行份额历史 DataFrame"""
    return pd.DataFrame({
        "净值日期": ["2026-03-31", "2026-04-01"],
        "基金份额(万份)": [shares_prev, shares_last],
        "基金规模(亿元)": [size, size + 10],
    })


class TestGetEtfFlow:
    def test_returns_list(self):
        p = _make_provider()
        p.ak.fund_etf_fund_info_em = MagicMock(return_value=_make_etf_df(100000, 95000))
        r = p.get_etf_flow("2026-04-01")
        assert r.success
        assert isinstance(r.data, list)
        assert len(r.data) > 0

    def test_net_subscription_positive(self):
        """份额增加 → shares_change_billion 为正"""
        p = _make_provider()
        p.ak.fund_etf_fund_info_em = MagicMock(return_value=_make_etf_df(110000, 100000))
        r = p.get_etf_flow("2026-04-01")
        assert r.success
        entry = next((e for e in r.data if e["code"] == "510300"), None)
        assert entry is not None
        assert entry.get("shares_change_billion", 0) > 0

    def test_net_redemption_negative(self):
        """份额减少 → shares_change_billion 为负"""
        p = _make_provider()
        p.ak.fund_etf_fund_info_em = MagicMock(return_value=_make_etf_df(90000, 100000))
        r = p.get_etf_flow("2026-04-01")
        assert r.success
        entry = next((e for e in r.data if e["code"] == "510300"), None)
        assert entry is not None
        assert entry.get("shares_change_billion", 0) < 0

    def test_partial_failure_returns_available(self):
        """部分 ETF 失败时，成功项仍返回"""
        p = _make_provider()
        call_count = {"n": 0}

        def _side_effect(fund, **kwargs):
            call_count["n"] += 1
            if call_count["n"] == 1:
                return _make_etf_df(100000, 95000)
            raise Exception("模拟网络异常")

        p.ak.fund_etf_fund_info_em = MagicMock(side_effect=_side_effect)
        r = p.get_etf_flow("2026-04-01")
        assert r.success
        assert len(r.data) >= 1

    def test_all_fail_returns_error(self):
        """全部 ETF 失败 → success=False"""
        p = _make_provider()
        p.ak.fund_etf_fund_info_em = MagicMock(side_effect=Exception("全失败"))
        r = p.get_etf_flow("2026-04-01")
        assert not r.success

    def test_empty_dataframe_skipped(self):
        """空 DataFrame 应被跳过，不抛异常"""
        p = _make_provider()
        p.ak.fund_etf_fund_info_em = MagicMock(return_value=pd.DataFrame())
        r = p.get_etf_flow("2026-04-01")
        assert not r.success

    def test_entry_has_required_fields(self):
        p = _make_provider()
        p.ak.fund_etf_fund_info_em = MagicMock(return_value=_make_etf_df(100000, 95000))
        r = p.get_etf_flow("2026-04-01")
        assert r.success
        for entry in r.data:
            assert "code" in entry
            assert "name" in entry

    def test_shares_calculation_precision(self):
        """份额 10000 万份 = 1 亿份；变化 5000 万份 = 0.5 亿份"""
        p = _make_provider()
        p.ak.fund_etf_fund_info_em = MagicMock(
            return_value=_make_etf_df(shares_last=15000, shares_prev=10000)
        )
        r = p.get_etf_flow("2026-04-01")
        assert r.success
        entry = next((e for e in r.data if e["code"] == "510300"), None)
        assert entry is not None
        assert entry.get("shares_change_billion") == pytest.approx(0.5, abs=0.001)

    def test_fallback_honors_request_date_and_exposes_lag(self):
        p = _make_provider()
        df = _make_etf_df(shares_last=15000, shares_prev=10000)
        df.loc[len(df)] = ["2026-04-06", 99999, 600]
        p.ak.fund_etf_fund_info_em.return_value = df
        row = p.get_etf_flow("2026-04-02").data[0]
        assert (row["as_of_date"], row["prev_date"], row["is_lagged"]) == ("2026-04-01", "2026-03-31", True)
        assert row["shares_change_billion"] == pytest.approx(0.5)

    def test_nav_is_not_share_count(self):
        p = _make_provider()
        p.ak.fund_etf_fund_info_em.return_value = pd.DataFrame({
            "净值日期": ["2026-03-31", "2026-04-01"],
            "累计净值": [1.1, 1.2],
        })
        assert not p.get_etf_flow("2026-04-01").success


REPORT_DAY = "2026-06-01"
LAGGED_LABEL = "截至 2026-05-29（T-1滞后）"


def _flow(code="510300", *, as_of="2026-05-29", prev="2026-05-28", lagged=True):
    return {"code": code, "name": f"ETF {code}", "as_of_date": as_of, "prev_date": prev,
            "is_lagged": lagged, "shares_change_billion": 1.2, "total_shares_billion": 3.4}


def test_post_market_and_formal_review_show_actual_disclosure_dates(tmp_path):
    from generators.report import ReportGenerator
    from services.review_post_asset_quotes import render

    generator = ReportGenerator()
    generator.daily_dir = tmp_path
    flows = [
        _flow(),
        _flow("159919", as_of=REPORT_DAY, prev="2026-05-29", lagged=False),
        {"code": "588000", "shares_change_billion": -0.5},
        _flow("512880", as_of="2026-05-28", prev="2026-05-27"),
    ]
    markdown, _ = generator.generate_post_market(REPORT_DAY, {"etf_flow": flows})
    html, gaps = render(tmp_path, REPORT_DAY)
    assert not gaps
    assert 'data-etf-flow="v1"' in html
    for output in (markdown, html):
        assert LAGGED_LABEL in output
        assert f"截至 {REPORT_DAY}" in output
        assert f"截至 {REPORT_DAY}（" not in output
        assert "截至 2026-05-28（披露滞后）" in output
        assert "份额日期未核验" in output
        assert "对比数据日" in output


def test_market_endpoints_and_review_prefill_expose_etf_dates(api_client):
    from db import queries as Q
    from db.connection import get_db

    client, db_path = api_client
    flows = [_flow(), {"code": "588000", "shares_change_billion": float("nan")}]
    with get_db(db_path) as conn:
        Q.upsert_daily_market(conn, {
            "date": REPORT_DAY,
            "raw_data": {"date": REPORT_DAY, "raw_data": {"etf_flow": flows}},
            "etf_flow": flows,
        })

    envelope = client.get(f"/api/post-market/{REPORT_DAY}")
    market = client.get(f"/api/market/{REPORT_DAY}")
    prefill = client.get(f"/api/review/{REPORT_DAY}/prefill")
    assert (envelope.status_code, market.status_code, prefill.status_code) == (200, 200, 200)
    for rows in (envelope.json()["raw_data"]["etf_flow"], market.json()["etf_flow"],
                 prefill.json()["market"]["etf_flow"]):
        assert rows[0] == {**flows[0], "date_label": LAGGED_LABEL}
        assert rows[1]["is_lagged"] is None
        assert rows[1]["shares_change_billion"] is None
        assert rows[1]["date_label"] == "份额日期未核验"


def test_date_label_checks_closed_sessions_and_holiday_gaps():
    import sqlite3
    from contextlib import closing

    from utils.etf_flow import etf_previous_session, label_etf_flow

    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE trade_calendar (date TEXT, is_open INTEGER, exchange TEXT)")
        rows = [("2026-04-30", 1), ("2026-05-01", 0), ("2026-05-02", 0),
                ("2026-05-03", 0), ("2026-05-04", 1), ("2026-05-05", 0)]
        conn.executemany("INSERT INTO trade_calendar VALUES (?, ?, 'SSE')", rows)
        previous = etf_previous_session("2026-05-04", conn=conn)
        flow = _flow(as_of="2026-04-30", prev="2026-04-29")
        assert label_etf_flow([flow], "2026-05-04", previous_session=previous)[0]["date_label"] == (
            "截至 2026-04-30（T-1滞后）"
        )
        assert etf_previous_session("2026-05-05", conn=conn) is None
        assert etf_previous_session("2026-05-03", conn=conn) is None


@pytest.fixture
def refresh_archive(tmp_path):
    from db import queries as Q
    from db.connection import get_db
    from db.migrate import migrate

    db = tmp_path / "trade.db"
    archive = tmp_path / REPORT_DAY / "post-market.yaml"
    archive.parent.mkdir()
    old_rows = [_flow(), _flow("159919")]
    contents = {"date": REPORT_DAY, "holdings_data": [{"code": "test"}],
                "raw_data": {"etf_flow": old_rows, "marker": "file"}}
    archive.write_text(yaml.safe_dump(contents), encoding="utf-8")
    with get_db(db) as conn:
        migrate(conn)
        Q.upsert_trade_calendar(conn, [{"date": d, "is_open": 1} for d in (REPORT_DAY, "2026-06-02")])
        Q.upsert_daily_market(conn, {
            "date": REPORT_DAY, "total_amount": 123, "etf_flow": old_rows,
            "raw_data": {**contents, "raw_data": {"etf_flow": old_rows, "marker": "db"}},
        })
    return archive, db, old_rows


def _refresh(registry, archive, db, *, target_date="2026-06-02", hour=7):
    from services.etf_flow_refresh import refresh_previous_etf_flow

    return refresh_previous_etf_flow(
        registry, target_date, input_by="test", daily_dir=archive.parent.parent, db_path=db,
        now=datetime.fromisoformat(f"{target_date}T{hour:02d}:00:00+08:00"),
    )


def test_pre_market_refresh_merges_only_published_rows_and_is_idempotent(refresh_archive):
    from db.connection import get_db

    archive, db, old_rows = refresh_archive
    registry = MagicMock()
    published = _flow(as_of=REPORT_DAY, prev="2026-05-29", lagged=False)
    registry.call_specific.return_value = DataResult(
        data=[published, _flow("159919")], source="tushare:fund_share",
    )
    assert _refresh(registry, archive, db) == 1
    registry.call_specific.assert_called_once_with("tushare", "get_etf_flow", REPORT_DAY)
    expected_rows = [published, old_rows[1]]
    stored = yaml.safe_load(archive.read_text(encoding="utf-8"))
    assert stored == {"date": REPORT_DAY, "holdings_data": [{"code": "test"}],
                      "raw_data": {"etf_flow": expected_rows, "marker": "file"}}
    with get_db(db) as conn:
        row = conn.execute("SELECT * FROM daily_market WHERE date=?", (REPORT_DAY,)).fetchone()
        assert row["total_amount"] == 123
        assert json.loads(row["etf_flow"]) == expected_rows
        assert json.loads(row["raw_data"]) == {**stored, "raw_data": {"etf_flow": expected_rows, "marker": "db"}}
    original = archive.read_bytes()
    assert _refresh(registry, archive, db) == 0
    assert archive.read_bytes() == original


def test_pre_market_refresh_skips_incomplete_calendar_closed_gate_and_failed_source(refresh_archive):
    archive, db, _ = refresh_archive
    registry = MagicMock()
    registry.call_specific.return_value = DataResult(data=None, source="tushare", error="timeout")
    original = archive.read_bytes()
    assert _refresh(registry, archive, db, target_date="2026-06-03") == 0
    assert _refresh(registry, archive, db, hour=10) == 0
    registry.call_specific.assert_not_called()
    assert _refresh(registry, archive, db) == 0
    assert archive.read_bytes() == original


def test_pre_market_refresh_repairs_database_from_completed_file(refresh_archive):
    from db.connection import get_db

    archive, db, _ = refresh_archive
    registry = MagicMock()
    stored = yaml.safe_load(archive.read_text(encoding="utf-8"))
    expected = [_flow(code, as_of=REPORT_DAY, prev="2026-05-29", lagged=False)
                for code in TushareProvider._ETF_WATCHLIST]
    stored["raw_data"]["etf_flow"] = expected
    archive.write_text(yaml.safe_dump(stored), encoding="utf-8")
    with get_db(db) as conn:
        conn.execute("UPDATE daily_market SET etf_flow = ?", ("legacy invalid json",))
    original = archive.read_bytes()
    assert _refresh(registry, archive, db) == len(expected)
    assert archive.read_bytes() == original
    with get_db(db) as conn:
        assert json.loads(conn.execute("SELECT etf_flow FROM daily_market").fetchone()[0]) == expected
    assert _refresh(registry, archive, db) == 0
    registry.call_specific.assert_not_called()


def test_pre_market_refresh_rolls_back_if_archive_changed(refresh_archive, monkeypatch):
    from pathlib import Path

    from db.connection import get_db

    archive, db, old_rows = refresh_archive
    registry = MagicMock()
    registry.call_specific.return_value = DataResult(
        data=[_flow(as_of=REPORT_DAY, prev="2026-05-29", lagged=False)], source="tushare:fund_share",
    )
    read_bytes = Path.read_bytes
    reads = 0

    def read_with_concurrent_change(path):
        nonlocal reads
        if path == archive:
            reads += 1
            if reads == 2:
                data = yaml.safe_load(read_bytes(archive))
                data["raw_data"]["marker"] = "concurrent-update"
                archive.write_text(yaml.safe_dump(data), encoding="utf-8")
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", read_with_concurrent_change)
    with pytest.raises(RuntimeError, match="盘后归档在 ETF 补采期间变化"):
        _refresh(registry, archive, db)
    file_data = yaml.safe_load(archive.read_text(encoding="utf-8"))
    assert file_data["raw_data"] == {"etf_flow": old_rows, "marker": "concurrent-update"}
    with get_db(db) as conn:
        assert json.loads(conn.execute("SELECT etf_flow FROM daily_market").fetchone()[0]) == old_rows
