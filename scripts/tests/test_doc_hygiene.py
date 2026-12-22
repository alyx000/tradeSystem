"""文档与 Prompt 卫生门禁测试。

防止再次出现“按日期倒序叠补丁”“跨入口整段复制导致语义漂移”“本机绝对路径链接”
及入口文档失控膨胀等问题，将原本依赖人工/维护 Skill 巡检的约束固化为自动化单测。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
AGENTS_SKILLS = REPO_ROOT / ".agents" / "skills"
AGENTS_RULES = REPO_ROOT / ".agents" / "rules"
AGENTS_TOPICS = REPO_ROOT / ".agents" / "topics"
AGENT_CONTEXT = REPO_ROOT / ".cursor" / "agent-context"

# 禁止在现行文档中出现的“补丁覆盖旧描述”反模式短语
OVERRIDE_PATCH_PATTERNS = (
    "优先于下方",
    "优先于下文",
    "优先于旧",
    "覆盖旧的",
    "覆盖下文",
    "取代下方",
    "取代此前",
    "下方历史说明",
    "下文旧",
    "下方旧",
)

# 独立成段的日期补丁开头（含列表项或标题前缀）或括号日期后缀标题
# 例："2026-11-17 ..."、"- 2026-10-26 历史掉期补缺：..."、"### 2026-09-29 ..."、"## 某节（2026-10-30）"
DATE_PATCH_LINE_RE = re.compile(
    r"^(?:[-*+]\s+|#{1,4}\s+)?202\d-\d{2}-\d{2}[：:\s（(]"
)
DATE_PATCH_HEADING_RE = re.compile(r"^#{1,4}\s+.*[（(]202\d-\d{2}-\d{2}[）)]\s*$")

# 本机绝对路径 Markdown 链接（如 [x](/Users/alyx/...)）
ABS_LOCAL_LINK_RE = re.compile(r"\]\(/Users/")

# Markdown 链接提取（排除图片与外部链接）
MD_LINK_RE = re.compile(r"(?<!!)\[[^\]]+\]\(([^)#]+)(?:#[^)]*)?\)")

# review_visuals.js 中注册面板的调用
VISUAL_PANEL_CALL_RE = re.compile(r"panel\(\s*'[^']+'\s*,\s*'([^']+)'\s*,")


def _active_docs() -> list[Path]:
    docs: list[Path] = [
        REPO_ROOT / "README.md",
        REPO_ROOT / "AGENTS.md",
        REPO_ROOT / "CLAUDE.md",
    ]
    docs.extend(sorted(AGENTS_SKILLS.rglob("*.md")))
    docs.extend(sorted(AGENTS_RULES.glob("*.md")))
    docs.extend(
        sorted(
            p
            for p in AGENTS_TOPICS.glob("*.md")
            if p.name != "price-history.md"
        )
    )
    docs.extend(
        sorted(
            p
            for p in AGENT_CONTEXT.glob("*.md")
            if p.name != "99-full-reference.md"
        )
    )
    return docs


def _strict_no_date_patch_docs() -> list[Path]:
    daily_review = AGENTS_SKILLS / "daily-review"
    market_tasks = AGENTS_SKILLS / "market-tasks"
    return [
        REPO_ROOT / "README.md",
        REPO_ROOT / "AGENTS.md",
        REPO_ROOT / "CLAUDE.md",
        daily_review / "SKILL.md",
        daily_review / "references" / "report-evidence.md",
        daily_review / "references" / "multi-agent-review.md",
        daily_review / "references" / "theme-feedback-display.md",
        daily_review / "references" / "sites-delivery.md",
        daily_review / "references" / "html-report-template" / "README.md",
        daily_review / "references" / "html-report-template" / "visuals.md",
        market_tasks / "SKILL.md",
        *sorted((market_tasks / "references").glob("*.md")),
    ]


def _is_stacked_date_patch_line(stripped: str) -> bool:
    return bool(
        DATE_PATCH_LINE_RE.match(stripped) or DATE_PATCH_HEADING_RE.match(stripped)
    )


@pytest.mark.parametrize(
    ("sample", "expected"),
    [
        ("2026-11-17 板块广度展示更正：...", True),
        ("### 2026-09-29 外汇趋势图假日修复", True),
        ("- 2026-10-26 历史掉期补缺：保存原文与 SHA", True),
        ("## 用户每日复盘默认模板（2026-10-30）", True),
        ("- 示例命令：`--date 2026-05-29`", False),
        ("2026-07 实测 Spearman≈0", False),
    ],
)
def test_date_patch_detector_regression_cases(sample: str, expected: bool) -> None:
    assert _is_stacked_date_patch_line(sample) is expected


def test_no_override_patch_phrases_in_active_docs() -> None:
    violations: list[str] = []
    for path in _active_docs():
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), 1):
            for phrase in OVERRIDE_PATCH_PATTERNS:
                if phrase in line:
                    rel = path.relative_to(REPO_ROOT)
                    violations.append(f"{rel}:{lineno} 命中反模式「{phrase}」")
    assert not violations, (
        "发现补丁覆盖式表述，请原地更新真源章节并删除旧描述：\n"
        + "\n".join(violations)
    )


def test_no_stacked_date_patch_blocks_in_core_docs() -> None:
    violations: list[str] = []
    for path in _strict_no_date_patch_docs():
        text = path.read_text(encoding="utf-8")
        in_code_block = False
        for lineno, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("```"):
                in_code_block = not in_code_block
                continue
            if in_code_block:
                continue
            if _is_stacked_date_patch_line(stripped):
                rel = path.relative_to(REPO_ROOT)
                violations.append(f"{rel}:{lineno}: {stripped[:80]}")
    assert not violations, (
        "发现按日期堆叠的补丁段落/标题，请合并到对应现行章节并删除日期前缀：\n"
        + "\n".join(violations)
    )


@pytest.mark.parametrize(
    ("rel_path", "max_bytes"),
    [
        ("AGENTS.md", 15_000),
        ("CLAUDE.md", 15_000),
        ("README.md", 25_000),
        (".agents/skills/daily-review/SKILL.md", 25_000),
    ],
)
def test_entry_doc_size_budgets(rel_path: str, max_bytes: int) -> None:
    path = REPO_ROOT / rel_path
    size = path.stat().st_size
    assert size <= max_bytes, (
        f"{rel_path} 当前 {size} bytes，超过上限 {max_bytes} bytes；"
        "请将专项细节下沉至对应附录或专题文档，避免入口膨胀"
    )


def test_no_machine_local_absolute_markdown_links() -> None:
    violations: list[str] = []
    for path in _active_docs():
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), 1):
            if ABS_LOCAL_LINK_RE.search(line):
                rel = path.relative_to(REPO_ROOT)
                violations.append(f"{rel}:{lineno}: {line.strip()[:100]}")
    assert not violations, (
        "发现指向 /Users/ 的本机绝对路径链接，请改用仓库相对路径：\n"
        + "\n".join(violations)
    )


def test_skill_tables_in_entry_docs_match_truth_source() -> None:
    expected = sorted(
        (f.parent.name, str(f.relative_to(REPO_ROOT)))
        for f in AGENTS_SKILLS.glob("*/SKILL.md")
    )
    assert expected, ".agents/skills/*/SKILL.md 为空"

    skill_row_re = re.compile(
        r"^\| ([\w-]+) \| (\.agents/skills/[^ ]+/SKILL\.md) \|",
        re.M,
    )
    agents_text = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    rows = sorted(skill_row_re.findall(agents_text))
    assert rows == expected, (
        f"AGENTS.md 技能表与 .agents/skills 真源不一致："
        f"entry={rows} expected={expected}"
    )

    claude_text = (REPO_ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    assert "@AGENTS.md" in claude_text, "CLAUDE.md 应导入 @AGENTS.md 作为共享真源"

    index_text = (AGENTS_SKILLS / "INDEX.md").read_text(encoding="utf-8")
    index_skills = sorted(
        re.findall(r"^\| \[([\w-]+)\]\(([\w-]+/SKILL\.md)\) \|", index_text, re.M)
    )
    expected_index = sorted((name, f"{name}/SKILL.md") for name, _ in expected)
    assert index_skills == expected_index, (
        f".agents/skills/INDEX.md 技能入口与真源不一致："
        f"index={index_skills} expected={expected_index}"
    )


@pytest.mark.parametrize(
    "rel_path",
    [
        "AGENTS.md",
        "CLAUDE.md",
        "README.md",
        ".agents/skills/INDEX.md",
        ".agents/skills/daily-review/SKILL.md",
        ".agents/skills/daily-review/references/report-evidence.md",
        ".agents/skills/daily-review/references/multi-agent-review.md",
        ".agents/skills/daily-review/references/html-report-template/README.md",
        ".agents/skills/daily-review/references/html-report-template/visuals.md",
    ],
)
def test_relative_markdown_links_exist(rel_path: str) -> None:
    doc = REPO_ROOT / rel_path
    text = doc.read_text(encoding="utf-8")
    missing: list[str] = []
    in_code_block = False
    for line in text.splitlines():
        if line.strip().startswith("```"):
            in_code_block = not in_code_block
            continue
        if in_code_block:
            continue
        for target in MD_LINK_RE.findall(line):
            target = target.strip()
            if not target or target.startswith(("http://", "https://", "mailto:")):
                continue
            resolved = (doc.parent / target).resolve()
            # 跳过运行时生成的 gitignored 产物路径（如 data/reports/...）
            try:
                rel_resolved = resolved.relative_to(REPO_ROOT.resolve())
            except ValueError:
                missing.append(f"{target}（越出仓库根）")
                continue
            if rel_resolved.parts and rel_resolved.parts[0] == "data":
                continue
            if not resolved.exists():
                missing.append(target)
    assert not missing, f"{rel_path} 存在失效相对链接：{missing}"


def test_daily_review_visual_panels_doc_matches_js_registry() -> None:
    template_dir = (
        AGENTS_SKILLS / "daily-review" / "references" / "html-report-template"
    )
    js_text = (template_dir / "review_visuals.js").read_text(encoding="utf-8")
    visuals_doc = (template_dir / "visuals.md").read_text(encoding="utf-8")

    js_panels = VISUAL_PANEL_CALL_RE.findall(js_text)
    assert js_panels, "未能从 review_visuals.js 解析出面板注册项"
    assert len(js_panels) == len(set(js_panels)), (
        f"review_visuals.js 面板 ID 重复：{js_panels}"
    )

    # 从「## 十五类图形与输入契约」表格提取面板 ID 列，做双向集合与唯一性校验
    table_section = re.search(
        r"^## .*图形与输入契约\s*$(.*?)(?=^## |\Z)",
        visuals_doc,
        re.M | re.S,
    )
    assert table_section is not None, "visuals.md 缺少「图形与输入契约」章节"
    table_panel_ids = re.findall(
        r"^\|\s*\d+\s*\|[^|]+\|\s*`([^`]+)`\s*\|",
        table_section.group(1),
        re.M,
    )
    assert table_panel_ids, "未能从 visuals.md 图形与输入契约表解析出面板 ID"
    assert len(table_panel_ids) == len(set(table_panel_ids)), (
        f"visuals.md 图形与输入契约表存在重复面板 ID：{table_panel_ids}"
    )

    js_set = set(js_panels)
    doc_set = set(table_panel_ids)
    assert doc_set == js_set, (
        "visuals.md 图形与输入契约表与 review_visuals.js 注册面板不一致："
        f"doc_only={sorted(doc_set - js_set)} js_only={sorted(js_set - doc_set)}"
    )
    assert f"{len(js_panels)} 类" in visuals_doc, (
        f"visuals.md 面板总数与 review_visuals.js 实际数量（{len(js_panels)}）不一致"
    )
