from __future__ import annotations

import hashlib
import json
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from services.daily_leaders import llm, service, store
from services.daily_leaders.candidates import teacher_alignment
from services.daily_leaders.evidence import attach_role_evidence, enforce_role_evidence
from services.daily_leaders.renderer import render_markdown
from services.daily_leaders.selection import assign_fallback_roles


@pytest.mark.parametrize("text,expected", [
    ("今天提到海光信息", "仅提及"),
    ("继续观察海光信息", "仅提及"),
    ("看好海光信息", "明确支持"),
    ("海光信息走弱", "明确否定"),
    ("不看好海光信息", "明确否定"),
    ("不能说看好海光信息", "不确定"),
    ("如果企稳看好海光信息", "不确定"),
    ("看好海光信息？", "不确定"),
    ("看好海光信息吗", "不确定"),
    ("不要看好海光信息", "不确定"),
    ("不再看好海光信息", "不确定"),
    ("以前看好海光信息", "不确定"),
    ("反对看好海光信息", "不确定"),
    ("文章引用别人看好海光信息", "仅提及"),
    ("如果明天放量突破，看好海光信息", "不确定"),
    ("只要明天放量突破，看好海光信息", "不确定"),
    ("看好海光信息，但还不能确认", "不确定"),
    ("海光信息是主线的说法不成立", "不确定"),
    ("海光信息走弱只是一个假设", "不确定"),
    ("海光信息是主线，是个错误判断", "不确定"),
    ("机器人走弱，海光信息继续观察", "仅提及"),
])
def test_teacher_claim_requires_direct_evidence(text, expected):
    note = {"id": 1, "date": "2026-11-10", "teacher_name": "老师", "core_view": text}
    out = teacher_alignment("688041 海光信息", "半导体", [note])
    assert out["stock_status"] == expected
    assert out["evidence"][0]["quote"] in text
    assert out["evidence"][0]["note"]["date"] == "2026-11-10"


def test_sector_support_is_not_stock_endorsement_and_conflicts_are_order_independent():
    positive = {"id": 1, "core_view": "看好半导体"}
    negative = {"id": 2, "core_view": "半导体退潮"}
    out = teacher_alignment("海光信息", "半导体", [positive])
    assert out["stock_status"] == "未提及"
    assert out["sector_status"] == "明确支持"
    for notes in ([positive, negative], [negative, positive]):
        assert teacher_alignment("海光信息", "半导体", notes)["sector_status"] == "不确定"
    tags_only = teacher_alignment("海光信息", "半导体", [{"sectors": '["半导体"]'}])
    assert tags_only["sector_status"] == "仅提及"
    assert tags_only["evidence"][0]["quote"] is None
    assert teacher_alignment("海光信息", "半导体", [{"core_view": "看好半导体设备"}])["sector_status"] == "仅提及"
    split_scope = teacher_alignment("海光信息", "半导体", [{"core_view": "看好海光信息，机器人走弱"}])
    assert split_scope["stock_status"] == "明确支持"
    assert split_scope["evidence"][0]["quote"] == "看好海光信息，机器人走弱"


def _items():
    return [{"stock": "甲", "stock_code": "688001", "sector": "半导体", "amount_yi": 80,
             "pct_chg": 12, "board_type": "20cm", "_selection_score": 100},
            {"stock": "乙", "stock_code": "688002", "sector": "半导体", "amount_yi": 30,
             "pct_chg": 11, "board_type": "20cm", "_selection_score": 90}]


def test_capacity_is_separate_from_uncomputed_trend_and_preserves_comparison():
    cards = attach_role_evidence(_items(), "2026-11-10")
    assigned = assign_fallback_roles(cards)
    assert assigned[0]["fallback_role"] == "容量领先"
    assert cards[0]["role_evidence"]["peer_codes"] == ["688001", "688002"]
    assert cards[0]["role_evidence"]["trend"]["status"] == "uncomputed"
    assert enforce_role_evidence(assigned, llm_ok=False)[0].get("review_status") is None
    cards[0]["llm_role"] = "趋势中军"
    cards[0]["role_evidence"]["trend"] = {"status": "complete"}
    guarded = enforce_role_evidence(cards, llm_ok=True)
    assert guarded[0]["review_status"] == "备选"
    assert "多日" in guarded[0]["role_evidence_gap"]


