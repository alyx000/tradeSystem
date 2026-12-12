from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from services.daily_leaders import llm, reuse, service
from services.daily_leaders.renderer import render_markdown


DATE = "2026-11-10"


@pytest.fixture
def runtime(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_MODEL", "gpt-test")
    monkeypatch.setenv("OPENAI_MAX_OUTPUT_TOKENS", "4096")
    monkeypatch.setattr(service, "_active_history", lambda _: [])
    state = {"calls": 0, "role": "弹性前排", "fail": False, "delay": 0}

    def run(prompt, *, audit):
        state["calls"] += 1
        time.sleep(state["delay"])
        audit.update(provider="openai", model=os.environ["LLM_MODEL"])
        if state["fail"]:
            return llm._llm_error("timeout")
        rows = json.loads(prompt.split("输入 proposal JSON：\n")[1])["top_leaders"]
        result = {f'{row["stock"]}|{row["sector"]}': {
            "rank": index, "role": state["role"],
            "reason": "当日涨幅12%，仍需人工确认", "risk_flags": [],
        } for index, row in enumerate(rows, 1)}
        audit["response_text"] = json.dumps(result, ensure_ascii=False)
        return result

    monkeypatch.setattr(llm, "_run_llm", run)
    return state


def _prefill():
    return {"market": {"stock_quotes": {"data": [
        {"code": "688001", "name": "甲", "sw_l2": "半导体", "pct_chg": 12, "amount_yi": 30},
    ]}}, "teacher_notes": []}


def _propose(root, prefill=None, **kwargs):
    return service.propose(object(), DATE, prefill or _prefill(), output_root=root,
                           input_by=kwargs.pop("input_by", "USER"), **kwargs)


def test_identical_market_reuses_valid_response_but_refreshes_actor_and_teacher_context(runtime, tmp_path):
    first = _propose(tmp_path)
    runtime["role"] = "备选"  # A new generation would change admission.
    changed = _prefill()
    changed["teacher_notes"] = [{"id": 1, "date": DATE, "teacher_name": "测试老师", "core_view": "甲退潮"}]
    second = _propose(tmp_path, changed, input_by="OTHER")
    assert runtime["calls"] == 1
    assert second["top_leaders"] == first["top_leaders"]
    assert second["teacher_comparison"] != first["teacher_comparison"]
    assert second["input_by"] == second["llm_audit"]["input_by"] == "OTHER"
    assert second["run_id"] != first["run_id"]
    assert second["llm_reuse"]["source_run_id"] == first["run_id"]
    assert second["llm_audit"]["execution"] == "reused"
    assert "本次未重新调用模型" in render_markdown(second)
    third = _propose(tmp_path)
    assert third["llm_reuse"]["source_run_id"] == first["run_id"]
    assert runtime["calls"] == 1


@pytest.mark.parametrize("change", ["market", "model", "tokens", "rules", "cap", "date"])
def test_changed_contract_does_not_reuse(runtime, tmp_path, monkeypatch, change):
    _propose(tmp_path)
    prefill = _prefill()
    kwargs = {}
    if change == "market":
        prefill["market"]["stock_quotes"]["data"][0]["amount_yi"] = 31
    elif change == "model":
        monkeypatch.setenv("LLM_MODEL", "gpt-another")
    elif change == "tokens":
        monkeypatch.setenv("OPENAI_MAX_OUTPUT_TOKENS", "8192")
    elif change == "rules":
        original = reuse.request_identity
        def changed(*args):
            identity = original(*args)
            identity["key"] += "new-rules"
            return identity
        monkeypatch.setattr(reuse, "request_identity", changed)
    elif change == "cap":
        kwargs["max_candidates"] = 1
    elif change == "date":
        service.propose(object(), "2026-11-09", prefill, output_root=tmp_path, input_by="USER")
        assert runtime["calls"] == 2
        return
    _propose(tmp_path, prefill, **kwargs)
    assert runtime["calls"] == 2


def test_explicit_refresh_replaces_reusable_source_without_removing_prior_versions(runtime, tmp_path):
    first = _propose(tmp_path)
    runtime["role"] = "备选"
    second = _propose(tmp_path, refresh_llm=True)
    third = _propose(tmp_path)
    assert runtime["calls"] == 2
    assert first["top_leaders"] and not second["top_leaders"]
    assert third["backup_candidates"] == second["backup_candidates"]
    assert third["llm_reuse"]["source_run_id"] == second["run_id"]
    assert (tmp_path / "runs" / DATE / first["run_id"] / "receipt.json").exists()


def test_failed_refresh_never_poisoned_successful_archive(runtime, tmp_path):
    first = _propose(tmp_path)
    runtime["fail"] = True
    failed = _propose(tmp_path, refresh_llm=True)
    assert failed["llm_reuse"]["status"] == "failed"
    third = _propose(tmp_path)
    assert runtime["calls"] == 2
    assert third["llm_reuse"]["source_run_id"] == first["run_id"]
    assert third["top_leaders"] == first["top_leaders"]


@pytest.mark.parametrize("file", ["proposal.json", "proposal.md", "receipt.json"])
def test_damaged_or_incomplete_archive_does_not_reuse(runtime, tmp_path, file):
    first = _propose(tmp_path)
    (tmp_path / "runs" / DATE / first["run_id"] / file).write_text("broken")
    _propose(tmp_path)
    assert runtime["calls"] == 2


def _set_receipt_time(root, run_id, value):
    path = root / "runs" / DATE / run_id / "receipt.json"
    receipt = json.loads(path.read_text())
    receipt["created_at"] = value
    path.write_text(json.dumps(receipt))


@pytest.mark.parametrize("timestamp", [
    "corrupt-timestamp", "2099-01-01T00:00:00", None, "9999-12-31T23:59:59-12:00",
])
def test_invalid_receipt_timestamp_cannot_restore_old_baseline(runtime, tmp_path, timestamp):
    first = _propose(tmp_path)
    runtime["role"] = "备选"
    refreshed = _propose(tmp_path, refresh_llm=True)
    _set_receipt_time(tmp_path, first["run_id"], timestamp)
    reused = _propose(tmp_path)
    assert runtime["calls"] == 2
    assert reused["llm_reuse"]["source_run_id"] == refreshed["run_id"]
    assert reused["backup_candidates"] == refreshed["backup_candidates"]


def test_latest_receipt_is_compared_by_absolute_time(runtime, tmp_path):
    first = _propose(tmp_path)
    refreshed = _propose(tmp_path, refresh_llm=True)
    _set_receipt_time(tmp_path, first["run_id"], "2026-11-10T15:00:00Z")
    _set_receipt_time(tmp_path, refreshed["run_id"], "2026-11-10T10:00:00-06:00")
    reused = _propose(tmp_path)
    assert reused["llm_reuse"]["source_run_id"] == refreshed["run_id"]
    assert runtime["calls"] == 2


def test_cache_response_is_revalidated_against_current_policy(runtime, tmp_path, monkeypatch):
    _propose(tmp_path)
    monkeypatch.setattr(service.Q, "list_teachers", lambda _: [{"name": "当日涨幅"}])
    second = _propose(tmp_path)
    assert runtime["calls"] == 2
    assert second["llm_status"]["reason"] == "teacher_context_in_judgement"
    assert second["llm_reuse"]["status"] == "failed"


def test_concurrent_same_date_requests_call_model_only_once(runtime, tmp_path):
    runtime["delay"] = 0.15
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: _propose(tmp_path), range(2)))
    assert runtime["calls"] == 1
    assert results[0]["top_leaders"] == results[1]["top_leaders"]
    assert sorted(r["llm_reuse"]["status"] for r in results) == ["generated", "reused"]


def test_no_llm_bypasses_reuse_and_conflicting_flags_fail(runtime, tmp_path):
    _propose(tmp_path)
    disabled = _propose(tmp_path, no_llm=True)
    assert disabled["llm_status"]["reason"] == "disabled"
    assert "llm_reuse" not in disabled
    assert runtime["calls"] == 1
    with pytest.raises(ValueError, match="cannot be combined"):
        _propose(tmp_path, no_llm=True, refresh_llm=True)


def test_unknown_runtime_never_reuses(runtime, tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "antigravity")
    _propose(tmp_path)
    second = _propose(tmp_path)
    assert runtime["calls"] == 2
    assert second["llm_reuse"]["eligible"] is False


def test_cli_refresh_option_and_mutual_exclusion():
    import argparse
    from cli.daily_leaders import register_subparser
    parser = argparse.ArgumentParser()
    register_subparser(parser.add_subparsers(dest="command"))
    assert parser.parse_args(["daily-leaders", "propose", "--refresh-llm"]).refresh_llm
    with pytest.raises(SystemExit):
        parser.parse_args(["daily-leaders", "propose", "--refresh-llm", "--no-llm"])
