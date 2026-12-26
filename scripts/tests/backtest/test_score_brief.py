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
                        "index": None,
                    }
                },
            },
            {"day": TODAY, "state": "partial", "n": 3},
        ],
    }


def document(*rows):
    return {
        "date": TODAY,
        "days": [PREV, TODAY],
        "status": "partial",
        "today_status": "partial",
        "today_signals": sum(3 for r in rows if r["cohort"] == "all") if rows else None,
        "context": {TODAY: {"volume": "放量", "emotion": None, "lead": "主线弱"}},
        "rows": list(rows),
    }


def test_report_summarizes_actual_lists_without_replays_or_pk_duplicates():
    doc = document(
        row("tail", 5, 4, 0.04),
        row("tail", 3, 3, 0.9, cohort="pk3"),
        row("no-new-low", 15, 6, -0.02),
        row("course-amp-close", 2, 2, 0.05, origin="recomputed"),
        row("tgb-wide-range", 11, None, None),
    )
    copy = render_brief(doc)
    assert TODAY in copy and "12月11日" in copy and "次日" in copy
    assert "10/20" in copy and "50.0%" in copy and "-0.50%" in copy
    assert not any(
        x in copy for x in ("2/2", "+5.00%", "复算", "时槽", "T+1", "未计分", "新信号")
    )
    assert "断板反包尾盘" in copy and "七天横盘" in copy and "4/5" in copy
    assert "部分" in copy and "6/15" in copy
    assert "放量" in copy and "主线弱" in copy and "情绪" not in copy
    assert "禁止转发" not in copy and "http" not in copy and "实盘" in copy
    assert len(copy) < 370


def second_board():
    item = row("post-emotion", 6, 5, 0.0596)
    item["strategy"] = "emotion-leader"
    return item


@pytest.mark.parametrize("count", [3, 0, None])
def test_second_board_shows_gains_and_promotion_separately(count):
    item = second_board()
    part = item["daily"][0]["horizons"]["1"]
    part["promoted_to_three"] = count
    text = render_brief(document(item))
    assert "昨日二板股今日表现" in text and "新增二连板" not in text
    assert "入选 6 只，5 只上涨，平均 **+5.96%**" in text
    assert text.count("二进三晋级率") == 1
    if count is None:
        assert "二进三晋级率未核实" in text and "0/6" not in text
    else:
        assert f"二进三晋级率 **{count / 6:.1%}**（{count}/6）" in text


def test_promotion_rounds_half_up_like_the_dashboard():
    item = row("post-emotion", 16, 3, -0.02)
    item["strategy"] = "emotion-leader"
    item["daily"][0]["horizons"]["1"]["promoted_to_three"] = 1
    assert "二进三晋级率 **6.3%**（1/16）" in render_brief(document(item))


def test_promotion_respects_ranking_and_older_archives():
    item = second_board()
    assert "二进三晋级率未核实" in render_brief(document(item))
    others = [
        row("tail", 7, 5, 0.09),
        row("no-new-low", 7, 4, 0.08),
        row("tgb-wide-range", 6, 2, -0.02),
        row("volume-buildup", 7, 3, -0.01),
    ]
    text = render_brief(document(item, *others))
    assert "二进三" not in text and text.count("\n- ") == 4
    item["origin"] = "recomputed"
    assert "二进三" not in render_brief(document(item))


@pytest.mark.parametrize("bad", [-1, 7, True, "3", 1.5])
def test_promotion_rejects_invalid_counts(bad):
    item = second_board()
    item["daily"][0]["horizons"]["1"]["promoted_to_three"] = bad
    with pytest.raises(ValueError):
        render_brief(document(item))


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
    assert "未计算" in text and "0.0%" not in text and "没有选出" not in text
    r["daily"][-2] = {
        "day": PREV,
        "state": "complete",
        "n": 0,
        "horizons": {"1": {"n": 0, "state": "empty", "end": TODAY}},
    }
    assert "没有选出" in render_brief(doc)


