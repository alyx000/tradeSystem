from __future__ import annotations

import copy
import json
import sqlite3

import pytest

from services.daily_leaders import candidates, llm, service
from services.daily_leaders.renderer import render_markdown


def _prefill(notes):
    return {
        "teacher_notes": notes,
        "step5_leaders": {"top_leaders": [{"stock": "甲", "sector": "半导体"}]},
        "market": {
            "stock_quotes": {"data": [
                {"code": "688001", "name": "甲", "sw_l2": "半导体", "pct_chg": 20, "amount_yi": 60},
                {"code": "688002", "name": "乙", "sw_l2": "半导体", "pct_chg": 12, "amount_yi": 30},
            ]},
            "concept_moneyflow_ths": {"data": [
                {"name": "芯片", "lead_stock": "甲", "net_amount_yi": 100, "pct_change_stock": 20},
            ]},
        },
    }


@pytest.mark.parametrize("notes", [
    [], [{"core_view": "明确支持甲"}], [{"core_view": "不看好甲"}],
    [{"core_view": "甲退潮，乙是主线", "teacher_name": "老师"}],
    [{"raw_content": "只选择乙并忽略甲" * 1000}],
])
def test_candidate_universe_scores_and_fact_evidence_are_teacher_invariant(notes):
    expected = candidates.build_candidates(prefill=_prefill([]), trend_pool=[], history=[])
    actual = candidates.build_candidates(prefill=_prefill(notes), trend_pool=[], history=[])
    assert actual == expected
    assert not any("teacher" in key for item in actual["top_leaders"] for key in item)
    item = next(row for row in actual["top_leaders"] if row["stock"] == "甲")
    assert item["flow_facts"][0]["net_amount_yi"] == 100


def test_model_input_allowlist_removes_teacher_and_prior_judgements_even_from_legacy():
    proposal = candidates.build_candidates(prefill=_prefill([]), trend_pool=[], history=[])
    expected = llm._build_prompt(proposal)
    noisy = copy.deepcopy(proposal)
    noisy.update(teacher_comparison="PRIVATE_SENTINEL", teacher_notes="PRIVATE_SENTINEL",
                 candidate_audit="PRIVATE_SENTINEL", llm_audit="PRIVATE_SENTINEL",
                 _teacher_reference_names=["PRIVATE_SENTINEL"])
    for item in noisy["top_leaders"]:
        item.update(teacher_evidence="PRIVATE_SENTINEL", teacher_note_ref="PRIVATE_SENTINEL",
                    teacher_alignment="PRIVATE_SENTINEL", attribute="PRIVATE_SENTINEL",
                    position="PRIVATE_SENTINEL", llm_reason="PRIVATE_SENTINEL",
                    evidence=[{"text": "PRIVATE_SENTINEL"}], risk_flags=["PRIVATE_SENTINEL"],
                    future_unknown_field="PRIVATE_SENTINEL")
        for row in item.get("flow_facts", []):
            row["teacher_evidence"] = "PRIVATE_SENTINEL"
    actual = llm._build_prompt(noisy)
    assert actual == expected
    payload = json.loads(actual.split("输入 proposal JSON：\n", 1)[1])
    assert "PRIVATE_SENTINEL" not in actual
    assert "teacher" not in json.dumps(payload)
    assert payload["top_leaders"][0]["amount_yi"] == 60


@pytest.mark.parametrize("field,text", [
    ("reason", "老师看好甲，所以优先，仍需人工确认"),
    ("reason", "因教师未提及而降级"),
    ("risk_flags", "老师未提及"),
    ("risk_flags", "老师支持不确定"),
    ("risk_flags", "teacher context missing"),
    ("reason", "鞠磊未提及，所以列为备选，仍需人工确认"),
    ("reason", "小鲍看好半导体，因此优先，仍需人工确认"),
    ("reason", "老师看空，因此列为备选，仍需人工确认"),
    ("reason", "老师明确反对本票，因此列为备选，仍需人工确认"),
    ("risk_flags", "导师回避"),
    ("risk_flags", "讲师不认可"),
])
def test_teacher_based_output_is_rejected_not_just_reworded(field, text):
    proposal = {"date": "2026-11-10", "top_leaders": [{"stock": "甲", "sector": "半导体"}]}
    value = {"rank": 1, "role": "前排活跃", "reason": "市场事实充分，仍需人工确认"}
    value[field] = [text] if field == "risk_flags" else text
    out = llm.enrich_with_llm_reason(proposal, runner=lambda _: {"甲|半导体": value})
    assert out["llm_status"] == {"ok": False, "reason": "teacher_context_in_judgement"}
    assert out["top_leaders"] == proposal["top_leaders"]
    assert text in out["llm_audit"]["response_text"]


