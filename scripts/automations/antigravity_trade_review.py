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
from tempfile import NamedTemporaryFile, TemporaryDirectory, gettempdir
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
DIRECTIONS = {"上升": "升", "下降": "降", "持平": "平", "样本不足": "缺"}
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
RENDER_VERSION = 8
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


def _directions(evidence: dict[str, str]) -> str:
    return "".join(DIRECTIONS[evidence[name]] if name in evidence else "无" for name in METRICS.values())


def _decode_directions(value: str) -> dict[str, str]:
    choices = {code: label for label, code in DIRECTIONS.items()}
    if len(value) != len(METRICS) or set(value) - choices.keys() - {"无"}:
        raise ValueError("方向必须逐项取自白名单")
    facts = {name: choices[code] for name, code in zip(METRICS.values(), value) if code != "无"}
    if "成交活跃度" not in facts or len(facts) < 3:
        raise ValueError("可复核指标不足")
    return facts


def _prompt(evidence: dict[str, str]) -> str:
    return """请用简体中文做两日交易复盘的文字分析，并生成其单文件 HTML 布局。你只拥有以下去标识化的券商流水派生方向，样本不足明确留缺，两个窗口各只有两个开放日。仅基于输入提出可复盘的过程问题。禁止编造数字、证券、账户、价格目标、买卖建议和归因，使用“进出节奏”“闭环”等中性词。直接返回 JSON 对象，勿调用工具、读取文件或访问网络。

JSON 字段 analysis 是恰好 3 个对象的数组，键为 metric、question。选择最值得复核的三项变化，优先选择上升或下降的指标。metric 必须逐字引用一个输入指标名，每个指标仅用一次。question 为单行中文问题，以“是否”“能否”或“可否”开头并以问号结尾，必须包含“复核”“核对”或“回看”字样。问题只写可复核的假设，不写阿拉伯数字、中文数量、链接、新事实或任何仓位操作。程序会在本机填上已有指标和方向。

html 是完整 HTML 文档字符串，从 <!doctype html> 开始。标签限 html/head/meta/title/style/body/main/header/section/article/div/h1/h2/p/aside/span/strong。meta 仅允许 charset=UTF-8 或标准 viewport；另允许 class/id/lang/aria-label 属性。使用一个内联 style，写清晰紧凑的离线中文交易复盘样式，适配窄屏和长表格。不用注释、脚本、表单、链接、远程字体或引用资源的 CSS。title 与 h1 文本分别用 {{DOC_TITLE}} 和 {{REPORT_TITLE}}。分析和事实证据分别使用一个空 div，内部仅放 {{ANALYSIS}} 和 {{REPORT_BODY}}。四个占位符恰好各出现一次，保留原样的小写 <head>。模板唯一允许的可见栏目文字是“复盘分析”和“交易事实”；正文、数字和账户相关内容由本机填入。

问题写成“能否回看……？”的短句，避免买入、卖出、仓位和交易指令。HTML 保持精简，控制在 2500 字符内，属性用单引号。不要输出任何 CSS 注释、伪元素、content、opacity、visibility、display:none、url 或外部资源。仅返回 analysis 和 html 两个字段。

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
    config = resolve_config(provider="antigravity", default_timeout=180)
    config = replace(config, model=config.model or DEFAULT_MODEL)
    command = build_prompt_command(config, _prompt(evidence))
    schema = {
        "type": "object", "required": ["analysis", "html"], "additionalProperties": False,
        "properties": {
            "analysis": {"type": "array", "minItems": 3, "maxItems": 3, "items": {
                "type": "object", "required": ["metric", "question"], "additionalProperties": False,
                "properties": {"metric": {"type": "string", "enum": list(evidence)},
                               "question": {"type": "string"}},
            }},
            "html": {"type": "string"},
        },
    }
    command[1:1] = [
        "--disable-slash-commands", "--settings", json.dumps(AGY_SETTINGS),
        "--output-format", "json", "--json-schema", json.dumps(schema, ensure_ascii=False),
    ]
    env = {key: value for key, value in os.environ.items() if key in PRIVATE_ENV}
    with TemporaryDirectory(prefix="trade-review-agy-") as workspace:
        process = subprocess.run(
            _isolated_command(command), cwd=workspace, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=config.timeout_seconds + 5,
        )
    if process.returncode:
        if "sandbox_apply: Operation not permitted" in process.stderr:
            raise PermissionError("sandbox_denied")
        raise OSError("Antigravity 运行失败")
    envelope = json.loads(process.stdout)
    if not isinstance(envelope, dict) or envelope.get("status") != "SUCCESS":
        raise ValueError("Antigravity 未返回有效生成结果")
    if isinstance(envelope.get("response"), dict):
        return json.dumps(envelope["response"], ensure_ascii=False), config.model
    if not isinstance(envelope.get("response"), str):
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
            r"|(?<![\w-])(?:content|visibility|opacity)\s*:|\bdisplay\s*:\s*none\b",
            data, re.I,
        ):
            raise ValueError("HTML 布局含外部资源或不受支持的样式")
        if parent != "style" and not slots and data.strip() and data.strip() not in LABELS:
            raise ValueError("HTML 布局含未经本机证据核验的文本")


def _generated(response: str, evidence: dict[str, str]) -> tuple[list[tuple[str, str]], str]:
    raw = response.strip()
    if raw.startswith("```") and raw.endswith("```") and "\n" in raw:
        raw = raw.split("\n", 1)[1][:-3].strip()
    result = json.loads(raw)
    analysis, template = result["analysis"], result["html"]
    if not isinstance(analysis, list) or len(analysis) != 3:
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
        findings.append((metric, question.strip()))
    if isinstance(template, str):
        template = re.sub(r"^<!doctype html>", "<!doctype html>", template.strip(), flags=re.I)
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


_TABLE_SEP = re.compile(r"^\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?$")
_NUM_CELL = re.compile(r"^[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?$")
_CODE_CELL = re.compile(r"^\d{6}$")

LOCAL_CSS = """
:root{--bg:#f4f6f8;--panel:#fff;--ink:#111827;--muted:#64748b;--line:#e2e8f0;--soft:#f8fafc;--navy:#162d4c;--accent:#1d4ed8;--pos:#b42318;--pos-bg:#fef2f2;--neg:#087a55;--neg-bg:#ecfdf5;--warn:#b45309;--warn-bg:#fffbeb;--flat:#475569;--flat-bg:#f1f5f9}
*{box-sizing:border-box}
body{margin:0;padding:0!important;background:var(--bg)!important;color:var(--ink)!important;font:14px/1.6 -apple-system,BlinkMacSystemFont,'PingFang SC','Hiragino Sans GB','Microsoft YaHei',sans-serif!important}
main,.page{max-width:1200px!important;width:calc(100% - 28px)!important;margin:0 auto!important;padding:18px 0 44px!important;display:flex;flex-direction:column;gap:14px}
main>header,.hero{order:1;background:linear-gradient(135deg,#162d4c,#1e3a5f)!important;color:#fff!important;border:none!important;border-radius:10px!important;padding:15px 20px!important;margin:0!important;box-shadow:0 2px 8px rgba(15,23,42,.08)}
main>header h1,.hero h1{margin:0!important;font-size:19px!important;line-height:1.35!important;color:#fff!important;font-weight:700!important}
main>section:last-of-type{order:2;background:transparent!important;border:none!important;border-radius:0!important;padding:0!important;margin:0!important;box-shadow:none!important}
main>section:last-of-type>h2{margin:0!important;padding:0!important;border:none!important;font-size:12px!important;line-height:1.2!important;letter-spacing:.06em;color:var(--muted)!important;font-weight:600!important}
main>section:first-of-type{order:3;background:var(--panel)!important;border:1px solid var(--line)!important;border-left:3px solid #94a3b8!important;border-radius:10px!important;padding:14px 18px!important;margin:0!important;box-shadow:none!important}
main>section:first-of-type>h2{margin:0 0 10px!important;padding:0 0 6px!important;border-bottom:1px solid var(--line)!important;font-size:13.5px!important;color:var(--muted)!important;font-weight:600!important}
main>section>div,.analysis-box,.facts-box{overflow:visible!important;width:100%!important}
.agy-changes{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 10px}
.agy-chip{background:var(--soft);border:1px solid var(--line);border-radius:999px;padding:4px 10px;display:inline-flex;align-items:center;gap:6px;font-size:12.5px;color:var(--ink)}
.agy-chip-left{display:inline-flex;align-items:center;gap:5px;font-weight:600}
.agy-q-title{margin:0 0 6px!important;font-size:12.5px!important;color:var(--muted)!important;font-weight:600!important}
.agy-q-list{list-style:none!important;margin:0 0 8px!important;padding:0!important;display:grid;gap:6px}
.agy-q-list li{background:var(--soft);border:1px solid var(--line);border-radius:7px;padding:7px 11px;margin:0!important;line-height:1.5;font-size:13px}
.agy-q-metric{display:inline-block;font-weight:600;color:var(--navy);margin:0 6px 0 2px}
.agy-meta{margin:4px 0 0!important;font-size:11.5px!important;color:var(--muted)!important}
.meta-strip{display:flex;flex-wrap:wrap;gap:6px 16px;background:var(--panel);border:1px solid var(--line);border-radius:9px;padding:8px 14px;margin:8px 0 12px;font-size:12.5px;color:var(--muted)}
.meta-strip strong{color:var(--ink);font-weight:600}
.kpi-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin:0 0 14px}
.kpi-card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px 14px;min-width:0;box-shadow:0 1px 2px rgba(15,23,42,.03)}
.kpi-label{font-size:12px;color:var(--muted);margin-bottom:3px;font-weight:500}
.kpi-value{font-size:20px;font-weight:700;line-height:1.25;font-variant-numeric:tabular-nums;color:var(--ink)}
.kpi-sub{font-size:12px;color:var(--muted);margin-top:4px;line-height:1.4}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:15px 18px;margin:0 0 12px;box-shadow:0 1px 2px rgba(15,23,42,.03);min-width:0}
.panel-problem{border-left:4px solid var(--pos)}
.panel-action{border-left:4px solid var(--warn)}
.panel-watch{border-left:4px solid var(--accent)}
.panel h2{margin:0 0 10px!important;padding:0 0 7px!important;border-bottom:1px solid var(--line)!important;font-size:15px!important;color:var(--navy)!important;font-weight:700!important}
.panel h3{margin:12px 0 6px!important;font-size:13.5px!important;color:var(--ink)!important;font-weight:600!important}
.panel p{margin:0 0 7px!important;font-size:13.5px}
.panel ul,.panel ol{margin:0 0 8px!important;padding-left:18px!important}
.panel li{margin:0 0 6px!important;font-size:13.5px;line-height:1.6}
.problem-list ul{list-style:none!important;padding-left:0!important;display:grid;gap:8px;margin:0!important}
.problem-list li{background:#fffafa;border:1px solid #f3d6d6;border-left:3px solid var(--pos);border-radius:7px;padding:9px 12px;margin:0!important;font-size:13.5px;line-height:1.55}
.loss-cards{display:grid;gap:9px;margin:0 0 10px}
.loss-card{background:#fffafa;border:1px solid #f2d4d4;border-left:4px solid var(--pos);border-radius:8px;padding:10px 13px}
.loss-head{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:6px 12px;margin-bottom:5px}
.loss-title{font-weight:700;font-size:14px;color:var(--ink)}
.loss-meta{font-size:12px;color:var(--muted);font-weight:400;margin-left:6px}
.loss-plan{font-size:13px;color:#334155;margin:3px 0;line-height:1.5}
.loss-plan strong{color:var(--navy);font-weight:600}
.loss-q{font-size:12.5px;color:var(--muted);margin:4px 0 0;line-height:1.5}
.inline-callout{background:var(--warn-bg);border:1px solid #f5d89a;border-radius:7px;padding:8px 12px;margin:10px 0 0;font-size:13px;color:#78350f}
.inline-callout strong{color:#78350f}
.inline-note{background:var(--soft);border:1px solid var(--line);border-radius:7px;padding:7px 11px;margin:8px 0 0;font-size:12.5px;color:var(--muted)}
.table-wrap{width:100%;overflow-x:auto;margin:6px 0 8px;border:1px solid var(--line);border-radius:8px}
.table-wrap table{width:100%;border-collapse:collapse;margin:0!important;font-size:13px!important;line-height:1.5;font-variant-numeric:tabular-nums;min-width:0!important}
.table-wrap th,.table-wrap td{padding:7px 10px!important;border:none!important;border-bottom:1px solid var(--line)!important;text-align:left;vertical-align:top;overflow-wrap:break-word!important;word-break:break-word}
.table-wrap thead th{background:#f5f7fa!important;color:var(--navy)!important;font-weight:600!important;white-space:nowrap;font-size:12.5px}
.table-wrap tbody tr:last-child td{border-bottom:none!important}
.table-wrap tbody tr:nth-child(even){background:#fafbfd}
.table-wrap tbody tr:hover{background:#f1f5f9}
.table-wrap td.num{text-align:right!important;white-space:nowrap;font-variant-numeric:tabular-nums}
.pos{color:var(--pos)!important;font-weight:600}
.neg{color:var(--neg)!important;font-weight:600}
.warn{color:var(--warn)!important;font-weight:600}
.muted{color:var(--muted)}
.tag{display:inline-block;padding:1px 6px;border-radius:4px;font-size:11px;font-weight:600;line-height:1.45;margin-right:5px;vertical-align:1px}
.tag-fact{background:#e0ecff;color:#1e40af}
.tag-judge{background:#fef3c7;color:#92400e}
.badge{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11.5px;font-weight:600;line-height:1.5;white-space:nowrap}
.dir-up{background:var(--pos-bg);color:var(--pos)}
.dir-down{background:var(--neg-bg);color:var(--neg)}
.dir-flat{background:var(--flat-bg);color:var(--flat)}
.dir-na{background:var(--warn-bg);color:var(--warn)}
.status-open{background:#e0f2fe;color:#0369a1}
.status-closed{background:var(--flat-bg);color:var(--flat)}
.status-warn{background:var(--warn-bg);color:var(--warn)}
.fold-group-title{margin:16px 0 8px;font-size:12.5px;font-weight:600;color:var(--muted);letter-spacing:.04em}
.fold-card{background:var(--panel);border:1px solid var(--line);border-radius:9px;margin:0 0 8px;overflow:hidden}
.fold-card summary{cursor:pointer;padding:10px 15px;font-size:13px;font-weight:600;color:var(--navy);background:#f8fafc;list-style:none}
.fold-card summary::-webkit-details-marker{display:none}
.fold-card[open] summary{border-bottom:1px solid var(--line)}
.fold-summary-hint{font-weight:400;font-size:12px;color:var(--muted);margin-left:8px}
.fold-body{padding:12px 16px}
.fold-body h2{margin:12px 0 8px!important;padding:0 0 6px!important;border-bottom:1px solid var(--line)!important;font-size:14px!important;color:var(--navy)!important}
.fold-body h2:first-child{margin-top:0!important}
.fold-body h3{margin:10px 0 6px!important;font-size:13px!important}
.fold-body ul{margin:0 0 8px!important;padding-left:18px!important}
.fold-body li{margin:0 0 5px!important;font-size:13px;line-height:1.55}
code{background:#f1f5f9;border-radius:4px;padding:1px 5px;font-size:12px;color:#0f172a}
@media (max-width:960px){.kpi-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media (max-width:640px){main,.page{width:calc(100% - 16px)!important;padding:12px 0 32px!important}.kpi-grid{grid-template-columns:1fr}main>header,.hero,.panel,main>section:first-of-type{padding:13px 13px!important}.kpi-value{font-size:18px}.table-wrap th,.table-wrap td{padding:6px 8px!important;font-size:12px!important}}
""".strip()


def _normalize_markdown(markdown_text: str) -> str:
    clean = re.sub(r"<!-- (?:tzzb|antigravity)-trade-review:(?:start|end) -->", "", markdown_text)
    lines = clean.splitlines()
    out: list[str] = []
    in_table = False
    for index, line in enumerate(lines):
        stripped = line.strip()
        is_pipe = stripped.startswith("|") and "|" in stripped[1:]
        next_sep = index + 1 < len(lines) and bool(_TABLE_SEP.match(lines[index + 1].strip()))
        if not in_table and is_pipe and next_sep:
            if out and out[-1].strip():
                out.append("")
            in_table = True
            out.append(line)
            continue
        if in_table:
            if is_pipe:
                out.append(line)
                continue
            if stripped:
                out.append("")
            in_table = False
        out.append(line)
    return "\n".join(out)


_HEADER_LABELS = {
    "thesis_id": "思路编号",
    "trade_mode": "交易模式",
    "sector": "板块",
    "planned_position_pct": "计划仓位",
    "failure_condition": "失效条件",
    "status": "状态",
    "exit_trigger": "离场触发",
    "stock_code": "股票",
    "剩余未闭环线索 shares(近似)": "剩余股数(近似)",
}

_CELL_LABELS = {
    "swing": "波段",
    "sentiment_relay": "情绪接力",
    "trend": "趋势",
    "event": "事件",
    "discretionary": "主观决定",
    "stop_loss": "触发止损",
    "failure_condition": "触发失效",
    "failure_triggered": "触发失效条件",
    "take_profit": "触发止盈",
    "time_stop": "时间止损",
}

_PROSE_LABELS = (
    ("thesis_id 覆盖率(按流水行)", "交易思路覆盖率"),
    ("需核查 thesis_review 的闭环交易数(启发式)", "待补复盘的闭环交易数"),
    ("“需核查 thesis_review 的闭环交易数”", "“待补复盘的闭环交易数”"),
    ("仅基于 thesis_id 是否缺失/状态是否已关闭", "仅基于交易思路是否缺失或已平仓"),
    ("Profit Factor(按卖出笔)", "收益因子(总盈/总亏)"),
    ("Profit Factor", "收益因子"),
    ("缺 thesis_review", "待补复盘"),
    ("补齐 thesis_review", "补齐复盘记录"),
    ("基于 thesis_review 纪律记录", "基于已录入的交易复盘记录"),
    ("缺 thesis_id 或 thesis 已关闭仍交易", "未绑定交易思路，或已平仓后仍有成交"),
    ("thesis 异常流水", "思路记录异常的流水"),
    ("补齐 thesis_id", "补齐关联交易思路"),
    ("归入任何 thesis", "归入任何交易思路"),
    ("历史已平仓 thesis 仍未复盘", "历史已平仓交易仍未补复盘"),
    ("当前 open 状态的交易思路", "当前仍持仓的交易思路"),
    ("对应 thesis ", "对应交易思路 "),
    ("buy ", "买 "),
    ("sell ", "卖 "),
)


def _format_pct(raw: str) -> str:
    text = raw.strip()
    if not text or text == "-":
        return "-"
    if text.endswith("%"):
        return text
    try:
        value = float(text)
    except ValueError:
        return text
    if 0 < value <= 1:
        return f"{value * 100:.1f}%"
    return f"{value:g}%"


def _extract_stock_names(markdown_text: str) -> dict[str, str]:
    names: dict[str, str] = {}
    for code, name in re.findall(r"(?<!\d)(\d{6})\s+([一-龥A-Za-z*ST]{2,8})", markdown_text):
        if not name.startswith(("已闭环", "剩余", "卖出", "买入")):
            names.setdefault(code, name)
    return names


def _label_stock(code: str, names: dict[str, str]) -> str:
    clean = code.strip()
    name = names.get(clean)
    return f"{name}（{clean}）" if name else clean


def _extract_theses(section_map: dict[str, str]) -> dict[str, dict[str, str]]:
    theses: dict[str, dict[str, str]] = {}
    for row in _parse_md_table(section_map.get("交易思路对照", ""))[1:]:
        if len(row) >= 8:
            theses[row[0].lstrip("#")] = {
                "code": row[2],
                "mode": _CELL_LABELS.get(row[3], row[3]),
                "sector": row[4],
                "pct": _format_pct(row[5]),
                "failure": row[6],
                "status": row[7],
            }
    discipline = section_map.get("纪律执行回顾", "")
    for row in _parse_md_table(discipline)[1:]:
        if not row or not row[0].startswith("#"):
            continue
        tid = row[0].lstrip("#")
        entry = theses.setdefault(tid, {})
        if len(row) == 4:
            entry["unreviewed"] = "1"
        elif len(row) >= 7:
            entry["review_result"] = row[2]
            entry["exit_trigger"] = _CELL_LABELS.get(row[3], row[3])
    return theses


def _enhance_th(match: re.Match[str]) -> str:
    text = match.group(1).strip()
    return f"<th>{escape(_HEADER_LABELS.get(text, text))}</th>"


def _enhance_td(match: re.Match[str]) -> str:
    inner = match.group(1)
    text = inner.strip()
    dir_badges = {
        "上升": '<span class="badge dir-up">↑ 上升</span>',
        "下降": '<span class="badge dir-down">↓ 下降</span>',
        "持平": '<span class="badge dir-flat">→ 持平</span>',
        "样本不足": '<span class="badge dir-na">样本不足</span>',
    }
    if text in dir_badges:
        return f"<td>{dir_badges[text]}</td>"
    status_badges = {
        "open": '<span class="badge status-open">持仓中</span>',
        "closed": '<span class="badge status-closed">已平仓</span>',
        "偏离": '<span class="badge status-warn">执行偏离</span>',
        "未执行": '<span class="badge status-warn">未执行</span>',
    }
    if text in status_badges:
        return f"<td>{status_badges[text]}</td>"
    if text in _CELL_LABELS:
        return f"<td>{escape(_CELL_LABELS[text])}</td>"
    if _NUM_CELL.match(text) and not _CODE_CELL.match(text):
        cls = "num"
        if text.startswith("-"):
            cls += " neg"
        elif text.startswith("+"):
            cls += " pos"
        return f'<td class="{cls}">{inner}</td>'
    return match.group(0)


def _enhance_html_fragment(fragment: str) -> str:
    enhanced = re.sub(r"<table>(.*?)</table>", r'<div class="table-wrap"><table>\1</table></div>', fragment, flags=re.S)
    enhanced = re.sub(r"<th>(.*?)</th>", _enhance_th, enhanced, flags=re.S)
    enhanced = re.sub(r"<td>(.*?)</td>", _enhance_td, enhanced, flags=re.S)
    for raw, friendly in _PROSE_LABELS:
        enhanced = enhanced.replace(raw, friendly)
    enhanced = enhanced.replace("[事实]", '<span class="tag tag-fact">事实</span>')
    enhanced = enhanced.replace("[判断]", '<span class="tag tag-judge">判断</span>')
    return enhanced


def _md_to_html(markdown_text: str) -> str:
    from markdown import Markdown

    engine = Markdown(extensions=["tables", "sane_lists"])
    engine.preprocessors.deregister("html_block")
    for name in ("html", "link", "image_link", "reference", "short_reference",
                 "image_reference", "short_image_ref", "autolink", "automail"):
        engine.inlinePatterns.deregister(name, strict=False)
    return _enhance_html_fragment(engine.convert(_normalize_markdown(markdown_text)))


def _split_headings(markdown_text: str, prefix: str) -> tuple[str, list[tuple[str, str]]]:
    preamble: list[str] = []
    sections: list[tuple[str, str]] = []
    current_title: str | None = None
    current_lines: list[str] = []
    for line in markdown_text.splitlines():
        if line.startswith(prefix) and not line.startswith(prefix[0] + prefix):
            if current_title is not None:
                sections.append((current_title, "\n".join(current_lines).strip()))
            current_title = line[len(prefix):].strip()
            current_lines = []
        elif current_title is None:
            preamble.append(line)
        else:
            current_lines.append(line)
    if current_title is not None:
        sections.append((current_title, "\n".join(current_lines).strip()))
    return "\n".join(preamble).strip(), sections


def _parse_md_table(section_text: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for line in section_text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        if _TABLE_SEP.match(stripped):
            continue
        rows.append([cell.strip() for cell in stripped.strip("|").split("|")])
    return rows


def _signed_class(value: str) -> str:
    cleaned = value.replace(",", "").replace("%", "").strip()
    try:
        number = float(cleaned)
    except ValueError:
        return ""
    if number > 0:
        return " pos"
    if number < 0:
        return " neg"
    return ""


def _clean_int(value: str) -> str:
    cleaned = value.strip()
    if "." in cleaned:
        cleaned = cleaned.rstrip("0").rstrip(".")
    return cleaned or "0"


def _build_overview_html(section_map: dict[str, str]) -> str:
    parts: list[str] = []
    meta_items: list[str] = []
    scope = section_map.get("本次范围与数据来源", "")
    freshness = section_map.get("数据新鲜度检查", "")
    for label, pattern in (
        ("本期", r"本期窗口[^：]*：(.+)"),
        ("上期", r"上期对照窗口[^：]*：(.+)"),
    ):
        if match := re.search(pattern, scope):
            meta_items.append(f"<span><strong>{label}：</strong>{escape(match.group(1).strip())}</span>")

    compare_rows: dict[str, list[str]] = {}
    trend = section_map.get("核心指标变化趋势", "")
    if COMPARE in trend:
        _, _, after = trend.partition(COMPARE)
        for row in _parse_md_table(after)[1:]:
            if len(row) >= 5:
                compare_rows[row[0]] = row

    summary_rows = _parse_md_table(section_map.get("交易事实摘要", ""))
    cur_summary = summary_rows[1] if len(summary_rows) >= 2 and len(summary_rows[1]) >= 9 else None
    if cur_summary:
        meta_items.append(
            f"<span><strong>动作：</strong>{escape(cur_summary[2])} 笔（买 {escape(cur_summary[3])} / 卖 {escape(cur_summary[4])}）"
            f" · 净现金流 {escape(cur_summary[8])}</span>"
        )
    if match := re.search(r"最近导入时间[^：]*：(.+)", freshness):
        meta_items.append(f"<span><strong>数据更新：</strong>{escape(match.group(1).strip())}</span>")
    if meta_items:
        parts.append(f'<div class="meta-strip">{"".join(meta_items)}</div>')

    cards: list[str] = []

    def add_card(label: str, value: str, sub: str, value_cls: str = "") -> None:
        cards.append(
            f'<div class="kpi-card"><div class="kpi-label">{escape(label)}</div>'
            f'<div class="kpi-value{value_cls}">{escape(value)}</div>'
            f'<div class="kpi-sub">{escape(sub)}</div></div>'
        )

    if "近似已实现净盈亏" in compare_rows:
        row = compare_rows["近似已实现净盈亏"]
        add_card("FIFO 近似净盈亏", row[1], f"上期 {row[2]} · 变化 {row[3]}", _signed_class(row[1]))

    tzzb = section_map.get("投资账本区间对照（本地）", "")
    if tzzb:
        cur_tzzb = re.search(r"-\s*本期\s+[^·]+·\s*([^·\n]+)(?:·\s*区间总盈亏\s*([+-]?[\d,.]+))?", tzzb)
        prev_tzzb = re.search(r"-\s*上期\s+[^·]+·\s*([^·\n]+)(?:·\s*区间总盈亏\s*([+-]?[\d,.]+))?", tzzb)
        if cur_tzzb:
            status_text = cur_tzzb.group(1).strip()
            pnl_text = cur_tzzb.group(2).strip() if cur_tzzb.group(2) else ""
            if pnl_text:
                sub = f"上期 {prev_tzzb.group(2).strip()}" if (prev_tzzb and prev_tzzb.group(2)) else status_text
                add_card("投资账本区间盈亏", pnl_text, sub, _signed_class(pnl_text))
            else:
                add_card("投资账本区间盈亏", "待核", status_text, " warn")

    if "胜率(按卖出笔)" in compare_rows:
        win_row = compare_rows["胜率(按卖出笔)"]
        try:
            win_val = f"{float(win_row[1]) * 100:.1f}%"
        except ValueError:
            win_val = win_row[1]
        conc_raw = compare_rows.get("亏损集中度(Top1/总亏损)", ["", "-"])[1]
        try:
            conc_txt = f"Top1 亏损占比 {float(conc_raw) * 100:.1f}%"
        except ValueError:
            conc_txt = f"上期胜率 {win_row[2]}"
        add_card("闭环胜率 & 亏损集中", win_val, conc_txt)

    if "隔日快进快出次数(按卖出笔)" in compare_rows or "thesis_id 覆盖率(按流水行)" in compare_rows:
        overnight = _clean_int(compare_rows.get("隔日快进快出次数(按卖出笔)", ["", "0"])[1])
        same_day = _clean_int(compare_rows.get("同日快进快出次数(按卖出笔)", ["", "0"])[1])
        cov_raw = compare_rows.get("thesis_id 覆盖率(按流水行)", ["", "-"])[1]
        try:
            cov_val = f"{float(cov_raw) * 100:.1f}%"
        except ValueError:
            cov_val = cov_raw
        review_need = _clean_int(compare_rows.get("需核查 thesis_review 的闭环交易数(启发式)", ["", "0"])[1])
        add_card(
            "节奏与纪律信号",
            f"隔日进出 {overnight} 次",
            f"同日 {same_day} 次 · 思路覆盖 {cov_val} · 待复核 {review_need} 笔",
            " warn" if int(overnight or 0) >= 2 or int(review_need or 0) > 0 else "",
        )

    if cards:
        parts.append(f'<div class="kpi-grid">{"".join(cards)}</div>')
    return "".join(parts)


def _render_analysis_html(
    findings: list[tuple[str, str]],
    evidence: dict[str, str],
    model: str,
    requester: str,
) -> str:
    dir_cls = {"上升": "dir-up", "下降": "dir-down", "持平": "dir-flat", "样本不足": "dir-na"}
    dir_prefix = {"上升": "↑ ", "下降": "↓ ", "持平": "→ ", "样本不足": ""}
    chips = []
    questions = []
    for metric, question in findings:
        direction = evidence[metric]
        badge = f'<span class="badge {dir_cls[direction]}">{dir_prefix[direction]}{escape(direction)}</span>'
        chips.append(
            f'<div class="agy-chip"><span class="agy-chip-left">'
            f'<span class="tag tag-fact">事实</span>{escape(metric)}</span>{badge}</div>'
        )
        questions.append(
            f'<li><span class="tag tag-judge">判断</span>'
            f'<span class="agy-q-metric">{escape(metric)}</span>{escape(question)}</li>'
        )
    return (
        f'<div class="agy-changes">{"".join(chips)}</div>'
        f'<h3 class="agy-q-title">3 个复盘问题</h3>'
        f'<ul class="agy-q-list">{"".join(questions)}</ul>'
        f'<p class="agy-meta">生成来源 Antigravity CLI（{escape(model)}） · 请求者 {escape(requester)}</p>'
    )


def _render_problems_html(
    problem_md: str,
    stock_names: dict[str, str],
    theses: dict[str, dict[str, str]],
) -> str:
    loss_pattern = re.compile(
        r"^-\s*(?:\[判断\]\s*)?(\d{4}-\d{2}-\d{2})\s+(\d{6})\s+已闭环盈亏\(近似\)\s*([+-]?[\d,.]+)："
        r"对应\s*thesis_id=(\d+|未关联|None|无|-)"
    )
    loss_cards: list[str] = []
    other_lines: list[str] = []
    for raw_line in problem_md.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = loss_pattern.match(line)
        if not match:
            other_lines.append(line)
            continue
        trade_day, code, pnl, tid = match.groups()
        info = theses.get(tid, {}) if tid.isdigit() else {}
        stock_label = _label_stock(code, stock_names)
        pnl_cls = _signed_class(pnl)
        badges: list[str] = []
        if info.get("review_result") in ("偏离", "未执行"):
            trigger = info.get("exit_trigger", "")
            label = "执行偏离" if info["review_result"] == "偏离" else "未按计划执行"
            badges.append(
                f'<span class="badge status-warn">{label}{f" · {trigger}" if trigger else ""}</span>'
            )
        if info.get("unreviewed") == "1":
            badges.append('<span class="badge dir-na">尚未补复盘</span>')
        status = info.get("status", "")
        if status == "open":
            badges.append('<span class="badge status-open">仍有持仓</span>')
        elif status == "closed" and not badges:
            badges.append('<span class="badge status-closed">已平仓</span>')

        meta_parts = [trade_day]
        if tid.isdigit():
            detail = " · ".join(x for x in (info.get("mode", ""), info.get("sector", "")) if x)
            meta_parts.append(f"思路 #{tid}" + (f"（{detail}）" if detail else ""))
        else:
            meta_parts.append("未关联交易思路")

        plan_parts: list[str] = []
        if info.get("failure"):
            plan_parts.append(f'<strong>原定失效条件：</strong>{escape(info["failure"])}')
        if info.get("pct") and info.get("pct") != "-":
            plan_parts.append(f'<strong>计划仓位：</strong>{escape(info["pct"])}')
        plan_html = f'<div class="loss-plan">{" ｜ ".join(plan_parts)}</div>' if plan_parts else ""
        if info.get("failure"):
            question = "复盘核对：这笔退出是按原定失效条件执行，还是盘中情绪化提前/延迟操作？实际仓位是否偏离计划？"
        else:
            question = "复盘核对：未查到对应的事前交易思路，核对这笔进出是否属于临时起意或漏记计划？"
        loss_cards.append(
            f'<div class="loss-card">'
            f'<div class="loss-head">'
            f'<div><span class="loss-title">{escape(stock_label)}</span>'
            f'<span class="loss-meta">{escape(" · ".join(meta_parts))}</span></div>'
            f'<div><span class="loss-title{pnl_cls}">盈亏 {escape(pnl)}</span> {" ".join(badges)}</div>'
            f'</div>'
            f'{plan_html}'
            f'<div class="loss-q"><span class="tag tag-judge">复盘核对</span>{escape(question)}</div>'
            f'</div>'
        )
    parts: list[str] = []
    if loss_cards:
        parts.append(f'<div class="loss-cards">{"".join(loss_cards)}</div>')
    if other_lines:
        parts.append(f'<div class="problem-list">{_md_to_html(chr(10).join(other_lines))}</div>')
    return "".join(parts)


def _enrich_codes(text: str, stock_names: dict[str, str]) -> str:
    return re.sub(r"(?<!\d)(\d{6})(?!\d)", lambda m: _label_stock(m.group(1), stock_names), text)


def _body(markdown_text: str) -> str:
    clean = re.sub(r"<!-- (?:tzzb|antigravity)-trade-review:(?:start|end) -->", "", markdown_text).strip()
    preamble, sections = _split_headings(clean, "## ")
    if not sections:
        return _md_to_html(clean)

    section_map = {title: content for title, content in sections}
    stock_names = _extract_stock_names(clean)
    theses = _extract_theses(section_map)
    seen_titles = [title for title, _ in sections]
    used: set[str] = set()
    primary: list[str] = []
    folded: list[str] = []

    if preamble:
        primary.append(f'<div class="panel">{_md_to_html(preamble)}</div>')
    overview = _build_overview_html(section_map)
    if overview:
        primary.append(overview)

    def render_fold(summary: str, hint: str, inner_html: str) -> str:
        return (
            f'<details class="fold-card"><summary>{escape(summary)}'
            f'<span class="fold-summary-hint">{escape(hint)}</span></summary>'
            f'<div class="fold-body">{inner_html}</div></details>'
        )

    # 模块 ①：本期暴露的问题（把原定失效条件、计划仓位、中文股名直接摊开）
    problem_title = "值得重点复盘的 3-6 个问题"
    risk_content = section_map.get("收益集中度与风险点", "")
    switch_lines = []
    if "### 同日切仓日明细" in risk_content:
        _, _, after_sw = risk_content.partition("### 同日切仓日明细")
        for line in after_sw.splitlines()[1:]:
            if line.startswith("#"):
                break
            if line.strip().startswith("- "):
                switch_lines.append(_enrich_codes(line.strip()[2:].strip(), stock_names))

    weak_title = "是否优先卖出最弱个股"
    weak_actionable = False
    weak_rows: list[list[str]] = []
    if weak_title in section_map:
        weak_rows = _parse_md_table(section_map[weak_title])[1:]
        weak_actionable = bool(weak_rows) and any("有更弱未先卖" in (row[-1] if row else "") for row in weak_rows)

    if problem_title in section_map or switch_lines:
        problem_html = ""
        if problem_title in section_map:
            used.add(problem_title)
            problem_html += _render_problems_html(section_map[problem_title], stock_names, theses)
        if switch_lines:
            joined = "；".join(escape(item) for item in switch_lines)
            problem_html += (
                f'<div class="inline-callout"><strong>同日切仓记录：</strong>{joined}</div>'
            )
        if weak_actionable:
            problem_html += (
                '<div class="inline-callout"><strong>卖弱顺序提醒：</strong>'
                '本期存在「有更弱未先卖」记录，请结合下方卖弱明细与原计划复核。</div>'
            )
        primary.append(f'<div class="panel panel-problem"><h2>① 本期暴露的问题（先复盘这些）</h2>{problem_html}</div>')

    # 模块 ②：纪律偏离与未复盘行动项
    if "纪律执行回顾" in section_map:
        used.add("纪律执行回顾")
        primary.append(
            f'<div class="panel panel-action"><h2>② 纪律偏离与待补复盘</h2>'
            f'{_md_to_html(section_map["纪律执行回顾"])}</div>'
        )
    if weak_actionable and weak_title in section_map:
        used.add(weak_title)
        primary.append(
            f'<div class="panel panel-action"><h2>{escape(weak_title)}</h2>'
            f'{_md_to_html(section_map[weak_title])}</div>'
        )

    # 模块 ③：当前在手失效线 + 未闭环线索 + 两日成交回放
    watch_parts: list[str] = []
    if "持仓失效自查清单（需人工核对）" in section_map:
        used.add("持仓失效自查清单（需人工核对）")
        watch_parts.append(f'<h3>持仓失效自查清单（需人工核对）</h3>{_md_to_html(section_map["持仓失效自查清单（需人工核对）"])}')
    leads_title = "未闭环的新买入/剩余券商流水仓位线索"
    if leads_title in section_map:
        used.add(leads_title)
        lead_rows = _parse_md_table(section_map[leads_title])[1:]
        if lead_rows:
            lead_summary = "；".join(
                f"{_label_stock(row[0], stock_names)} 剩余 {row[1]} 股（近似）"
                for row in lead_rows if len(row) >= 2
            )
            watch_parts.append(f'<div class="inline-note"><strong>未闭环券商流水线索：</strong>{escape(lead_summary)}</div>')
        else:
            watch_parts.append(f'<h3>{escape(leads_title)}</h3>{_md_to_html(section_map[leads_title])}')

    daily_table_md = ""
    compare_table_md = ""
    trend_extra_md = ""
    if "核心指标变化趋势" in section_map:
        used.add("核心指标变化趋势")
        trend_pre, trend_subs = _split_headings(section_map["核心指标变化趋势"], "### ")
        if trend_pre:
            trend_extra_md = trend_pre
        for sub_title, sub_body in trend_subs:
            if "日度趋势表" in sub_title:
                daily_table_md = f"### {sub_title}\n\n{sub_body}"
            elif "环比表" in sub_title:
                compare_table_md = f"### {sub_title}\n\n{sub_body}"
            else:
                trend_extra_md += f"\n\n### {sub_title}\n\n{sub_body}"
        if not trend_subs:
            compare_table_md = section_map["核心指标变化趋势"]

    if daily_table_md:
        watch_parts.append(_md_to_html(daily_table_md))
    if watch_parts:
        primary.append(f'<div class="panel panel-watch"><h2>③ 在手失效线与两日成交回放</h2>{"".join(watch_parts)}</div>')

    # 附表 1：完整 19 项环比与统计明细（默认折叠，查细账时展开）
    stats_html = ""
    for title in ("交易事实摘要", "已闭环交易表现表", "收益集中度与风险点", "按交易日拆分节奏"):
        if title in section_map:
            used.add(title)
            stats_html += f"<h2>{escape(title)}</h2>{_md_to_html(section_map[title])}"
    if compare_table_md or trend_extra_md:
        stats_html = f"<h2>核心指标环比明细（19 项）</h2>{_md_to_html((compare_table_md + chr(10) + chr(10) + trend_extra_md).strip())}" + stats_html
    if stats_html:
        folded.append(render_fold(
            "完整环比表与统计附表",
            "19 项窗口对比、交易事实摘要、闭环表现与文本节奏，点击展开",
            stats_html,
        ))

    # 附表 2：思路全表、卖弱代理与待确认项
    ref_html = ""
    for title in ("交易思路对照", "需要用户补充确认的问题"):
        if title in section_map:
            used.add(title)
            ref_html += f"<h2>{escape(title)}</h2>{_md_to_html(section_map[title])}"
    if weak_title in section_map and weak_title not in used:
        used.add(weak_title)
        ref_html += f"<h2>{escape(weak_title)}</h2>{_md_to_html(section_map[weak_title])}"
    if ref_html:
        weak_hint = f" · 卖弱检查 {len(weak_rows)} 条均无法判断" if weak_rows and not weak_actionable else ""
        folded.append(render_fold(
            "思路全表、待确认项与卖弱核查",
            f"交易思路对照表与补充确认清单{weak_hint}，点击展开",
            ref_html,
        ))

    # 附表 3：账本原文、数据来源与样本限制
    tech_html = ""
    for title in ("投资账本区间对照（本地）", "本次范围与数据来源", "数据新鲜度检查", "样本限制"):
        if title in section_map:
            used.add(title)
            tech_html += f"<h2>{escape(title)}</h2>{_md_to_html(section_map[title])}"
    if tech_html:
        folded.append(render_fold(
            "账本原文、数据来源与样本限制",
            "同花顺账本两期汇总原文、导入新鲜度与口径边界，点击展开",
            tech_html,
        ))

    for title in seen_titles:
        if title not in used:
            primary.append(f'<div class="panel"><h2>{escape(title)}</h2>{_md_to_html(section_map[title])}</div>')

    if folded:
        primary.append(f'<div class="fold-group-title">完整附表与核验口径（默认折叠，需查细账再展开）</div>{"".join(folded)}')
    return "".join(primary)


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


def _analyze(evidence: dict[str, str]) -> tuple[str, str]:
    try:
        return run_agy(evidence)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        exc.error_stage = "sandbox_denied" if isinstance(exc, PermissionError) and str(exc) == "sandbox_denied" else "agy_cli"
        raise


def _validate(response: str, evidence: dict[str, str]) -> tuple[list[tuple[str, str]], str]:
    try:
        return _generated(response, evidence)
    except (ValueError, TypeError, KeyError) as exc:
        if isinstance(exc, json.JSONDecodeError):
            exc.error_stage = "response_json"
        elif isinstance(exc, (KeyError, TypeError)):
            exc.error_stage = "response_fields"
        else:
            exc.error_stage = "html_validation" if "HTML" in str(exc) else "analysis_validation"
        raise


def _stage_layout(directions: str, day: date, requester: str) -> str:
    # 此阶段不接收报告路径，不读取本地复盘。只持久化校验过的布局与问题，供本机回填。
    evidence = _decode_directions(directions)
    response, model = _analyze(evidence)
    _validate(response, evidence)
    with NamedTemporaryFile("w", encoding="utf-8", prefix="review-agy-", delete=False) as handle:
        json.dump(dict(day=str(day), requester=requester, directions=directions,
                       response=response, model=model), handle)
        return Path(handle.name).name


def _existing(report: Path, current: str) -> bool:
    html_path = report.with_suffix(".html")
    if BEGIN in current or END in current:
        if current.count(BEGIN) != 1 or current.count(END) != 1 or current.index(END) < current.index(BEGIN):
            raise ValueError("复盘分析的本地标记异常")
        return html_path.is_file() and _receipt(current) in html_path.read_text(encoding="utf-8")
    return False


def generate(report: Path, *, requester: str, layout_id: str | None = None) -> tuple[str, str | None]:
    current = report.read_text(encoding="utf-8")
    html_path = report.with_suffix(".html")
    if _existing(report, current):
        return "existing", None
    if BEGIN in current:
        source = current[:current.index(BEGIN)] + current[current.index(END) + len(END):]
    else:
        source = current
    title, _, body = source.strip().partition("\n")
    if not title.startswith("# 最近 2 个交易日交易复盘"):
        raise ValueError("需要标准两日交易复盘")
    evidence = evidence_from_report(source)
    if layout_id is None:
        response, model = _analyze(evidence)
    else:
        if not re.fullmatch(r"review-agy-[a-z0-9_]{8}", layout_id):
            raise ValueError("布局凭条无效")
        staged = Path(gettempdir()) / layout_id
        if (staged.is_symlink() or not staged.is_file() or staged.stat().st_uid != os.getuid()
                or staged.stat().st_mode & 0o077 or staged.stat().st_size > 256000):
            raise ValueError("布局来源无效")
        payload = json.loads(staged.read_text(encoding="utf-8"))
        if (not isinstance(payload, dict) or not isinstance(payload.get("response"), str)
                or payload["directions"] != _directions(evidence) or payload["requester"] != requester
                or payload["day"] != report.name[:10] or not re.fullmatch(r"[\w.-]+", payload["model"])):
            raise ValueError("布局与当前报告不匹配")
        response, model = payload["response"], payload["model"]
    findings, template = _validate(response, evidence)
    title = title.removeprefix("# ")
    analysis = "## 反重力文字分析\n\n### 3 项主要变化\n\n"
    analysis += "\n".join(f"- [事实] {metric}：{evidence[metric]}" for metric, _ in findings)
    analysis += "\n\n### 3 个复盘问题\n\n"
    analysis += "\n".join(f"- [判断] {metric}：{question}" for metric, question in findings)
    # 旧稿的两条绝对值公式含 Markdown 分隔符，仅修正公式说明列。
    body = body.replace(" | avg_win / |avg_loss| |", " | avg_win / abs(avg_loss) |")
    body = body.replace(" | sum(win)/|sum(loss)| |", " | sum(win)/abs(sum(loss)) |")
    analysis += f"\n\n生成来源 Antigravity CLI（{model}） · 请求者 {requester}"
    new_md = f"# {title}\n\n{BEGIN}\n{analysis}\n{END}\n\n{body.strip()}\n"
    replacements = {
        "DOC_TITLE": escape(title), "REPORT_TITLE": escape(title),
        "ANALYSIS": _render_analysis_html(findings, evidence, model, requester),
        "REPORT_BODY": _body(body),
    }
    rendered = re.sub(r"\{\{([A-Z_]+)}}", lambda match: replacements[match[1]], template)
    rendered = rendered.replace("<head>", "<head>" + CSP, 1)
    rendered = rendered.replace("</head>", f"<style>{LOCAL_CSS}</style></head>", 1)
    if report.read_text(encoding="utf-8") != current:
        raise ValueError("生成期间本地复盘报告已更新")
    _write(html_path, rendered + "\n" + _receipt(new_md) + "\n")
    _write(report, new_md)
    if layout_id is not None:
        try:
            staged.unlink(missing_ok=True)
        except OSError:
            return "ok_cleanup_pending", model
    return "ok", model


def main() -> None:
    parser = argparse.ArgumentParser(description="调用 Antigravity 生成两日复盘分析及本地 HTML")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--report", type=Path)
    mode.add_argument("--directions", help="仅从固定顺序的升降平缺无生成布局，不读报告")
    step = parser.add_mutually_exclusive_group()
    step.add_argument("--prepare", action="store_true", help="仅在本机提取白名单方向")
    step.add_argument("--layout-id", help="仅在本机核验并回填本次生成的布局")
    parser.add_argument("--date", required=True, type=date.fromisoformat)
    parser.add_argument("--input-by", required=True)
    args = parser.parse_args()
    try:
        requester = validate_requester(args.input_by)
        if args.date != datetime.now(ZoneInfo("Asia/Shanghai")).date():
            raise ValueError("只生成当日两日复盘的分析与 HTML")
        if args.directions is not None:
            if args.prepare or args.layout_id is not None:
                parser.error("生成布局不能同时读取报告")
            token = _stage_layout(args.directions, args.date, requester)
            print(json.dumps({"agy_status": "layout_ready", "layout_id": token}))
            return
        report = args.report.resolve(strict=True)
        name = re.escape(str(args.date)) + r"-(?:four-trading-day-review|two-day-notification-test-[0-9]{4})\.md"
        if report.parent != REPORTS or not re.fullmatch(name, report.name):
            raise ValueError("报告必须为指定运行日的本地两日复盘")
        source = report.read_text(encoding="utf-8")
        if f"运行日 {args.date}" not in source.splitlines()[0] or "## 钉钉推送状态" in source:
            raise ValueError("报告运行日期不符")
        if args.prepare:
            if _existing(report, source):
                print(json.dumps({"agy_status": "existing", "html_generated": True}))
                return
            directions = _directions(evidence_from_report(source))
            _decode_directions(directions)
            print(json.dumps({"agy_status": "prepared", "directions": directions}, ensure_ascii=False))
            return
        status, model = generate(report, requester=requester, layout_id=args.layout_id)
    except (ImportError, IndexError, KeyError, OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
        print(json.dumps({"agy_status": "failed", "error_type": type(error).__name__,
                          "error_stage": getattr(error, "error_stage", "local_report")}))
        raise SystemExit(1)
    print(json.dumps({"agy_status": status, "html_generated": True, "agy_model": model}))


if __name__ == "__main__":
    main()
