"""活跃持仓盘后深度体检（holdings_checkup）单元测试。"""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from providers.base import DataProvider, DataResult
from providers.registry import ProviderRegistry
from services.holdings_checkup.collector import TZ
from services.holdings_checkup.service import run


def _make_db(tmp_path: Path, *, include_holdings: bool = True) -> Path:
    db = tmp_path / "trade.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE trade_calendar(date text, is_open integer, exchange text)")
        c.execute(
            """WITH RECURSIVE d(x) AS (SELECT '2026-01-01' UNION ALL SELECT date(x,'+1 day') FROM d
               WHERE x<'2026-12-31') INSERT INTO trade_calendar SELECT x, cast(strftime('%w',x) as integer)
               between 1 and 5, 'SSE' FROM d"""
        )
        c.execute(
            "CREATE TABLE holdings(id integer primary key, stock_code text, stock_name text, sector text, "
            "shares integer, entry_date text, entry_price real, current_price real, stop_loss real, "
            "target_price real, position_ratio real, status text, entry_reason text, thesis_id integer)"
        )
        c.execute(
            "CREATE TABLE trade_thesis(id integer primary key, stock_code text, stock_name text, opened_at text, "
            "status text, entry_reason text, failure_condition text, target_price real, stop_loss real, "
            "trade_mode text, sector text, planned_position_pct real, notes text)"
        )
        c.execute("CREATE TABLE daily_market(date text primary key, raw_data text)")
        if include_holdings:
            c.execute(
                "INSERT INTO trade_thesis VALUES (10, '601579.SH', '会稽山', '2026-12-10', 'open', "
                "'4板换手龙', '跌破27.5走人', 32.0, 27.5, 'sentiment_relay', '大消费', 15.0, '')"
            )
            c.execute(
                "INSERT INTO holdings VALUES (1, '601579.SH', '会稽山', '大消费', 1000, '2026-12-10', "
                "29.30, 27.70, 27.5, 32.0, 15.0, 'active', '4板换手龙', 10)"
            )
            c.execute(
                "INSERT INTO holdings VALUES (2, '920092.BJ', '汉鑫科技', '算力', 500, '2026-12-10', "
                "44.50, 43.00, 40.0, NULL, 8.0, 'active', '北交算力', NULL)"
            )
            c.execute(
                "INSERT INTO holdings VALUES (3, '000001.SZ', '已平仓股', '银行', 0, '2026-12-01', "
                "10.0, 10.5, NULL, NULL, 0.0, 'closed', '', NULL)"
            )
    return db


class _StubCheckupProvider(DataProvider):
    name = "stub"
    priority = 1

    def initialize(self) -> bool:
        return True

    def get_capabilities(self) -> list[str]:
        return [
            "get_stock_ticks",
            "get_hot_stock_rank_trend",
            "get_stock_notices_hithink",
            "get_notice_detail_hithink",
            "get_dragon_tiger_stock_institution",
            "get_anomaly_analysis_range",
            "get_abnormal_monitor_list",
        ]

    def get_stock_ticks(self, stock_code: str, trade_date: str | None = None) -> DataResult:
        return DataResult(data={"raw": stock_code}, source="tencent:ticks")

    def get_hot_stock_rank_trend(self, thscode: str, start_date: str, end_date: str) -> DataResult:
        return DataResult(
            data={"items": [{"date": "2026-12-10", "rank": 18}, {"date": "2026-12-11", "rank": 17}]},
            source="hithink:hot_stock_rank_trend",
        )

    def get_stock_notices_hithink(self, thscode: str, limit: int = 10) -> DataResult:
        if thscode == "601579.SH":
            return DataResult(
                data={
                    "items": [
                        {"date": "2026-12-11", "title": "股票交易异常波动公告", "seq": "60821559", "pc_url": "https://example.com/1"},
                    ]
                },
                source="hithink:news_notice_list",
            )
        return DataResult(data={"items": []}, source="hithink:news_notice_list")

    def get_notice_detail_hithink(self, seq: str) -> DataResult:
        return DataResult(
            data={"seq": seq, "summary": {"items": [{"title": "提示", "content": "连续3日偏离值超20%"}]}},
            source="hithink:news_notice_detail",
        )

    def get_dragon_tiger_stock_institution(self, thscode: str, date: str) -> DataResult:
        if thscode == "601579.SH":
            return DataResult(
                data={
                    "items": [
                        {"range_days": 1, "org_buy_value": 50000000.0, "org_sell_value": 10000000.0, "org_net_value": 40000000.0, "org_buy_num": 2, "org_sell_num": 1}
                    ]
                },
                source="hithink:dragon_tiger_stock_institution",
            )
        return DataResult(data={"items": []}, source="hithink:dragon_tiger_stock_institution")

    def get_anomaly_analysis_range(self, begin_date: str, end_date: str, thscode: str | None = None) -> DataResult:
        return DataResult(
            data={"items": [{"tag_name": "大跌", "key_word_list": ["高位分歧"], "analysis_content": "高位获利回吐。"}]},
            source="hithink:news_anomaly_analysis",
        )

    def get_abnormal_monitor_list(self, state: str = "current", max_pages: int = 10) -> DataResult:
        return DataResult(
            data={"items": [{"thscode": "601579.SH", "monitor_label": "严重异动", "start_date_ms": 1796918400000, "end_date_ms": 1797523200000}]},
            source="hithink:abnormal_monitor_list",
        )