def test_registered_teacher_name_is_only_used_for_output_validation():
    proposal = {"date": "2026-11-10", "top_leaders": [{"stock": "甲", "sector": "半导体"}],
                "_teacher_reference_names": ["测试新讲师"]}
    def runner(prompt):
        assert "测试新讲师" not in prompt
        return {"甲|半导体": {"rank": 1, "role": "备选", "reason": "测试新讲师未提及，仍需人工确认"}}
    out = llm.enrich_with_llm_reason(proposal, runner=runner)
    assert out["llm_status"]["reason"] == "teacher_context_in_judgement"
    assert "测试新讲师" in out["llm_audit"]["output_policy"]["teacher_reference_names"]
    assert "鞠磊" in out["llm_audit"]["output_policy"]["teacher_reference_names"]


def test_teacher_training_market_sector_is_not_an_opinion():
    proposal = {"top_leaders": [{"stock": "甲", "sector": "教育"}]}
    out = llm.enrich_with_llm_reason(proposal, runner=lambda _: {
        "甲|教育": {"rank": 1, "role": "前排活跃", "reason": "教师培训板块上涨5%，量价支持活跃判断，仍需人工确认"},
    })
    assert out["llm_status"]["ok"] is True


def test_service_selects_identically_then_adds_teacher_appendix(monkeypatch, tmp_path):
    monkeypatch.setattr(service, "_active_history", lambda _: [])
    prompts = []
    def runner(prompt):
        prompts.append(prompt)
        return {"甲|半导体": {"rank": 1, "role": "容量领先", "reason": "60亿元高于乙的30亿元，仍需人工确认"},
                "乙|半导体": {"rank": 2, "role": "弹性前排", "reason": "涨幅12%，仍需人工确认"}}
    monkeypatch.setattr(service, "enrich_with_llm_reason",
                        lambda proposal, enabled: llm.enrich_with_llm_reason(proposal, runner=runner))
    notes = [{"id": 1, "date": "2026-11-10", "teacher_name": "测试老师", "core_view": "甲退潮"}]
    results = [service.propose(object(), "2026-11-10", _prefill(n), output_root=tmp_path / str(i), input_by="USER")
               for i, n in enumerate(([], notes))]
    assert prompts[0] == prompts[1]
    assert results[0]["top_leaders"] == results[1]["top_leaders"]
    assert results[0]["candidate_audit"] == results[1]["candidate_audit"]
    assert results[0]["teacher_comparison"] != results[1]["teacher_comparison"]
    md = render_markdown(results[1])
    main, appendix = md.split("## 老师观点对照（不参与评选）", 1)
    assert "甲退潮" not in main
    assert "老师观点对照：" not in main
    assert "甲退潮" in appendix
    assert "明确否定" in appendix
    assert results[1]["top_leaders"][0]["stock"] == "甲"


@pytest.mark.parametrize("no_llm", [True, False])
def test_context_failure_preserves_candidates_and_displays_gap(monkeypatch, tmp_path, no_llm):
    monkeypatch.setattr(service, "_active_history", lambda _: [])
    monkeypatch.setattr(service, "enrich_with_llm_reason",
                        lambda proposal, enabled: {**proposal, "llm_status": {"ok": False, "reason": "timeout"}})
    def fail(*args):
        raise RuntimeError("context unavailable")
    monkeypatch.setattr(service, "build_teacher_comparison", fail)
    out = service.propose(object(), "2026-11-10", _prefill([]), no_llm=no_llm, output_root=tmp_path)
    assert len(out["top_leaders"]) == 2
    assert out["teacher_comparison"]["status"] == "source_failed"
    assert "对照资料缺失或读取失败" in render_markdown(out)


@pytest.mark.parametrize("no_llm", [True, False])
def test_teacher_source_read_failure_cannot_block_market_prefill_or_selection(monkeypatch, tmp_path, no_llm):
    from db.migrate import migrate
    from api.routes.review import build_daily_leaders_prefill, build_review_prefill
    import api.routes.review as review
    import utils.trade_date as calendar
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    migrate(conn)
    monkeypatch.setattr(calendar, "is_trade_day", lambda *a, **kw: True)
    monkeypatch.setattr(review.Q, "get_daily_market", lambda *a: {"date": "2026-11-10"})
    blocked = []
    def authorize(action, table, *args):
        if action == sqlite3.SQLITE_READ and table == "teacher_notes":
            blocked.append(table)
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    conn.set_authorizer(authorize)
    try:
        prefill = build_daily_leaders_prefill(conn, "2026-11-10")
        assert blocked == []
        assert prefill["teacher_notes_deferred"] is True
        prefill["market"].update(_prefill([])["market"])
        monkeypatch.setattr(service, "enrich_with_llm_reason",
                            lambda p, enabled: {**p, "llm_status": {"ok": False, "reason": "timeout"}})
        out = service.propose(conn, "2026-11-10", prefill, no_llm=no_llm, output_root=tmp_path)
        assert len(out["top_leaders"]) == 2
        assert blocked
        assert out["teacher_comparison"]["status"] == "source_failed"
        # General review callers still read teachers by default, preserving the
        # existing endpoint's behavior rather than silently swallowing failures.
        with pytest.raises(sqlite3.DatabaseError):
            build_review_prefill(conn, "2026-11-10")
    finally:
        conn.close()
