"""七天横盘不创新低报告与落盘收据。"""
from __future__ import annotations

import json

import pytest

from services.no_new_low import constants, renderer


def _candidate(code="600001"):
    return {
        "code": code, "name": "示例", "industry": "电力", "anchor_date": "2026-08-01",
        "base_range_pct": 8.0, "low_floor_margin_pct": 1.0,
        "latest_low_lift_pct": 2.0, "window_return_pct": 3.0,
        "abs_window_return_pct": 3.0, "max_close_deviation_pct": 4.0,
        "volume_ratio": 0.8, "today_amount_yi": 20.0, "horizontal_rank": 1,
    }


def _result():
    candidate = _candidate()
    return {
        "status": "ok", "date": "2026-08-10", "universe_count": 5000,
        "candidate_count": 1, "candidates": [candidate], "top_candidates": [candidate],
        "snapshot_dates": ["d"] * 20,
        "industry": {"status": "ok", "basis": "current_membership_snapshot",
                     "candidate_rows": 1, "matched_rows": 1, "coverage": 1.0},
        "coverage_by_date": {"2026-08-10": {"joint_rows": 5000, "target_universe_coverage": 0.99}},
        "rejects": {"new_low_within_seven_bars": 3000},
    }


def test_render_labels_mechanical_facts_only():
    markdown = renderer.render_daily(_result())
    assert "[事实·机械筛选]" in markdown
    assert "总振幅≤12%" in markdown
    assert "横盘事实名次" in markdown
    assert "申万二级[事实]" in markdown
    assert "电力" in markdown
    assert "仅展示，不参与筛选和排序" in markdown
    assert "不写关注池或计划层" in markdown
    for report in (markdown, renderer.render_push(_result()), renderer.render_html(_result())):
        assert not any(word in report for word in ("PK", "胜场", "对局", "未运行", "LLM", "[判断]"))


def test_valid_empty_list_is_distinct_from_source_failure():
    result = dict(_result(), candidate_count=0, candidates=[], top_candidates=[], industry={"status": "skipped"})
    assert "真实空候选" in renderer.render_daily(result)
    assert "没有股票满足机械条件" in renderer.render_html(result)
    assert "机械筛选命中 0 只" in renderer.render_push(result)


def test_save_artifacts_keeps_full_json(tmp_path):
    result = _result()
    md_path, json_path = renderer.save_artifacts(
        "# report", result, result["date"], out_root=str(tmp_path))
    assert md_path.read_text(encoding="utf-8") == "# report"
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload == {"date": result["date"], "status": "ok", "scan": result}
    assert payload["scan"]["top_candidates"] == payload["scan"]["candidates"]
    assert payload["scan"]["candidates"][0]["code"] == "600001"
    assert payload["scan"]["candidates"][0]["industry"] == "电力"
    assert payload["scan"]["industry"]["basis"] == "current_membership_snapshot"
    assert payload["scan"]["industry"]["coverage"] == 1.0
    assert (tmp_path / f"{result['date']}.html").exists()


def test_save_artifacts_rejects_date_path_traversal(tmp_path):
    with pytest.raises(ValueError):
        renderer.save_artifacts(
            "# report", {"status": "source_failed"},
            "../../escape", out_root=str(tmp_path),
        )


def test_push_summarizes_first_three_mechanical_entries_with_ties():
    pool = [dict(_candidate(str(600000 + i)), horizontal_rank=1 if i < 2 else i + 1)
            for i in range(12)]
    result = dict(_result(), top_candidates=pool, candidate_count=227)
    pushed = renderer.render_push(result)
    assert len(pushed.encode("utf-8")) <= constants.PUSH_BODY_MAX_BYTES
    assert "机械筛选命中 227 只" in pushed
    assert "极窄横盘 [事实]" in pushed and "摘录 3/12 只" in pushed
    assert "第 1 · 示例（600000） · 8 根 K 线总振幅 8.00%" in pushed
    assert "第 1 · 示例（600001）" in pushed and "第 3 · 示例（600002）" in pushed
    assert "600003" not in pushed
    assert "数据完整性" not in pushed and "附表" not in pushed


def test_source_failed_says_not_empty():
    markdown = renderer.render_source_failed({
        "date": "2026-08-10", "failed_sources": {"daily": "timeout"}})
    assert "不代表没有候选" in markdown
    assert "timeout" in markdown


def test_industry_failure_is_rendered_as_auxiliary_degradation():
    result = _result()
    result["industry"] = {
        "status": "source_failed", "candidate_rows": 1, "matched_rows": 0,
        "coverage": 0.0, "error": "industry timeout",
    }
    result["top_candidates"][0]["industry"] = "未分类"
    markdown = renderer.render_daily(result)
    assert "板块标签：source_failed" in markdown
    assert "未分类" in markdown
    assert "industry timeout" in markdown
    pushed = renderer.render_push(result)
    assert "板块标签缺失" in pushed
    assert "industry timeout" not in pushed


def test_full_candidates_outside_pool_are_visible_before_appendix():
    result = _result()
    drug = dict(_candidate("603259"), name="药明康德", industry="医疗服务", horizontal_rank=13)
    pool = [dict(_candidate(str(600012 - i)), horizontal_rank=i + 1) for i in range(12)]
    result.update(candidate_count=13, candidates=pool + [drug], top_candidates=pool)
    original = json.dumps(result, sort_keys=True)
    markdown = renderer.render_daily(result)
    assert markdown.index("药明康德") < markdown.index("## 附表")
    assert "医疗服务 · 1 只" in markdown
    table = markdown.split("## 附表")[1].split("## 数据完整性")[0]
    assert "药明康德" not in table
    page = renderer.render_html(result)
    html_table = page.split("极窄横盘前 12 只 · 机械排序")[1].split("</table>")[0]
    assert html_table.count("<tr><td>") == 12 and "药明康德" not in html_table
    for listing in (table, html_table):
        positions = [listing.index(item["code"]) for item in pool]
        assert positions == sorted(positions)
    assert 'data-search="药明康德 603259 医疗服务"' in page
    assert 'id="search"' in page
    assert "显示 13 / 13 只" in page
    assert json.dumps(result, sort_keys=True) == original
    pushed = renderer.render_push(result)
    assert "机械筛选命中 13 只" in pushed
    assert "完整名单及机械排序" in pushed
    assert "药明康德" not in pushed


def test_html_escapes_source_text_and_keeps_unknown_sector():
    result = _result()
    result["candidates"][0].update(name='<script>alert("x")</script>', industry="")
    page = renderer.render_html(result)
    assert '<script>alert("x")</script>' not in page
    assert "&lt;script&gt;" in page
    assert "未分类" in page


def test_failed_html_does_not_claim_empty_or_show_stale_candidates():
    result = _result()
    result.update(status="source_failed", failed_sources={"daily": "timeout"})
    page = renderer.render_html(result)
    assert "本次不代表没有候选" in page
    assert "timeout" in page
    assert 'id="search"' not in page
    assert '<tr data-search=' not in page
    assert "真实空候选" not in page and "600001" not in page
    pushed = renderer.render_push(result)
    assert "未完成筛选" in pushed and "失败环节 · daily" in pushed
    assert "timeout" not in pushed and "命中" not in pushed and "600001" not in pushed


def test_sector_order_is_for_lookup_not_horizontal_rank():
    result = _result()
    result["candidates"] = [dict(_candidate("600009"), horizontal_rank=1),
                            dict(_candidate("600002"), horizontal_rank=500)]
    markdown = renderer.render_daily(result).split("## 附表")[0]
    assert markdown.index("600002") < markdown.index("600009")