def test_prior_coverage_loss_run_and_partial_are_visible():
    a = row("tail", 8, 2, -0.02)
    doc = timeline(a, old=(2, 0.02), new=(1, -0.02))
    doc.update(today_status="complete")
    text = render_brief(doc)
    assert "连续5天" in text and "部分" in text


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
    assert "4/7" in text and "部分" in text and "时槽" not in text
    observed["daily"][-2] = {
        "day": PREV,
        "state": "complete",
        "n": 0,
        "horizons": {"1": {"n": 0, "state": "empty", "end": TODAY}},
    }
    text = render_brief(doc)
    assert "没有选出" not in text and "部分" in text and "时槽" not in text
    assert "未计算" in text


def timeline(item, old=(1, -0.02), new=(4, 0.03)):
    # 周末不占位置。最近结算的是 12 月 11 日入选、14 日收盘的一组。
    days = [
        "2026-11-30",
        "2026-12-01",
        "2026-12-02",
        "2026-12-03",
        "2026-12-04",
        "2026-12-07",
        "2026-12-08",
        "2026-12-09",
        "2026-12-10",
        PREV,
        TODAY,
    ]
    doc = document(item)
    doc["days"] = days
    today = item["daily"][-1]
    item["daily"] = []
    for i, day in enumerate(days[:-1]):
        wins, avg = old if i < 5 else new
        part = row("tail", 5, wins, avg)["daily"][0]
        part["day"] = day
        part["horizons"]["1"]["end"] = days[i + 1]
        item["daily"].append(part)
    item["daily"].append(today)
    return doc


def gap(item, i, state="unarchived"):
    r = item["daily"][i]
    r.update(state=state, n=None, horizons={})


def test_adjacent_completed_windows_ignore_today_and_preceding_days():
    a = row("tail", 5, 4, 0.03)
    doc = timeline(a)
    a["daily"][-1]["horizons"] = {"1": {"state": "pending", "n": 3}}
    gap(a, 4)  # 最近三日的对照段有缺口，自动选五日。
    stale = row("tail", 999, 999, 0.95)["daily"][0]
    stale["day"] = "2026-11-27"
    stale["horizons"]["1"]["end"] = doc["days"][0]
    doc["days"].insert(0, stale["day"])
    a["daily"].insert(0, stale)
    text = render_brief(doc)
    assert "走强" in text and "走弱" not in text
    assert "20.0%→80.0%" in text and "-2.00%→+3.00%" in text
    assert "前5日" in text and "近5日" in text and "4/5" in text


def test_trend_uses_candidate_weights_and_flags_opposing_changes():
    a = row("tail", 5, 4, 0.03)
    doc = timeline(a, old=(2, 0.01), new=(3, 0.02))
    gap(a, 4)
    last = a["daily"][-2]
    last["n"] = 20
    last["horizons"]["1"].update(n=20, wins=10, avg=-0.04)
    text = render_brief(doc)
    # 12+10 次上涨，(20×2%-20×4%)/40，不能等权平均各日胜率。
    assert "40.0%→55.0%" in text and "+1.00%→-1.00%" in text
    assert "走强" not in text and "走弱" not in text


def test_negative_trend_never_mistakes_missing_group_for_a_loss():
    a = row("tail", 5, 1, -0.02)
    doc = timeline(a, old=(4, 0.03), new=(1, -0.02))
    a["daily"][-4]["horizons"]["1"].update(
        state="missing_data", wins=None, avg=None, missing=1
    )
    text = render_brief(doc)
    assert "走弱" in text and "80.0%→20.0%" in text
    assert "连续2天" in text and "连续5天" not in text and "部分" in text


