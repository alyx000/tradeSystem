"""日报只统计紧邻开放日的全名单，不从页面文本拼接外发内容。"""

import pytest
from backtest.scorecard.brief import render_brief

PREV, TODAY = "2026-12-11", "2026-12-14"


def row(stage, n, wins, avg, *, origin="archive", cohort="all", state="partial"):
    return {
        "strategy": "board-break" if stage == "tail" else stage,
        "stage": stage,
        "origin": origin,
        "title": "禁止转发[明细](https://example.invalid/secret)",
        "cohort": cohort,
        "daily": [
            {
                "day": PREV,
                "state": state,
                "n": n,
                "horizons": {
                    "1": {
                        "state": "ok" if avg is not None else "missing_data",
                        "end": TODAY,
                        "n": n,
                        "wins": wins,
                        "avg": avg,
                    }
                },
            },
            {"day": TODAY, "state": "partial", "n": 3},
        ],
    }


def document(*rows):
    return {
        "date": TODAY,
        "days": ["2026-12-10", PREV, TODAY],
        "status": "partial",
        "today_status": "partial",
        "today_signals": sum(3 for r in rows if r["cohort"] == "all") if rows else None,
        "context": {TODAY: {"volume": "放量", "emotion": None, "lead": "主线弱"}},
        "rows": list(rows),
    }


def test_short_card_uses_previous_open_day_weights_and_separate_replay():
    doc = document(
        row("tail", 5, 4, 0.04),
        row("tail", 3, 3, 0.9, cohort="pk3"),
        row("no-new-low", 15, 6, -0.02),
        row("trend-breakout", 2, 2, 0.05, origin="recomputed"),
        row("tgb-wide-range", 11, None, None),
    )
    copy = render_brief(doc)
    assert TODAY in copy and "12-11" in copy and "T+1" in copy
    assert "10/20" in copy and "50.0%" in copy and "-0.50%" in copy
    assert "2/2" in copy and "+5.00%" in copy and "复算" in copy
    assert "14:50" in copy and "七天横盘" in copy and "11" in copy
    assert "12 次" in copy and "部分覆盖" in copy
    assert "放量" in copy and "情绪未核" in copy and "主线弱" in copy
    assert "禁止转发" not in copy and "http" not in copy and "实盘" in copy
    assert len(copy) < 370


def test_no_ranking_for_tiny_samples_and_no_invented_zero():
    one = row("volume-buildup", 1, 0, 0)
    text = render_brief(document(one))
    assert "0/1" in text and "0.0%" in text and "持续堆量" not in text
    doc = document()
    doc.update(today_status="source_failed", status="missing_data")
    text = render_brief(doc)
    assert "来源失败" in text and "未计算" in text and "0.0%" not in text
    assert "0 次" not in text and "0/0" not in text


def test_known_empty_and_excluded_or_unknown_batch_are_distinct():
    r = row("tail", 5, 3, 0.03)
    doc = document(r)
    r["daily"][-2] = {"day": PREV, "state": "unarchived", "n": None, "horizons": {}}
    r["daily"][-1].update(state="complete", n=0)
    doc.update(today_signals=0, today_status="complete")
    text = render_brief(doc)
    assert "0 次" in text and "未计算" in text and "0.0%" not in text
    r["daily"][-2] = {
        "day": PREV,
        "state": "complete",
        "n": 0,
        "horizons": {"1": {"n": 0, "state": "empty", "end": TODAY}},
    }
    assert "原名单无入选" in render_brief(doc)


def test_prior_coverage_loss_run_and_partial_are_visible():
    a = row("tail", 8, 2, -0.02)
    a["scopes"] = {"observed": {"horizons": {"1": {"loss_run": 3}}}}
    doc = document(a)
    doc.update(today_status="complete")
    text = render_brief(doc)
    assert "连负 3" in text and "部分" in text


@pytest.mark.parametrize(
    "bad", ["wrong-day", "stale", "duplicate", "wins", "nonfinite", "lead", "count"]
)
def test_never_forward_wrong_day_bad_math_or_raw_labels(bad):
    a = row("tail", 8, 4, 0.01)
    doc = document(a)
    h = a["daily"][-2]["horizons"]["1"]
    if bad == "wrong-day":
        a["daily"][-2]["day"] = "2026-12-10"
    elif bad == "stale":
        h["end"] = PREV
    elif bad == "duplicate":
        doc["rows"].append(a)
        doc["today_signals"] = 6
    elif bad == "wins":
        h["wins"] = 9
    elif bad == "nonfinite":
        h["avg"] = float("nan")
    elif bad == "lead":
        doc["context"][TODAY]["lead"] = "evil http://example.invalid/"
    else:
        doc["today_signals"] = 999
    with pytest.raises(ValueError):
        render_brief(doc)


@pytest.mark.parametrize(
    "state", ["unarchived", "ambiguous", "source_failed", "unverified"]
)
def test_missing_slots_never_look_like_empty_or_fully_observed(state):
    observed = row("no-new-low", 7, 4, 0.01, state="complete")
    absent = row("tail", 0, 0, 0)
    absent["daily"] = [
        {"day": d, "state": state, "n": None, "horizons": {}} for d in (PREV, TODAY)
    ]
    # 一个没有批次的时槽可出现在多个历史版本中，仍只算一次。
    doc = document(observed, absent, absent)
    doc["today_signals"] = 3
    text = render_brief(doc)
    assert "4/7" in text and "1 个时槽未核" in text
    observed["daily"][-2] = {
        "day": PREV,
        "state": "complete",
        "n": 0,
        "horizons": {"1": {"n": 0, "state": "empty", "end": TODAY}},
    }
    text = render_brief(doc)
    assert "原名单无入选" not in text and "1 个时槽未核" in text
    assert "原名单未计算" in text
