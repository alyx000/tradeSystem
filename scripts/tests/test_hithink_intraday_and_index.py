"""盘中异动实时归因（intraday_events）与同花顺一手指数目录/成分核验单元测试。"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from analyzers import theme_launch as tl
from analyzers import tracked_theme_members as ttm
from providers.base import DataProvider, DataResult
from providers.hithink_provider import HithinkProvider
from providers.registry import ProviderRegistry
from services.intraday_events.alerts import format_alert
from services.intraday_events.anomaly_context import enrich_anchor_alerts, format_hithink_context_line
from services.ths_index_verify import (
    fetch_catalog,
    fetch_members,
    verify_concepts_against_tushare,
)

TZ = ZoneInfo("Asia/Shanghai")


class _FakeResp:
    def __init__(self, status_code=200, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}

    def json(self):
        return self._payload


# ---------------------------------------------------------------------------
# 1. HithinkProvider 新增盘中异动 / 飙升榜 / 指数目录与成分接口
# ---------------------------------------------------------------------------

def test_hithink_intraday_anomaly_batches_over_50_and_skyrocket():
    batches = []

    def fake_req(url, params=None, headers=None, timeout=None):
        if "anomaly-analysis-stock" in url:
            codes = params["thscodes"].split(",")
            batches.append(len(codes))
            return _FakeResp(
                200,
                {
                    "code": 0,
                    "data": {
                        "timestamp": 1796955000000,
                        "item": [
                            {
                                "thscode": codes[0],
                                "stock_name": "测试股",
                                "tag_name": "快速拉升",
                                "keyword_list": ["AI算力", "液冷"],
                                "analysis_content": "1、板块拉升。（免责声明：仅供参考）",
                            }
                        ],
                    },
                },
            )
        if "skyrocket-list" in url:
            return _FakeResp(
                200,
                {
                    "code": 0,
                    "data": {
                        "timestamp": 1796955000000,
                        "item": [{"thscode": "600000.SH", "name": "浦发银行", "rank": 2, "rank_change": 18, "rank_trend": "up"}],
                    },
                },
            )
        raise AssertionError(url)

    p = HithinkProvider({"api_key": "k", "_request_fn": fake_req, "_sleep": lambda _: None})
    codes = [f"60{i:04d}.SH" for i in range(55)] + ["600000.SH"]
    r1 = p.get_intraday_anomaly_stocks(codes)
    assert r1.success
    assert batches == [50, 5]
    assert r1.data["count"] == 2

    r2 = p.get_skyrocket_list(period="hour", limit=20)
    assert r2.success
    assert r2.data["items"][0]["rank"] == 2

    assert not p.get_skyrocket_list(period="week").success
    assert not p.get_skyrocket_list(period="hour", limit=0).success


def test_hithink_ths_index_catalog_constituents_and_snapshot_contracts():
    today = datetime.now(TZ).date().isoformat()

    def fake_req(url, params=None, headers=None, timeout=None):
        if "ths-index-list" in url:
            tag = params["tag"]
            return _FakeResp(
                200,
                {
                    "code": 0,
                    "data": {
                        "timestamp": 1796955000000,
                        "item": [
                            {"thscode": "886033.TI", "name": "共封装光学(CPO)"},
                            {"thscode": "885959.TI", "name": "PCB概念"},
                        ],
                    },
                },
            )
        if "ths-stock-list" in url:
            assert params["thscode"] == "886033.TI"
            return _FakeResp(
                200,
                {
                    "code": 0,
                    "data": {
                        "timestamp": int(datetime.now(TZ).timestamp() * 1000),
                        "item": [
                            {"thscode": "300308.SZ", "ticker": "300308", "name": "中际旭创"},
                            {"thscode": "920185.BJ", "ticker": "920185", "name": "贝特瑞"},
                        ],
                    },
                },
            )
        raise AssertionError(url)

    p = HithinkProvider({"api_key": "k", "_request_fn": fake_req, "_sleep": lambda _: None})
    for tag in ("cn_concept", "region", "tszs", "industry"):
        r = p.get_ths_index_catalog_hithink(tag)
        assert r.success and r.data["count"] == 2
    assert not p.get_ths_index_catalog_hithink("invalid").success

    rm = p.get_ths_index_constituents_hithink("886033.TI")
    assert rm.success and rm.data["count"] == 2
    assert not p.get_ths_index_constituents_hithink("886033.TI,885959.TI").success

    # Snapshot contract passes strict tracked_theme_members & theme_launch validators
    cat_snap = p.get_concept_catalog_snapshot(today)
    assert cat_snap.success
    assert cat_snap.source == ttm.HITHINK_CATALOG
    parsed_cat = ttm._catalog_rows(cat_snap.data, today)
    assert parsed_cat["886033.TI"] == "共封装光学(CPO)"

    mem_snap = p.get_theme_member_snapshot(today, ["886033.TI"])
    assert mem_snap.success
    assert mem_snap.source == tl.HITHINK_SOURCE
    parsed_mem = tl._members(mem_snap.data, "886033.TI", today)
    assert parsed_mem == {"300308.SZ": "中际旭创", "920185.BJ": "贝特瑞"}

    # Historical date must fail-closed (no current backfill)
    assert not p.get_concept_catalog_snapshot("2025-01-02").success
    assert not p.get_theme_member_snapshot("2025-01-02", ["886033.TI"]).success


# ---------------------------------------------------------------------------
# 2. intraday_events: 盘中异动推送附实时归因与小时飙升排名
# ---------------------------------------------------------------------------

class _StubIntradayHithink(DataProvider):
    name = "hithink"
    priority = 5

    def __init__(self, anom_res, sky_res):
        super().__init__()
        self._anom = anom_res
        self._sky = sky_res

    def initialize(self) -> bool:
        return True

    def get_capabilities(self) -> list[str]:
        return ["get_intraday_anomaly_stocks", "get_skyrocket_list"]

    def get_intraday_anomaly_stocks(self, codes: list[str]) -> DataResult:
        return self._anom

    def get_skyrocket_list(self, period: str = "hour", limit: int = 50) -> DataResult:
        return self._sky


def test_intraday_events_enrichment_and_alert_formatting():
    captured_at = "2026-12-11T10:12:00+08:00"
    same_day_ms = int(datetime.fromisoformat(captured_at).timestamp() * 1000)

    reg = ProviderRegistry()
    reg.register(
        _StubIntradayHithink(
            anom_res=DataResult(
                data={
                    "timestamp": same_day_ms,
                    "items": [
                        {
                            "thscode": "300308.SZ",
                            "stock_name": "中际旭创",
                            "tag_name": "快速拉升",
                            "keyword_list": ["AI算力", "CPO概念"],
                            "analysis_content": "1、CPO板块拉升。（免责声明：仅供参考）",
                        }
                    ],
                },
                source="hithink:anomaly_analysis_stock",
            ),
            sky_res=DataResult(
                data={
                    "timestamp": same_day_ms,
                    "items": [
                        {"thscode": "300308.SZ", "name": "中际旭创", "rank": 3, "rank_change": 45, "rank_trend": "up"},
                        {"thscode": "000721.SZ", "name": "西安饮食", "rank": 7, "rank_change": -2, "rank_trend": "down"},
                    ],
                },
                source="hithink:skyrocket_list",
            ),
        )
    )

    alert = {
        "window_start_at": "2026-12-11T10:02:00+08:00",
        "market_median_pct": 0.12,
        "sectors": [],
        "anchors": [
            {"code": "300308.SZ", "name": "中际旭创", "price": 150.0, "interval_pct": 2.8, "pct_chg": 4.2, "direction": "up"},
            {"code": "000721.SZ", "name": "西安饮食", "price": 9.14, "interval_pct": 2.1, "pct_chg": 5.0, "direction": "up"},
        ],
    }

    meta = enrich_anchor_alerts(reg, alert, captured_at)
    assert meta["status"] == "complete"
    assert meta["matched"] == 2
    assert "免责声明" not in alert["anchors"][0]["hithink_context"]["summary"]

    title, body = format_alert(captured_at, alert)
    assert "锚点 2 只上冲" in title
    assert "**中际旭创（300308.SZ）**" in body
    assert "> [来源陈述] 同花顺异动（快速拉升）：AI算力、CPO概念；同花顺小时飙升榜第 3 名（↑45）" in body
    assert "> [事实] 同花顺小时飙升榜第 7 名（↓2）" in body


def test_intraday_events_rejects_stale_timestamp_and_preserves_legacy_format():
    captured_at = "2026-12-11T10:12:00+08:00"
    stale_ms = int(datetime.fromisoformat("2026-12-10T14:55:00+08:00").timestamp() * 1000)

    reg = ProviderRegistry()
    reg.register(
        _StubIntradayHithink(
            anom_res=DataResult(
                data={"timestamp": stale_ms, "items": [{"thscode": "300308.SZ", "tag_name": "涨停", "keyword_list": ["昨日旧数据"]}]},
                source="hithink:anomaly_analysis_stock",
            ),
            sky_res=DataResult(data=None, source="hithink:skyrocket_list", error="timeout"),
        )
    )
    alert = {
        "window_start_at": "2026-12-11T10:02:00+08:00",
        "market_median_pct": 0.0,
        "sectors": [],
        "anchors": [{"code": "300308.SZ", "name": "中际旭创", "price": 150.0, "interval_pct": 2.5, "pct_chg": 3.0, "direction": "up"}],
    }
    meta = enrich_anchor_alerts(reg, alert, captured_at)
    assert meta["matched"] == 0
    assert "hithink_context" not in alert["anchors"][0]
    assert format_hithink_context_line(alert["anchors"][0]) == ""
    _, body = format_alert(captured_at, alert)
    assert "同花顺" not in body


# ---------------------------------------------------------------------------
# 3. ths_index_verify: 目录 / 成分 / 与 Tushare 交叉对账
# ---------------------------------------------------------------------------

class _StubDualVerifyProvider(DataProvider):
    def __init__(self, name, priority, caps, handlers):
        super().__init__()
        self.name = name
        self.priority = priority
        self._caps = caps
        for k, fn in handlers.items():
            setattr(self, k, fn)

    def initialize(self) -> bool:
        return True

    def get_capabilities(self) -> list[str]:
        return self._caps


def test_ths_index_verify_catalog_members_and_tushare_cross_check():
    reg = ProviderRegistry()
    reg.register(
        _StubDualVerifyProvider(
            "tushare",
            1,
            ["get_concept_catalog_snapshot", "get_theme_member_snapshot"],
            {
                "get_concept_catalog_snapshot": lambda day: DataResult(
                    data={
                        "date": day,
                        "rows": [
                            {"ts_code": "886033.TI", "name": "共封装光学(CPO)"},
                            {"ts_code": "885001.TI", "name": "仅TS概念"},
                        ],
                    },
                    source="tushare:ths_index:concept_snapshot",
                ),
                "get_theme_member_snapshot": lambda day, codes: DataResult(
                    data={
                        "date": day,
                        "themes": {
                            "886033.TI": {
                                "status": "complete",
                                "rows": [
                                    {"ts_code": "886033.TI", "con_code": "300308.SZ", "con_name": "中际旭创", "is_new": "Y"},
                                    {"ts_code": "886033.TI", "con_code": "000001.SZ", "con_name": "旧成分", "is_new": "N"},
                                ],
                            }
                        },
                    },
                    source="tushare:ths_member:snapshot",
                ),
            },
        )
    )
    reg.register(
        _StubDualVerifyProvider(
            "hithink",
            5,
            ["get_ths_index_catalog_hithink", "get_ths_index_constituents_hithink"],
            {
                "get_ths_index_catalog_hithink": lambda tag="cn_concept": DataResult(
                    data={
                        "tag": tag,
                        "timestamp": 1796955000000,
                        "count": 2,
                        "items": [
                            {"thscode": "886033.TI", "name": "共封装光学(CPO)"},
                            {"thscode": "889999.TI", "name": "新概念"},
                        ],
                    },
                    source=f"hithink:ths_index_list:{tag}",
                ),
                "get_ths_index_constituents_hithink": lambda code: DataResult(
                    data={
                        "thscode": code,
                        "timestamp": 1796955000000,
                        "count": 2,
                        "items": [
                            {"thscode": "300308.SZ", "ticker": "300308", "name": "中际旭创"},
                            {"thscode": "300502.SZ", "ticker": "300502", "name": "新易盛"},
                        ],
                    },
                    source="hithink:ths_stock_list",
                ),
            },
        )
    )

    cat = fetch_catalog(reg, "cn_concept", keyword="CPO")
    assert cat["status"] == "complete"
    assert cat["catalogs"]["cn_concept"]["count"] == 1

    mem = fetch_members(reg, "886033.TI", compare_tushare=True)
    assert mem["status"] == "complete"
    assert mem["tushare_comparison"]["overlap_count"] == 1
    assert mem["tushare_comparison"]["only_in_hithink_count"] == 1
    assert mem["tushare_comparison"]["only_in_tushare_count"] == 0

    ver = verify_concepts_against_tushare(reg, codes=["886033.TI"])
    assert ver["status"] == "complete"
    cc = ver["catalog_comparison"]
    assert cc["overlap_count"] == 1
    assert cc["only_in_hithink_count"] == 1
    assert cc["only_in_tushare_count"] == 1
    assert ver["member_comparisons"]["886033.TI"]["overlap_count"] == 1
