import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from automations import antigravity_trade_review as review


SOURCE = """# 最近 2 个交易日交易复盘（运行日 2026-12-09，Asia/Shanghai）

## 交易事实摘要

券商原始数额 12345.67，证券 123456.SH。

### 本期 vs 上期 环比表

| 指标 | 本期(2日) | 上期(2日) | 变化量 | 方向 | 需要关注的解释 |
| --- | --- | --- | --- | --- | --- |
| 成交笔数(合并动作) | 16 | 10 | 6 | 上升 | 私人备注 |
| 交易费用 | 123.45 | 100.00 | 23.45 | 上升 | |
| 胜率(按卖出笔) | - | - | 样本不足 | 样本不足 | |
| 私人账户标签 | 帐号123456 | - | - | 上升 | |

## 投资账本区间对照（本地）

<!-- tzzb-trade-review:start -->
- 账本原始明细和账户标识 78910。
<!-- tzzb-trade-review:end -->
<img src="https://invalid.example/private" onload="alert(1)">
[可疑链接](javascript:alert)
"""

TEMPLATE = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>{{DOC_TITLE}}</title><style>body { color: #222; } table { border-collapse: collapse; }</style>
</head><body><main><header><h1>{{REPORT_TITLE}}</h1></header>
<section><div>{{ANALYSIS}}</div></section><section><div>{{REPORT_BODY}}</div></section>
</main></body></html>"""

FINDINGS = [
    {"metric": "成交活跃度", "question": "是否需要核对动作增多是否集中于同一时段？"},
    {"metric": "闭环胜率", "question": "能否先核对历史成本匹配与样本覆盖？"},
]


def test_evidence_is_allowlisted_and_qualitative():
    facts = review.evidence_from_report(SOURCE)
    assert facts == {
        "成交活跃度": "上升",
        "交易摩擦": "上升",
        "闭环胜率": "样本不足",
    }
    sent = review._prompt(facts)
    for value in ("12345.67", "123.45", "78910", "123456", "私人备注", "invalid.example"):
        assert value not in sent


def test_uses_antigravity_in_isolated_workspace_without_forwarding_secrets(monkeypatch, tmp_path):
    monkeypatch.setenv("DINGTALK_WEBHOOK_SECRET", "synthetic-private")
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.delenv("ANTIGRAVITY_MODEL", raising=False)
    sandbox = tmp_path / "sandbox-exec"
    sandbox.touch()
    monkeypatch.setattr(review, "SANDBOX", sandbox)

    def shell(command, **kwargs):
        assert command[:2] == [str(sandbox), "-p"]
        assert str(review.ROOT) in command[2]
        assert "file-read* file-write*" in command[2] and "/.gemini/config/hooks.json" in command[2]
        assert "tzzb_oauth_client.json" in command[2]
        assert "--disable-slash-commands" in command
        assert command[command.index("--model") + 1] == "gemini-4-neon-high"
        assert kwargs["env"].get("DINGTALK_WEBHOOK_SECRET") is None
        assert list(Path(kwargs["cwd"]).iterdir()) == []
        assert str(review.ROOT) not in command[-1]
        settings = json.loads(command[command.index("--settings") + 1])
        assert "mcp(*)" in settings["permissions"]["deny"]
        assert "read_file(*)" in settings["permissions"]["deny"]
        return SimpleNamespace(returncode=0, stdout=json.dumps({
            "status": "SUCCESS", "response": "good",
        }))

    monkeypatch.setattr(review.subprocess, "run", shell)
    assert review.run_agy({"成交活跃度": "上升"}) == ("good", "gemini-4-neon-high")


@pytest.mark.parametrize("template", [
    TEMPLATE.replace("</head>", '<script src="https://example.test/a.js"></script></head>'),
    TEMPLATE.replace("color: #222", "background: url(https://example.test/p)"),
    TEMPLATE.replace("<body>", '<body onload="alert(1)">'),
    TEMPLATE.replace("{{REPORT_BODY}}", "&#123;&#123;REPORT_BODY&#125;&#125;"),
    TEMPLATE.replace("<head>", '<!-- fake <head> --><head class="actual">').replace(
        "color: #222", 'background-image: image-set("https://example.test/p" 1x)',
    ),
    TEMPLATE.replace("{{ANALYSIS}}</div>", "{{ANALYSIS}}</div><p>99%</p>"),
    TEMPLATE.replace("<head>", "<body></body><head>"),
    TEMPLATE.replace("color: #222", "display: none"),
    TEMPLATE.replace("color: #222", 'content: "虚假结论"'),
])
def test_rejects_unsafe_or_malformed_agy_html(template):
    with pytest.raises(ValueError):
        review._generated(json.dumps({"analysis": FINDINGS, "html": template}), review.evidence_from_report(SOURCE))


@pytest.mark.parametrize("metric, question", [
    ("未知指标", "是否需要核对历史成本匹配与样本覆盖？"),
    ("成交活跃度", "是否因某一时段集中造成上涨99%？"),
    ("成交活跃度", "是否复核同一时段？ ![](//example.test/synthetic)"),
    ("成交活跃度", "是否复核已有三十笔未闭环并造成显著亏损？"),
    ("成交活跃度", "是否宜在明日复核后全部清仓以锁定收益？"),
])
def test_rejects_unverified_numbers_and_markup(metric, question):
    response = json.dumps({
        "analysis": [{"metric": metric, "question": question}, FINDINGS[1]],
        "html": TEMPLATE,
    })
    with pytest.raises(ValueError):
        review._generated(response, review.evidence_from_report(SOURCE))


def test_uses_agy_layout_for_private_local_html_and_reuses_verified_output(tmp_path, monkeypatch):
    report = tmp_path / "review.md"
    report.write_text(SOURCE, encoding="utf-8")
    calls = []

    def make(facts):
        calls.append(facts)
        return json.dumps({"analysis": FINDINGS, "html": TEMPLATE}), "gemini-4-neon-high"

    monkeypatch.setattr(review, "run_agy", make)
    assert review.generate(report, requester="USER") == ("ok", "gemini-4-neon-high")
    assert review.generate(report, requester="USER") == ("existing", None)
    assert len(calls) == 1
    md = report.read_text(encoding="utf-8")
    html = report.with_suffix(".html").read_text(encoding="utf-8")
    assert md.count(review.BEGIN) == 1
    assert "账本原始明细和账户标识 78910" in md and "账本原始明细和账户标识 78910" in html
    assert FINDINGS[0]["question"] in md and FINDINGS[0]["question"] in html and "gemini-4-neon-high" in md
    assert "Content-Security-Policy" in html and "<table>" in html
    assert "<img" not in html and "href=" not in html and "<script" not in html
    assert "{{REPORT_BODY}}" not in html


def test_rejects_incomplete_analysis_marker_without_rewriting(tmp_path):
    report = tmp_path / "review.md"
    content = SOURCE + review.BEGIN
    report.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="标记异常"):
        review.generate(report, requester="USER")
    assert report.read_text(encoding="utf-8") == content
