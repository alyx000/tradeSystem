"""Generate two-day review analysis and an offline HTML layout with agy."""
from __future__ import annotations

import argparse
import hashlib
from dataclasses import replace
from datetime import date, datetime
from html import escape
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.automations.tzzb_trade_review import validate_requester
from scripts.services.recommend.formatter import REDLINE_KEYWORDS
from scripts.utils.llm_cli import build_prompt_command, resolve_config


REPORTS = ROOT / "tmp" / "daily-trade-reviews"
SANDBOX = Path("/usr/bin/sandbox-exec")
BEGIN = "<!-- antigravity-trade-review:start -->"
END = "<!-- antigravity-trade-review:end -->"
COMPARE = "### 本期 vs 上期 环比表"
METRICS = {
    "成交笔数(合并动作)": "成交活跃度",
    "净现金流(近似)": "净现金流变化",
    "交易费用": "交易摩擦",
    "近似已实现净盈亏": "FIFO近似已实现盈亏变化",
    "胜率(按卖出笔)": "闭环胜率",
    "盈亏比(按卖出笔)": "闭环盈亏比",
    "Profit Factor(按卖出笔)": "闭环收益因子",
    "亏损集中度(Top1/总亏损)": "亏损集中度",
    "未闭环线索数": "未闭环线索",
    "同日快进快出次数(按卖出笔)": "同日快进快出",
    "隔日快进快出次数(按卖出笔)": "隔日快进快出",
    "thesis_id 覆盖率(按流水行)": "交易思路覆盖率",
    "需核查 thesis_review 的闭环交易数(启发式)": "闭环复核线索",
}
DIRECTIONS = {"上升", "下降", "持平", "样本不足"}
DEFAULT_MODEL = "gemini-4-neon-high"
PRIVATE_ENV = {"HOME", "USER", "LOGNAME", "SHELL", "PATH", "TMPDIR", "LANG", "TERM",
               "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
               "http_proxy", "https_proxy", "all_proxy", "no_proxy",
               "SSL_CERT_FILE", "SSL_CERT_DIR"}
AGY_SETTINGS = {
    "allowNonWorkspaceAccess": False,
    "toolPermission": "strict",
    "agentMode": "",
    "notifications": False,
    "permissions": {
        "allow": [],
        "deny": ["read_file(*)", "write_file(*)", "command(*)", "mcp(*)", "read_url(*)"],
    },
}
SLOTS = {"DOC_TITLE": "title", "REPORT_TITLE": "h1", "ANALYSIS": "div", "REPORT_BODY": "div"}
LABELS = {"复盘分析", "交易事实"}
RENDER_VERSION = 4
QUESTION_REVIEW = re.compile(r"查验|检查|核查|复核|核对|核验|回看|确认|区分|比对|对照|追踪|查找|回放|梳理|识别|检视|验证|定位|追溯")
QUESTION_INSTRUCTIONS = re.compile(
    r"是否(?:宜|适合|应(?:该)?)|清仓|平仓|补仓|调仓|减仓|加仓|满仓|重仓|换仓|换股|追涨|抄底|止盈|止损"
    r"|[零〇一二三四五六七八九十百千万两]+\s*(?:笔|次|只|成|倍|元|个交易日)"
)
CSP = (
    "<meta http-equiv=\"Content-Security-Policy\" "
    "content=\"default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'\">"
)


def evidence_from_report(source: str) -> dict[str, str]:
    # Send only controlled metric labels and relative directions. All report
    # prose, source paths, identifiers and numerical values stay in this process.
    _, hit, after = source.partition("\n" + COMPARE + "\n")
    if not hit:
        raise ValueError("两日环比表缺失")
    evidence = {}
    for line in after.splitlines():
        if line.startswith("#"):
            break
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) == 6 and cells[0] in METRICS and cells[4] in DIRECTIONS:
            evidence[METRICS[cells[0]]] = cells[4]
    if "成交活跃度" not in evidence:
        raise ValueError("两日环比口径未核验")
    return evidence


