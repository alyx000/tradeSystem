"""官方 Responses 子进程隔离，不读取真实密钥或连网。"""

import os
from unittest.mock import Mock

import pytest
from services import course_0823_astra as astra
from utils.network_env import without_standard_http_proxy


def test_child_uses_only_allowed_network_settings(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "fake-key")
    monkeypatch.setenv("TUSHARE_TOKEN", "fake-token")
    monkeypatch.setenv("HTTPS_PROXY", "http://example.invalid")
    monkeypatch.delenv("TRADESYSTEM_USE_HTTP_PROXY", raising=False)
    call = Mock(return_value=Mock(returncode=0, stdout="ok"))
    monkeypatch.setattr(astra.subprocess, "run", call)
    network = astra.network_settings()
    with without_standard_http_proxy():
        assert "HTTPS_PROXY" not in os.environ
        assert astra._request("body", 12, {**network, "PYTHONPATH": "bad"}) == "ok"
        assert "HTTPS_PROXY" not in os.environ
    args, kw = call.call_args
    assert "gpt-6.3-astra" in args[0] and "fake-key" not in str(args) and "body" not in str(args)
    assert kw["env"]["HTTPS_PROXY"] == network["HTTPS_PROXY"]
    assert kw["env"]["OPENAI_API_KEY"] == "fake-key"
    assert "TUSHARE_TOKEN" not in kw["env"] and "PYTHONPATH" not in kw["env"]
    assert kw["input"] == "body" and kw["timeout"] == 12


def test_missing_key_or_failed_adapter(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    run = Mock(return_value=Mock(returncode=1, stderr="private"))
    monkeypatch.setattr(astra.subprocess, "run", run)
    with pytest.raises(ValueError, match="未配置密钥"):
        astra._request("prompt", 10, {})
    run.assert_not_called()
    monkeypatch.setenv("OPENAI_API_KEY", "fake")
    with pytest.raises(ValueError, match="^模型请求失败$"):
        astra._request("prompt", 10, {})
