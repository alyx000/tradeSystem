"""Read TZZB through the local Codex host and render only report aggregates."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from html import escape
import json
import math
import os
from pathlib import Path
import re
import select
import shutil
import subprocess
from tempfile import NamedTemporaryFile
import time
from typing import Any
from zoneinfo import ZoneInfo


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DESKTOP_CODEX = Path(
    "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"
)
ACCOUNT_PARAMS = {
    "fund_key": "fundKey",
    "rzrq_fund_key": "rzrqFundKey",
    "manual_id": "manualId",
    "fund_id": "fundId",
    "cust_id": "custId",
}
QUERY_TIMEOUT = 45
BEGIN = "<!-- tzzb-trade-review:start -->"
END = "<!-- tzzb-trade-review:end -->"
SECTION_TITLE = "投资账本区间对照（本地）"
STATUS_LABELS = {
    "ok": "已取得区间汇总",
    "no_period_data": "账本未返回区间内净值点",
    "no_accounts": "账户列表为空",
    "source_failed": "来源失败，账本指标待核",
}


@dataclass(frozen=True)
class Window:
    label: str
    start: date
    end: date


@dataclass(frozen=True)
class LedgerSummary:
    window: Window
    status: str
    profit_loss: float | None = None
    observed: tuple[date, ...] = ()


def _codex_rpc(process: subprocess.Popen, deadline: float) -> Callable:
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


@contextmanager
def _connect():
    binary = str(DESKTOP_CODEX) if DESKTOP_CODEX.is_file() else shutil.which("codex")
    if not binary:
        raise OSError("Codex CLI 不可用")
    # Use the saved local configuration and OAuth store. There is no model turn.
    with subprocess.Popen(
        [binary, "app-server", "--listen", "stdio://"],
        cwd=PROJECT_ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
    ) as process:
        try:
            rpc = _codex_rpc(process, time.monotonic() + QUERY_TIMEOUT)
            rpc("initialize", {
                "clientInfo": {"name": "tzzb-trade-review", "version": "1.0.0"},
                "capabilities": {"experimentalApi": True},
            })
            rpc("initialized", notify=True)
            thread = rpc("thread/start", {
                "cwd": str(PROJECT_ROOT),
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
            if not {"promptAccountSelection", "queryPnlSummary"}.issubset(server["tools"]):
                raise ValueError("TZZB 只读工具不完整")

            def query(tool: str, arguments: dict) -> dict:
                return _payload(rpc("mcpServer/tool/call", {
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


def _payload(response: dict) -> dict:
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


def _account_arguments(accounts: dict) -> dict[str, str]:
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


def _point_date(value: str) -> date:
    if len(value) == 8 and value.isascii() and value.isdigit():
        return datetime.strptime(value, "%Y%m%d").date()
    return date.fromisoformat(value)


def _summary(window: Window, result: dict) -> LedgerSummary:
    trend = result["netValueTrend"]
    if not isinstance(trend, list):
        raise ValueError("TZZB 净值日期未核验")
    dates = {_point_date(point["time"]) for point in trend}
    if any(day > window.end for day in dates):
        raise ValueError("TZZB 净值超过请求截止日")
    observed = tuple(sorted(day for day in dates if day >= window.start))
    if not observed:
        return LedgerSummary(window, "no_period_data")
    value = result["totalProfitLoss"]
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("TZZB 区间总盈亏未核验")
    return LedgerSummary(window, "ok", float(value), observed)


# Keep exceptions and account arguments out of both report text and process output.
_QUERY_ERRORS = (
    AttributeError, KeyError, OSError, OverflowError, TypeError, ValueError,
    subprocess.SubprocessError,
)


def read_windows(windows: list[Window]) -> list[LedgerSummary]:
    try:
        with _connect() as query:
            accounts = _account_arguments(query("promptAccountSelection", {"scope": "all"}))
            if not any(accounts.values()):
                return [LedgerSummary(window, "no_accounts") for window in windows]
            summaries = []
            for window in windows:
                try:
                    totals = query("queryPnlSummary", {
                        "startDate": window.start.strftime("%Y%m%d"),
                        "endDate": window.end.strftime("%Y%m%d"),
                        **accounts,
                    })
                    summaries.append(_summary(window, totals))
                except _QUERY_ERRORS:
                    summaries.append(LedgerSummary(window, "source_failed"))
            return summaries
    except _QUERY_ERRORS:
        return [LedgerSummary(window, "source_failed") for window in windows]


def validate_requester(requester: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", requester):
        raise ValueError("请提供有效的 --input-by")
    return requester


def _window_label(window: Window) -> str:
    return f"{window.label} {window.start} 至 {window.end}"


def _report_lines(summaries: list[LedgerSummary], requester: str) -> list[str]:
    lines = [
        "来源为同花顺投资账本授权账户的区间汇总。可见账户范围与券商流水、FIFO 已实现盈亏口径可能不同。",
    ]
    for result in summaries:
        window = result.window
        line = f"{_window_label(window)} · {STATUS_LABELS[result.status]}"
        if result.status == "ok":
            line += (
                f" · 区间总盈亏 {result.profit_loss:+,.2f}"
                f" · 净值点 {len(result.observed)} 日"
                f"（{result.observed[0]} 至 {result.observed[-1]}）"
            )
        lines.append(line)
    lines.append(f"运行请求者 {requester}")
    return lines


def markdown_section(
    summaries: list[LedgerSummary], requester: str, *, previous: str = "",
) -> tuple[str, list[str]]:
    lines = ["- " + line for line in _report_lines(summaries, requester)]
    statuses = [summary.status for summary in summaries]
    note = " · 本次刷新未取得新结果，沿用同窗已核验值"
    for index, summary in enumerate(summaries):
        retained = prior_success_section(previous, [summary])
        if retained:
            prefix = f"- {_window_label(summary.window)} · {STATUS_LABELS['ok']} · 区间总盈亏 "
            prior_line = next((line for line in retained.splitlines() if line.startswith(prefix)), None)
            if prior_line:
                lines[index + 1] = prior_line.removesuffix(note) + note
                statuses[index] = "fallback_preserved"
    return "\n".join([BEGIN, f"## {SECTION_TITLE}", "", *lines, END]), statuses


def _html_section(summaries: list[LedgerSummary], requester: str) -> str:
    items = "\n".join(f"<li>{escape(line)}</li>" for line in _report_lines(summaries, requester))
    return (
        f"{BEGIN}\n<section aria-label=\"投资账本区间对照\">"
        f"<h2>{SECTION_TITLE}</h2><ul>{items}</ul></section>\n{END}"
    )


def _replace_section(content: str, section: str, *, html: bool) -> str:
    if BEGIN in content or END in content:
        if content.count(BEGIN) != 1 or content.count(END) != 1:
            raise ValueError("账本章节标记不完整")
        start, end = content.index(BEGIN), content.index(END)
        if end < start:
            raise ValueError("账本章节标记顺序异常")
        return content[:start] + section + content[end + len(END):]
    if html:
        closing = list(re.finditer(r"</body\s*>", content, re.I))
        if not closing:
            raise ValueError("周报 HTML 缺少正文结束标签")
        index = closing[-1].start()
        return content[:index] + "\n" + section + "\n" + content[index:]
    return content.rstrip() + "\n\n" + section + "\n"


def prior_success_section(content: str, summaries: list[LedgerSummary]) -> str | None:
    if all(result.status == "ok" for result in summaries):
        return None
    if content.count(BEGIN) != 1 or content.count(END) != 1:
        return None
    start, end = content.index(BEGIN), content.index(END)
    section = content[start:end + len(END)]
    if end > start and all(
        f"{_window_label(result.window)} · {STATUS_LABELS['ok']}" in section
        for result in summaries
    ):
        return section
    return None


def _replace_report(path: Path, content: str) -> None:
    previous_mode = path.stat().st_mode & 0o777
    with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(content)
            handle.flush()
            temporary.chmod(previous_mode)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def apply_weekly_section(
    report_base: Path, summaries: list[LedgerSummary], requester: str,
) -> bool:
    markdown_path, html_path = report_base.with_suffix(".md"), report_base.with_suffix(".html")
    original_md = markdown_path.read_text(encoding="utf-8")
    original_html = html_path.read_text(encoding="utf-8")
    if prior_success_section(original_md, summaries) and prior_success_section(original_html, summaries):
        return False
    markdown, _ = markdown_section(summaries, requester)
    markdown = _replace_section(original_md, markdown, html=False)
    html = _replace_section(original_html, _html_section(summaries, requester), html=True)
    _replace_report(markdown_path, markdown)
    _replace_report(html_path, html)
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="为本地每周交易复盘补充投资账本区间汇总")
    parser.add_argument("--from", dest="start", required=True, type=date.fromisoformat)
    parser.add_argument("--to", dest="end", required=True, type=date.fromisoformat)
    parser.add_argument("--date", dest="run_date", type=date.fromisoformat)
    parser.add_argument("--input-by", default="")
    parser.add_argument("--check", action="store_true", help="只读检查，输出状态，省略账号及数值")
    args = parser.parse_args()
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    if not args.start <= args.end <= today:
        parser.error("查询日期范围无效")
    requester = ""
    if not args.check:
        if args.run_date != today or args.end != today or args.start != today - timedelta(days=6):
            parser.error("周报归档仅允许写入当天的最近七个自然日")
        try:
            requester = validate_requester(args.input_by)
        except ValueError:
            parser.error("请提供有效的 --input-by")
    if args.check:
        summaries = read_windows([Window("本期", args.start, args.end)])
        status = summaries[0].status
    else:
        base = PROJECT_ROOT / "tmp" / "weekly-trade-reports" / f"{today}-weekly-trade-review"
        if not all(base.with_suffix(suffix).is_file() for suffix in (".md", ".html")):
            parser.error("当日周报 Markdown 和 HTML 必须已生成")
        summaries = read_windows([Window("本期", args.start, args.end)])
        updated = apply_weekly_section(base, summaries, requester)
        status = summaries[0].status if updated else "fallback_preserved"
    print(json.dumps({"tzzb_status": status}, ensure_ascii=False))


if __name__ == "__main__":
    main()
