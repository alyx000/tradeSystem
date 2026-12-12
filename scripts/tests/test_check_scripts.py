"""统一检查入口必须隔离数据库和 Python 缓存，不依赖机器上的缓存目录。"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys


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
    assert [row[0] for row in recorded] == ["-m compileall .", "-m pytest -q"]
    for _, database, cache in recorded:
        workspace = Path(database).parent
        assert workspace.parent == tmp_path
        assert workspace.name.startswith("tradesystem-check.")
        assert Path(cache) == workspace / "pycache"
        assert not workspace.exists()
    assert not (tmp_path / "must-not-use.db").exists()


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
