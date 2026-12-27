import hashlib
import json
import os

import pytest
from backtest.data.calendar import local
from backtest.data.point_in_time import Market
from backtest.registry import strategy
from tools.volume_buildup_recent import VERSION

from .conftest import DAYS, A, B

D = DAYS[-1]


def save(path, value, day=D, time="22:00"):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (
        value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    ).encode()
    path.write_bytes(raw)
    t = local(day, time).timestamp()
    os.utime(path, (t, t))
    return hashlib.sha256(raw).hexdigest()


def volume(root, day=D, *, mutate=lambda d: None):
    path = root / "data/reports/volume-buildup/runs" / day / "enhanced-v2"
    counts = {"current_A": 1, "current_B": 0}
    items = [
        {
            "code": A,
            "name": "甲",
            "current_stages": ["A"],
            "limit_down_check": {
                "date": day,
                "status": "clear",
                "close": 10,
                "down_limit": 9,
            },
            "events": [
                {
                    "stage": "A",
                    "code": A,
                    "name": "甲",
                    "occurrence_date": day,
                    "start_date": DAYS[max(0, DAYS.index(day) - 2)],
                    "end_date": day,
                    "third_bar": "raised_yin",
                    "volume_ratio": 2.3,
                }
            ],
        },
        {
            "code": B,
            "name": "乙",
            "current_stages": [],
            "events": [{"stage": "B", "code": B, "occurrence_date": DAYS[-2]}],
        },
    ]
    data = {
        "rows": items,
        "version": VERSION,
        "date": day,
        "status": "partial",
        "counts": counts,
        "verified_dates": [day],
        "current_rule_exclusions": [{"code": A}, {"code": B}],
        "pending_limit_down": [],
        "excluded_beijing": [],
        "excluded_limit_down": [],
    }
    mutate(data)
    sha = hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()
    base = path / "recent-shapes" / (sha + ".json")
    first = save(base, data, day)
    second = save(
        base.with_suffix(".validation.json"),
        {
            "status": "passed",
            "date": day,
            "evidence_sha256": sha,
            "version": VERSION,
            "counts": counts,
        },
        day,
    )
    save(
        path / "run-receipt.json",
        {
            "date": day,
            "validation": "passed",
            "completed_at": day + "T21:55:00+08:00",
            "recent_status": "partial",
            "rule_version": VERSION,
            "sha256": {
                f"enhanced-v2/recent-shapes/{sha}.json": first,
                f"enhanced-v2/recent-shapes/{sha}.validation.json": second,
            },
        },
        day,
    )
    return base


def replay(root, name, day=D):
    with Market(root, day, day) as m:
        return strategy(name).replay(m)


def test_final_current_not_historical_union(source):
    f = volume(source)
    book = replay(source, "volume-buildup")
    assert [s.code for s in book.signals] == [A]
    assert "阴线上移" in book.signals[0].reason
    assert book.signals[0].status == "partial"
    other = replay(source, "limit-shrink")
    assert not other.signals and other.batches[0]["candidates"] == 0
    save(f, "{}")
    assert not replay(source, "volume-buildup").batches[0]["verified"]


def test_wrong_event_identity_and_missing(source):
    assert not replay(source, "volume-buildup").signals
    volume(source, mutate=lambda d: d["rows"][0]["events"][0].update(code=B))
    assert not replay(source, "volume-buildup").signals


def wide(root, day=D, **opts):
    folder = root / "data/reports/tgb-wide-range/runs" / day
    receipt = {
        "status": "complete",
        "screen_rules": "ma30_v1",
        "run_date": day,
        "market_date": day,
        "calendar_today": "1",
        "history_calendar_complete": "true",
        "verified_at": day + "T20:39:00+08:00",
        "candidates": "1",
    }
    receipt.update(opts)
    a = save(
        folder / "verification.txt",
        "".join(f"{k}={v}\n" for k, v in receipt.items()),
        day,
    )
    b = save(
        folder / "candidates.csv",
        f"code,name,close_qfq,ma30_qfq,ma30_pass\n{A},测试,10,9,True\n",
        day,
    )
    save(folder / "SHA256SUMS", f"{a}  verification.txt\n{b}  candidates.csv\n", day)
    return folder


def test_wide_requires_seal_rules_and_same_day(source):
    folder = wide(source)
    book = replay(source, "tgb-wide-range")
    assert book.signals[0].available_at >= local(D, "21:00")
    assert book.signals[0].price == 10
    save(folder / "candidates.csv", "")
    assert not replay(source, "tgb-wide-range").signals


