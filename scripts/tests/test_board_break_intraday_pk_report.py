import pytest

from services.board_break_intraday.pk_report import render_rows


def result_with(pk, stage="tail"):
    return {
        "stage": stage,
        "candidates": [
            {"name": "甲", "code": "600001.SH", "pct_chg": 3.2},
            {"name": "乙", "code": "600002.SH", "pct_chg": 1.8},
        ],
        "excluded": [{"name": "丙", "code": "600003.SH", "status": "excluded", "reason": "14:50仍涨停"}],
        "unverified": [],
        "evaluation": {"response": {"candidates": [
            {"code": "600001.SH", "assessment": "观察", "reason": "手写原文列为核心"},
            {"code": "600002.SH", "assessment": "证据不足", "reason": "手写未列前排"},
        ]}},
        "pk": pk,
    }


MATCH = {"a": "600001.SH", "b": "600002.SH", "winner": "600002.SH",
         "state": "valid", "reason": "乙盘中回撤更小，甲尾段回落"}


@pytest.mark.parametrize(("stage", "label"), [("tail", "14:50 尾盘"), ("open-review", "09:40 开盘复核")])
def test_rank_order_keeps_assessment_and_reports_every_match(stage, label):
    pk = {"status": "complete", "matches": [MATCH], "rows": [
        {"code": "600002.SH", "rank": 1, "wins": 1, "losses": 0, "reason": "胜甲，乙盘中回撤更小"},
        {"code": "600001.SH", "rank": 2, "wins": 0, "losses": 1, "reason": "负乙，甲尾段回落"},
    ]}
    report = "\n".join(render_rows(result_with(pk, stage)))
    assert f"## {label} PK 排名 [判断]" in report
    assert report.index("|第1名|乙（600002.SH）") < report.index("|第2名|甲（600001.SH）")
    assert "1／0|胜甲，乙盘中回撤更小|1.8|证据不足：手写未列前排" in report
    assert "0／1|负乙，甲尾段回落|3.2|观察：手写原文列为核心" in report
    assert "甲（600001.SH） / 乙（600002.SH）|乙|乙盘中回撤更小，甲尾段回落" in report
    assert "|600003.SH|丙|excluded|—|14:50仍涨停|" in report


def test_tied_standings_show_shared_rank_and_basis():
    result = result_with({"status": "complete", "matches": [], "rows": []})
    result["candidates"].append({"name": "丁", "code": "600004.SH"})
    codes = [row["code"] for row in result["candidates"]]
    for i, code in enumerate(codes):
        other = codes[(i + 1) % 3]
        result["pk"]["matches"].append(dict(a=code, b=other, winner=code, state="valid", reason="回撤较小"))
        result["pk"]["rows"].append(dict(code=code, rank=1, wins=1, losses=1, reason="同胜组内各胜一场"))
    report = "\n".join(render_rows(result))
    assert report.count("|并列第1名|") == 3
    assert report.count("同胜组内各胜一场") == 3
    assert "逐场 PK 胜负与依据（3 场）" in report


def test_partial_ranking_shows_existing_matches_without_positions():
    result = result_with({"status": "incomplete", "total": 3, "matches": [MATCH],
                          "rows": [], "reason": "后续比较超时"})
    result["candidates"].append({"name": "丁", "code": "600004.SH"})
    result["unverified"].append({"name": "戊", "code": "600005.SH", "status": "unverified",
                                 "reason": "分钟缺口"})
    report = "\n".join(render_rows(result))
    assert "排名未计算。后续比较超时" in report and "1/3 场" in report
    assert "手写原文列为核心" in report and "乙盘中回撤更小，甲尾段回落" in report
    assert "分钟缺口" in report and "|第1名|" not in report


def test_empty_and_unknown_coverage_are_distinct_from_observation_decisions():
    result = result_with({"status": "not_needed", "total": 0, "matches": [], "rows": []})
    result["candidates"] = []
    assert "本次无数值候选。" in render_rows(result)
    result["pk"] = {"status": "not_run", "reason": "候选覆盖不全"}
    report = "\n".join(render_rows(result))
    assert "排名未计算。候选覆盖不全" in report and "本次无数值候选" not in report


def test_legacy_report_still_renders_without_pk_and_escapes_table_content():
    result = result_with(None)
    del result["pk"]
    result["evaluation"]["response"]["candidates"][0]["reason"] = "前排|样本\n<a>"
    report = "\n".join(render_rows(result))
    assert "PK 排名" not in report and "前排／样本 &lt;a&gt;" in report
    assert "14:50仍涨停" in report
