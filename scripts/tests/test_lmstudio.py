from __future__ import annotations

import subprocess
from unittest.mock import Mock

import pytest
import requests

from utils import llm_cli, lmstudio as api


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch):
    for name in ("LLM_PROVIDER", "LLM_MODEL", "LLM_TIMEOUT_SECONDS",
                 "LMSTUDIO_BASE_URL", "LMSTUDIO_API_KEY", "LMSTUDIO_MAX_OUTPUT_TOKENS"):
        monkeypatch.delenv(name, raising=False)


def payload(content="来源缺失，保持待核", finish="stop"):
    return {"choices": [{"finish_reason": finish,
                         "message": {"role": "assistant", "content": content}}]}


@pytest.fixture
def session(monkeypatch):
    client = Mock()
    client.post.return_value = Mock(status_code=200, json=Mock(return_value=payload()))
    factory = Mock()
    factory.return_value.__enter__ = Mock(return_value=client)
    factory.return_value.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(api.requests, "Session", factory)
    return client


def test_local_success_ignores_cloud_credentials_and_proxy(session, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "cloud-secret")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid")
    assert api.generate("证据", model="qwen3.5-9b", timeout=10) == "来源缺失，保持待核"
    assert session.trust_env is False
    args, kwargs = session.post.call_args
    assert args == ("http://127.0.0.1:1234/v1/chat/completions",)
    assert kwargs["headers"] == {}
    assert kwargs["allow_redirects"] is False
    assert kwargs["timeout"] == 10
    assert kwargs["json"]["model"] == "qwen3.5-9b"
    assert kwargs["json"]["messages"] == [{"role": "user", "content": "证据"}]
    assert kwargs["json"]["stream"] is False
    assert "cloud-secret" not in repr(kwargs)


@pytest.mark.parametrize("url", ["https://example.com/v1", "http://192.168.1.2:1234/v1",
    "http://127.0.0.1.evil/v1", "http://user:secret@127.0.0.1/v1",
    "http://127.0.0.1/v1?key=secret", "http://127.0.0.1/v1#secret",
    "http://127.0.0.1:wrong/v1", "file:///tmp/v1", "http://127.0.0.1/other",
    "http://127.0.0.1:0/v1"])
def test_nonlocal_or_ambiguous_endpoint_rejected(session, monkeypatch, url):
    monkeypatch.setenv("LMSTUDIO_BASE_URL", url)
    with pytest.raises(api.ResponseFailure, match="misconfigured"):
        api.generate("p", model="m", timeout=1)
    session.post.assert_not_called()


@pytest.mark.parametrize("url", ["http://localhost:1235/v1/", "http://[::1]:1234/v1"])
def test_local_custom_endpoint_and_separate_auth(session, monkeypatch, url):
    monkeypatch.setenv("LMSTUDIO_BASE_URL", url)
    monkeypatch.setenv("LMSTUDIO_API_KEY", "local-secret")
    api.generate("p", model="m", timeout=1)
    assert session.post.call_args.args[0] == url.rstrip("/") + "/chat/completions"
    assert session.post.call_args.kwargs["headers"] == {"Authorization": "Bearer local-secret"}


