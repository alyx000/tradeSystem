#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root/scripts"

check_db_dir="$(mktemp -d "${TMPDIR:-/tmp}/tradesystem-check.XXXXXX")"
trap 'rm -rf "$check_db_dir"' EXIT
export TRADE_DB_PATH="$check_db_dir/trade.db"
# 桌面环境可能把 Python 缓存指到不可写的用户缓存区；与测试 DB 一起隔离并清理。
export PYTHONPYCACHEPREFIX="$check_db_dir/pycache"
unset SINA_SMOKE  # 真机抽检只能单独显式执行

# 用同一进程选定的物理解释器完成两步，安装更新期间也不会跨环境。
"$repo_root/scripts/project-python" --require-ready - <<'PYTHON'
import subprocess
import sys

for module, args in (
    ("compileall", ["."]),
    ("pytest", ["-q", "--strict-config", "--strict-markers", "-p", "check_regressions",
                "--ignore=tests/test_pushers.py"]),
):
    print(f"[scripts-check] {module}", flush=True)
    result = subprocess.run([sys.executable, "-m", module, *args])
    if result.returncode:
        sys.exit(result.returncode)
PYTHON