@pytest.mark.parametrize(
    "fields",
    [
        {"market_date": DAYS[-2]},
        {"screen_rules": "old"},
        {"candidates": "2"},
        {"verified_at": DAYS[-2] + "T20:00:00+08:00"},
    ],
)
def test_wide_conflicts_not_empty(source, fields):
    wide(source, **fields)
    b = replay(source, "tgb-wide-range")
    assert not b.signals and not b.batches[0]["verified"]


def test_tail_signal_references_close_not_missing_intraday_quote(source):
    p = source / "data/reports/tail-scan" / (D + ".md")
    text = f"# 尾盘强势股观察清单 · {D} 14:40:06\n筛选：条件 · 全市场扫 5500 只 → 命中 **1** 只\n- **测试**（{A}）涨8.00% 成交25.00亿\n"
    save(p, text, time="14:45")
    b = replay(source, "tail-scan")
    assert b.signals[0].status == "partial"
    assert b.signals[0].price == 10
    assert b.signals[0].cutoff == local(D, "15:00")
    save(p, text, day="2026-12-12")
    assert not replay(source, "tail-scan").signals
    save(p, text.replace("**1**", "**2**"), time="14:45")
    assert not replay(source, "tail-scan").signals


def test_body_top_not_wick_and_day_release(source):
    path = source / "data/reports/opening-large-bearish" / D / "report.json"
    item = {
        "anchor": DAYS[-4],
        "upper": 9.7,
        "high": 10.5,
        "status": "hit",
        "code": A,
        "name": "甲",
        "minute": {"vol": 100, "close": 9.89, "time": D + " 09:40:00"},
    }
    d = {"items": [item], "universe": 1, "date": D, "cutoff": "09:40"}
    save(path, d, time="09:42")
    assert replay(source, "opening-large-bearish").signals[0].price == 10.0
    item["minute"]["vol"] = 0
    save(path, d, time="09:42")
    assert not replay(source, "opening-large-bearish").signals
    item["minute"]["vol"] = 100
    item["minute"]["close"] = 9.7
    save(path, d, time="09:42")
    assert not replay(source, "opening-large-bearish").signals


def _horizontal_document():
    rule = {
        "logic_version": "horizontal_v2",
        "price_basis": "qfq_low",
        "max_abs_window_return_pct": 5,
        "max_base_range_pct": 12,
        "max_close_deviation_pct": 8,
        "following_bars_without_new_low": 7,
    }
    r = {
        "name": "甲",
        "code": "600000",
        "bar_count": 8,
        "latest_date": D,
        "anchor_date": DAYS[0],
        "base_range_pct": 12.00000000001,
        "horizontal_rank": 1,
        "abs_window_return_pct": 5.00000000001,
        "max_close_deviation_pct": 8.00000000001,
    }
    return {
        "date": D,
        "scan": {
            "status": "ok",
            "date": D,
            "definition": rule,
            "candidates": [r],
            "universe_count": 1,
            "candidate_count": 1,
        },
    }


def test_horizontal_threshold_tolerance_matches_production(source):
    path = source / "data/reports/no-new-low" / (D + ".json")
    d = _horizontal_document()
    save(path, d)
    assert replay(source, "no-new-low").signals[0].code == A
    d["scan"]["candidates"][0]["base_range_pct"] = 12.001
    save(path, d)
    assert not replay(source, "no-new-low").signals


def test_horizontal_history_keeps_candidates_outside_top_twelve(source):
    from backtest.signals.build import enrich
    from .conftest import write_day

    path = source / "data/reports/no-new-low" / (D + ".json")
    d = _horizontal_document()
    first = d["scan"]["candidates"][0]
    pool = [
        dict(first, code=str(600000 + i), horizontal_rank=i + 1, base_range_pct=5 + i / 2)
        for i in range(13)
    ]
    d["scan"].update(candidates=pool, top_candidates=pool[:12], universe_count=13, candidate_count=13)
    write_day(source / "data/reports", D, [r["code"] + ".SH" for r in pool])
    save(path, d)
    with Market(source, D, D) as market:
        signals = strategy("no-new-low").replay(market).signals
        cache = {}
        rows = [enrich(market, signal, cache) for signal in signals]
        assert [row["mechanical_rank"] for row in rows] == list(range(1, 14))
        assert all(row["rank"] is None and row["ai"] is None for row in rows)
        assert all("score" not in row and "review_status" not in row for row in rows)
        assert all("PK" not in signal.reason for signal in signals)


def test_horizontal_history_preserves_old_incomplete_comparison(source):
    from backtest.signals.build import enrich

    path = source / "data/reports/no-new-low" / (D + ".json")
    d = _horizontal_document()
    save(path, d | {"pk": {"status": "melted"}})
    with Market(source, D, D) as market:
        signal = strategy("no-new-low").replay(market).signals[0]
        assert "未经 PK 截取" in signal.reason
        row = enrich(market, signal, {})
        assert row["review_status"] == "unverified" and row["mechanical_rank"] == 1


