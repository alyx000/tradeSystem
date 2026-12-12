"""高度依赖原始回执的天量、月线与课程规则。"""

import json
import sqlite3

import pytest
from backtest.data.point_in_time import Market
from backtest.registry import strategy
from services.volume_record.history import fingerprint

from .conftest import DAYS, A, write_day
from .test_scanners import D, replay, save


def test_lifetime_records_strict_anchor_and_sha(source):
    row = {
        "code": A,
        "name": "甲",
        "volume": 10000,
        "list_date": "2020-03-12",
        "previous_max_volume": 8000,
        "previous_max_date": DAYS[-2],
        "history_through": D,
        "history_first_date": "2020-03-12",
        "multiple": 1.25,
    }
    base = {
        "version": "lifetime-raw-volume-v1",
        "date": D,
        "metric": "volume",
        "status": "partial",
        "input_by": "system_post",
        "generated_at": D + "T20:12:00+08:00",
        "matched_count": 1,
        "definition": {
            "metric": "raw_daily_vol",
            "history": "since_listing",
            "comparison": "strictly_greater",
            "unit": "手",
        },
        "stocks": [row],
        "failed_codes": [],
        "is_exhaustive": False,
        "coverage": {
            "universe": 3,
            "requested": 3,
            "evaluated": 2,
            "suspended": 1,
            "first_listing_day": 0,
            "excluded_by_prior_observation": 0,
        },
        "prior_observation_exclusions": [],
    }
    path = source / "data/reports/volume-record" / f"{D}.json"

    def run(d, sha=None):
        save(path, dict(d, sha256=sha or fingerprint(d)))
        return replay(source, "volume-record")

    book = run(base)
    assert [s.stage for s in book.signals] == ["record-volume"]
    assert book.signals[0].status == "partial"
    for modified in [
        dict(base, matched_count=0),
        dict(base, input_by=" "),
        dict(base, generated_at=D + "T15:20:00+08:00"),
        dict(base, stocks=[dict(row, history_first_date="2021-03-12")]),
        dict(base, stocks=[dict(row, previous_max_date="2026-02-31")]),
        dict(
            base,
            status="complete",
            is_exhaustive=True,
            coverage=dict(base["coverage"], suspended=0),
        ),
        dict(
            base,
            prior_observation_exclusions=[{"code": A}],
            coverage=dict(base["coverage"], excluded_by_prior_observation=1),
        ),
        dict(base, failed_codes=[A]),
        dict(base, status="complete"),
        dict(base, stocks=[dict(row, volume=12000, multiple=1.5)]),
        dict(base, stocks=[dict(row, previous_max_date=D)]),
    ]:
        assert not run(modified).signals
    assert not run(base, "0" * 64).signals
    empty = dict(
        base, matched_count=0, stocks=[], is_exhaustive=True, status="complete"
    )
    assert run(empty).batches[0]["verified"]
    amount = dict(
        base,
        metric="amount",
        version="lifetime-raw-amount-v1",
        definition=dict(base["definition"], unit="千元", metric="raw_daily_amount"),
        stocks=[dict(row, amount=10000, previous_max_amount=8000)],
    )
    save(path.parent / "amount" / path.name, dict(amount, sha256=fingerprint(amount)))
    assert [s.stage for s in run(empty).signals] == ["record-amount"]


def test_monthly_priority_no_later_pool_substitution(source):
    d = "2026-12-02"
    write_day(source / "data/reports", d, [A])
    text = f"""# 月线模式观察池日报 · {d}
- 扫描日：{d}
- 信号月：2026-11
- 运行状态：[事实] 完成
- 专池重点层：展示 1/1 只。
> 综合观察分 100 分（monthly_focus_score_v1）
## 专池重点层（全市场前 3）

1. 600000 甲｜银行｜综合观察分 70/100

## 候选观察（按申万二级板块聚合）
#### 1. 600000 甲｜生命周期观察分 4｜综合观察分 70/100（全市场第1）
"""
    with sqlite3.connect(source / "data/trade.db") as db:
        db.executescript("""create table monthly_pattern_runs(scan_date,signal_month,status,created_at,updated_at,input_by,counts_json);
        insert into monthly_pattern_runs values ('2026-12-02','2026-11','complete','2026-12-02 15:11:00','2026-12-02 15:11:00','launchd','{"matched_candidates":0,"pool_active":0,"pool_technical_candidate":0,"pool_fundamental_verified":0,"pool_risk":0}');""")

    def run(t):
        save(source / "data/reports/monthly-pattern" / f"{d}.md", t, d, "23:11:01")
        with Market(source, d, DAYS[0]) as m:
            return strategy("monthly-focus").replay(m)

    book = run(text)
    assert [s.code for s in book.signals] == [A]
    assert book.batches[1]["status"] == "skipped"
    empty = (
        text.split("- 专池重点层")[0]
        + "真实空候选（非采集故障）：来源均成功，完成月规则筛选后数量为 0。"
    )
    assert run(empty).batches[0]["verified"]
    full = "".join(
        f"#### {i}. {600000 + i} 其他｜生命周期观察分 4｜综合观察分 77/100（全市场第{i}）\n"
        for i in range(1, 11)
    )
    outside = text.split("#### 1.")[0] + "- 重点观察层：展示 10/11 只。\n" + full
    assert run(outside).signals[0].code == A
    for old, new in [
        ("1/1", "1/2"),
        ("2026-11", "2026-12"),
        ("重点层（", "无关层（"),
        ("#### 1. 600000", "#### 1. 600002"),
    ]:
        assert not run(text.replace(old, new)).signals


@pytest.mark.parametrize("mode", ["empty", "mismatch", "failed", "price"])
def test_amp_bad_limit_and_conflicting_close(source, mode, monkeypatch):
    code = "300001.SZ"
    p, d = DAYS[-2:]
    write_day(source / "data/reports", p, [code], 10, high=10, low=9)
    write_day(source / "data/reports", d, [code], 10, high=10.6, low=9.6)
    with sqlite3.connect(source / "data/trade.db") as db:
        env = json.loads(
            db.execute(
                "select raw_data from daily_market where date=?", (p,)
            ).fetchone()[0]
        )
        limit = {
            "_source": "tushare:limit_list_d",
            "count": 1,
            "stocks": [{"code": code, "name": "甲", "close": 10}],
        }
        if mode == "empty":
            limit.update(count=0, stocks=[])
        if mode == "mismatch":
            limit["stocks"][0]["ts_code"] = "300999.SZ"
        if mode == "failed":
            limit["success"] = False
        env["raw_data"]["limit_up"] = limit
        db.execute(
            "update daily_market set raw_data=? where date=?", (json.dumps(env), p)
        )
    with Market(source, d, d) as m:
        if mode == "price":
            m._packet(d, "daily")[1][code]["price"] = 10.01
        b = strategy("course-amp-close").replay(m)
        assert not b.signals and not b.batches[0]["verified"]


def test_monthly_holiday_publication_disclosed_not_moved(source):
    previous = "2026-12-01"
    d = "2026-12-02"
    path = source / "data/reports/monthly-pattern" / (d + ".md")
    save(path, "仅自然日发布", d, "23:11")
    with sqlite3.connect(source / "data/trade.db") as db:
        db.execute("update trade_calendar set is_open=0 where date=?", (d,))
    with Market(source, previous, DAYS[0]) as m:
        b = strategy("monthly-focus").replay(m)
        holidays = [x for x in b.batches if x.get("outside_session")]
        assert not b.signals and len(holidays) == 1 and holidays[0]["day"] == d
