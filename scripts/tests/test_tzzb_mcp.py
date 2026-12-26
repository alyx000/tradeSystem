"""Unit tests for shared TZZB MCP client helpers in automations._tzzb_mcp."""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from automations import _tzzb_mcp as mcp
from automations import tzzb_executions_sync, tzzb_trade_review
from automations._tzzb_mcp import (
    ACCOUNT_PARAMS,
    account_arguments,
    codex_rpc,
    connect_tzzb_mcp,
    parse_tool_payload,
)


def test_account_params_reexported_for_both_automations():
    assert tzzb_trade_review.ACCOUNT_PARAMS == ACCOUNT_PARAMS
    assert tzzb_executions_sync.ACCOUNT_PARAMS == ACCOUNT_PARAMS


def test_parse_tool_payload_accepts_structured_content_and_fenced_json():
    assert parse_tool_payload({"structuredContent": {"ok": True}}) == {"ok": True}
    fenced = {
        "content": [
            {"type": "text", "text": "```json\n{\"items\": [1, 2]}\n```"},
        ]
    }
    assert parse_tool_payload(fenced) == {"items": [1, 2]}


def test_parse_tool_payload_rejects_errors_and_invalid_content():
    with pytest.raises(ValueError, match="TZZB 工具失败"):
        parse_tool_payload({"isError": True, "structuredContent": {"ok": True}})
    with pytest.raises(ValueError, match="TZZB 返回格式未核验"):
        parse_tool_payload({"content": [{"type": "text", "text": "not-json"}]})


def test_account_arguments_deduplicates_and_validates():
    accounts = {key: [] for key in ACCOUNT_PARAMS}
    accounts["fund_key"] = [
        {"param": "fundKey", "id": " A1 "},
        {"param": "fundKey", "id": "A1"},
        {"param": "fundKey", "id": "B2"},
    ]
    assert account_arguments(accounts) == {
        "fundKey": "A1,B2",
        "rzrqFundKey": "",
        "manualId": "",
        "fundId": "",
        "custId": "",
    }


@pytest.mark.parametrize(
    "bad_accounts,match",
    [
        ({}, "TZZB 账户分类未核验"),
        (
            {**{k: [] for k in ACCOUNT_PARAMS}, "fund_key": [{"param": "wrong", "id": "A1"}]},
            "TZZB 账户标识未核验",
        ),
        (
            {**{k: [] for k in ACCOUNT_PARAMS}, "fund_key": [{"param": "fundKey", "id": "A1,B2"}]},
            "TZZB 账户标识未核验",
        ),
    ],
)
def test_account_arguments_rejects_invalid_shapes(bad_accounts, match):
    with pytest.raises(ValueError, match=match):
        account_arguments(bad_accounts)


class _PipeProcess:
    """In-memory POSIX pipe stand-in for subprocess.Popen in RPC/lifecycle tests."""

    def __init__(self, *, handler=None, hang_on_terminate: bool = False):
        self._in_r, self._in_w = os.pipe()
        self._out_r, self._out_w = os.pipe()
        self.stdin = self
        self.stdout = os.fdopen(self._out_r, "rb", buffering=0)
        self._handler = handler
        self._hang_on_terminate = hang_on_terminate
        self._alive = True
        self.terminated = False
        self.killed = False
        self.written: list[dict] = []

    def write(self, data: bytes) -> int:
        msg = json.loads(data.decode("utf-8"))
        self.written.append(msg)
        if self._handler is not None:
            reply = self._handler(msg)
            if reply == "EOF":
                self._close_out_writer()
            elif reply is not None:
                os.write(self._out_w, (json.dumps(reply) + "\n").encode("utf-8"))
        return len(data)

    def _close_out_writer(self) -> None:
        if self._out_w is not None:
            os.close(self._out_w)
            self._out_w = None

    def poll(self):
        return None if self._alive else 0

    def terminate(self):
        self.terminated = True
        if not self._hang_on_terminate:
            self._alive = False

    def wait(self, timeout=None):
        if self._hang_on_terminate and self._alive:
            raise subprocess.TimeoutExpired(cmd="codex", timeout=timeout or 0)
        self._alive = False
        return 0

    def kill(self):
        self.killed = True
        self._alive = False

    def close_pipes(self):
        self._close_out_writer()
        if not self.stdout.closed:
            self.stdout.close()
        for fd_attr in ("_in_r", "_in_w"):
            fd = getattr(self, fd_attr)
            if fd is not None:
                os.close(fd)
                setattr(self, fd_attr, None)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close_pipes()
        return False


