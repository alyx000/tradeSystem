"""只在临时目录运行包装脚本。模拟外层任务与 Git，不运行扫描、不加载用户凭据。"""

import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
DEPLOY = REPO / "deploy/launchd"
MAIN = "no-new-low-runner.sh"
HOOK = "scorecard_after_close.py"
SERVICE = "com.alyx.tradesystem.no-new-low"
SHA = "a" * 40


def text_file(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o700)


@pytest.fixture
def env(tmp_path):
    home = tmp_path.resolve()
    root = home / "tradeSystem"
    target = home / ".codex/worktrees/demo/tradeSystem"
    pin = root / ".runtime/backtest-scorecard.pin"
    deploy = root / "deploy/launchd"
    text_file(pin, "demo " + SHA + "\n")
    text_file(target / "scripts/backtest/scorecard/runner.py", "# stub\n")
    text_file(target / "scripts/main.py", "# stub\n")
    text_file(
        root / "scripts/.env",
        "TUSHARE_TOKEN=TEST_MARKET\nDINGTALK_WEBHOOK_TOKEN=TEST_SEND\nPYTHONPATH=TEST_PATH\n",
    )
    text_file(home / ".config/tradeSystem.env", "DINGTALK_WEBHOOK_SECRET=TEST_SECRET\n")
    text_file(
        home / "date",
        """#!/bin/bash
[ "$TZ" = Asia/Shanghai ] || exit 77
cat "$HOME/stamp"
""",
    )
    text_file(
        home / "git",
        """#!/bin/bash
set -eu
[[ "$*" = *"$HOME/.codex/worktrees/demo/tradeSystem"* ]] && target=yes || target=no
case "$*" in
  *--show-toplevel*) echo "$HOME/.codex/worktrees/demo/tradeSystem";;
  *--git-common-dir*)
      if [ "$target" = yes ] && [ -f "$HOME/wrong-repo" ]; then echo /other; else echo "$HOME/tradeSystem/.git"; fi;;
  *"rev-parse"*"HEAD"*) cat "$HOME/head";;
  *"status"*"--porcelain"*)
      [ ! -f "$HOME/status-failed" ] || exit 1
      [[ "$*" = *"--untracked-files=all"* ]] || exit 91
      if [ -f "$HOME/dirty" ]; then echo "?? scripts/unreviewed.py"; fi;;
  *) exit 92;;
esac
""",
    )
    text_file(home / "head", SHA + "\n")
    text_file(
        root / "scripts/project-python",
        """#!/bin/bash
set -eu
if [ "$1" = -I ]; then exec "TEST_INTERPRETER" "$@"; fi
if [ "$1" = scripts/main.py ]; then
    [ "$PWD" = "$HOME/tradeSystem" ] && [ "$DINGTALK_WEBHOOK_TOKEN" = TEST_SEND ] && [ "$DINGTALK_WEBHOOK_SECRET" = TEST_SECRET ] && [ "$TUSHARE_TOKEN" = TEST_MARKET ] || exit 91
    echo "primary $*" >> "$HOME/calls"
    echo '2026-12-12 0005' > "$HOME/stamp"
    exit "$PRIMARY_RC"
fi
if env | grep -qE 'TEST_(SECRET|MARKET|SEND|PATH)|DINGTALK|TUSHARE_TOKEN|PYTHONPATH|PRIMARY_RC|AGY_BIN|HTTP_PROXY'; then
    echo "leak" >> "$HOME/calls"
    exit 93
fi
[ "$PWD" = "$HOME/.codex/worktrees/demo/tradeSystem" ] && [ "$TZ" = "Asia/Shanghai" ] || exit 94
echo "secondary $*" >> "$HOME/calls"
if [ -f "$HOME/score-failed" ]; then exit 2; fi
if [ -f "$HOME/score-gap" ]; then exit 3; fi
if [ -f "$HOME/score-hung" ]; then sleep 30; fi
if [ -f "$HOME/score-cancel" ]; then
    # 此脚本仅作为临时目录内的模拟子进程执行。通知测试包装器取消，再等待回收。
    kill -TERM "$PPID"
    sleep 3
    echo "leaked" >> "$HOME/calls"
fi
""".replace("TEST_INTERPRETER", sys.executable),
    )
    text_file(
        deploy / MAIN,
        (DEPLOY / MAIN)
        .read_text()
        .replace("/Users/alyx/tradeSystem", str(root))
        .replace("/bin/date", str(home / "date")),
    )
    if (DEPLOY / HOOK).exists():
        text_file(
            deploy / HOOK,
            (DEPLOY / HOOK).read_text().replace("/usr/bin/git", str(home / "git")),
        )
    return home, root, pin, deploy


