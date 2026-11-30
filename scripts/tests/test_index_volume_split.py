"""以既有监控入口、临时状态和模拟推送验证15分钟成交额分段。"""
from copy import deepcopy

import pytest

from services.index_volume_monitor.core import render_alert
from services.index_volume_monitor.service import run_index_volume
from services.index_volume_monitor.volume_split import attach_volume_splits, split_lines
from .test_index_volume_monitor import CODE, INDEX_NAMES, bars, calendar, moment, setup


def amounts(code, head, tail, *, old_head="100", old_tail="100"):
    rows = bars(code, current="100", previous="100")
    for row in rows:
        day, hm = row["trade_time"].split()
        if hm in ("09:50", "09:55", "10:00"):
            front, last = (head, tail) if day == "2026-11-04" else (old_head, old_tail)
            row["amount"] = last if hm == "10:00" else front
    return rows


def single(registry, head, tail, **kwargs):
    for code in INDEX_NAMES:
        registry.dirty[code] = amounts(code, "100", "100")
    registry.dirty[CODE] = amounts(CODE, head, tail, **kwargs)


@pytest.mark.parametrize("front,last,periods,label", [
    ("95", "170", [5], "-5.0% → +70.0%"),
    ("185", "90", [15], "+85.0% → -10.0%"),
    ("100", "250", [5, 15], "+0.0% → +150.0%"),
])
def test_either_period_can_trigger_both_segments_once(setup, front, last, periods, label):
    registry, pusher, options = setup
    single(registry, front, last)
    result = run_index_volume(registry, **options)
    assert result["pushed"] and [e["period_minutes"] for e in result["events"]] == periods
    text = pusher.messages[0]["content"]
    assert text.count("前10分 → 末5分") == 1 and label in text
    assert len(registry.calls) == 4
    assert not run_index_volume(registry, **options)["pushed"]


@pytest.mark.parametrize("old_head,old_tail", [("0", "100"), ("100", "0")])
def test_zero_segment_baseline_omits_split_but_keeps_volume(setup, old_head, old_tail):
    registry, pusher, options = setup
    single(registry, "160", "200", old_head=old_head, old_tail=old_tail)
    assert run_index_volume(registry, **options)["pushed"]
    assert "前10分" not in pusher.messages[0]["content"]


def test_three_roots_from_new_attempt_can_explain_a_late_15m_hit(setup):
    registry, pusher, options = setup
    single(registry, "100", "200")
    complete = registry.dirty[CODE]
    registry.dirty[CODE] = [r for r in complete if r["trade_time"] != "2026-11-04 09:55"]
    options["clock"] = lambda: moment("10:02")
    result = run_index_volume(registry, **options)
    assert [e["period_minutes"] for e in result["events"]] == [5]
    assert "前10分" not in pusher.messages[0]["content"]
    registry.dirty[CODE] = amounts(CODE, "115", "230")
    options["clock"] = lambda: moment("10:04")
    result = run_index_volume(registry, **options)
    assert [e["period_minutes"] for e in result["events"]] == [15]
    assert "+15.0% → +130.0%" in pusher.messages[-1]["content"]
    assert len(registry.calls) == 5


def test_split_omitted_when_new_15m_last_bar_conflicts_with_still_pending_5m(setup):
    registry, pusher, options = setup
    single(registry, "100", "200")
    registry.dirty[CODE] = [r for r in registry.dirty[CODE] if r["trade_time"] != "2026-11-04 09:55"]
    options["clock"] = lambda: moment("10:02")
    pusher.ok = False
    assert run_index_volume(registry, **options)["status"] == "push_failed"
    pusher.ok = True
    registry.dirty[CODE] = amounts(CODE, "115", "230")
    options["clock"] = lambda: moment("10:04")
    result = run_index_volume(registry, **options)
    text = pusher.messages[-1]["content"]
    assert result["pushed"] and "5分钟" in text and "15分钟" in text
    assert "前10分" not in text and len(registry.calls) == 5


def test_failed_delivery_reuses_frozen_split_and_legacy_amounts_need_same_attempt(setup):
    registry, pusher, options = setup
    single(registry, "95", "170")
    pusher.ok = False
    first = run_index_volume(registry, **options)
    assert first["status"] == "push_failed"
    pusher.ok = True
    assert run_index_volume(registry, **options)["pushed"]
    assert pusher.messages[0] == pusher.messages[1] and len(registry.calls) == 4
    rows = deepcopy([e for e in first["evaluations"] if e["code"] == CODE])
    for row in rows:
        row.pop("last_5m_amounts", None)
        row.pop("volume_split")
    assert "前10分" not in render_alert([rows[0]])
    rows[1]["captured_at"] = moment("10:04").isoformat()
    attach_volume_splits(rows)
    assert list(split_lines(rows)) == []
    rows[1]["captured_at"] = rows[0]["captured_at"]
    attach_volume_splits(rows)
    assert "-5.0% → +70.0%" in next(split_lines(rows))
    rows[0]["volume_split"]["previous_trade_date"] = "2026-10-30"
    assert "前10分" not in render_alert([rows[0]])


def test_two_disagreements_precede_larger_already_high_growth(setup):
    registry, pusher, options = setup
    for code, (head, tail) in zip(INDEX_NAMES, (("155", "900"), ("95", "300"), ("185", "90"), ("160", "160"))):
        registry.dirty[code] = amounts(code, head, tail)
    assert run_index_volume(registry, **options)["pushed"]
    line = next(s for s in pusher.messages[0]["content"].splitlines() if "前10分" in s)
    assert "深证成指" in line and "创业板指" in line and "列2/4项" in line
    assert "上证指数" not in line
