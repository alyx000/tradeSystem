"""离线协作检查的临时仓库，不读取用户目录或触发任务。"""
import shutil

import pytest

import check_agents


def put(root, name, content):
    file = root / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(content, encoding="utf-8")
    return file


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "snapshot"
    put(root, "AGENTS.md", """| demo | .agents/skills/demo/SKILL.md | 示例 |
| `post-dev-review.md` | [审查](.agents/rules/post-dev-review.md) |
""")
    put(root, "CLAUDE.md", "@AGENTS.md\n")
    put(root, ".agents/skills/INDEX.md", "| [demo](demo/SKILL.md) | 示例 |\n")
    put(root, ".agents/skills/demo/SKILL.md", "---\nname: demo\n---\n# 示例\n[示例](#示例)\n")
    put(root, ".agents/rules/post-dev-review.md", "高风险改动由 1 名会话内独立审查者只读核对。\n")
    put(root, ".agents/topics/example.md", "[入口](../../AGENTS.md)\n")
    put(root, ".cursor/agent-context/10-agent-collaboration.md", "见[入口](../../AGENTS.md)。")
    for client, ext in ((".cursor", "mdc"), (".claude", "md")):
        (root / client / "rules").mkdir(parents=True)
        (root / client / "skills").symlink_to("../.agents/skills")
        (root / client / "rules" / f"post-dev-review.{ext}").symlink_to(
            "../../.agents/rules/post-dev-review.md")
    return root


def mirror(repo):
    return shutil.copytree(repo, repo.parent / "live", symlinks=True)


def test_clean_and_no_writes(repo, capsys):
    runtime = mirror(repo)
    put(runtime, "data/trade.db", "不检查业务目录")
    before = {p: p.stat().st_mtime_ns for p in repo.parent.rglob("*")}
    assert check_agents.main(["--runtime", str(runtime)], root=repo) == 0
    assert "运行目录" in capsys.readouterr().out
    assert {p: p.stat().st_mtime_ns for p in repo.parent.rglob("*")} == before


@pytest.mark.parametrize(("path", "value", "message"), [
    ("CLAUDE.md", "旧版", "导入"),
    ("AGENTS.md", "表格丢失", "技能"),
    (".agents/skills/INDEX.md", "[旧](demo/references/gone.md)", "gone.md"),
    (".agents/skills/INDEX.md", "| [demo](demo/SKILL.md) |\n" * 2, "技能"),
    (".agents/skills/demo/SKILL.md", "---\nname: other\n---", "名称"),
    (".agents/rules/post-dev-review.md", "例行自检", "独立审查"),
    (".cursor/agent-context/10-agent-collaboration.md", "高风险跑 /code-review", "旧审查"),
    (".agents/topics/example.md", "python3 -B scripts/main.py pre", "旧命令"),
    (".agents/topics/example.md", "[跳转](/Users/someone/repo/AGENTS.md)", "绝对路径"),
    (".agents/topics/example.md", "[跳转](../../../outside.md)", "越界"),
])
def test_static_regressions(repo, capsys, path, value, message):
    put(repo, path, value)
    assert check_agents.main([], root=repo) == 2
    assert message in capsys.readouterr().out


def test_non_links_and_size_notice(repo, capsys):
    put(repo, ".agents/topics/example.md", "```\n[代码](unknown)\n```\n[外部](https://example.org)\n")
    with (repo / "AGENTS.md").open("a") as dest:
        dest.write("示" * 5000)
    assert check_agents.main([], root=repo) == 0
    assert "15 KB" in capsys.readouterr().out


def test_bad_links_and_rule_set(repo, capsys):
    (repo / ".claude/skills").unlink()
    (repo / ".cursor/rules/post-dev-review.mdc").unlink()
    put(repo, ".cursor/rules/old.mdc", "过时")
    assert check_agents.main([], root=repo) == 2
    output = capsys.readouterr().out
    assert ".claude/skills" in output and "post-dev-review.mdc" in output and "old.mdc" in output


def test_compare_add_remove_edit_and_runtime_only_symlink_drift(repo, capsys):
    runtime = mirror(repo)
    (runtime / ".agents/topics/example.md").unlink()
    put(runtime, ".agents/topics/extra.md", "不可输出的内容")
    put(runtime, ".cursor/agent-context/10-agent-collaboration.md", "不可输出的内容")
    (runtime / ".claude/skills").unlink()
    assert check_agents.main(["--runtime", str(runtime)], root=repo) == 2
    out = capsys.readouterr().out
    for path in ("example.md", "extra.md", "10-agent-collaboration.md", ".claude/skills"):
        assert path in out
    assert "不可输出" not in out


def test_missing_evidence_is_not_a_pass(repo, capsys):
    for path in (repo, repo / "absent"):
        assert check_agents.main(["--runtime", str(path)], root=repo) == 1
        assert "未核验" in capsys.readouterr().out


