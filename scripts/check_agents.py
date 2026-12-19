"""只读核对当前快照的协作入口、技能、规则和可选的运行目录。仅使用标准库。"""
from __future__ import annotations

import argparse
import os
import re
import tomllib
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
LEGACY = re.compile(r"(?<![\w/-])python3?\s+(?:-B\s+)?(?:\S*/tradeSystem/)?(?:main\.py\b|(?:scripts|\.agents)/\S+?\.py\b|-m pytest\b)")
LINK = re.compile(r"\]\(([^\s)#?]*)(?:\?[^#)]*)?(?:#([^)]*))?\)")
OLD_REVIEW = re.compile(r"Codex MCP|/code-review\b|adversarial-review|codex-reply|双路并行审查", re.I)


def raise_error(error):
    raise error


def read_rules(root: Path, issues: list[str]) -> dict[str, str]:
    """只收集规则、使用说明和技能界面元数据。忽略运行脚本、数据和生成的报告。"""
    files = [root / "AGENTS.md", root / "CLAUDE.md"]
    for folder in (root / ".agents", root / ".cursor/agent-context"):
        if folder.is_symlink() or folder.resolve() != folder:
            issues.append(f"{folder.relative_to(root)} 不应跨工作树引用")
            continue
        for path, dirs, names in os.walk(folder, onerror=raise_error):
            current = Path(path)
            for child in dirs:
                subdir = current / child
                if subdir.is_symlink():
                    issues.append(f"{subdir.relative_to(root)} 不应跨目录引用")
                elif current == root / ".agents/skills" and not (subdir / "SKILL.md").is_file():
                    issues.append(f"{child} 技能缺少 SKILL.md")
            files.extend(current / n for n in names if n.endswith(".md") or n == "openai.yaml")
    docs = {}
    for file in sorted(files):
        name = file.relative_to(root).as_posix()
        if file.is_symlink() or not file.is_file():
            issues.append(f"{name} 缺失或不是普通文件")
            continue
        docs[name] = file.read_bytes().decode("utf-8")
    return docs


def prose(body):
    """保留正文行号，围栏内示例不当作导入、标题或导航。"""
    marker = None
    lines = []
    for line in body.splitlines():
        start = line.lstrip()[:3]
        if start in ("```", "~~~"):
            if not marker:
                marker = start
            elif start == marker:
                marker = None
            lines.append("")
        else:
            lines.append("" if marker else line)
    return "\n".join(lines)


def heading_ids(target):
    """核对仓库文档使用的井号标题，不访问外部链接。"""
    titles = re.findall(r"^#{1,6} +(.+)$", prose(target.read_text(encoding="utf-8")), re.M)
    return {re.sub(r"[^\w -]", "", title.strip()).lower().replace(" ", "-") for title in titles}


def check_documents(root, docs, issues):
    anchors = {}
    for name, body in docs.items():
        if not name.endswith(".md"):
            continue
        for n, line in enumerate(body.splitlines(), 1):
            at = f"{name}:{n}"
            if LEGACY.search(line):
                issues.append(f"{at} 旧命令，请用 scripts/project-python")
            if OLD_REVIEW.search(line):
                issues.append(f"{at} 旧审查要求")
        for n, line in enumerate(prose(body).splitlines(), 1):
            at = f"{name}:{n}"
            for ref, fragment in LINK.findall(line):
                if re.match(r"^[a-z]+:|^//", ref, re.I):
                    continue
                path = Path(unquote(ref))
                if path.is_absolute():
                    issues.append(f"{at} 本机绝对路径")
                    continue
                target = (root / name).parent / path if ref else root / name
                if not target.resolve().is_relative_to(root):
                    issues.append(f"{at} 链接越界")
                elif not target.exists():
                    issues.append(f"{at} 缺少 {ref}")
                elif fragment and target.suffix == ".md" and target.is_file():
                    if target not in anchors:
                        anchors[target] = heading_ids(target)
                    if unquote(fragment).lower() not in anchors[target]:
                        issues.append(f"{at} 缺少标题 {ref}#{fragment}")


