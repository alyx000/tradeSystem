"""统一检查入口必须隔离数据库和 Python 缓存，不依赖机器上的缓存目录。"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from check_regressions import INDEX, read_cases


def test_verified_regression_inventory_does_not_shrink():
    # 7859a7ae 上筛出的 355 个历史案例中有 326 个独立的 pytest 复现用例。
    # 重命名或迁移可以更新节点，新功能增加用例不需要修改这个下限。
    assert len(read_cases(INDEX)) >= 326


@pytest.mark.parametrize("rows", [
    "",
    "1234abcd\tcase\n1234abcd\tother",
    "1234abcd\tcase\n5678abcd\tcase",
    "1234abcd\t",
])
def test_regression_inventory_rejects_empty_or_duplicate_evidence(tmp_path, rows):
    index = tmp_path / "regressions.tsv"
    index.write_text(rows)
    with pytest.raises(pytest.UsageError):
        read_cases(index)


def test_check_scripts_isolates_and_cleans_test_db_and_python_cache(tmp_path):
    root = Path(__file__).resolve().parents[2]
    scripts = tmp_path / "项目 空格" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy(root / "scripts/check.sh", scripts)
    recorder = tmp_path / "record-python"
    recorder.write_text(
        '#!/bin/sh\n'
        'printf "%s|%s|%s\\n" "$*" "$TRADE_DB_PATH" "$PYTHONPYCACHEPREFIX" >> "$CHECK_ENV_LOG"\n'
        'mkdir -p "$PYTHONPYCACHEPREFIX"\n'
        'touch "$TRADE_DB_PATH"\n', encoding="utf-8",
    )
    recorder.chmod(0o700)
    launcher = scripts / "project-python"
    launcher.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "assert sys.argv[1:] == ['--require-ready', '-']\n"
        f"sys.executable = {str(recorder)!r}\n"
        "exec(sys.stdin.read())\n"
    )
    launcher.chmod(0o700)
    log = tmp_path / "commands.log"
    environment = {**os.environ, "CHECK_ENV_LOG": str(log), "TMPDIR": str(tmp_path),
                   "TRADE_DB_PATH": str(tmp_path / "must-not-use.db"),
                   "PYTHONPYCACHEPREFIX": "/nonexistent/caller-cache"}
    result = subprocess.run(["bash", str(scripts / "check.sh")], env=environment,
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    recorded = [line.split("|") for line in log.read_text().splitlines()]
    assert [row[0] for row in recorded] == [
        "-m compileall .",
        "-m pytest -q --strict-config --strict-markers -p check_regressions --ignore=tests/test_pushers.py",
    ]
    for _, database, cache in recorded:
        workspace = Path(database).parent
        assert workspace.parent == tmp_path
        assert workspace.name.startswith("tradesystem-check.")
        assert Path(cache) == workspace / "pycache"
        assert not workspace.exists()
    assert not (tmp_path / "must-not-use.db").exists()


def test_full_suite_requires_real_pass_for_each_regression(tmp_path):
    root = Path(__file__).resolve().parents[2]
    shutil.copy(root / "scripts/check_regressions.py", tmp_path)
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_example.py").write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('value', [1, 2])\n"
        "def test_bound(value): assert value > 0\n"
        "@pytest.mark.skip(reason='excluded')\n"
        "def test_disabled(): pass\n"
        "@pytest.mark.xfail\n"
        "def test_known(): assert False\n"
        "@pytest.mark.xfail\n"
        "def test_unexpected_pass(): pass\n"
    )
    for name, success in [
        ("test_bound[2]", True), ("test_bound[3]", False),
        ("test_missing", False), ("test_disabled", False), ("test_known", False),
        ("test_unexpected_pass", False),
    ]:
        (tests / "regressions.tsv").write_text(f"1234abcd\ttests/test_example.py::{name}\n")
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "check_regressions"],
            cwd=tmp_path, text=True, capture_output=True, timeout=20,
            env={**os.environ, "PYTEST_ADDOPTS": "", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
        )
        assert result.returncode == (0 if success else 1), result.stdout + result.stderr
        if not success:
            assert "1234abcd" in result.stdout and name in result.stdout


def test_dev_propagates_service_exit_on_macos_bash(tmp_path):
    root = Path(__file__).resolve().parents[2]
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (tmp_path / "web").mkdir()
    shutil.copy2(root / "dev.sh", tmp_path)
    api = scripts / "project-python"
    api.write_text('#!/bin/sh\n[ "$1" = "-m" ] && [ "$2" = uvicorn ] || exit 1\nexit 23\n')
    api.chmod(0o700)
    npm = tmp_path / "npm"
    npm.write_text("#!/bin/sh\nexec sleep 6\n")
    npm.chmod(0o700)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    run = subprocess.run(["/bin/bash", str(tmp_path / "dev.sh")], env=env,
                         capture_output=True, text=True, timeout=5)
    assert run.returncode == 23, run.stderr
