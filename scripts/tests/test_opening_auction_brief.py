"""09:25 集合竞价终态盘前速览（opening_auction_brief）单元测试。"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from providers.base import DataProvider, DataResult
from providers.registry import ProviderRegistry
from services.opening_auction_brief.collector import TZ
from services.opening_auction_brief.formatter import MAX_DINGTALK_BYTES, render_markdown
from services.opening_auction_brief.service import run


def _make_test_db(tmp_path: Path, prev_day: str = "2026-12-10") -> Path:
    db = tmp_path / "trade.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE trade_calendar(date text, is_open integer, exchange text)")
        c.execute(
            """WITH RECURSIVE d(x) AS (SELECT '2026-01-01' UNION ALL SELECT date(x,'+1 day') FROM d
               WHERE x<'2026-12-31') INSERT INTO trade_calendar SELECT x, cast(strftime('%w',x) as integer)
               between 1 and 5, 'SSE' FROM d"""
        )
        c.execute("CREATE TABLE holdings(id integer primary key, stock_code text, stock_name text, status text)")
        c.execute("INSERT INTO holdings(stock_code, stock_name, status) VALUES ('600519', '贵州茅台', 'active')")
        c.execute("INSERT INTO holdings(stock_code, stock_name, status) VALUES ('920185.BJ', '贝特瑞', 'active')")
        c.execute("CREATE TABLE watchlist(id integer primary key, stock_code text, stock_name text, tier text, status text, add_date text)")
        c.execute("INSERT INTO watchlist(stock_code, stock_name, tier, status, add_date) VALUES ('300308.SZ', '中际旭创', 'tier1', 'watching', '2026-12-09')")
        c.execute("CREATE TABLE daily_market(date text primary key, raw_data text)")
        prev_raw = {
            "date": prev_day,
            "raw_data": {
                "limit_up": {
                    "stocks": [
                        {"code": "000721.SZ", "name": "西安饮食", "limit_times": 4, "industry": "餐饮"},
                        {"code": "002685.SZ", "name": "华东重机", "limit_times": 2, "industry": "信创"},
                        {"code": "000001.SZ", "name": "首板样本", "limit_times": 1, "industry": "银行"},
                        {"code": "000010.SZ", "name": "*ST样本", "limit_times": 3, "industry": "ST"},
                    ]
                }
            },
        }
        c.execute("INSERT INTO daily_market(date, raw_data) VALUES (?, ?)", (prev_day, json.dumps(prev_raw, ensure_ascii=False)))
    return db


class _StubAuctionProvider(DataProvider):
    name = "hithink"
    priority = 5

    def __init__(self, *, snap_seq, bench_res, opp_fn):
        super().__init__()
        self._snap_seq = list(snap_seq)
        self._bench = bench_res
        self._opp_fn = opp_fn
        self.snap_calls = 0

    def initialize(self) -> bool:
        return True

    def get_capabilities(self) -> list[str]:
        return [
            "get_auction_snapshot",
            "get_auction_short_term_benchmark",
            "get_auction_opportunities",
        ]

    def get_auction_snapshot(self, codes: list[str], stage: str = "final") -> DataResult:
        idx = min(self.snap_calls, len(self._snap_seq) - 1)
        self.snap_calls += 1
        return self._snap_seq[idx]

    def get_auction_short_term_benchmark(self, date: str) -> DataResult:
        return self._bench

    def get_auction_opportunities(self, date: str, **kwargs) -> DataResult:
        return self._opp_fn(date, **kwargs)


class _StubPusher:
    def __init__(self, ok=True):
        self.ok = ok
        self.sent = []

    def initialize(self) -> bool:
        return True

    def send_markdown(self, title: str, content: str, channel: str = "default") -> bool:
        self.sent.append((title, content))
        return self.ok


def test_same_day_wait_ready_push_dedup_and_rare_signals(tmp_path):
    day = "2026-12-11"
    db = _make_test_db(tmp_path)
    clock_state = [datetime(2026, 12, 11, 9, 25, 35, tzinfo=TZ)]
    sleeps = []

    def fake_sleep(sec):
        sleeps.append(sec)
        clock_state[0] += timedelta(seconds=sec)

    ready_ts = int(datetime(2026, 12, 11, 9, 25, 45, tzinfo=TZ).timestamp() * 1000)

    snap_not_ready = DataResult(
        data={"timestamp": ready_ts, "data_status": "not_ready", "auction_phase": "call", "items": []},
        source="hithink:auction_snapshot",
    )
    snap_ready = DataResult(
        data={
            "timestamp": ready_ts,
            "data_status": "ready",
            "auction_phase": "closed",
            "items": [
                {"thscode": "000721.SZ", "name": "西安饮食", "auction_price": 9.14, "auction_pct": 9.99, "auction_amount": 39370000, "auction_yesterday_ratio_pct": 18.5, "auction_unmatched": 795000},
                {"thscode": "002685.SZ", "name": "华东重机", "auction_price": 8.0, "auction_pct": 7.81, "auction_amount": 25000000, "auction_yesterday_ratio_pct": 12.0, "auction_unmatched": 1200},
                {"thscode": "000001.SZ", "name": "首板样本", "auction_price": 11.0, "auction_pct": -5.5, "auction_amount": 8000000, "auction_yesterday_ratio_pct": 4.0, "auction_unmatched": -500},
                {"thscode": "600519.SH", "name": "贵州茅台", "auction_price": 1538.68, "auction_pct": 0.86, "auction_amount": 133249688, "auction_yesterday_ratio_pct": 2.1, "auction_unmatched": -1},
                {"thscode": "920185.BJ", "name": "贝特瑞", "auction_price": 17.0, "auction_pct": 3.6, "auction_amount": 5200000, "auction_yesterday_ratio_pct": 11.2, "auction_unmatched": 420},
                {"thscode": "300308.SZ", "name": "中际旭创", "auction_price": 150.0, "auction_pct": 4.2, "auction_amount": 48000000, "auction_yesterday_ratio_pct": 9.5, "auction_unmatched": 300},
            ],
        },
        source="hithink:auction_snapshot",
    )
    bench_res = DataResult(
        data={
            "trade_date": day,
            "items": [
                {"thscode": "000721.SZ", "name": "西安饮食", "auction_pct": 9.99, "tags": ["餐饮", "预制菜"]},
                {"thscode": "002579.SZ", "name": "中京电子", "auction_pct": -6.0, "tags": ["PCB", "CPO"]},
            ],
        },
        source="hithink:auction_short_term_benchmark",
    )

    def opp_fn(d, warn_types=None, thscodes=None, **kw):
        if thscodes:
            # 旧 watchlist 中的 300308.SZ 不应再出现在请求中
            assert "300308.SZ" not in thscodes
            return DataResult(
                data={
                    "trade_date": d,
                    "total": 1,
                    "items": [
                        {"thscode": "920185.BJ", "name": "贝特瑞", "warn_type": "68713", "warn_name": "竞价抢筹", "bid_price": 17.0, "bid_change_ratio": 0.036, "bid_amount": 5200000, "previous_amount": 100000000}
                    ],
                },
                source="hithink:auction_opportunities",
            )
        wt = (warn_types or [""])[0]
        if wt == "68712":
            return DataResult(
                data={
                    "trade_date": d,
                    "total": 2,
                    "items": [
                        {"thscode": "002451.SZ", "name": "摩恩电气", "warn_type": "68712", "warn_name": "涨停撤单", "bid_price": 6.5, "bid_change_ratio": -0.028, "bid_amount": 3500000, "previous_amount": 100000000},
                        {"thscode": "002999.SZ", "name": "小成交过滤", "warn_type": "68712", "warn_name": "涨停撤单", "bid_price": 5.0, "bid_change_ratio": -0.01, "bid_amount": 500000, "previous_amount": 50000000},
                    ],
                },
                source="hithink:auction_opportunities",
            )
        return DataResult(data={"trade_date": d, "total": 0, "items": []}, source="hithink:auction_opportunities")

    prov = _StubAuctionProvider(snap_seq=[snap_not_ready, snap_ready], bench_res=bench_res, opp_fn=opp_fn)
    reg = ProviderRegistry()
    reg.register(prov)
    pusher = _StubPusher(ok=True)
    out_root = tmp_path / "reports"

    res1 = run(
        reg,
        date=day,
        input_by="launchd",
        push=True,
        wait_ready=True,
        root=out_root,
        db_path=db,
        archive_root=tmp_path / "no-handwritten",
        clock_fn=lambda: clock_state[0],
        sleep_fn=fake_sleep,
        pusher=pusher,
    )
    assert res1["status"] == "complete"
    assert res1["pushed"] is True
    assert res1["delivery"] == "accepted"
    assert prov.snap_calls == 2 and sleeps == [10]
    assert len(pusher.sent) == 1
    title, body = pusher.sent[0]
    assert "盘前竞价速览 · 2026-12-11" in title
    assert len(body.encode("utf-8")) <= MAX_DINGTALK_BYTES
    assert "西安饮食" in body
    assert "贝特瑞" in body and "竞价抢筹" in body  # BJ holding included!
    assert "中际旭创" not in body  # legacy watchlist excluded!
    assert "摩恩电气" in body and "小成交过滤" not in body  # filtered by min amount!
    assert "贵州茅台" in body
    assert "---" in body  # 分区视觉留白与分隔线
    assert len(body.encode("utf-8")) <= 3000  # 精简紧凑
    assert (out_root / f"{day}.md").is_file()
    assert (out_root / f"{day}.json").is_file()

    # Re-running with identical content deduplicates DingTalk delivery
    prov2 = _StubAuctionProvider(snap_seq=[snap_ready], bench_res=bench_res, opp_fn=opp_fn)
    reg2 = ProviderRegistry()
    reg2.register(prov2)
    res2 = run(
        reg2,
        date=day,
        input_by="launchd",
        push=True,
        root=out_root,
        db_path=db,
        archive_root=tmp_path / "no-handwritten",
        clock_fn=lambda: clock_state[0],
        sleep_fn=fake_sleep,
        pusher=pusher,
    )
    assert res2["delivery"] == "deduplicated"
    assert len(pusher.sent) == 1


def test_skip_closed_day_before_0925_and_block_historical_push(tmp_path):
    db = _make_test_db(tmp_path)
    reg = ProviderRegistry()

    # Saturday -> skipped
    r_sat = run(
        reg,
        date="2026-12-12",
        input_by="USER",
        dry_run=True,
        db_path=db,
        now=datetime(2026, 12, 12, 10, 0, tzinfo=TZ),
    )
    assert r_sat["status"] == "skipped"

    # Same day 09:20 -> skipped
    r_early = run(
        reg,
        date="2026-12-11",
        input_by="USER",
        dry_run=True,
        db_path=db,
        now=datetime(2026, 12, 11, 9, 20, tzinfo=TZ),
    )
    assert r_early["status"] == "skipped"

    # Historical replay with push=True -> never calls snapshot & blocks DingTalk push
    prov = _StubAuctionProvider(
        snap_seq=[DataResult(data=None, source="hithink", error="should not call")],
        bench_res=DataResult(data={"trade_date": "2026-12-11", "items": [{"thscode": "000721.SZ", "name": "西安饮食", "auction_pct": 9.99, "tags": ["餐饮"]}]}, source="hithink:auction_short_term_benchmark"),
        opp_fn=lambda d, **kw: DataResult(data={"trade_date": d, "total": 0, "items": []}, source="hithink:auction_opportunities"),
    )
    reg.register(prov)
    pusher = _StubPusher(ok=True)
    r_hist = run(
        reg,
        date="2026-12-11",
        input_by="USER",
        push=True,
        root=tmp_path / "hist",
        db_path=db,
        archive_root=tmp_path / "no-handwritten",
        now=datetime(2026, 12, 12, 10, 0, tzinfo=TZ),
        pusher=pusher,
    )
    assert r_hist["mode"] == "historical_replay"
    assert prov.snap_calls == 0
    assert r_hist["delivery"] == "blocked_historical"
    assert len(pusher.sent) == 0


def test_handwritten_anchor_extraction_ignores_prose_mentions():
    from services.opening_auction_brief.collector import _extract_handwritten_anchors

    sample = """
