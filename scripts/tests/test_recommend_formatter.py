"""钉钉正文中的排序依据、同档、产业证据和模型选句。"""
from __future__ import annotations

from dataclasses import replace

import pytest

from services.recommend.aggregator import AggregateResult, Catalyst, MarketView, SectorHeat
from services.recommend.formatter import render_daily


@pytest.fixture
def report():
    source = Catalyst(31, "2026-05-15", "半导体", "材料已通过验证。", "高", "公告")
    other = Catalyst(32, "2026-05-14", "军工", "会议下周召开。", None, None)
    return AggregateResult(
        market_views=[
            MarketView(12, "2026-05-16", "甲", "市场放量。若回落须观察承接。"),
            MarketView(11, "2026-05-16", "甲", "同一老师另一篇。"),
            MarketView(10, "2026-05-15", "乙", "方向仍有分歧。"),
        ],
        sectors=[
            SectorHeat("半导体", 4, 2, 1, "2026-05-16", 1, source, (("甲", 12), ("乙", 10))),
            SectorHeat("AI", 1, 1, 0, "2026-05-16", 0, None),
            SectorHeat("通信", 3, 1, 0, "2026-05-16", 0, None),
        ],
        catalysts=[source, other], window_start="2026-05-14", window_end="2026-05-16",
        lookback_days=3, previous_start="2026-05-11", previous_end="2026-05-13",
        note_count=5, teacher_count=3, previous_teacher_count=4, cutoff_ties=2,
        incomplete_tags=0, previous_incomplete_tags=0,
    )


def test_report_opens_with_ranking_and_cites_selected_originals(report):
    title, body = render_daily(report, '["12.2","10.1"]')
    assert "2026-05-16" in title and "Top" not in title
    assert body.index("行业关注榜") < body.index("产业资料摘录") < body.index("老师观点摘录")
    assert "2/3 位老师 · 前期 1/4 位 · 4 篇" in body
    assert "半导体提及笔记举例　甲 #12、乙 #10" in body
    assert "2. AI" in body and "2. 通信" in body and "第 2 名另有 2 个方向并列" in body
    assert body.count("材料已通过验证。") == 1 and "产业资料 #31" in body
    assert "会议下周召开。" in body and "产业资料 #32" in body
    assert "若回落须观察承接。" in body and "市场放量。" not in body
    assert "笔记 #12" in body and "笔记 #10" in body


@pytest.mark.parametrize("output", [None, "市场必将反转", '["12.2","999.1"]',
                                    '["12.2","11.1"]', '[{"摘要":"改写原句"}]', "[[]]"])
def test_invalid_selection_falls_back_to_two_different_attributed_notes(report, output):
    _, body = render_daily(report, output)
    assert "市场放量。" in body and "方向仍有分歧。" in body
    assert "同一老师另一篇。" not in body and "若回落须观察承接。" not in body
    assert "市场必将反转" not in body and "改写原句" not in body


def test_raw_teacher_quote_and_redline_have_distinct_treatment(report, caplog):
    views = [MarketView(12, "2026-05-16", "甲", "注意风险，不宜建仓。")]
    _, body = render_daily(replace(report, market_views=views), "建议买入")
    assert "注意风险，不宜建仓。" in body and "建议买入" not in body
    assert any("买入" in rec.message for rec in caplog.records)


def test_missing_evidence_and_previous_sample_are_explicit(report):
    empty = replace(report, market_views=[], sectors=[], catalysts=[], note_count=0)
    _, body = render_daily(empty, None)
    for text in ("未录入老师笔记", "无可展示的产业资料", "暂无大盘观点录入"):
        assert text in body
    _, body = render_daily(replace(report, previous_teacher_count=0), "[]")
    assert "无可比署名样本" in body and "0/0" not in body
    assert "本期未选出大盘观点" in body


def test_breadth_labels_require_comparable_samples_and_aligned_changes(report):
    top = report.sectors[0]
    _, body = render_daily(report, None)
    assert "提及面扩大" in body
    new = replace(top, previous_teachers=0)
    _, body = render_daily(replace(report, sectors=[new]), None)
    assert "新见多人提及" in body
    _, body = render_daily(replace(report, sectors=[new], previous_incomplete_tags=1), None)
    assert "新见多人提及" not in body
    _, body = render_daily(replace(report, sectors=[top], teacher_count=12), None)
    assert "提及面扩大" not in body and "提及面收窄" not in body
    _, body = render_daily(replace(report, sectors=[replace(top, previous_teachers=4)]), None)
    assert "提及面收窄" in body