def test_only_count_active_project_examples(repo, capsys):
    runtime = mirror(repo)
    configs = repo.parent / "automations"
    args = ["--runtime", str(runtime), "--automations-dir", str(configs)]
    assert check_agents.main(args, root=repo) == 1
    for name, status, project in [("active", "ACTIVE", runtime), ("paused", "PAUSED", runtime),
                                  ("other", "ACTIVE", "other")]:
        put(configs, name + "/automation.toml", f'status="{status}"\nprompt="{project} python3 scripts/main.py pre 私有内容"\n')
    assert check_agents.main(args, root=repo) == 0
    out = capsys.readouterr().out
    assert "旧命令 1 处" in out and "私有内容" not in out and "paused" not in out
    put(configs, "broken/automation.toml", 'prompt="私有内容')
    assert check_agents.main(args, root=repo) == 1
    assert "私有内容" not in capsys.readouterr().out


def test_does_not_read_symlinked_documents_outside_tree(repo, capsys):
    target = put(repo.parent, "outside", "私有内容")
    (repo / ".agents/topics/link.md").symlink_to(target)
    assert check_agents.main([], root=repo) == 2
    out = capsys.readouterr().out
    assert "link.md" in out and "私有内容" not in out


def test_project_commands_and_link_anchors(repo, capsys):
    put(repo, ".agents/topics/example.md",
        "# 今日 说明\n[此页](#今日-说明)\nscripts/project-python -B scripts/main.py pre\n")
    assert check_agents.main([], root=repo) == 0
    put(repo, ".agents/topics/ref.md", "[跳转](example.md#旧标题)")
    assert check_agents.main([], root=repo) == 2
    assert "旧标题" in capsys.readouterr().out


def test_symlinked_rule_folder_is_reported(repo, capsys):
    folder = repo / ".agents/topics"
    folder.rename(repo.parent / "outside")
    folder.symlink_to(repo.parent / "outside")
    assert check_agents.main([], root=repo) == 2
    assert "topics" in capsys.readouterr().out


def test_distinguish_orphan_and_incomplete_skill(repo, capsys):
    put(repo, ".agents/skills/orphan/references/example.md", "无入口")
    assert check_agents.main([], root=repo) == 2
    assert "orphan" in capsys.readouterr().out


def test_root_read_failure_does_not_leak_content(repo, capsys):
    (repo / "AGENTS.md").write_bytes(b"\xff")
    assert check_agents.main([], root=repo) == 1
    assert "未核验" in capsys.readouterr().out


def test_wrong_tree_commands_and_inactive_tasks_not_counted(repo, capsys):
    runtime = mirror(repo)
    configs = repo.parent / "automations"
    put(configs, "active/automation.toml", f'status="ACTIVE"\ncwds=["{runtime}"]\nprompt="scripts/project-python scripts/main.py pre"')
    put(configs, "another/automation.toml", f'status="ACTIVE"\nprompt="{runtime}-other python3 scripts/main.py pre"')
    assert check_agents.main(["--runtime", str(runtime), "--automations-dir", str(configs)], root=repo) == 0
    out = capsys.readouterr().out
    assert "启用配置 1 项" in out and "旧命令 0 处" in out


@pytest.mark.parametrize(("name", "text", "issue"), [
    ("CLAUDE.md", "```\n@AGENTS.md\n```", "导入"),
    (".agents/skills/demo/SKILL.md", "name: demo\n", "名称"),
    (".agents/skills/demo/SKILL.md", "---\nname: demo\n", "名称"),
    (".agents/skills/demo/SKILL.md", "---\nname: demo\nname: x\n---", "名称"),
    (".agents/skills/demo/agents/openai.yaml",
     'interface:\n  display_name: 示例\n  short_description: 示例\n  default_prompt: "$demo-other"', "元数据"),
])
def test_entry_validation_in_memory(repo, name, text, issue):
    issues = []
    docs = check_agents.read_rules(repo, issues)
    docs[name] = text
    check_agents.check_entries(repo, docs, issues, [])
    assert any(issue in problem for problem in issues)


@pytest.mark.parametrize(("name", "extra"), [
    ("AGENTS.md", "| missing | .agents/skills/wrong/SKILL.md | 已失效 |"),
    ("AGENTS.md", "| demo | .agents/skills/demo/old.md | 已失效 |"),
    (".agents/skills/INDEX.md", "| [wrong](demo/SKILL.md) | 错配 |"),
])
def test_mismatched_extra_row(repo, name, extra, capsys):
    with (repo / name).open("a") as dest:
        dest.write(extra + "\n")
    assert check_agents.main([], root=repo) == 2
    assert "技能" in capsys.readouterr().out