@pytest.mark.parametrize("case", ["single", "unknown_sector", "missing", "nan", "negative"])
def test_capacity_cannot_claim_leadership_with_missing_comparison(case):
    items = _items()
    if case == "single":
        items = items[:1]
    elif case == "unknown_sector":
        for item in items:
            item["sector"] = "未分类"
    else:
        items[1]["amount_yi"] = {"missing": None, "nan": float("nan"), "negative": -1}[case]
    cards = attach_role_evidence(items, "2026-11-10")
    cards[0]["llm_role"] = "容量领先"
    assert cards[0]["role_evidence"]["capacity"]["leading"] is False
    assert enforce_role_evidence(cards, llm_ok=True)[0]["review_status"] == "备选"


def test_capacity_tie_is_not_code_ranked_in_evidence():
    items = _items()
    items[1]["amount_yi"] = 80
    cards = attach_role_evidence(items, "2026-11-10")
    assert all(row["role_evidence"]["capacity"]["leading"] for row in cards)
    assert all(row["role_evidence"]["capacity"]["tied"] for row in cards)


def test_renderer_qualifies_missing_amount_and_top_tie():
    items = _items()
    items[1]["amount_yi"] = None
    cards = attach_role_evidence(items, "2026-11-10")
    md = render_markdown({"date": "2026-11-10", "top_leaders": cards})
    assert "本票 待核" in md
    assert "已知样本最高 80.0 亿" in md
    assert "并列状态待核" in md
    assert "None 亿" not in md
    assert "最高额未并列" not in md
    items = _items()
    items.append({**items[1], "stock": "丙", "stock_code": "688003"})
    items[1]["amount_yi"] = 80
    cards = attach_role_evidence(items, "2026-11-10")
    md = render_markdown({"date": "2026-11-10", "top_leaders": cards})
    assert "本票 30.0 亿／候选最高 80.0 亿；最高额并列" in md
    assert "；并列；" not in md


def test_cli_forwards_actor_from_scheduled_command(monkeypatch):
    import argparse
    import datetime as dt
    from functools import partial
    import shlex
    import sqlite3
    from cli import daily_leaders
    from services.daily_leaders import retry
    from services.daily_leaders.readiness import SHANGHAI
    import api.routes.review as review
    import api.deps as deps
    runner = Path(__file__).resolve().parents[2] / "deploy/launchd/daily-leaders-runner.sh"
    command = next(line for line in runner.read_text().splitlines() if line.startswith("exec "))
    tokens = shlex.split(command)
    parser = argparse.ArgumentParser()
    daily_leaders.register_subparser(parser.add_subparsers(dest="command"))
    args = parser.parse_args(tokens[tokens.index("daily-leaders"):])
    assert args.input_by == "launchd"
    assert args.push is True
    assert args.wait_ready is True
    # Exercise the real time/calendar gates with fixed inputs, not the host clock.
    now = dt.datetime(2026, 11, 10, 21, 15, tzinfo=SHANGHAI)
    monkeypatch.setattr(daily_leaders, "now_shanghai", lambda: now)
    def unexpected_sleep(seconds):
        pytest.fail("Ready scheduled input must not sleep or retry")
    monkeypatch.setattr(daily_leaders, "run_when_ready", partial(
        retry.run_when_ready, now=lambda: now, sleep=unexpected_sleep))
    monkeypatch.setattr(daily_leaders, "check_window", partial(retry.check_window, now=now))
    connection = sqlite3.connect(":memory:")
    connection.execute("CREATE TABLE trade_calendar(date TEXT, exchange TEXT, is_open INTEGER)")
    connection.execute("INSERT INTO trade_calendar VALUES ('2026-11-10','SSE',1)")
    monkeypatch.setattr(daily_leaders, "get_connection", lambda: connection)
    monkeypatch.setattr(review, "build_daily_leaders_prefill", lambda *a, **kw: {})
    monkeypatch.setattr(deps, "get_provider_registry", lambda: object())
    captured = {}
    def propose(*a, **kwargs):
        assert a[1] == "2026-11-10"
        captured.update(kwargs)
        return {"date": "2026-11-10", "top_leaders": []}
    monkeypatch.setattr(service, "propose", propose)
    sends = []
    monkeypatch.setattr(daily_leaders, "_push_to_dingtalk", lambda *a: sends.append(a) or True)
    daily_leaders._handle_propose(args)
    assert captured["input_by"] == "launchd"
    assert captured["require_ready"] is True
    assert len(sends) == 1 and sends[0][0].endswith("2026-11-10")
    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute("SELECT 1")


