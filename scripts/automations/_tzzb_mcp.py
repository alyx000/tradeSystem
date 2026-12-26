"""Shared local Codex app-server MCP client helpers for TZZB automations."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import time
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DESKTOP_CODEX = Path(
    "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"
)
QUERY_TIMEOUT = 45
ACCOUNT_PARAMS = {
    "fund_key": "fundKey",
    "rzrq_fund_key": "rzrqFundKey",
    "manual_id": "manualId",
    "fund_id": "fundId",
    "cust_id": "custId",
}


def codex_rpc(process: subprocess.Popen, deadline: float) -> Callable:
    pending = bytearray()
    sequence = 0

    def send(method: str, params: dict | None = None, *, notify: bool = False) -> dict:
        nonlocal sequence
        request: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            request["params"] = params
        if not notify:
            sequence += 1
            request["id"] = sequence
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(json.dumps(request).encode() + b"\n")
        if notify:
            return {}
        while (remaining := deadline - time.monotonic()) > 0:
            line_end = pending.find(b"\n")
            if line_end >= 0:
                line = bytes(pending[:line_end])
                del pending[:line_end + 1]
                message = json.loads(line)
                if message.get("id") == sequence:
                    if "error" in message or not isinstance(message.get("result"), dict):
                        raise ValueError("Codex MCP 请求失败")
                    return message["result"]
                continue
            if not select.select([process.stdout], [], [], remaining)[0]:
                break
            chunk = os.read(process.stdout.fileno(), 65536)
            if not chunk:
                raise OSError("Codex 本地会话已关闭")
            pending.extend(chunk)
        raise TimeoutError("Codex MCP 请求超时")

    return send


def parse_tool_payload(response: dict) -> dict:
    if response.get("isError"):
        raise ValueError("TZZB 工具失败")
    structured = response.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    for block in response.get("content", []):
        if block.get("type") == "text":
            value = block["text"].strip()
            if value.startswith("```") and value.endswith("```") and "\n" in value:
                value = value.split("\n", 1)[1][:-3].strip()
            try:
                parsed = json.loads(value)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                return parsed
    raise ValueError("TZZB 返回格式未核验")


def account_arguments(accounts: dict) -> dict[str, str]:
    arguments = {}
    for group, param in ACCOUNT_PARAMS.items():
        rows = accounts.get(group)
        if not isinstance(rows, list):
            raise ValueError("TZZB 账户分类未核验")
        ids = []
        for row in rows:
            identity = row.get("id")
            if (
                row.get("param") != param
                or not isinstance(identity, str)
                or not identity.strip()
                or "," in identity
            ):
                raise ValueError("TZZB 账户标识未核验")
            ids.append(identity.strip())
        arguments[param] = ",".join(dict.fromkeys(ids))
    return arguments


@contextmanager
def connect_tzzb_mcp(
    *,
    client_name: str,
    required_tools: set[str] | frozenset[str],
    missing_tools_error: str,
    timeout_seconds: int = QUERY_TIMEOUT,
    project_root: Path = PROJECT_ROOT,
    desktop_codex: Path = DESKTOP_CODEX,
):
    """Connect directly to local Codex app-server TZZB MCP using saved OAuth credentials."""
    binary = str(desktop_codex) if desktop_codex.is_file() else shutil.which("codex")
    if not binary:
        raise OSError("Codex CLI 不可用")
    with subprocess.Popen(
        [binary, "app-server", "--listen", "stdio://"],
        cwd=project_root,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
    ) as process:
        try:
            rpc = codex_rpc(process, time.monotonic() + timeout_seconds)
            rpc("initialize", {
                "clientInfo": {"name": client_name, "version": "1.0.0"},
                "capabilities": {"experimentalApi": True},
            })
            rpc("initialized", notify=True)
            thread = rpc("thread/start", {
                "cwd": str(project_root),
                "ephemeral": True,
                "approvalPolicy": "never",
            })["thread"]["id"]
            status = rpc("mcpServerStatus/list", {
                "threadId": thread,
                "serverName": "TZZB",
                "detail": "toolsAndAuthOnly",
            })
            server = next((item for item in status["data"] if item["name"] == "TZZB"), {})
            if server.get("authStatus") != "oAuth" or not server.get("tools"):
                raise ValueError("TZZB 授权或工具不可用")
            if not set(required_tools).issubset(server["tools"]):
                raise ValueError(missing_tools_error)

            def query(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
                return parse_tool_payload(rpc("mcpServer/tool/call", {
                    "threadId": thread,
                    "server": "TZZB",
                    "tool": tool,
                    "arguments": arguments,
                }))

            yield query
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
