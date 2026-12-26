"""离线短卡验收，标的和错误信息均为合成数据。"""
from copy import deepcopy

from services.course_model_card import render

DAY = "2026-12-22"
PREV = "2026-12-21"


def test_timeout_precedes_empty_pool_and_no_false_zero():
    reports = {
        "macd-cyq-intraday": dict(status="partial", prev_trade_date=PREV, items=[],
                                  summary=dict(prev_pool_partial=True, candidate_count=0, evaluated_count=0)),
        "yin-break": dict(status="source_failed", gap="历史池或行情超时", error="private"),
    }
    parent = dict(trade_date=PREV, status="partial", hits=[], summary=dict(candidate_count=75, evaluated_count=71))
    card = render(DAY, "1400", reports, parent)[1]
    assert "午后复核" in card and card.index("历史池或行情超时") < card.index("盘中状态")
    assert "71/75" in card and "0/0" not in card and "无命中" not in card and "private" not in card
    reports["yin-break"]["gap"] = "private error https://private"
    assert "private" not in render(DAY, "1400", reports, parent)[1]


def test_tail_list_first_and_parent_coverage_is_separate():
    rows = [dict(name="样本", ts_code="600001.SH", price=12, pct_chg=1, amplitude_pct=9, tight_close=True)]
    reports = {"amp-20cm": dict(status="complete", prev_trade_date=PREV, hits=rows,
                                 summary=dict(evaluated_count=13, candidate_count=13))}
    before = deepcopy(reports)
    parent = dict(trade_date=PREV, status="partial", hits=[], summary=dict(candidate_count=75, evaluated_count=71))
    card = render(DAY, "1450", reports, parent)[1]
    assert "尾盘" in card and "13/13" in card and "71/75" in card
    assert card.index("**样本 600001**") < card.index("组合①")
    assert "未核全" in card and "振幅 9.00%" in card and "12.00 元" in card
    assert reports == before


def test_exclusions_are_not_reported_as_no_quotes():
    x = dict(status="empty", hits=[], prev_trade_date=PREV, selection_risk={"excluded": {"600001": {}}},
             summary=dict(prev_20cm_limit_up_count=1, candidate_count=0, evaluated_count=0))
    card = render(DAY, "1450", {"amp-20cm": x})[1]
    assert "风险过滤 1 只" in card and "0/0" not in card


def test_partial_live_no_review_boilerplate_or_false_zero():
    x = dict(status="partial", mode="live", breakouts=[], variants=[], params=dict(first_close_only=True),
             summary=dict(source_error_count=1, stale_or_missing_count=1),
             astra=dict(candidates=0, status="not_run"),
             stale_or_missing=[dict(ts_code="000001.SZ", reason="private")])
    card = render(DAY, "0935", {"yin-break": x})[1]
    assert "早盘" in card and "000001" in card and "private" not in card
    assert "未调用 Astra" not in card and "未核全" in card and "无命中" not in card


def test_partial_macd_discloses_missing_sample_and_avoids_raw_details():
    x = dict(status="partial", hits=[], params={"first_wave": True},
             summary=dict(evaluated_count=2, candidate_count=3),
             insufficient=[dict(ts_code="600001.SH", name="样本", missing_open_dates=[PREV], reason="private")])
    card = render(DAY, "2015", {"macd-cyq": x})[1]
    assert "2/3" in card and "样本 600001" in card and "日线" in card and "private" not in card
    assert "未核全" in card


def test_filtered_today_does_not_erase_previous_match():
    report = dict(status="empty", items=[], prev_trade_date=PREV, summary=dict(candidate_count=0, evaluated_count=0),
                  selection_risk={"excluded": {"600001": {}}})
    parent = dict(status="complete", hits=[{"ts_code": "600001.SH"}], trade_date=PREV)
    card = render(DAY, "0935", {"macd-cyq-intraday": report}, parent)[1]
    assert "今日风险过滤 1 只" in card and "前日无符合" not in card


def test_comparison_gap_remains_visible_when_quotes_are_complete():
    row = dict(ts_code="600001.SH", name="样本", price=10.1, pct_chg=1, bucket_label="站上开盘价",
               comparison_gap="private")
    report = dict(status="partial", items=[row], prev_trade_date=PREV,
                  summary=dict(candidate_count=1, evaluated_count=1, prev_pool_partial=True))
    card = render(DAY, "1400", {"macd-cyq-intraday": report})[1]
    assert "昨收不可比" in card and "前日池未核全" in card and "private" not in card


def test_partial_yin_empty_is_not_a_confirmed_empty_watchlist():
    report = dict(status="partial", mode="post", breakouts=[], new_entries=[], variants=[], pullback_dojis=[],
                  summary=dict(active_pool_count=0, new_entry_count=0, source_error_count=20))
    card = render(DAY, "2015", {"yin-break": report})[1]
    assert "观察池待核" in card and "新增待核" in card and "0 只" not in card