def test_llm_receipt_uses_effective_model_exact_input_and_response(monkeypatch, tmp_path):
    import utils.llm_cli as cli
    monkeypatch.setenv("ANTIGRAVITY_LOG_DIR", str(tmp_path))
    monkeypatch.setattr(cli, "resolve_config", lambda **kw: SimpleNamespace(
        provider="openai", model="test-model", timeout_seconds=180))
    monkeypatch.setattr(cli, "build_prompt_command", lambda *args, **kwargs: ["mock"])
    response = '{"甲|半导体":{"rank":1,"role":"容量领先","reason":"仍需人工确认"}}'
    monkeypatch.setattr(subprocess, "run", lambda *args, **kw: SimpleNamespace(
        returncode=0, stdout=response, stderr="PRIVATE AUTH DIAGNOSTIC"))
    proposal = {"date": "2026-11-10", "input_by": "USER", "top_leaders": [_items()[0]],
                "candidate_audit": {"admitted_candidates": [{"stock": "NOT_MODEL_INPUT"}]}}
    out = llm.enrich_with_llm_reason(proposal)
    audit = out["llm_audit"]
    assert out["llm_status"] == {"ok": True}
    assert (audit["provider"], audit["model"], audit["input_by"]) == ("openai", "test-model", "USER")
    assert audit["response_text"] == response
    assert audit["prompt_sha256"] == hashlib.sha256(audit["prompt"].encode()).hexdigest()
    assert "NOT_MODEL_INPUT" not in audit["prompt"]
    assert "PRIVATE AUTH" not in json.dumps(out)
    assert "llm_audit" not in proposal


def test_timeout_keeps_attempt_receipt_and_failure_state(monkeypatch, tmp_path):
    monkeypatch.setenv("ANTIGRAVITY_LOG_DIR", str(tmp_path))
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("mock", 180, output="partial private output")
    monkeypatch.setattr(subprocess, "run", timeout)
    out = llm.enrich_with_llm_reason({"date": "2026-11-10", "top_leaders": [_items()[0]]})
    assert out["llm_status"]["reason"] == "timeout"
    assert out["llm_audit"]["transport_status"] == "timeout"
    assert out["llm_audit"]["completed_at"]
    assert "partial private output" not in json.dumps(out)


def test_failure_receipt_omits_transport_auth_output(monkeypatch, tmp_path):
    monkeypatch.setenv("ANTIGRAVITY_LOG_DIR", str(tmp_path))
    monkeypatch.setattr(subprocess, "run", lambda *args, **kw: SimpleNamespace(
        returncode=1, stdout="not authenticated PRIVATE_TOKEN", stderr="PRIVATE_TOKEN"))
    out = llm.enrich_with_llm_reason({"date": "2026-11-10", "top_leaders": [_items()[0]]})
    assert out["llm_status"]["ok"] is False
    assert out["llm_audit"]["response_omitted"] == "transport_or_auth_diagnostic"
    assert "PRIVATE_TOKEN" not in json.dumps(out)