def run(env, *args, at="2026-12-11 2320", rc=0, service=SERVICE, manual=False):
    home, _root, _pin, deploy = env
    text_file(home / "stamp", at + "\n")
    text_file(home / "calls", "")
    result = subprocess.run(
        [sys.executable, "-I", "-B", str(deploy / HOOK), *args]
        if manual
        else ["/bin/bash", str(deploy / MAIN), *args],
        check=False,
        cwd=home,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(home),
            "XPC_SERVICE_NAME": service,
            "PRIMARY_RC": str(rc),
            "HTTP_PROXY": "TEST_PATH",
            "AGY_BIN": "TEST_PATH",
        },
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert "TEST_" not in result.stdout + result.stderr
    calls = (home / "calls").read_text().splitlines()
    if not manual:
        assert (
            result.returncode == rc
            and calls[0]
            == ("primary scripts/main.py no-new-low daily " + " ".join(args)).strip()
        )
    return calls, result


@pytest.mark.parametrize("rc", [0, 1, 3])
def test_after_scan_preserves_exit_and_frozen_date_strips_secrets(env, rc):
    _home, root, _pin, _deploy = env
    calls, result = run(env, rc=rc)
    assert calls[1:] == [
        f"secondary -B scripts/main.py backtest scorecard --date 2026-12-11 --lookback 36 --source-root {root} --input-by launchd --no-push --json"
    ]
    assert "scorecard" in result.stdout


@pytest.mark.parametrize(
    "bad", ["manual", "args", "early", "midnight", "no-pin", "stopped"]
)
def test_existing_scan_only_on_replay_or_outside_slot(env, bad):
    _home, _root, pin, _deploy = env
    if bad == "no-pin":
        pin.rename(pin.with_suffix(".disabled"))
    opts = {
        "manual": {"service": ""},
        "early": {"at": "2026-12-11 2319"},
        "midnight": {"at": "2026-12-12 0002"},
        "stopped": {"rc": 143},
    }
    args = ("--date", "2026-12-04", "--no-push") if bad == "args" else ()
    calls, _ = run(env, *args, **opts.get(bad, {}))
    assert len(calls) == 1


@pytest.mark.parametrize(
    "failure",
    [
        "bad-name",
        "wrong-repo",
        "wrong-commit",
        "dirty",
        "status-failed",
        "pin-link",
        "parent-link",
        "open-pin",
        "open-parent",
        "tree-link",
        "bad-digest",
        "extra-line",
        "missing-code",
        "score-failed",
    ],
)
def test_failed_score_never_masks_or_repeats_original_call(env, failure):
    home, _root, pin, _deploy = env
    if failure in ("wrong-repo", "dirty", "status-failed", "score-failed"):
        (home / failure).touch()
    elif failure == "wrong-commit":
        (home / "head").write_text("b" * 40)
    elif failure == "bad-name":
        pin.write_text("../demo " + SHA)
    elif failure == "bad-digest":
        pin.write_text("demo aaaa")
    elif failure == "extra-line":
        pin.write_text("demo " + SHA + "\nunchecked\n")
    elif failure == "pin-link":
        pin.symlink_to(pin.rename(pin.with_suffix(".alt")))
    elif failure == "open-pin":
        pin.chmod(0o660)
    elif failure == "open-parent":
        pin.parent.chmod(0o777)
    elif failure == "parent-link":
        parent = pin.parent
        parent.symlink_to(parent.rename(home / "redirected"), target_is_directory=True)
    elif failure == "tree-link":
        tree = home / ".codex/worktrees/demo/tradeSystem"
        tree.symlink_to(tree.rename(home / "other"), target_is_directory=True)
    elif failure == "missing-code":
        code = home / ".codex/worktrees/demo/tradeSystem/scripts/main.py"
        code.rename(code.with_suffix(".other"))
    calls, result = run(env, rc=7)
    assert len(calls) == (2 if failure == "score-failed" else 1)
    assert "scorecard" in result.stderr and "失败" in result.stderr


def test_direct_verification_explicit_actor_never_invokes_scan(env):
    calls, result = run(env, "2026-12-11", "USER", manual=True)
    assert (
        len(calls) == 1
        and "--input-by USER --no-push" in calls[0]
        and result.returncode == 0
    )
    for args in [
        ("20261211", "USER"),
        ("2026-12-11", "--push"),
        ("2026-12-11", "USER", "--push"),
    ]:
        commands, bad = run(env, *args, manual=True)
        assert not commands and bad.returncode != 0


def test_gap_exit_is_a_receipt_not_a_generation_error(env):
    home, *_ = env
    (home / "score-gap").touch()
    commands, result = run(env)
    assert (
        len(commands) == 2
        and "核对缺口" in result.stderr
        and "生成失败" not in result.stderr
        and "已归档" not in result.stderr
        and "回执" in result.stderr
    )


def test_only_the_score_process_group_is_time_bounded(env):
    home, _, _, deploy = env
    (home / "score-hung").touch()
    hook = deploy / HOOK
    hook.write_text(
        hook.read_text().replace("SCORE_TIMEOUT = 600", "SCORE_TIMEOUT = 1")
    )
    commands, result = run(env, rc=7)
    assert len(commands) == 2 and "超时" in result.stderr and result.returncode == 7


def test_termination_while_waiting_reaps_the_isolated_child(env):
    home, *_ = env
    (home / "score-cancel").touch()
    calls, result = run(env, rc=7)
    assert len(calls) == 2 and "取消" in result.stderr
    assert "143" in result.stderr and result.returncode == 7