@pytest.mark.parametrize("state", ["unarchived", "other_version", "source_failed"])
@pytest.mark.parametrize("start", [2, 5])
def test_no_rolling_backfill_no_cross_version_trend(state, start):
    a = row("tail", 5, 3, 0.01)
    doc = timeline(a)
    for i in range(start, start + 3):
        gap(a, i, state)
    text = render_brief(doc)
    assert "样本不足" in text and "走强" not in text and "走弱" not in text
    assert "20.0%→80.0%" not in text
    if start == 2:
        assert "80.0%" in text


def test_little_history_cannot_invent_a_change_or_carry_old_versions():
    a = row("tail", 5, 1, -0.02)
    doc = timeline(a)
    for i in range(6):
        a["daily"][i]["n"] = 1
        a["daily"][i]["horizons"]["1"].update(n=1, wins=0)
    text = render_brief(doc)
    assert "样本不足" in text and "走强" not in text
    assert "0.0%→" not in text


@pytest.mark.parametrize(
    "bad", ["wrong_end", "misaligned", "nan", "extra_wins", "negative_n"]
)
def test_history_checked_before_external_text(bad):
    a = row("tail", 5, 1, -0.02)
    doc = timeline(a)
    item = a["daily"][2]
    part = item["horizons"]["1"]
    if bad == "wrong_end":
        part["end"] = TODAY
    elif bad == "misaligned":
        item["day"] = PREV
    elif bad == "nan":
        part["avg"] = float("nan")
    elif bad == "extra_wins":
        part["wins"] = 6
    else:
        part["n"] = item["n"] = -1
    with pytest.raises(ValueError):
        render_brief(doc)


def test_environment_uses_today_matching_label_and_checked_contrast_only():
    a = row("tail", 5, 4, 0.03)
    doc = timeline(a)
    valid = {
        "bucket": "放量",
        "mean_daily": 0.021,
        "other_mean": -0.003,
        "delta": 0.024,
        "interval": [0.002, 0.04],
        "days": 6,
        "other_days": 8,
        "n": 34,
        "other_n": 47,
        "enough": True,
        "partial_days": 0,
    }
    groups = {"volume": [{**valid, "bucket": "缩量", "mean_daily": 0.99}, valid]}
    a["scopes"] = {"observed": {"groups": groups}}
    text = render_brief(doc)
    assert "放量" in text and "6天" in text
    assert "+2.10%" in text and "-0.30%" in text and "99.00%" not in text
    valid["interval"] = [-0.01, 0.04]
    text = render_brief(doc)
    assert "+2.10%" not in text and "差异不明显" in text
    valid.update(enough=False, interval=None)
    text = render_brief(doc)
    assert "+2.10%" not in text and "样本不足" in text


def test_replay_and_partial_slots_do_not_pad_empty_results():
    doc = document(row("course-amp-close", 100, 90, 0.08, origin="recomputed"))
    text = render_brief(doc)
    assert "未计算" in text and "+8.00%" not in text and "没有选出" not in text
    assert "100" not in text and "90%" not in text and "复算" not in text


def test_rising_percentages_must_be_visible_to_call_a_change():
    a = row("tail", 5, 1, -0.02)
    doc = timeline(a, old=(1, 0.010001), new=(4, 0.010002))
    text = render_brief(doc)
    assert "走强" not in text and "走弱" not in text


def test_mobile_brief_limits_changes_and_results_without_conflating_older_picks():
    items = []
    for name, old, new in (
        ("tail", (1, -0.02), (4, 0.03)),
        ("no-new-low", (1, -0.01), (3, 0.01)),
        ("tgb-wide-range", (3, 0.01), (2, -0.02)),
        ("volume-buildup", (2, 0.01), (4, -0.01)),
        ("tail-scan", (4, 0.02), (2, -0.04)),
        ("opening-large-bearish", (2, 0.02), (1, -0.06)),
        ("course-amp-close", (1, -0.10), (5, 0.15)),
    ):
        item = row(
            name,
            5,
            3,
            0.01,
            origin="recomputed" if name == "course-amp-close" else "archive",
        )
        doc = timeline(item, old=old, new=new)
        items.append(item)
    doc.update(rows=items, today_signals=3 * len(items))
    card = render_brief(doc)
    assert card.count("走强") == card.count("走弱") == 1
    assert "走强 · 断板反包尾盘" in card and "走弱 · 开盘过大阴" in card
    assert "高振幅" not in card and "15.00%" not in card
    assert "前2名和后2名" in card and card.count("\n- ") == 4
    assert "5/5" not in card and len(card) < 500


