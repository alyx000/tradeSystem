"""在临时项目里只模拟解释器选择。生产调度和研究环境不能互相替换。"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.fixture
def project(tmp_path):
    root = tmp_path.resolve() / "主项目 with spaces"
    repo = Path(__file__).resolve().parents[3]
    scripts = root / "scripts"
    (scripts / "backtest").mkdir(parents=True)
    shutil.copy2(repo / "scripts/project-python", scripts)
    (scripts / "backtest/requirements.txt").write_text("extra\n")
    (scripts / "requirements.txt").write_text("base\n")
    runtime = root / ".runtime/python"
    (runtime / "current").parent.mkdir(parents=True)
    (runtime / "current").symlink_to("standard")
    for version in ("standard", "backtest"):
        env = runtime / version
        (env / "bin").mkdir(parents=True)
        (env / ".requirements-sha256").write_text("verified\n")
        (env / "requirements.txt").write_text("base\n")
        (env / "pyvenv.cfg").write_text("home = /test\n")
        launcher = env / "bin/python"
        launcher.write_text(
            "#!/bin/sh\n"
            "set -eu\n"
            "if printenv PYTHONPATH >/dev/null || printenv PYTHONHOME >/dev/null; then exit 65; fi\n"
            'printf \'%s\\n\' "$VIRTUAL_ENV" "$@"\n'
        )
        launcher.chmod(0o700)
    (runtime / "backtest/research-requirements.txt").write_text("extra\n")
    return root


def call(project, *args, cwd=None):
    return subprocess.run(
        [project / "scripts/project-python", *args],
        cwd=cwd or project,
        env={**os.environ, "PYTHONPATH": "forbidden", "PYTHONHOME": "forbidden"},
        text=True,
        capture_output=True,
        check=False,
        timeout=5,
    )


@pytest.mark.parametrize(
    "args",
    [
        ["scripts/main.py", "backtest", "run", "--input-by", "USER"],
        ["-B", "scripts/main.py", "backtest", "optimize", "--config", "-"],
        ["-B", "scripts/main.py", "backtest", "list", "--runs"],
        ["scripts/tools/backtest_workbench.py", "--port", "8765"],
        ["-B", "scripts/tools/backtest_verify.py"],
    ],
)
def test_only_research_commands_use_the_project_research_environment(project, args):
    result = call(project, *args)
    assert result.returncode == 0
    assert result.stdout.splitlines() == [
        str(project / ".runtime/python/backtest"),
        *args,
    ]


@pytest.mark.parametrize(
    "args",
    [
        [
            "-B",
            "scripts/main.py",
            "backtest",
            "scorecard",
            "--input-by",
            "launchd",
            "--no-push",
        ],
        ["scripts/main.py", "no-new-low", "daily"],
        ["scripts/main.py", "post"],
        ["-I", "-B", "scripts/automations/scorecard_dingtalk.py"],
        ["-I", "-B", "deploy/launchd/scorecard_after_close.py"],
        ["scripts/tools/course_models.py", "backtest", "run"],
        ["scripts/tools/backtest_benchmark.py"],
        ["scripts/tools/backtest_cache_benchmark.py"],
        ["scripts/tools/backtest_audit.py"],
        ["-m", "pytest"],
        [],
        ["-c", "print(1)"],
    ],
)
def test_daily_commands_never_enter_research_env_even_if_stale(project, args):
    (project / ".runtime/python/backtest/.requirements-sha256").write_text("wrong")
    result = call(project, *args)
    assert result.returncode == 0
    assert result.stdout.splitlines() == [
        str(project / ".runtime/python/standard"),
        *args,
    ]


@pytest.mark.parametrize(
    "bad",
    ["base", "stale", "extra", "python", "symlink", "config", "config_link", "removed"],
)
def test_uninstalled_uses_existing_runtime_but_broken_install_fails_closed(
    project, bad
):
    env = project / ".runtime/python/backtest"
    if bad == "base":
        (env / ".requirements-sha256").write_text("other")
    elif bad == "stale":
        (project / "scripts/requirements.txt").write_text("new")
    elif bad in {"config", "config_link"}:
        (env / "pyvenv.cfg").unlink()
        if bad == "config_link":
            (env / "pyvenv.cfg").symlink_to(env.parent / "standard/pyvenv.cfg")
    elif bad == "extra":
        (env / "research-requirements.txt").write_text("other")
    elif bad == "python":
        (env / "bin/python").chmod(0o600)
    elif bad == "symlink":
        env.symlink_to(env.rename(env.parent / "elsewhere"), target_is_directory=True)
    else:
        env.rename(env.parent / "off")
    result = call(project, "scripts/main.py", "backtest", "run")
    if bad == "removed":
        assert result.returncode == 0 and "standard" in result.stdout
    else:
        assert result.returncode != 0 and not result.stdout and "回测" in result.stderr


def test_relative_script_in_another_directory_never_selects_research(project, tmp_path):
    foreign = tmp_path / "other"
    foreign.mkdir()
    entry = "scripts/main.py"
    a = call(project, entry, "backtest", "run", cwd=foreign)
    b = call(project, "-B", str(project / entry), "backtest", "run", cwd=foreign)
    assert a.returncode == b.returncode == 0
    assert a.stdout.splitlines()[0] == str(project / ".runtime/python/standard")
    assert b.stdout.splitlines()[0] == str(project / ".runtime/python/backtest")