def _fake_summarizer(_payload):
    return {
        "complete": True,
        "complete_reason": None,
        "overview": {
            "session_amount": 2411198483.0,
            "amount_diff": 0.0,
            "first_price": 29.48,
            "last_price": 27.70,
            "high_price": 29.98,
            "low_price": 27.29,
            "open_auction_amount": 59879776.0,
            "close_auction_amount": 41485988.0,
        },
        "active_flow": {"net_active": -109258596.0, "buy_pct": 44.06, "sell_pct": 48.60},
        "size_tiers": {
            "large": {"share_pct": 57.33, "net_active": -120437356.0},
            "medium": {"net_active": -3858761.0},
            "small": {"net_active": 15037521.0},
        },
        "poc_price": 29.52,
        "price_profile_top": [{"price": 29.52, "amount": 88225453.0, "net_active": -49815153.0}],
        "periods": [
            {"key": "open_30m", "label": "早盘前30分钟", "amount": 1147818442.0, "share_pct": 47.6, "net_active": 30002033.0, "window_move_pct": -4.3}
        ],
    }


def test_holdings_checkup_full_5_dimensions_and_bj_skip(tmp_path):
    day = "2026-12-11"
    db = _make_db(tmp_path)
    reg = ProviderRegistry()
    reg.register(_StubCheckupProvider())
    out_dir = tmp_path / "out"

    res = run(
        reg,
        date=day,
        input_by="USER",
        root=out_dir,
        db_path=db,
        now=datetime(2026, 12, 11, 20, 15, tzinfo=TZ),
        tick_summarizer=_fake_summarizer,
    )
    assert res["status"] == "complete"
    assert res["count"] == 2  # only active holdings (closed stock excluded!)
    md = (out_dir / f"{day}.md").read_text(encoding="utf-8")
    data = json.loads((out_dir / f"{day}.json").read_text(encoding="utf-8"))
    assert data["sha256"]

    # 601579.SH checks
    assert "会稽山" in md and "大单净流出、小单净买入" in md
    assert "29.52 元" in md and "跌破27.5走人" in md
    assert "严重异动" in md and "[来源陈述] 提示：连续3日偏离值超20%" in md
    assert "龙虎榜机构" in md and "+4000万" in md
    assert "已平仓股" not in md

    # 920092.BJ skips Tencent ticks gracefully without failing checkup
    bj = next(x for x in data["holdings"] if x["code"] == "920092.BJ")
    assert bj["ticks"]["status"] == "skipped"
    assert "北交所" in bj["ticks"]["reason"]


def test_holdings_checkup_skips_closed_day_and_before_close(tmp_path):
    db = _make_db(tmp_path)
    reg = ProviderRegistry()
    r_sat = run(reg, date="2026-12-12", input_by="USER", dry_run=True, db_path=db, now=datetime(2026, 12, 12, 20, 15, tzinfo=TZ))
    assert r_sat["status"] == "skipped"
    r_early = run(reg, date="2026-12-11", input_by="USER", dry_run=True, db_path=db, now=datetime(2026, 12, 11, 14, 0, tzinfo=TZ))
    assert r_early["status"] == "skipped"


def test_holdings_checkup_launchd_files():
    root = Path(__file__).resolve().parents[2]
    runner = (root / "deploy/launchd/holdings-checkup-runner.sh").read_text(encoding="utf-8")
    plist = (root / "deploy/launchd/com.alyx.tradesystem.holdings-checkup.plist").read_text(encoding="utf-8")
    assert "scripts/project-python scripts/tools/holdings_checkup.py --input-by launchd" in runner
    assert "com.alyx.tradesystem.holdings-checkup" in plist
    assert "<key>RunAtLoad</key>\n    <false/>" in plist