def test_environment_invalid_evidence_never_prints_arbitrary_values():
    a = row("tail", 5, 4, 0.03)
    doc = timeline(a)
    a["scopes"] = {
        "observed": {
            "groups": {
                "volume": [
                    {
                        "enough": True,
                        "days": "https://example.invalid",
                        "other_days": 7,
                        "bucket": "放量",
                        "n": 30,
                        "other_n": 28,
                        "interval": [0.01, 0.02],
                        "mean_daily": 0.02,
                        "other_mean": 0.005,
                    }
                ]
            }
        }
    }
    with pytest.raises(ValueError):
        render_brief(doc)


def test_brief_labels_each_adaptive_period_and_keeps_daily_ranking_separate():
    up = row("volume-buildup", 5, 4, 0.02)
    down = row("ma-breakout", 5, 2, -0.03)
    doc = timeline(up)
    timeline(down, old=(4, 0.03), new=(1, -0.02))
    for entry in down["daily"][:-1]:
        entry["n"] = 2
        entry["horizons"]["1"].update(n=2, wins=int(entry["day"] < "2026-12-07"))
    doc.update(rows=[up, down], today_signals=6)
    text = render_brief(doc)
    assert "走强 · 持续堆量**　前3日→近3日" in text
    assert "走弱 · 4日均线拐头**　前5日→近5日" in text
    assert "60.0%→80.0%" in text and "50.0%→0.0%" in text
    assert "- 4日均线拐头" not in text and "5/7" not in text
    assert "4/7" in text and "前5日 → 近5日" not in text


def test_brief_sparse_model_shows_past_evidence_even_when_latest_list_empty():
    a = row("ma-breakout", 2, 1, 0.01)
    doc = timeline(a, old=(1, 0.01), new=(1, 0.01))
    for item in a["daily"][:-1]:
        item["n"] = 2
        item["horizons"]["1"].update(n=2)
    a["daily"][-2].update(n=0, horizons={"1": {"state": "empty", "n": 0, "end": TODAY}})
    text = render_brief(doc)
    assert "4日均线拐头" in text and "9/18" in text and "近11日" in text
    assert "样本不足" in text and "走强" not in text and "走弱" not in text
    assert "当日表现" not in text and "未计算" in text
    assert "+1.00%" in text and "50.0%" in text
    # 最新名单来源失败时，不再拿旧版概况占位。
    gap(a, -2, "source_failed")
    assert "4日均线拐头" not in render_brief(doc)


def test_sparse_summary_cannot_mix_versions_recomputations_or_pending_signals():
    a = row("ma-breakout", 2, 1, 0.01)
    doc = timeline(a, old=(1, 0.01), new=(1, 0.01))
    for item in a["daily"][:-1]:
        item["n"] = 2
        item["horizons"]["1"].update(n=2)
    gap(a, 1, "other_version")
    a["daily"][-1]["n"] = 1000
    doc["today_signals"] = 1000
    assert "9/18" in render_brief(doc)
    a["origin"] = "recomputed"
    assert "9/18" not in render_brief(doc)


def test_short_history_is_not_a_trend_and_zero_is_not_a_loss():
    a = row("ma-breakout", 2, 1, 0.01)
    doc = document(a)
    text = render_brief(doc)
    assert "4日均线拐头" not in text and "前3日" not in text
    assert "前5日" not in text and "近期变化" not in text