def _prompt(evidence: dict[str, str]) -> str:
    return """请用简体中文做两日交易复盘的文字分析，并生成其单文件 HTML 布局。你只拥有以下去标识化的券商流水派生方向，样本不足明确留缺，两个窗口各只有两个开放日。仅基于输入提出可复盘的过程问题。禁止编造数字、证券、账户、价格目标、买卖建议和归因，使用“进出节奏”“闭环”等中性词。直接返回 JSON 对象，勿调用工具、读取文件或访问网络。

JSON 字段 analysis 是 2 至 4 个对象，键为 metric、question。metric 必须逐字引用一个输入指标名，每个指标仅用一次。question 为单行中文问题，以“是否”“能否”或“可否”开头并以问号结尾，必须包含“复核”“核对”或“回看”字样。问题只写可复核的假设，不写阿拉伯数字、中文数量、链接、新事实或任何仓位操作。程序会在本机填上已有指标和方向。

html 是完整 HTML 文档字符串，从 <!doctype html> 开始。标签限 html/head/meta/title/style/body/main/header/section/article/div/h1/h2/p/aside/span/strong。meta 仅允许 charset=UTF-8 或标准 viewport；另允许 class/id/lang/aria-label 属性。使用一个内联 style，写清晰紧凑的离线中文交易复盘样式，适配窄屏和长表格。不用注释、脚本、表单、链接、远程字体或引用资源的 CSS。title 与 h1 文本分别用 {{DOC_TITLE}} 和 {{REPORT_TITLE}}。分析和事实证据分别使用一个空 div，内部仅放 {{ANALYSIS}} 和 {{REPORT_BODY}}。四个占位符恰好各出现一次，保留原样的小写 <head>。模板唯一允许的可见栏目文字是“复盘分析”和“交易事实”；正文、数字和账户相关内容由本机填入。

方向：
""" + json.dumps(evidence, ensure_ascii=False, sort_keys=True)


def _isolated_command(command: list[str]) -> list[str]:
    if not SANDBOX.is_file():
        raise OSError("Antigravity 的本机文件隔离不可用")
    home = Path.home()
    gemini = home / ".gemini"
    denied = (
        ROOT,
        Path(os.environ.get("CODEX_HOME") or home / ".codex").resolve(),
        home / ".config" / "tradeSystem.env",
        home / ".agents",
        *(gemini / "config" / name for name in (
            "hooks", "hooks.json", "plugins", "mcp_config.json", "rules", "skills",
            "tzzb_oauth_client.json",
        )),
        gemini / "extensions",
        gemini / "GEMINI.md",
        gemini / "antigravity-cli" / "plugins",
        gemini / "antigravity" / "mcp_config.json",
        home / "Library" / "Application Support" / "com.google.antigravity" / "mcp_config.json",
    )
    rules = " ".join(f"(subpath {json.dumps(str(path.resolve()), ensure_ascii=False)})" for path in denied)
    return [str(SANDBOX), "-p", f"(version 1) (allow default) (deny file-read* file-write* {rules})", *command]


def run_agy(evidence: dict[str, str]) -> tuple[str, str]:
    config = resolve_config(provider="antigravity", default_timeout=90)
    config = replace(config, model=config.model or DEFAULT_MODEL)
    command = build_prompt_command(config, _prompt(evidence))
    command[1:1] = [
        "--disable-slash-commands", "--settings", json.dumps(AGY_SETTINGS),
        "--output-format", "json",
    ]
    env = {key: value for key, value in os.environ.items() if key in PRIVATE_ENV}
    with TemporaryDirectory(prefix="trade-review-agy-") as workspace:
        process = subprocess.run(
            _isolated_command(command), cwd=workspace, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=config.timeout_seconds + 5,
        )
    if process.returncode:
        raise OSError("Antigravity 运行失败")
    envelope = json.loads(process.stdout)
    if envelope.get("status") != "SUCCESS" or not isinstance(envelope.get("response"), str):
        raise ValueError("Antigravity 未返回有效生成结果")
    return envelope["response"], config.model