@pytest.mark.parametrize("status", [301, 401, 403, 429, 500])
def test_http_failures_no_output_or_response_leak(session, capsys, status):
    session.post.return_value.status_code = status
    session.post.return_value.text = "private upstream response"
    assert api.main(["--model", "m", "--prompt", "p"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err
    assert "private" not in captured.err


@pytest.mark.parametrize("failure", [requests.Timeout("private"), requests.ConnectionError("private")])
def test_network_errors_redacted(session, failure):
    session.post.side_effect = failure
    with pytest.raises(api.ResponseFailure) as exc:
        api.generate("p", model="m", timeout=1)
    assert "private" not in str(exc.value)


@pytest.mark.parametrize("value", [None, {}, {"choices": []}, {"choices": [None]},
    payload(""), payload(" "), payload(None), payload({}), payload("partial", "length"),
    payload("refused", "content_filter"), payload("tool", "tool_calls"),
    {"choices": [{"finish_reason": "stop", "message": {"content": "x", "tool_calls": [{}]}}]},
    {"choices": [{"finish_reason": "stop", "message": {"content": "x", "refusal": "no"}}]},
    {"choices": [{"finish_reason": "stop", "message": {"reasoning_content": "thinking only"}}]}])
def test_invalid_incomplete_and_reasoning_only_fail(session, value):
    session.post.return_value.json.return_value = value
    with pytest.raises(api.ResponseFailure):
        api.generate("p", model="m", timeout=1)


def test_reasoning_is_not_returned_as_evidence(session):
    result = payload()
    result["choices"][0]["message"]["reasoning_content"] = "private reasoning"
    session.post.return_value.json.return_value = result
    assert api.generate("p", model="m", timeout=1) == "来源缺失，保持待核"


def test_invalid_json_is_redacted(session):
    session.post.return_value.json.side_effect = ValueError("private")
    with pytest.raises(api.ResponseFailure, match="invalid LM Studio JSON"):
        api.generate("p", model="m", timeout=1)


@pytest.mark.parametrize("value", ["0", "32769", "bad"])
def test_invalid_token_budget_no_request(session, monkeypatch, value):
    monkeypatch.setenv("LMSTUDIO_MAX_OUTPUT_TOKENS", value)
    with pytest.raises(api.ResponseFailure):
        api.generate("p", model="m", timeout=1)
    session.post.assert_not_called()


@pytest.mark.parametrize("model,timeout", [("", 1), ("m", 0), ("m", -1)])
def test_invalid_model_timeout_no_request(session, model, timeout):
    with pytest.raises(api.ResponseFailure):
        api.generate("p", model=model, timeout=timeout)
    session.post.assert_not_called()


def test_unknown_provider_and_files_rejected_before_network(session):
    for args in (["--provider", "typo"], ["--unsupported-local-files"]):
        assert api.main(["--model", "m", "--prompt", "p", *args]) == 1
    session.post.assert_not_called()


def test_unified_route_and_child_file_guard(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "lmstudio")
    monkeypatch.setenv("LLM_MODEL", "qwen3.5-9b")
    monkeypatch.setenv("LMSTUDIO_API_KEY", "local-secret")
    cmd = llm_cli.build_prompt_command(llm_cli.resolve_config(), "p", add_dirs=["/tmp"])
    assert cmd[1].endswith("lmstudio.py")
    assert "local-secret" not in " ".join(cmd)
    result = subprocess.run(cmd, cwd=tmp_path, capture_output=True, text=True, timeout=10)
    assert result.returncode == 1
    assert result.stdout == ""
    assert "local files unavailable" in result.stderr


def test_business_comment_uses_local_adapter(monkeypatch):
    from services.recommend import llm_commentary
    monkeypatch.setenv("LLM_PROVIDER", "lmstudio")
    monkeypatch.setenv("LLM_MODEL", "qwen3.5-9b")
    run = Mock(return_value=subprocess.CompletedProcess([], 0, "缺源待核", ""))
    monkeypatch.setattr(llm_commentary.subprocess, "run", run)
    assert llm_commentary.comment("来源失败") == "缺源待核"
    assert run.call_args.args[0][1].endswith("lmstudio.py")


def test_structured_runner_records_local_provider(monkeypatch):
    from services.trinity_factor.runner import AntigravityStructuredRunner
    monkeypatch.setenv("LLM_PROVIDER", "lmstudio")
    monkeypatch.setenv("LLM_MODEL", "qwen3.5-9b")
    run = Mock(return_value=subprocess.CompletedProcess([], 0, '{"ok":true}', ""))
    result = AntigravityStructuredRunner(run_command=run).run(
        prompt_version="v1", prompt="p", input_payload={}, validator=lambda raw: {"ok": True},
        schema_version="v1", ruleset_version="v1")
    assert result.provider == "lmstudio"
    assert result.cli_version == "lmstudio-chat-v1"
    assert result.is_cacheable
    assert run.call_args.args[0][1].endswith("lmstudio.py")
