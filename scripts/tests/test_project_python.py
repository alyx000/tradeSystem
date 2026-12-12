"""项目解释器的选择、安装失败恢复及调度接线。"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

import bootstrap_python as installer


ROOT = Path(__file__).resolve().parents[2]
MINOR = f"{sys.version_info.major}.{sys.version_info.minor}"


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "项目 with spaces"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(ROOT / "scripts/project-python", scripts)
    shutil.copy2(ROOT / "scripts/bootstrap_python.py", scripts)
    (root / ".python-version").write_text(MINOR)
    requirements = scripts / "requirements.txt"
    requirements.write_text("# 测试环境只需标准库\n")
    monkeypatch.setattr(installer, "ROOT", root)
    monkeypatch.setattr(installer, "RUNTIME", root / ".runtime/python")
    monkeypatch.setattr(installer, "REQUIREMENTS", requirements)
    monkeypatch.setattr(installer, "SMOKE", "import sqlite3, ssl")
    monkeypatch.setenv("PIP_NO_INDEX", "1")
    monkeypatch.setenv("PIP_FIND_LINKS", "")
    monkeypatch.setenv("PIP_DISABLE_PIP_VERSION_CHECK", "1")
    return root


def launch(project, *args):
    return subprocess.run(
        [project / "scripts/project-python", *args],
        cwd=project.parent, capture_output=True, text=True, timeout=20,
    )


def test_install_reuse_and_failed_refresh_keep_active_environment(project, monkeypatch):
    runtime = installer.RUNTIME
    runtime.mkdir(parents=True)
    marker = runtime / "legacy-system-python"
    marker.touch()
    installer.bootstrap()
    current = runtime / "current"
    first = current.resolve(strict=True)
    assert not marker.exists()
    monkeypatch.setenv("PYTHONHOME", str(project / "alien-prefix"))
    monkeypatch.setenv("PYTHONPATH", str(project / "alien-modules"))
    result = launch(project, "--require-ready", "-c",
                    "import json, os, sys, shutil; print(json.dumps([sys.prefix, os.getcwd(), "
                    "os.environ['VIRTUAL_ENV'], shutil.which('python3'), os.getenv('PYTHONPATH'), *sys.argv[1:]]))", "中文 A")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [
        str(first), str(project.parent), str(first), str(first / "bin/python3"), None, "中文 A",
    ]
    assert launch(project, "-c", "raise SystemExit(37)").returncode == 37
    installer.bootstrap()
    assert current.resolve() == first
    installer.REQUIREMENTS.write_text("tradesystem-test-unavailable==0\n")
    with pytest.raises(subprocess.CalledProcessError):
        installer.bootstrap()
    assert current.resolve(strict=True) == first
    assert list(runtime.glob("env-*")) == [first]
    assert launch(project, "--version").returncode == 0
    assert launch(project, "--require-ready", "--version").returncode != 0


def test_legacy_is_opt_in_and_strict_checks_reject_it(project):
    assert launch(project, "--version").returncode != 0
    runtime = installer.RUNTIME
    runtime.mkdir(parents=True)
    (runtime / "legacy-system-python").touch()
    assert launch(project, "--require-ready", "--version").returncode != 0
    if Path("/usr/bin/python3").is_file():
        result = launch(project, "-c", "print('legacy')")
        assert result.returncode == 0 and result.stdout.strip() == "legacy"
        assert "/usr/bin/python3" in result.stderr
    (runtime / "current").symlink_to("broken-environment")
    assert launch(project, "--version").returncode != 0


def test_wrong_base_minor_fails_before_install(project):
    (project / ".python-version").write_text("0.0")
    with pytest.raises(RuntimeError, match="0.0"):
        installer.bootstrap()
    assert not installer.RUNTIME.exists()


def test_verify_detects_changed_direct_dependency(project):
    installer.REQUIREMENTS.write_text("pip==0.0\n")
    with pytest.raises(subprocess.CalledProcessError):
        installer.verify(Path(sys.executable))


def test_maintained_launchd_commands_use_project_python():
    runners = sorted((ROOT / "deploy/launchd").glob("*-runner.sh"))
    for runner in runners:
        source = runner.read_text()
        if runner.name == "research-digest-runner.sh":
            assert "已废弃" in source
            continue
        commands = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
        if runner.name == "intraday-monitor-runner.sh":
            # 独立工作树共享主仓解释器，仍从工作树加载业务代码。
            assert 'exec "$runtime_root/scripts/project-python" scripts/main.py intraday-monitor check' in commands
        else:
            assert "./scripts/project-python" in commands, runner.name
        assert "/usr/bin/python3" not in commands and "python3 scripts/" not in commands, runner.name


def test_ci_and_local_setup_share_version_and_manifest():
    ci = (ROOT / ".github/workflows/scripts-check.yml").read_text()
    makefile = (ROOT / "Makefile").read_text()
    assert "python-version-file: '.python-version'" in ci
    assert "make bootstrap-python PYTHON_BASE=python" in ci and "make check-scripts" in ci
    assert "PYTHON_BASE ?= python$(shell cat .python-version)" in makefile
    assert "yfinance==" in (ROOT / "scripts/requirements.txt").read_text()


def test_concurrent_installers_reuse_one_verified_environment(project):
    command = [sys.executable, "-c",
               "import bootstrap_python as b; b.SMOKE = 'import sqlite3'; b.bootstrap()"]
    processes = [subprocess.Popen(command, cwd=project / "scripts",
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                 for _ in range(2)]
    for process in processes:
        output, _ = process.communicate(timeout=60)
        assert process.returncode == 0, output
    current = (installer.RUNTIME / "current").resolve(strict=True)
    assert list(installer.RUNTIME.glob("env-*")) == [current]


def test_changing_manifest_during_install_keeps_previous_state(project, monkeypatch):
    original_verify = installer.verify

    def verify_then_edit(python):
        original_verify(python)
        installer.REQUIREMENTS.write_text("# 安装中发生更新\n")

    monkeypatch.setattr(installer, "verify", verify_then_edit)
    with pytest.raises(RuntimeError, match="清单发生变化"):
        installer.bootstrap()
    assert not (installer.RUNTIME / "current").is_symlink()
    assert not list(installer.RUNTIME.glob("env-*"))
