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
    {"metric": "交易摩擦", "question": "可否回看费用变化与成交节奏是否一致？"},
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
        schema = json.loads(command[command.index("--json-schema") + 1])
        assert schema["properties"]["analysis"]["minItems"] == schema["properties"]["analysis"]["maxItems"] == 3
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
        "analysis": [{"metric": metric, "question": question}, *FINDINGS[1:]],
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
    assert "### 3 项主要变化" in md and md.count("- [事实] ") == 3
    assert "### 3 个复盘问题" in md and md.count("- [判断] ") == 3
    assert "账本原始明细和账户标识 78910" in md and "账本原始明细和账户标识 78910" in html
    assert FINDINGS[0]["question"] in md and FINDINGS[0]["question"] in html and "gemini-4-neon-high" in md
    assert "Content-Security-Policy" in html and "<table>" in html
    assert "<img" not in html and "href=" not in html and "<script" not in html
    assert "{{REPORT_BODY}}" not in html


def test_sandbox_failure_is_actionable_and_private(monkeypatch, tmp_path, capsys):
    day = review.datetime.now(review.ZoneInfo("Asia/Shanghai")).date()
    report = tmp_path / f"{day}-four-trading-day-review.md"
    source = SOURCE.replace("2026-12-09", str(day))
    report.write_text(source, encoding="utf-8")
    monkeypatch.setattr(review, "REPORTS", tmp_path)
    monkeypatch.setattr(review, "SANDBOX", report)
    monkeypatch.setattr(review.sys, "argv", ["agy", "--report", str(report), "--date", str(day),
                                           "--input-by", "USER"])
    monkeypatch.setattr(review.subprocess, "run", lambda *a, **kw: SimpleNamespace(
        returncode=71, stderr="sandbox-exec: sandbox_apply: Operation not permitted PRIVATE"))
    with pytest.raises(SystemExit):
        review.main()
    receipt = capsys.readouterr().out
    assert json.loads(receipt)["error_stage"] == "sandbox_denied"
    assert "PRIVATE" not in receipt and report.read_text(encoding="utf-8") == source
    assert not report.with_suffix(".html").exists()


def test_three_findings_required_and_common_layout_allowed():
    facts = review.evidence_from_report(SOURCE)
    layout = TEMPLATE.replace("doctype", "DOCTYPE").replace("color: #222", "justify-content: center")
    with pytest.raises(ValueError):
        review._generated(json.dumps({"analysis": FINDINGS[:2], "html": layout}), facts)
    assert len(review._generated(json.dumps({"analysis": FINDINGS, "html": layout}), facts)[0]) == 3


def test_split_cli_only_transmits_fixed_choices_and_rechecks_before_local_render(monkeypatch, tmp_path, capsys):
    day = review.datetime.now(review.ZoneInfo("Asia/Shanghai")).date()
    report = tmp_path / f"{day}-four-trading-day-review.md"
    source = SOURCE.replace("2026-12-09", str(day)) + "\n| 盈亏比 | - | avg_win / |avg_loss| |\n"
    monkeypatch.setattr(review, "REPORTS", tmp_path)
    report.write_text(source, encoding="utf-8")
    def cli(*args):
        monkeypatch.setattr(review.sys, "argv", ["review", "--date", str(day), "--input-by", "USER", *args])
        review.main()
        return json.loads(capsys.readouterr().out)

    local = ["--report", str(report)]
    prepared = cli(*local, "--prepare")
    code = prepared["directions"]
    assert len(code) == 13 and set(code) <= set("升降平缺无")
    for bad in (code + "1", code[:-1] + "账", "无" * 13):
        with pytest.raises(ValueError):
            review._decode_directions(bad)
    def model(facts):
        assert facts == review.evidence_from_report(SOURCE)
        assert not report.exists()
        return json.dumps({"analysis": FINDINGS, "html": TEMPLATE}), "gemini-4-neon-high"
    monkeypatch.setattr(review, "run_agy", model)
    report.unlink()
    token = cli("--directions", code)["layout_id"]
    staged = Path(review.gettempdir()) / token
    assert "78910" not in staged.read_text() and not (staged.stat().st_mode & 0o077)
    report.write_text(source.replace("上升", "下降"), encoding="utf-8")
    with pytest.raises(SystemExit):
        cli(*local, "--layout-id", token)
    assert "failed" in capsys.readouterr().out
    assert not report.with_suffix(".html").exists()
    report.write_text(source, encoding="utf-8")
    payload = json.loads(staged.read_text())
    for invalid in (dict(payload, day="2001-01-01"), dict(payload, response=[])):
        staged.write_text(json.dumps(invalid))
        with pytest.raises(SystemExit):
            cli(*local, "--layout-id", token)
        assert "failed" in capsys.readouterr().out
        assert not report.with_suffix(".html").exists()
    staged.write_text(json.dumps(payload))
    assert cli(*local, "--layout-id", token)["agy_status"] == "ok"
    assert not staged.exists()
    assert "avg_win / abs(avg_loss)" in report.read_text(encoding="utf-8")
    assert cli(*local, "--prepare")["agy_status"] == "existing"
    monkeypatch.setattr(review, "RENDER_VERSION", review.RENDER_VERSION + 1)
    assert cli(*local, "--prepare")["agy_status"] == "prepared"


