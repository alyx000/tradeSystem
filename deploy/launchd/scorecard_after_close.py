"""既有 23:20 任务的本地收尾步骤。只运行主项目的离线 backtest scorecard。"""

from __future__ import annotations

import os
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
        "主项目目录或入口的类型、属主或写入权限异常",
    )


def _project():
    _require(ROOT == Path.home() / "tradeSystem", "仅允许从主项目运行")
    for folder in (ROOT, ROOT / ".git", ROOT / "scripts"):
        _private(folder, stat.S_ISDIR)
    for filename in (
        "scripts/project-python",
        "scripts/main.py",
        "scripts/backtest/scorecard/runner.py",
    ):
        path = ROOT / filename
        _private(path, stat.S_ISREG)
        _require(path.resolve(strict=True) == path, "项目入口异常")
    return ROOT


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
    target = _project()
    now = datetime.now(ZoneInfo(env["TZ"]))
    print(
        f"===== {now:%Y-%m-%d %H:%M:%S} scorecard {day} · 主项目 =====",
        file=sys.stderr,
        flush=True,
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
        "--sync-signals",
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
