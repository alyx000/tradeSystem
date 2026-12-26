"""同花顺开放平台三项集成单元测试：炸板兜底、北交所竞价与核验、盘后增量事实与复盘/最票只读对照。"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sqlite3
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from analyzers import broken_board_pool as bbp
from analyzers import hithink_post_signals as hps
from providers.base import DataProvider, DataResult
from providers.registry import ProviderRegistry
from services import course_opening_auction as coa
from services.daily_leaders.renderer import render_markdown as render_daily_leaders_md


# ---------------------------------------------------------------------------
# 1. broken_board_pool: 东财失败自动兜底同花顺 + readback + apply_rates
# ---------------------------------------------------------------------------

def _hithink_broken_payload(day="2026-12-11"):
    return {
        "trade_date": day,
        "date_ms": 1796918400000,
        "timestamp": 1796980000000,
        "total": 2,
        "pages": 1,
        "items": [
            {
                "thscode": "603580.SH",
                "ticker": "603580",
                "name": "艾艾精工",
                "last_price": 63.0,
                "price_change_ratio_pct": 8.15,
                "open_times": 1,
                "turnover_ratio_pct": 3.96,
                "turnover": 321105830.0,
                "first_seal_time": "10:42",
                "last_seal_time": "10:48",
            },
            {
                "thscode": "000010.SZ",
                "ticker": "000010",
                "name": "*ST样本",
                "last_price": 4.2,
                "price_change_ratio_pct": 3.1,
                "open_times": 2,
                "turnover_ratio_pct": 5.5,
                "turnover": 12000000.0,
                "first_seal_time": "09:35",
                "last_seal_time": "09:40",
            },
        ],
    }


def test_broken_board_pool_hithink_fallback_and_readback():
    day = "2026-12-11"
    now = datetime(2026, 12, 11, 20, 0, tzinfo=bbp.TZ)

    def broken_em(_):
        raise ConnectionError("东财超时")

    block = bbp.collect(day, fetch=broken_em, fallback_fetch=lambda _: _hithink_broken_payload(day), now=now)
    assert block["status"] == "complete"
    assert block["source"] == bbp.HITHINK_SOURCE
    assert block["count"] == 2
    assert block["count_ex_st"] == 1
    assert block["primary_attempt"]["source"] == bbp.SOURCE
    assert block["primary_attempt"]["status"] == "source_failed"
    assert block["stocks"][0]["code"] == "603580.SH"
    assert block["stocks"][0]["first_seal_time"] == "10:42:00"
    assert block["stocks"][0]["break_times"] == 1

    # readback must verify Hithink payload & reject tampered/unknown source
    restored = bbp.readback(block, day)
    assert restored is not None
    assert restored["source"] == bbp.HITHINK_SOURCE
    assert restored["source_sha256"] == block["source_sha256"]
    assert bbp.readback(dict(block, source="unknown"), day) is None

    # apply_rates reports actual broken_source
    lu = {"stocks": [{"code": "000001.SZ"}], "count": 1}
    bbp.apply_rates(lu, block, lu["stocks"], sealed_source="tushare:limit_list_d")
    assert lu["seal_rate_scope"]["broken_source"] == bbp.HITHINK_SOURCE
    assert "同花顺" in lu["seal_rate_scope"]["broken_scope"]
    assert lu["seal_rate_pct_ex_st"] == 50.0


def test_broken_board_pool_before_close_never_calls_fallback():
    day = "2026-12-11"
    now = datetime(2026, 12, 11, 15, 30, tzinfo=bbp.TZ)
    block = bbp.collect(
        day,
        fetch=lambda _: pytest.fail("盘前不应请求东财"),
        fallback_fetch=lambda _: pytest.fail("盘前不应请求同花顺"),
        now=now,
    )
    assert block["status"] == "source_failed"


# ---------------------------------------------------------------------------
# 2. course_opening_auction: 北交所补齐 + 交叉核验 + 日期/状态守卫
# ---------------------------------------------------------------------------

def _make_cal_db(tmp_path):
    db = tmp_path / "cal.db"
    if db.exists():
        return db
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE trade_calendar(date text,is_open integer,exchange text)")
        c.execute(
            """WITH RECURSIVE d(x) AS (SELECT '2026-01-01' UNION ALL SELECT date(x,'+1 day') FROM d
               WHERE x<'2026-12-31') INSERT INTO trade_calendar SELECT x,cast(strftime('%w',x) as integer)
               between 1 and 5,'SSE' FROM d"""
        )
    return db


@pytest.mark.parametrize("reference_from_daily", [False, True])
def test_course_opening_auction_hithink_fills_bj_and_corroborates_sh(tmp_path, reference_from_daily):
    day = "2026-12-11"
    sh_code = "688797.SH"
    bj_code = "920185.BJ"
    now = datetime.fromisoformat(f"{day}T09:35:00+08:00")
    ts_ms = int(now.timestamp() * 1000)

    def build_roster(conn, d, cal):
        members = [
            {"code": sh_code, "core": True, "previous_limit_up": False, "groups": []},
            {"code": bj_code, "core": True, "previous_limit_up": True, "groups": []},
        ]
        obj = {"trade_date": d, "as_of_date": cal["previous"], "cutoff_at": f"{d}T09:15:00+08:00", "members": members, "gaps": []}
        return {**obj, "sha256": coa.data.digest(obj)}

    # Tushare only returns SH stock (simulates missing BJ stock)
    def primary_query(_):
        return [{"ts_code": sh_code, "trade_date": "20261211", "price": 207.81, "vol": 159992, "amount": 33247938.0, "pre_close": 212.16}]

    def ht_query(_day, _codes):
        return {
            "stage": "final",
            "timestamp": ts_ms,
            "auction_phase": "closed",
            "data_status": "ready",
            "items": [
                {
                    "thscode": sh_code,
                    "auction_price": 207.81,
                    "auction_volume": 1599.92,
                    "auction_amount": 33247938.0,
                    "pre_close_price": 212.16,
                    "auction_unmatched": 69.25,
                    "auction_turnover_pct": 0.41,
                },
                {
                    "thscode": bj_code,
                    "auction_price": 16.18,
                    "auction_volume": 202.0,
                    "auction_amount": 326836.0,
                    "pre_close_price": None if reference_from_daily else 16.41,
                    "auction_unmatched": -152.08,
                    "auction_turnover_pct": 0.0018,
                },
            ],
        }

    res = coa.capture(
        day,
        "USER",
        root=tmp_path / "out",
        db_path=_make_cal_db(tmp_path),
        now=now,
        build_selection=build_roster,
        query=primary_query,
        load_references=lambda *a: {bj_code: {"open": 16.18, "pre_close": 16.41}} if reference_from_daily else {},
        hithink_query=ht_query,
    )
    assert res["status"] == "complete"
    assert res["coverage"]["observed"] == 2
    assert res["coverage"]["hithink_observed"] == 1
    assert res["coverage"]["hithink_corroborated"] == 1
    # BJ filled via Hithink
    bj_obs = res["observations"][bj_code]
    assert bj_obs["source"] == coa.HITHINK_SOURCE
    assert bj_obs["pre_close"] == 16.41
    assert bj_obs["pre_close_source"] == ("tushare:daily" if reference_from_daily else coa.HITHINK_SOURCE)
    assert bj_obs["volume_shares"] == 20200
    assert bj_obs["amount_cny"] == 326836.0
    assert bj_obs["hithink_metrics"]["auction_unmatched"] == -152.08
    # SH corroborated without mutating original observation
    sh_obs = res["observations"][sh_code]
    assert sh_obs["source"] == coa.SOURCE
    assert sh_obs["pre_close_source"] == coa.SOURCE
    assert sh_obs["hithink_corroboration"]["consistent"] is True
    assert sh_obs["hithink_corroboration"]["auction_unmatched"] == 69.25


def test_course_opening_auction_hithink_rejects_not_ready_and_historical_replay(tmp_path):
    day = "2026-12-11"
    bj_code = "920185.BJ"

    def build_roster(conn, d, cal):
        members = [{"code": bj_code, "core": True, "previous_limit_up": False, "groups": []}]
        obj = {"trade_date": d, "as_of_date": cal["previous"], "cutoff_at": f"{d}T09:15:00+08:00", "members": members, "gaps": []}
        return {**obj, "sha256": coa.data.digest(obj)}

    # Historical replay (next day): must NOT call hithink_query
    res_hist = coa.capture(
        day,
        "USER",
        dry_run=True,
        root=tmp_path / "out1",
        db_path=_make_cal_db(tmp_path),
        now=datetime.fromisoformat("2026-12-12T10:00:00+08:00"),
        build_selection=build_roster,
        query=lambda _: [],
        load_references=lambda *a: {},
        hithink_query=lambda *a: pytest.fail("历史回放不得调用无日期参数的实时终态快照"),
    )
    assert res_hist["status"] == "source_failed"
    assert res_hist["hithink_attempt"]["status"] == "skipped"

    # Same day but data_status == not_ready: must reject
    now = datetime.fromisoformat(f"{day}T09:35:00+08:00")
    res_nr = coa.capture(
        day,
        "USER",
        dry_run=True,
        root=tmp_path / "out2",
        db_path=_make_cal_db(tmp_path),
        now=now,
        build_selection=build_roster,
        query=lambda _: [],
        load_references=lambda *a: {},
        hithink_query=lambda *a: {
            "timestamp": int(now.timestamp() * 1000),
            "data_status": "not_ready",
            "auction_phase": "closed",
            "items": [{"thscode": bj_code, "auction_price": 16.18, "auction_volume": 202, "auction_amount": 326836}],
        },
    )
    assert res_nr["status"] == "source_failed"
    assert res_nr["hithink_attempt"]["status"] == "not_ready"


# ---------------------------------------------------------------------------
# 3. hithink_post_signals: 盘后三项增量、过滤非A股、复盘摘要、最票只读对照
# ---------------------------------------------------------------------------

class _StubHithinkProvider(DataProvider):
    name = "hithink"
    priority = 5

    def __init__(self, hot_res, hm_res, anom_res):
        super().__init__()
        self._hot = hot_res
        self._hm = hm_res
        self._anom = anom_res

    def initialize(self) -> bool:
        return True

    def get_capabilities(self) -> list[str]:
        return [
            "get_hot_stock_list_history",
            "get_dragon_tiger_hithink",
            "get_anomaly_analysis_range",
        ]

    def get_hot_stock_list_history(self, date: str) -> DataResult:
        return self._hot

    def get_dragon_tiger_hithink(self, date: str, board_type: str = "all") -> DataResult:
        return self._hm

    def get_anomaly_analysis_range(self, begin_date: str, end_date: str, thscode: str | None = None) -> DataResult:
        return self._anom


def test_hithink_post_signals_collect_render_and_comparisons():
    day = "2026-12-11"
    reg = ProviderRegistry()
    reg.register(
        _StubHithinkProvider(
            hot_res=DataResult(
                data={"date": day, "items": [{"thscode": "000721.SZ", "name": "西安饮食", "rank": 2}]},
                source="hithink:hot_stock_list_history",
            ),
            hm_res=DataResult(
                data={
                    "trade_date": day,
                    "hot_money_items": [
                        {
                            "name": "杭州帮",
                            "buying": 85000000.0,
                            "rows": [
                                {
                                    "thscode": "000721.SZ",
                                    "name": "西安饮食",
                                    "change": 0.0998,
                                    "hot_money_item_net_value": 45000000.0,
                                    "hot_money_net_value": 60000000.0,
                                    "hot_rank": 2,
                                    "range_days": 1,
                                    "concept_list": [{"name": "旅游"}],
                                }
                            ],
                        }
                    ],
                },
                source="hithink:dragon_tiger:hot_money",
            ),
            anom_res=DataResult(
                data={
                    "begin_date": day,
                    "end_date": day,
                    "was_truncated": False,
                    "items": [
                        {
                            "analysis_id": "1001",
                            "domain": "A_SHARES",
                            "tag_code": "LIMIT_UP",
                            "tag_name": "涨停",
                            "key_word_list": ["扩内需", "资产出售"],
                            "analysis_content": "行业原因：扩内需。\n\n（免责声明：仅供参考）",
                            "link_url": "https://flow.10jqka.com.cn/app/anomaly_analysis/?marketId=33&thsHqCode=000721&date=2026-12-11",
                        },
                        {
                            "analysis_id": "1002",
                            "domain": "HK_SHARES",
                            "tag_code": "SHARP_RISE",
                            "tag_name": "大涨",
                            "key_word_list": ["港股"],
                            "analysis_content": "港股异动",
                            "link_url": "https://flow.10jqka.com.cn/app/anomaly_analysis/?marketId=177&thsHqCode=HK0700&date=2026-12-11",
                        },
                    ],
                },
                source="hithink:news_anomaly_analysis",
            ),
        )
    )

    block = hps.collect(reg, day)
    assert block["status"] == "complete"
    assert block["hot_stocks"]["count"] == 1
    assert block["hot_money"]["group_count"] == 1
    # Only A_SHARES kept; HK_SHARES excluded; disclaimer stripped
    assert block["anomaly_analysis"]["raw_total"] == 2
    assert block["anomaly_analysis"]["a_share_count"] == 1
    assert block["anomaly_analysis"]["items"][0]["code"] == "000721.SZ"
    assert "免责声明" not in block["anomaly_analysis"]["items"][0]["summary"]
    assert block["anomaly_analysis"]["data_label"] == "[来源陈述]"

    md = hps.render_markdown(block, day)
    assert "西安饮食" in md and "杭州帮" in md and "[来源陈述]" in md

    summary = hps.build_review_summary(block)
    assert summary["status"] == "complete"
    assert len(summary["anomaly_analysis"]["limit_up_anomalies"]) == 1

    # Daily leaders post-selection read-only comparison
    comp = hps.build_daily_leaders_comparison(
        [{"stock": "000721.SZ 西安饮食", "stock_code": "000721.SZ", "sector": "餐饮"}],
        block,
    )
    assert comp["status"] == "complete"
    assert len(comp["items"]) == 1
    assert comp["items"][0]["hot_rank"] == 2
    assert comp["items"][0]["hot_money_groups"][0]["name"] == "杭州帮"

    leader_md = render_daily_leaders_md(
        {
            "date": day,
            "top_leaders": [{"stock": "000721.SZ 西安饮食", "sector": "餐饮", "leader_role": "连板核心", "board_type": "10cm"}],
            "hithink_comparison": comp,
        }
    )
    assert "同花顺人气 / 游资 / 异动对照（不参与评选）" in leader_md
    assert "第 2 名" in leader_md
    assert "杭州帮" in leader_md
    assert "[来源陈述]" in leader_md


def test_hithink_post_signals_partial_and_all_failed():
    day = "2026-12-11"
    empty_reg = ProviderRegistry()
    failed_block = hps.collect(empty_reg, day)
    assert failed_block["status"] == "source_failed"
    assert len(failed_block["gaps"]) == 3

    partial_reg = ProviderRegistry()
    partial_reg.register(
        _StubHithinkProvider(
            hot_res=DataResult(
                data={"date": day, "items": [{"thscode": "600519.SH", "name": "贵州茅台", "rank": 1}]},
                source="hithink:hot_stock_list_history",
            ),
            hm_res=DataResult(data=None, source="hithink:dragon_tiger:hot_money", error="timeout"),
            anom_res=DataResult(data=None, source="hithink:news_anomaly_analysis", error="timeout"),
        )
    )
    partial_block = hps.collect(partial_reg, day)
    assert partial_block["status"] == "partial"
    assert partial_block["hot_stocks"]["count"] == 1
    assert partial_block["hot_money"]["group_count"] is None
    assert len(partial_block["gaps"]) == 2


def test_course_opening_auction_hithink_conflict_marks_partial(tmp_path):
    day = "2026-12-11"
    sh_code = "688797.SH"
    now = datetime.fromisoformat(f"{day}T09:35:00+08:00")
    ts_ms = int(now.timestamp() * 1000)

    def build_roster(conn, d, cal):
        members = [{"code": sh_code, "core": True, "previous_limit_up": False, "groups": []}]
        obj = {"trade_date": d, "as_of_date": cal["previous"], "cutoff_at": f"{d}T09:15:00+08:00", "members": members, "gaps": []}
        return {**obj, "sha256": coa.data.digest(obj)}

    res = coa.capture(
        day,
        "USER",
        dry_run=True,
        root=tmp_path / "out",
        db_path=_make_cal_db(tmp_path),
        now=now,
        build_selection=build_roster,
        query=lambda _: [{"ts_code": sh_code, "trade_date": "20261211", "price": 10.0, "vol": 1000, "amount": 10000.0, "pre_close": 9.5}],
        load_references=lambda *a: {},
        hithink_query=lambda *a: {
            "timestamp": ts_ms,
            "data_status": "ready",
            "auction_phase": "closed",
            "items": [{"thscode": sh_code, "auction_price": 10.5, "auction_volume": 10.0, "auction_amount": 10500.0, "pre_close_price": 9.5}],
        },
    )
    assert res["status"] == "partial"
    assert res["observations"][sh_code]["price"] == 10.0
    assert res["observations"][sh_code]["hithink_corroboration"]["consistent"] is False
    assert sh_code in res["auction_source_conflicts"]


def test_course_opening_auction_hithink_tdx_odd_lot_rounding_is_consistent():
    fact = {
        "status": "matched",
        "source": "tdx:history_transaction",
        "price": 9.14,
        "volume_shares": 4308300,
        "amount_cny": 39377862.0,
    }
    ht_trade = {
        "status": "matched",
        "price": 9.14,
        "volume_shares": 4308279,
        "amount_cny": 39377670.0,
    }
    assert coa._trades_consistent(fact, ht_trade) is True
    # Over 50 shares diff must still flag conflict
    assert coa._trades_consistent(fact, {**ht_trade, "volume_shares": 4308100, "amount_cny": 39376034.0}) is False


def test_setup_providers_registers_hithink():
    import main as main_mod
    reg = main_mod.setup_providers({"providers": {"hithink": {"enabled": True, "priority": 5}}})
    ht = reg.get_provider("hithink")
    assert ht is not None
    assert ht.priority == 5
    assert "get_auction_snapshot" in ht.get_capabilities()
    assert "get_limit_break_pool" in ht.get_capabilities()