def test_invalid_crossday_candidate_and_duplicate_batch_are_atomic(source):
    p = source / "data/reports/pattern-scan" / (D + ".md")
    head = (
        f"# 形态篇选股观察清单 · {D}  [判断]\n- 命中数量：2\n## 四条件共振池 [判断]\n"
    )
    save(p, head + "| 600000 | 测试 | 行业 |\n" * 2)
    b = replay(source, "pattern-scan")
    assert not b.signals and not b.population and not b.batches[0]["verified"]
    save(p, head + "| 600000 | 测试 | 行业 |\n| 000001 | 测试乙 | 行业 |\n")
    assert len(replay(source, "pattern-scan").signals) == 2


def test_b_valid_and_row_level_conflicts(source):
    def b(doc):
        stock = doc["rows"][0]
        stock["current_stages"] = ["B"]
        stock["events"][0].update(
            stage="B",
            end_date=DAYS[-3],
            limit_date=DAYS[-2],
            structure_broken=False,
            today_limit_down=False,
        )
        doc["counts"].update(current_A=0, current_B=1)

    volume(source, mutate=b)
    assert [s.code for s in replay(source, "limit-shrink").signals] == [A]
    for bad in [
        {"status": "limit_down"},
        {"status": "unverified"},
        {"close": 11},
        {"down_limit": 8},
        {"date": DAYS[-2]},
    ]:
        volume(
            source,
            mutate=lambda d, bad=bad: d["rows"][0]["limit_down_check"].update(**bad),
        )
        assert not replay(source, "volume-buildup").signals


def test_opening_entirely_unobserved_is_not_a_zero(source):
    p = source / "data/reports/opening-large-bearish" / D / "report.json"
    save(
        p,
        {
            "items": [{"code": A, "status": "minute_missing"}],
            "cutoff": "09:40",
            "universe": 1,
            "date": D,
        },
    )
    assert not replay(source, "opening-large-bearish").batches[0]["verified"]


def _fractal_sample(source, leg):
    from services.board_break_intraday.data import digest
    from services.julei_fractal import FOLDER, STAGES, VERSION

    tag = dict(theme="板块", code="885517.TI", rank=2, count=12)
    stage = STAGES[leg]
    path = source / "data/reports" / FOLDER / D / stage / "report.json"
    b = DAYS[-1 - leg]
    row = dict(
        code=A,
        name="样本",
        themes=[tag],
        breakout=b,
        base_close=10,
        streak=6,
        vs5=1.4,
        vs13=1.3,
        vs_break=0.5,
        vol_ratio=0.8,
        pivots=[f"2026-11-{i}" for i in range(16, 21)],
    )
    data = dict(
        date=D,
        version=VERSION,
        input_by="launchd",
        status="complete",
        stage=stage,
        breakout=b,
        board={"active": [tag]},
        rows=[row],
        count=1,
        universe=2,
        unknown=0,
        risk={},
        gaps=[],
        created_at=D + "T22:46:00+08:00",
    )
    doc = dict(data, sha256=digest(data))
    save(path, doc, time="22:47")
    return path, doc, stage


@pytest.mark.parametrize("leg", [1, 2])
def test_julei_two_fractal_groups_sealed_separately(source, leg):
    from services.julei_fractal import STAGES

    path, doc, stage = _fractal_sample(source, leg)
    result = replay(source, stage)
    assert len(result.signals) == 1 and result.signals[0].stage == stage
    assert not replay(source, STAGES[3 - leg]).signals
    doc["count"] = 0
    save(path, doc, time="22:47")
    assert replay(source, stage).batches[0]["status"] == "source_failed"


def test_fractal_signal_history_isolated(source, tmp_path, monkeypatch):
    import socket

    from backtest.reports import archive
    from backtest.scorecard import runner
    from backtest.signals import query

    stages = [_fractal_sample(source, i)[2] for i in (2, 1)]
    out = tmp_path / "scores"
    monkeypatch.setattr(socket.socket, "connect", lambda *args: pytest.fail("不许联网"))
    monkeypatch.setattr(archive, "ROOT", source)
    monkeypatch.setattr(archive, "OUTPUT", out)
    monkeypatch.setattr(runner, "window", lambda *args: DAYS)
    monkeypatch.setattr(archive, "code_identity", lambda: {"commit": "fixture"})
    result = runner.run(
        source, out, D, 36, "USER", now=local(D, "23:20"), sync_signals=True
    )
    assert result["signal_history"]["status"] == "complete"
    for stage in stages:
        rows = query.search(out, D, A, stage)["items"]
        assert len(rows) == 1 and rows[0]["feedback"]["states"]["10"] == "pending"