def test_rerun_preserves_legacy_and_versions_with_verifiable_receipts(tmp_path):
    (tmp_path / "2026-11-10.json").write_text('{"legacy": true}')
    saved = []
    for stock in ("甲", "乙"):
        proposal = {"date": "2026-11-10", "input_by": "USER", "top_leaders": [{"stock": stock}]}
        paths = store.write_proposal(proposal, root=tmp_path)
        archive = paths["archive"]
        saved.append(archive)
        receipt = json.loads((archive / "receipt.json").read_text())
        for filename, digest in receipt["sha256"].items():
            p = archive / filename
            assert hashlib.sha256(p.read_bytes()).hexdigest() == digest
            assert stat.S_IMODE(p.stat().st_mode) == 0o600
        assert receipt["input_by"] == "USER"
    assert saved[0] != saved[1]
    assert json.loads((saved[0] / "proposal.json").read_text())["top_leaders"][0]["stock"] == "甲"
    assert store.read_proposal("2026-11-10", root=tmp_path)["top_leaders"][0]["stock"] == "乙"
    assert any(p.read_text() == '{"legacy": true}' for p in (tmp_path / "runs/2026-11-10").glob("previous-*.json"))


def test_archive_write_failure_does_not_publish_new_latest(monkeypatch, tmp_path):
    old = {"date": "2026-11-10", "top_leaders": []}
    store.write_proposal(old, root=tmp_path)
    before = (tmp_path / "2026-11-10.json").read_bytes()
    original = store._atomic_write
    def fail_receipt(path, content):
        if path.name == "receipt.json":
            raise OSError("disk failure")
        original(path, content)
    monkeypatch.setattr(store, "_atomic_write", fail_receipt)
    with pytest.raises(OSError):
        store.write_proposal({"date": "2026-11-10", "top_leaders": [{"stock": "新"}]}, root=tmp_path)
    assert (tmp_path / "2026-11-10.json").read_bytes() == before


def test_truncated_legacy_backup_is_repaired_before_overwrite(tmp_path):
    content = b'{"legacy": true}'
    (tmp_path / "2026-11-10.json").write_bytes(content)
    runs = tmp_path / "runs/2026-11-10"
    runs.mkdir(parents=True)
    backup = runs / f"previous-{hashlib.sha256(content).hexdigest()}.json"
    backup.write_bytes(b'{')
    store.write_proposal({"date": "2026-11-10", "top_leaders": []}, root=tmp_path)
    assert backup.read_bytes() == content


def test_propose_enforces_role_evidence_before_confirmation_and_keeps_audit(monkeypatch, tmp_path):
    monkeypatch.setattr(service, "_active_history", lambda _: [])
    monkeypatch.setattr(service, "build_candidates", lambda **kw: {"date": kw["date"], "top_leaders": _items()})
    def fake_enrich(proposal, enabled):
        for item in proposal["top_leaders"]:
            item["llm_role"] = "趋势中军"
            item["llm_rank"] = 1
        proposal["llm_status"] = {"ok": True}
        return proposal
    monkeypatch.setattr(service, "enrich_with_llm_reason", fake_enrich)
    out = service.propose(object(), "2026-11-10", {}, output_root=tmp_path, input_by="USER")
    assert not out["top_leaders"]
    assert len(out["backup_candidates"]) == 2
    assert len(out["candidate_audit"]["admitted_candidates"]) == 2
    assert "llm_role" not in out["candidate_audit"]["review_pool"][0]
    assert Path(out["paths"]["archive"]).exists()
    md = render_markdown(out)
    assert "不授予趋势中军" in md
    assert "缺少可核验的多日日线趋势证据" in md
    assert "确认，全部录入" not in md