def test_codex_rpc_handles_response_error_eof_and_timeout():
    def ok_and_err(msg):
        if msg["method"] == "ping":
            return {"id": msg["id"], "result": {"pong": True}}
        if msg["method"] == "fail":
            return {"id": msg["id"], "error": {"code": -1}}
        if msg["method"] == "eof":
            return "EOF"
        return None

    with _PipeProcess(handler=ok_and_err) as proc:
        rpc = codex_rpc(proc, time.monotonic() + 5)
        assert rpc("notify_only", notify=True) == {}
        assert rpc("ping") == {"pong": True}
        with pytest.raises(ValueError, match="Codex MCP 请求失败"):
            rpc("fail")
        with pytest.raises(OSError, match="Codex 本地会话已关闭"):
            rpc("eof")

    with _PipeProcess(handler=lambda _msg: None) as silent_proc:
        rpc = codex_rpc(silent_proc, time.monotonic() + 0.05)
        with pytest.raises(TimeoutError, match="Codex MCP 请求超时"):
            rpc("slow")


def test_connect_tzzb_mcp_lifecycle_auth_tools_and_forced_kill(tmp_path: Path):
    fake_bin = tmp_path / "codex"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")

    def make_handler(auth_status: str, tools: list[str]):
        def handler(msg):
            if "id" not in msg:
                return None
            method = msg["method"]
            if method == "initialize":
                return {"id": msg["id"], "result": {"ok": True}}
            if method == "thread/start":
                return {"id": msg["id"], "result": {"thread": {"id": "thr-1"}}}
            if method == "mcpServerStatus/list":
                return {
                    "id": msg["id"],
                    "result": {
                        "data": [{"name": "TZZB", "authStatus": auth_status, "tools": tools}]
                    },
                }
            if method == "mcpServer/tool/call":
                return {
                    "id": msg["id"],
                    "result": {"structuredContent": {"echo": msg["params"]["tool"]}},
                }
            return None

        return handler

    # 1. Success path + clean terminate
    proc_ok = _PipeProcess(handler=make_handler("oAuth", ["promptAccountSelection", "queryPnlSummary"]))
    with patch.object(mcp.subprocess, "Popen", return_value=proc_ok):
        with connect_tzzb_mcp(
            client_name="test-client",
            required_tools={"promptAccountSelection", "queryPnlSummary"},
            missing_tools_error="missing",
            desktop_codex=fake_bin,
        ) as query:
            assert query("promptAccountSelection", {"scope": "all"}) == {
                "echo": "promptAccountSelection"
            }
    assert proc_ok.terminated and not proc_ok.killed

    # 2. Missing OAuth + forced kill on hung terminate
    proc_auth = _PipeProcess(handler=make_handler("none", ["promptAccountSelection"]), hang_on_terminate=True)
    with patch.object(mcp.subprocess, "Popen", return_value=proc_auth):
        with pytest.raises(ValueError, match="TZZB 授权或工具不可用"):
            with connect_tzzb_mcp(
                client_name="test-client",
                required_tools={"promptAccountSelection"},
                missing_tools_error="missing",
                desktop_codex=fake_bin,
            ):
                pass
    assert proc_auth.terminated and proc_auth.killed

    # 3. Missing required tools raises caller-specified message
    proc_tools = _PipeProcess(handler=make_handler("oAuth", ["promptAccountSelection"]))
    with patch.object(mcp.subprocess, "Popen", return_value=proc_tools):
        with pytest.raises(ValueError, match="custom missing tools"):
            with connect_tzzb_mcp(
                client_name="test-client",
                required_tools={"promptAccountSelection", "queryMoneyHistory"},
                missing_tools_error="custom missing tools",
                desktop_codex=fake_bin,
            ):
                pass
    assert proc_tools.terminated
