"""既有 23:20 任务的本地收尾步骤。只启动已固定的 backtest scorecard。"""

from __future__ import annotations

import os
import re
import signal
import stat
import subprocess
import sys
from contextlib import suppress
from datetime import date, datetime
from pathlib import Path
from time import monotonic
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
SCORE_TIMEOUT = 600


def _require(ok, why):
    if not ok:
        raise ValueError(why)


def _private(path, check_type):
    info = path.lstat()
    _require(
        check_type(info.st_mode)
        and info.st_uid == os.geteuid()
        and not info.st_mode & 0o022,
        "运行目录或版本文件的类型、属主或写入权限异常",
    )


def _git(root, env, *args):
    return subprocess.run(
        [
            "/usr/bin/git",
            "--no-optional-locks",
            "-c",
            "core.fsmonitor=false",
            "-C",
            str(root),
            *args,
        ],
        env={**env, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0"},
        capture_output=True,
        check=True,
        text=True,
        timeout=15,
    ).stdout.strip()


def _resolve(env):
    pin = ROOT / ".runtime/backtest-scorecard.pin"
    _private(pin.parent, stat.S_ISDIR)
    _private(pin, stat.S_ISREG)
    _require(pin.stat().st_size <= 256, "运行版本过长")
    match = re.fullmatch(
        r"([a-zA-Z0-9][a-zA-Z0-9._-]*) ([0-9a-f]{40})\n?",
        pin.read_text(encoding="ascii"),
    )
    _require(match, "运行版本格式错误")
    name, expected = match.groups()
    target = Path(env["HOME"]) / ".codex/worktrees" / name / "tradeSystem"
    _require(target.resolve(strict=True) == target, "工作树路径异常")
    _private(target, stat.S_ISDIR)
    for file in ("scripts/main.py", "scripts/backtest/scorecard/runner.py"):
        path = target / file
        _require(path.is_file() and path.resolve() == path, "工作树入口不可用")
    args = ("rev-parse", "--path-format=absolute", "--git-common-dir")
    common = _git(ROOT, env, *args)
    _require(
        common
        and common == _git(target, env, *args)
        and str(target) == _git(target, env, "rev-parse", "--show-toplevel")
        and expected == _git(target, env, "rev-parse", "--verify", "HEAD"),
        "仓库或提交已变化",
    )
    _require(
        not _git(target, env, "status", "--porcelain=v1", "--untracked-files=all"),
        "独立工作树有未审查改动",
    )
    return target, expected


def run(args):
    _require(
        len(args) == 2 and args[1] in ("launchd", "USER"), "需要事实日与真实请求者"
    )
    day, actor = args
    _require(date.fromisoformat(day).isoformat() == day, "事实日格式错误")
    # 主仓解释器只提供标准依赖。子进程不继承代理、行情、模型或推送凭据。
    env = {
        "HOME": str(Path.home()),
        "PATH": "/usr/bin:/bin",
        "TZ": "Asia/Shanghai",
        "PYTHONNOUSERSITE": "1",
    }
    target, head = _resolve(env)
    now = datetime.now(ZoneInfo(env["TZ"]))
    print(
        f"===== {now:%Y-%m-%d %H:%M:%S} scorecard {day} · {head[:12]} =====", flush=True
    )
    cmd = [
        str(ROOT / "scripts/project-python"),
        "-B",
        "scripts/main.py",
        "backtest",
        "scorecard",
        "--date",
        day,
        "--lookback",
        "36",
        "--source-root",
        str(ROOT),
        "--input-by",
        actor,
        "--no-push",
        "--json",
    ]
    # 仅计分进程及其子进程使用独立进程组。原扫描已经退出，超时不影响下一次扫描。
    return _bounded(cmd, env, target)


def _bounded(cmd, env, target):
    # handler 不在 Popen 组建途中抛异常，避免还拿不到 pid 时丢下后台进程。
    stopped = None

    def cancel(signum, _frame):
        nonlocal stopped
        stopped = signum

    signals = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    initial = {s: signal.signal(s, cancel) for s in signals}
    try:
        with subprocess.Popen(
            cmd,
            env=env,
            cwd=target,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            umask=0o077,
        ) as child:
            end = monotonic() + SCORE_TIMEOUT
            try:
                while not stopped:
                    left = end - monotonic()
                    if left <= 0:
                        print("[scorecard] 计分超时，终止本次子进程组", file=sys.stderr)
                        return 124
                    try:
                        return child.wait(timeout=min(left, 0.25))
                    except subprocess.TimeoutExpired:
                        continue
                print("[scorecard] 收到取消信号，终止本次子进程组", file=sys.stderr)
                return 128 + stopped
            finally:
                if child.returncode is None:
                    with suppress(ProcessLookupError):
                        os.killpg(child.pid, signal.SIGKILL)
                    child.wait()
    finally:
        for number, handler in initial.items():
            signal.signal(number, handler)


if __name__ == "__main__":
    try:
        sys.exit(run(sys.argv[1:]))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        detail = str(exc) if type(exc) is ValueError else type(exc).__name__
        print(f"[scorecard] 运行失败，{detail}", file=sys.stderr)
        sys.exit(2)
