"""CI 自检，全部使用本地配置和模拟调度器。"""
import os
from pathlib import Path
import shlex
import subprocess
from unittest.mock import Mock

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
LAUNCHD = ROOT / "deploy/launchd"


def test_shell_and_embedded_report_syntax():
    # 只解析，不启动包装脚本或执行页面代码。
    paths = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "*.sh", ".githooks/pre-push", "scripts/project-python",
         "scripts/*.js", ".agents/*.js"], cwd=ROOT, text=True,
    ).split("\0")
    for path in filter(None, paths):
        command = ["node", "--check"] if path.endswith(".js") else ["bash", "-n"]
        subprocess.run([*command, ROOT / path], check=True)


@pytest.mark.parametrize("job", ["scripts-check", "web-check"])
def test_ci_runs_on_cross_tree_changes_with_dom_dependencies(job):
    workflow = ROOT / f".github/workflows/{job}.yml"
    config = yaml.load(workflow.read_text(), Loader=yaml.BaseLoader)
    # Web 用到 scripts/backtest 下的页面，pytest 用到 Web、技能、模板、配置和文档。
    for event in ("push", "pull_request"):
        assert event in config["on"]
        assert not ({"paths", "paths-ignore"} & set(config["on"][event] or {}))
    steps = config["jobs"][job]["steps"]
    commands = [(step.get("working-directory"), step.get("run")) for step in steps]
    check = "make check-scripts" if job == "scripts-check" else "make check-web"
    assert commands.index(("web", "npm ci --include=dev")) < commands.index((None, check))


def test_skill_sync_globs_are_editor_strings():
    path = ROOT / ".agents/rules/skills-sync.md"
    header = path.read_text().split("---", 2)[1]
    globs = yaml.safe_load(header)["globs"]
    assert isinstance(globs, str) and "scripts/main.py" in {item.strip() for item in globs.split(",")}


def runner_commands(name):
    text = (LAUNCHD / f"{name}-runner.sh").read_text().replace("\\\n", " ")
    return [shlex.split(line, comments=True) for line in text.splitlines()]


@pytest.mark.parametrize("name", ["board-break", "tail-scan", "trend-leader", "string-yang"])
def test_scheduled_model_runner_can_find_user_local_executable(name):
    exports = [arg for cmd in runner_commands(name) if cmd[:1] == ["export"]
               for arg in cmd[1:] if arg.startswith("PATH=")]
    assert exports and "$HOME/.local/bin" in exports[-1].removeprefix("PATH=").split(":")


@pytest.mark.parametrize(("runner", "subcommand"), [
    ("sector-correlation", "daily"),
    ("macro-flash", "run"),
])
def test_paused_notification_runners_cannot_push(runner, subcommand):
    arguments = [cmd[i + 3:] for cmd in runner_commands(runner) for i, arg in enumerate(cmd)
                 if arg.endswith("scripts/main.py") and cmd[i + 1:i + 3] == [runner, subcommand]]
    assert arguments and all("--no-push" in args and "--push" not in args for args in arguments)


def test_post_market_clock_matches_its_startup_message(monkeypatch):
    import main

    scheduler = Mock()
    log = Mock()
    monkeypatch.setattr("apscheduler.schedulers.blocking.BlockingScheduler", lambda **kw: scheduler)
    monkeypatch.setattr(main, "logger", log)
    main.cmd_schedule({})
    trigger, = [call.args[1] for call in scheduler.add_job.call_args_list
                if call.kwargs["id"] == "post_market"]
    fields = {field.name: str(field) for field in trigger.fields}
    assert (fields["day_of_week"], fields["hour"], fields["minute"]) == ("mon-fri", "20", "0")
    assert any("盘后" in args[0] and "20:00" in args[0] for args, _ in log.info.call_args_list)


def test_private_env_paths_ignored_even_in_clean_clone(tmp_path):
    # 不读取任何真实 .env 或依赖开发者的全局忽略规则。
    (tmp_path / ".gitignore").write_bytes((ROOT / ".gitignore").read_bytes())
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, env=env, check=True)
    command = ["git", "-c", "core.excludesFile=/dev/null", "check-ignore", "--no-index"]
    private = [".env", "scripts/.env", "config/local.env"]
    result = subprocess.run([*command, *private, "scripts/.env.example"],
                            cwd=tmp_path, env=env, capture_output=True, text=True, check=True)
    assert result.stdout.splitlines() == private