class _Layout(HTMLParser):
    TAGS = set("html head meta title style body main header section article div h1 h2 p aside span strong".split())

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[str] = []
        self.slots: set[str] = set()
        self.seen: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag not in self.TAGS or any(value is None for _, value in attrs):
            raise ValueError("HTML 布局标签或属性不受支持")
        parent = self.stack[-1] if self.stack else None
        if (
            (parent is None and tag != "html")
            or (parent == "html" and tag != ("body" if "head" in self.seen else "head"))
            or (tag in {"head", "body"} and parent != "html")
            or (parent == "head" and tag not in {"meta", "style", "title"})
            or (tag in {"meta", "style", "title"} and parent != "head")
        ):
            raise ValueError("HTML 布局文档结构无效")
        if tag == "meta":
            fields = dict(attrs)
            if (fields.get("charset", "").lower() == "utf-8" and len(fields) == 1) or (
                fields.get("name") == "viewport" and set(fields) == {"name", "content"}
                and re.fullmatch(r"[a-z0-9=, .-]+", fields["content"], re.I)
            ):
                return
            raise ValueError("HTML 布局元数据不受支持")
        if any(k not in {"class", "id", "lang", "aria-label"} or re.search(r"[<>{}]", v) for k, v in attrs):
            raise ValueError("HTML 布局属性不受支持")
        if tag == "head" and (self.get_starttag_text() != "<head>" or self.stack != ["html"]):
            raise ValueError("HTML 布局 head 无效")
        if tag in {"html", "head", "body", "title", "style", "h1"} and tag in self.seen:
            raise ValueError("HTML 布局包含重复关键元素")
        self.seen.add(tag)
        self.stack.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if not self.stack or self.stack.pop() != tag:
            raise ValueError("HTML 布局层级无效")

    def handle_startendtag(self, tag: str, attrs: list) -> None:
        if tag != "meta":
            raise ValueError("HTML 布局自闭合标签不受支持")
        self.handle_starttag(tag, attrs)

    def handle_comment(self, data: str) -> None:
        raise ValueError("HTML 布局不应含注释")

    def handle_pi(self, data: str) -> None:
        raise ValueError("HTML 布局包含处理指令")

    def handle_data(self, data: str) -> None:
        parent = self.stack[-1] if self.stack else ""
        slots = re.findall(r"\{\{([A-Z_]+)}}", data)
        for slot in slots:
            if slot in self.slots or SLOTS.get(slot) != parent or data.strip() != "{{" + slot + "}}":
                raise ValueError("HTML 布局占位符无效")
            self.slots.add(slot)
        if parent == "style" and re.search(
            r"@import|(?:url|image(?:-set)?|src|expression)\s*\(|https?:|data:|file:|//|\\|<"
            r"|\b(?:content|visibility|opacity)\s*:|\bdisplay\s*:\s*none\b",
            data, re.I,
        ):
            raise ValueError("HTML 布局含外部资源或不受支持的样式")
        if parent != "style" and not slots and data.strip() and data.strip() not in LABELS:
            raise ValueError("HTML 布局含未经本机证据核验的文本")


def _generated(response: str, evidence: dict[str, str]) -> tuple[list[str], str]:
    raw = response.strip()
    if raw.startswith("```") and raw.endswith("```") and "\n" in raw:
        raw = raw.split("\n", 1)[1][:-3].strip()
    result = json.loads(raw)
    analysis, template = result["analysis"], result["html"]
    if not isinstance(analysis, list) or not 2 <= len(analysis) <= 4:
        raise ValueError("Antigravity 分析未通过格式或交易红线核验")
    findings = []
    seen = set()
    for item in analysis:
        metric, question = item["metric"], item["question"]
        if not isinstance(metric, str) or metric not in evidence or metric in seen or (
            not isinstance(question, str) or not 10 <= len(question.strip()) <= 220
            or not question.strip().startswith(("是否", "能否", "可否"))
            or not question.strip().endswith(("？", "?"))
            or not re.fullmatch(r"[㐀-鿿A-Za-z ，、；：。！？,.!?（）-]+", question.strip())
            or not QUESTION_REVIEW.search(question)
            or QUESTION_INSTRUCTIONS.search(question)
            or any(word in question for word in REDLINE_KEYWORDS)
        ):
            raise ValueError("Antigravity 分析未通过证据或交易红线核验")
        seen.add(metric)
        findings.append(f"{metric}{evidence[metric]}，{question.strip()}")
    if not isinstance(template, str) or len(template) > 18000 or not template.startswith("<!doctype html>"):
        raise ValueError("Antigravity HTML 布局格式无效")
    if any(template.count("{{" + slot + "}}") != 1 for slot in SLOTS):
        raise ValueError("Antigravity HTML 布局缺少原始占位符")
    layout = _Layout()
    layout.feed(template)
    layout.close()
    if layout.stack or layout.slots != set(SLOTS) or template.count("<head>") != 1 or not {
        "html", "head", "body", "style", "h1", "main",
    }.issubset(layout.seen):
        raise ValueError("Antigravity HTML 布局不完整")
    return findings, template