def test_rejects_incomplete_analysis_marker_without_rewriting(tmp_path):
    report = tmp_path / "review.md"
    content = SOURCE + review.BEGIN
    report.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="标记异常"):
        review.generate(report, requester="USER")
    assert report.read_text(encoding="utf-8") == content


def test_normalizes_adjacent_markdown_tables_and_renders_structured_layout(tmp_path, monkeypatch):
    rich_source = """# 最近 2 个交易日交易复盘（运行日 2026-12-15，Asia/Shanghai）

## 本次范围与数据来源
- [事实] 本期窗口（最近 2 个A股交易日）：2026-12-14 ~ 2026-12-15
- [事实] 上期对照窗口（上一组 2 个A股交易日）：2026-12-10 ~ 2026-12-11

## 数据新鲜度检查
- [事实] 最近成交日期（biz_date max）：2026-12-15
- [事实] 最近导入时间 imported_at（max）：2026-12-15 14:20:09

## 交易事实摘要
| 窗口 | 原始流水行数 | 合并动作数 | 买入动作数 | 卖出动作数 | 买入金额 | 卖出金额 | 交易费用 | 净现金流(近似) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 本期 2026-12-14~2026-12-15 | 10 | 6 | 2 | 4 | 60,420.00 | 108,560.00 | 45.53 | 48,094.47 |

## 按交易日拆分节奏
- 2026-12-14：测试明细

## 核心指标变化趋势
### 当前 2 个交易日日度趋势表
| 交易日 | 合并动作数 | 当日闭环盈亏(近似) |
| --- | --- | --- |
| 2026-12-15 | 2 | -2,905.50 |

### 本期 vs 上期 环比表
| 指标 | 本期(2日) | 上期(2日) | 变化量 | 方向 | 需要关注的解释 |
| --- | --- | --- | --- | --- | --- |
| 成交笔数(合并动作) | 6.00 | 11.00 | -5.00 | 下降 | |
| 净现金流(近似) | 48,094.47 | 9,393.36 | 38,701.11 | 上升 | |
| 交易费用 | 45.53 | 114.72 | -69.19 | 下降 | |
| 近似已实现净盈亏 | -2,949.97 | -211.90 | -2,738.07 | 下降 | |
| 胜率(按卖出笔) | 0.0000 | 0.7500 | -0.7500 | 下降 | |
| 未闭环线索数 | 1.00 | 4.00 | -3.00 | 下降 | |
| 同日快进快出次数(按卖出笔) | 0.0000 | 1.00 | -1.00 | 下降 | |
| 隔日快进快出次数(按卖出笔) | 3.00 | 2.00 | 1.00 | 上升 | |
| thesis_id 覆盖率(按流水行) | 0.9000 | 0.9474 | -0.0474 | 下降 | |
| 需核查 thesis_review 的闭环交易数(启发式) | 2.00 | 4.00 | -2.00 | 下降 | |

## 收益集中度与风险点
| 指标 | 值 | 说明 |
| --- | --- | --- |
| 同日切仓日数(启发式) | 1 | 同日既买又卖且股票集合不同 |

### 同日切仓日明细(启发式)
- 2026-12-14：卖出 000001；买入 000002

## 是否优先卖出最弱个股
- [判断] 无前视弱势代理说明。
| 卖出时间 | 卖出标的 | 代理结论 |
| --- | --- | --- |
| 2026-12-15 - | 000001 示例A | 无法判断：前一交易日快照缺失/不完整 |

## 值得重点复盘的 3-6 个问题
- [判断] 2026-12-15 000002 已闭环盈亏(近似)-1,913.00：对应 thesis_id=70；是否与 thesis 的 failure_condition / planned_position_pct 一致？

## 交易思路对照
| thesis_id | 本期相关流水笔数 | 相关股票 | trade_mode | sector | planned_position_pct | failure_condition | status |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 70 | 2 | 000002 | sentiment_relay | 科技 | 0.184 | 有效跌破5日均线 | closed |

## 持仓失效自查清单（需人工核对）
- [判断] 请逐条人工核对。
| 思路# | 股票 | 失效条件 |
| --- | --- | --- |
| #69 | 000001 示例A | 跌破5日均线 |

## 纪律执行回顾
### 未复盘（已平仓缺 thesis_review）
| 思路# | 股票 | 平仓日 | 失效条件 |
| --- | --- | --- | --- |
| #70 | 000002 示例B | 2026-12-15 | 有效跌破5日均线 |
- [判断] 上述已平仓交易尚未复盘，建议补 `python3 main.py db thesis-review`。

### 复盘标记偏离/未执行/低分
| 思路# | 股票 | 执行情况 | exit_trigger | 纪律分 | 已实现盈亏 | 教训 |
| --- | --- | --- | --- | --- | --- | --- |
| #67 | 000003 示例C | 偏离 | discretionary | - | - | 提前主观卖出 |

## 额外自定义章节
- 保留不丢失内容

<!-- tzzb-trade-review:start -->
## 投资账本区间对照（本地）

- 来源为同花顺投资账本授权账户的区间汇总。
- 本期 2026-12-14 至 2026-12-15 · 来源失败，账本指标待核
- 上期 2026-12-10 至 2026-12-11 · 来源失败，账本指标待核
<!-- tzzb-trade-review:end -->
"""
    report = tmp_path / "2026-12-15-four-trading-day-review.md"
    report.write_text(rich_source, encoding="utf-8")
    monkeypatch.setattr(
        review,
        "run_agy",
        lambda facts: (json.dumps({"analysis": FINDINGS, "html": TEMPLATE}), "gemini-4-neon-high"),
    )
    assert review.generate(report, requester="USER") == ("ok", "gemini-4-neon-high")
    html = report.with_suffix(".html").read_text(encoding="utf-8")
    # All three previously broken tables render as proper HTML tables, never raw pipe text or swallowed bullets.
    assert "| --- |" not in html
    assert "<td>- [判断]" not in html
    assert "<td>#69</td>" in html and "<td>#70</td>" in html
    assert "上述已平仓交易尚未复盘" in html
    # Human-readable Chinese cards: stock names, failure condition, formatted %, and no raw DB jargon.
    expanded, _, folded = html.partition('class="fold-group-title"')
    assert "示例B（000002）" in expanded
    assert "有效跌破5日均线" in expanded and "18.4%" in expanded and "尚未补复盘" in expanded
    assert "主观决定" in expanded and "情绪接力" in expanded
    for raw_jargon in ("failure_condition", "planned_position_pct", "thesis_id=", "discretionary", "sentiment_relay", "exit_trigger"):
        assert raw_jargon not in html
    # Problem-first hierarchy: expanded core has 4 KPI cards + 3 problem-focused modules + same-day switch callout,
    # while bulky 19-row comparison table & technical metadata are cleanly folded in <details>.
    assert expanded.count('class="kpi-card"') == 4
    assert "① 本期暴露的问题" in expanded
    assert "同日切仓记录" in expanded and "示例A（000001）" in expanded and "示例B（000002）" in expanded
    assert "② 纪律偏离与待补复盘" in expanded
    assert "③ 在手失效线与两日成交回放" in expanded
    assert "投资账本区间盈亏" in expanded and "待核" in expanded
    assert "核心指标环比明细（19 项）" in folded and "核心指标环比明细（19 项）" not in expanded
    assert "是否优先卖出最弱个股" in folded
    assert "额外自定义章节" in expanded and "保留不丢失内容" in expanded
    assert 'class="table-wrap"' in html
    assert 'class="badge dir-up"' in html and 'class="badge dir-down"' in html
    assert 'class="tag tag-fact"' in html and 'class="tag tag-judge"' in html
    # Offline CSP safety invariants preserved.
    assert "<script" not in html and "<img" not in html and "href=" not in html