#### 3）情绪核心（L1，人工维护，定稿 2 只）

| 股票 | 节点与标签 | 表现 |
| --- | --- | --- |
| **盛合晶微** `688820.SH` | 1117 | +7.65% |
| **汉鑫科技** `920092.BJ` | 1127 | +10.81% |

#### 4）连续跌停

[事实] 当日全市场非 ST 首日跌停仅 1 只（**博菲电气 `001255.SZ` -10.00%**）。

#### 12）最（L2 · 定稿 1 只）

| 序号 | 角色 | 股票 | 事实 |
| --- | --- | --- | --- |
| **01** | 龙头 | **西安饮食** `000721.SZ` | 4连板 |
"""
    extracted = _extract_handwritten_anchors(sample)
    codes = {c for c, _, _ in extracted}
    assert codes == {"688820.SH", "920092.BJ", "000721.SZ"}
    assert "001255.SZ" not in codes
    assert ("688820.SH", "盛合晶微", "L1核心") in extracted
    assert ("000721.SZ", "西安饮食", "L2最票") in extracted


def test_launchd_runner_and_plist_conventions():
    root = Path(__file__).resolve().parents[2]
    runner = (root / "deploy/launchd/opening-auction-brief-runner.sh").read_text(encoding="utf-8")
    plist = (root / "deploy/launchd/com.alyx.tradesystem.opening-auction-brief.plist").read_text(encoding="utf-8")
    assert "DINGTALK_WEBHOOK_TOKEN=${DINGTALK_WEBHOOK_TOKEN:+set}" in runner
    assert "scripts/project-python scripts/tools/opening_auction_brief.py" in runner
    assert "--push --wait-ready --input-by launchd" in runner
    assert "com.alyx.tradesystem.opening-auction-brief" in plist
    assert "<key>RunAtLoad</key>\n    <false/>" in plist