def check_entries(root, docs, issues, notes):
    agents = docs.get("AGENTS.md", "")
    if len(agents.encode()) > 15_000:
        notes.append("AGENTS.md 超过 15 KB，建议拆出专项细节")
    agents = prose(agents)
    if prose(docs.get("CLAUDE.md", "")).splitlines().count("@AGENTS.md") != 1:
        issues.append("CLAUDE.md 应只导入一次 @AGENTS.md")
    if "会话内独立审查" not in prose(docs.get(".agents/rules/post-dev-review.md", "")):
        issues.append("缺少会话内独立审查规则")
    skills = sorted(Path(p).parts[2] for p in docs if re.fullmatch(r"\.agents/skills/[^/]+/SKILL\.md", p))
    index = prose(docs.get(".agents/skills/INDEX.md", ""))
    root_rows = re.findall(r"^\| *([^|\n]+?) *\| *(\.agents/skills/[^|\n]+?) *\|", agents, re.M)
    index_rows = re.findall(r"^\| *\[([^]]+)\]\(([^)]+/SKILL\.md)\) *\|", index, re.M)
    for name, rows, prefix in [("AGENTS.md", root_rows, ".agents/skills/"), ("INDEX.md", index_rows, "")]:
        expected = [(skill, f"{prefix}{skill}/SKILL.md") for skill in skills]
        if not skills or sorted(rows) != expected:
            diff = [label for label, path in set(rows + expected)
                    if rows.count((label, path)) != expected.count((label, path))]
            issues.append(f"{name} 技能清单错配、遗漏或重复 {' '.join(sorted(set(diff)))}")
    for skill in skills:
        content = docs[f".agents/skills/{skill}/SKILL.md"]
        header = re.match(r"\A---\r?\n(.*?)^---[ \t]*\r?$", content, re.M | re.S)
        names = re.findall(r"^name:[ \t]*(.*)$", header[1], re.M) if header else []
        if [n.strip().strip("'\"") for n in names] != [skill]:
            issues.append(f"{skill} 技能头缺失或名称与目录不一致")
        ui = docs.get(f".agents/skills/{skill}/agents/openai.yaml")
        if ui is not None:
            keys = ("display_name", "short_description", "default_prompt")
            fields = dict(re.findall(r"^ +(\w+): +(.+)$", ui, re.M))
            prompt = fields.get("default_prompt", "")
            if not all(fields.get(k, "").strip(" '\"") for k in keys) or not re.search(
                    rf"\${re.escape(skill)}(?![A-Za-z0-9_-])", prompt):
                issues.append(f"{skill} 界面元数据字段或技能引用缺失")
    rules = sorted(Path(p).stem for p in docs if re.fullmatch(r"\.agents/rules/[^/]+\.md", p))
    if not rules or sorted(re.findall(r"^\|\s*`([\w-]+)\.md`\s*\|", agents, re.M)) != rules:
        issues.append("AGENTS.md 规则清单与 .agents/rules 不一致")
    for client, ext in ((".claude", ".md"), (".cursor", ".mdc")):
        shell = root / client
        links = {shell / "skills": root / ".agents/skills"}
        for name in rules:
            links[shell / "rules" / (name + ext)] = root / ".agents/rules" / (name + ".md")
        for link, target in links.items():
            if not link.is_symlink() or link.resolve() != target or not target.exists():
                issues.append(f"{link.relative_to(root)} 软链接缺失或错指")
        for extra in (shell / "rules").glob("*" + ext):
            if extra not in links:
                issues.append(f"{extra.relative_to(root)} 多余规则")
    return len(skills), len(rules)


def inspect_tree(root, label, findings, notices):
    issues, notes = [], []
    docs = read_rules(root, issues)
    check_documents(root, docs, issues)
    skills, rules = check_entries(root, docs, issues, notes)
    size = len(docs.get("AGENTS.md", "").encode())
    print(f"[{label}] 入口 {size} 字节，{len(docs)} 份文件，{skills} 项技能，{rules} 条规则，{len(issues)} 项异常")
    findings.extend(f"{label} {m}" for m in issues)
    notices.extend(f"{label} {m}" for m in notes)
    return docs


def check_automations(directory, runtime, notes, gaps):
    """仅统计明确引用本项目的启用配置，禁止打印原文。"""
    active = total = 0
    project = re.compile(re.escape(str(runtime)) + r"(?![a-zA-Z0-9_.-])")
    for path in sorted(directory.glob("*/automation.toml")):
        try:
            if path.is_symlink() or path.parent.is_symlink():
                raise ValueError
            task = tomllib.loads(path.read_text(encoding="utf-8"))
            if task["status"] != "ACTIVE":
                continue
            prompt = task["prompt"]
            if not isinstance(prompt, str):
                raise ValueError
            if not project.search(prompt) and str(runtime) not in (task.get("cwds") or []):
                continue
            active += 1
            count = len(LEGACY.findall(prompt))
            if count:
                notes.append(f"自动化 {path.parent.name} 旧命令 {count} 处，仅核对示例")
                total += count
        except (KeyError, OSError, ValueError, TypeError):
            gaps.append("有自动化配置无法读取或解析")
    if not active:
        gaps.append("未读到明确引用运行目录的启用配置")
    print(f"[自动化] 本项目启用配置 {active} 项，旧命令 {total} 处")


def main(argv=None, *, root=ROOT):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, help="对照运行目录，不切换分支")
    parser.add_argument("--automations-dir", type=Path, help="配合 --runtime 核对旧命令")
    args = parser.parse_args(argv)
    if args.automations_dir and not args.runtime:
        parser.error("--automations-dir 需要 --runtime")
    issues, notes, gaps = [], [], []
    try:
        root = root.resolve(strict=True)
        docs = inspect_tree(root, "当前快照", issues, notes)
        if args.runtime:
            runtime = args.runtime.resolve(strict=True)
            if runtime == root or not (runtime / "AGENTS.md").is_file():
                gaps.append("需要独立且包含 AGENTS.md 的运行目录")
            else:
                live = inspect_tree(runtime, "运行目录", issues, notes)
                for name in sorted(docs.keys() | live.keys()):
                    if docs.get(name) != live.get(name):
                        reason = "内容不同"
                        if name not in docs:
                            reason = "仅运行目录有"
                        elif name not in live:
                            reason = "运行目录缺失"
                        issues.append(f"{reason} {name}")
                if args.automations_dir:
                    check_automations(args.automations_dir, runtime, notes, gaps)
    except (OSError, UnicodeError, RuntimeError) as exc:
        gaps.append(f"文件读取或路径核验中断（{type(exc).__name__}）")
    for label, messages in [("提示", notes), ("异常", issues), ("未核验", gaps)]:
        for message in messages:
            print(f"[{label}] {message}")
    print(f"[汇总] 异常 {len(issues)}，未核验 {len(gaps)}，提示 {len(notes)}")
    return 1 if gaps else 2 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