def _body(markdown_text: str) -> str:
    from markdown import Markdown

    engine = Markdown(extensions=["tables", "sane_lists"])
    engine.preprocessors.deregister("html_block")
    for name in ("html", "link", "image_link", "reference", "short_reference",
                 "image_reference", "short_image_ref", "autolink", "automail"):
        engine.inlinePatterns.deregister(name, strict=False)
    clean = re.sub(r"<!-- (?:tzzb|antigravity)-trade-review:(?:start|end) -->", "", markdown_text)
    return engine.convert(clean)


def _write(path: Path, content: str) -> None:
    with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(content)
            handle.flush()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def _source_digest(source: str) -> str:
    return hashlib.sha256(source.encode()).hexdigest()


def _receipt(source: str) -> str:
    return f"<!-- review:{RENDER_VERSION}:{_source_digest(source)} -->"


def generate(report: Path, *, requester: str) -> tuple[str, str | None]:
    current = report.read_text(encoding="utf-8")
    html_path = report.with_suffix(".html")
    if BEGIN in current or END in current:
        if current.count(BEGIN) != 1 or current.count(END) != 1 or current.index(END) < current.index(BEGIN):
            raise ValueError("复盘分析的本地标记异常")
        if html_path.is_file() and _receipt(current) in html_path.read_text(encoding="utf-8"):
            return "existing", None
        source = current[:current.index(BEGIN)] + current[current.index(END) + len(END):]
    else:
        source = current
    title, _, body = source.strip().partition("\n")
    if not title.startswith("# 最近 2 个交易日交易复盘"):
        raise ValueError("需要标准两日交易复盘")
    evidence = evidence_from_report(source)
    response, model = run_agy(evidence)
    findings, template = _generated(response, evidence)
    title = title.removeprefix("# ")
    analysis = "## 反重力文字分析\n\n" + "\n".join(f"- [判断] {line}" for line in findings)
    analysis += f"\n\n生成来源 Antigravity CLI（{model}） · 请求者 {requester}"
    new_md = f"# {title}\n\n{BEGIN}\n{analysis}\n{END}\n\n{body.strip()}\n"
    replacements = {
        "DOC_TITLE": escape(title), "REPORT_TITLE": escape(title),
        "ANALYSIS": _body(analysis), "REPORT_BODY": _body(body),
    }
    rendered = re.sub(r"\{\{([A-Z_]+)}}", lambda match: replacements[match[1]], template)
    rendered = rendered.replace("<head>", "<head>" + CSP, 1)
    if report.read_text(encoding="utf-8") != current:
        raise ValueError("生成期间本地复盘报告已更新")
    _write(html_path, rendered + "\n" + _receipt(new_md) + "\n")
    _write(report, new_md)
    return "ok", model


def main() -> None:
    parser = argparse.ArgumentParser(description="调用 Antigravity 生成两日复盘分析及本地 HTML")
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--date", required=True, type=date.fromisoformat)
    parser.add_argument("--input-by", required=True)
    args = parser.parse_args()
    try:
        requester = validate_requester(args.input_by)
        if args.date != datetime.now(ZoneInfo("Asia/Shanghai")).date():
            raise ValueError("只生成当日两日复盘的分析与 HTML")
        report = args.report.resolve(strict=True)
        name = re.escape(str(args.date)) + r"-(?:four-trading-day-review|two-day-notification-test-[0-9]{4})\.md"
        if report.parent != REPORTS or not re.fullmatch(name, report.name):
            raise ValueError("报告必须为指定运行日的本地两日复盘")
        if f"运行日 {args.date}" not in report.read_text(encoding="utf-8").splitlines()[0]:
            raise ValueError("报告运行日期不符")
        status, model = generate(report, requester=requester)
    except (ImportError, IndexError, KeyError, OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
        print(json.dumps({"agy_status": "failed", "error_type": type(error).__name__}))
        raise SystemExit(1)
    print(json.dumps({"agy_status": status, "html_generated": True, "agy_model": model}))


if __name__ == "__main__":
    main()
