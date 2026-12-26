"""只在临时目录运行包装脚本。模拟扫描、计分与钉钉出口，不运行扫描、不加载用户凭据。"""

import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
DEPLOY = REPO / "deploy/launchd"
MAIN = "no-new-low-runner.sh"
HOOK = "scorecard_after_close.py"
SERVICE = "com.alyx.tradesystem.no-new-low"


def text_file(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o700)


@pytest.fixture
def env(tmp_path):
    home = tmp_path.resolve()
    root = home / "tradeSystem"
    deploy = root / "deploy/launchd"
    flag = root / ".runtime/backtest-scorecard.dingtalk"
    text_file(flag, "")
    (root / ".git").mkdir()
    text_file(root / "scripts/backtest/scorecard/runner.py", "# stub")
    text_file(root / "scripts/main.py", "# stub")
    text_file(
        root / "scripts/automations/scorecard_dingtalk.py",
        """import os,sys
from pathlib import Path
home = Path.home()
assert os.environ['DINGTALK_WEBHOOK_TOKEN'] == 'TEST_SEND'
assert not any(k in os.environ for k in ('PYTHONPATH','TUSHARE_TOKEN','OPENAI_API_KEY','AGY_BIN','HTTP_PROXY','PRIMARY_RC'))
assert os.environ['DINGTALK_WEBHOOK_SECRET'] == 'TEST_SECRET'
assert os.environ['TRADESYSTEM_SCORECARD_SERVICE'] == 'com.alyx.tradesystem.no-new-low'
assert sys.argv[1:]==["2026-12-11"]
assert sys.stdin.read().strip() == '{"score_id":"sample"}'
with (home / 'calls').open('a') as f: print('notify', file=f)
sys.exit(4 if (home/'notify-error').is_file() else 0)
""",
    )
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
[ "$PWD" = "$HOME/tradeSystem" ] && [ "$TZ" = "Asia/Shanghai" ] || exit 94
echo "secondary $*" >> "$HOME/calls"
if [ -f "$HOME/score-failed" ]; then exit 2; fi
echo '{"score_id":"sample"}'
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
            (DEPLOY / HOOK).read_text(),
        )
    return home, root, flag, deploy


def run(env, *args, at="2026-12-11 2320", rc=0, service=SERVICE, manual=False):
    home, _root, _flag, deploy = env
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
            "OPENAI_API_KEY": "TEST_PRIVATE",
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
    _home, root, _flag, _deploy = env
    calls, result = run(env, rc=rc)
    assert calls[1:] == [
        f"secondary -B scripts/main.py backtest scorecard --date 2026-12-11 --lookback 36 --source-root {root} --input-by launchd --no-push --sync-signals --json",
        "notify",
    ]
    assert "scorecard" in result.stderr


@pytest.mark.parametrize("bad", ["manual", "args", "early", "midnight", "stopped"])
def test_existing_scan_only_on_replay_or_outside_slot(env, bad):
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
    "failure", ["other-project", "linked", "entry", "missing-code", "score-failed"]
)
def test_failed_score_never_masks_or_repeats_original_call(env, failure):
    home, root, _flag, _ = env
    if failure == "score-failed":
        (home / failure).touch()
    elif failure == "linked":
        (root / ".git").rmdir()
        (root / ".git").write_text("gitdir: elsewhere")
    elif failure == "other-project":
        (root / ".git").rename(home / "outside")
        (root / ".git").symlink_to(home / "outside")
    else:
        path = root / "scripts/main.py"
        path.rename(home / "other")
        if failure == "entry":
            path.symlink_to(home / "other")
    calls, result = run(env, rc=7)
    assert len(calls) == (2 if failure == "score-failed" else 1)
    assert "scorecard" in result.stderr and "失败" in result.stderr


def test_local_daily_works_without_dingtalk_switch_or_pin(env):
    _, root, flag, _ = env
    flag.rename(flag.with_suffix(".off"))
    # 旧版配置没有选择执行路径的权力。
    text_file(root / ".runtime/backtest-scorecard.pin", "../elsewhere")
    calls, _ = run(env)
    assert len(calls) == 2 and "backtest scorecard" in calls[-1]


def test_failed_notification_never_masks_or_repeats_scan(env):
    home, *_ = env
    (home / "notify-error").touch()
    calls, result = run(env, rc=7)
    assert len(calls) == 3 and calls[-1] == "notify"
    assert "钉钉" in result.stderr and "失败" in result.stderr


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
        len(commands) == 3
        and commands[-1] == "notify"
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


@pytest.mark.parametrize("case", ("normal", "manual", "earlier", "signal", "rc", "bad_service"))
def test_local_audit_runs_after_delivery_without_inheriting_credentials(env, case):
    home, root, _, _ = env
    text_file(root / "scripts/tools/schedule_audit.py", """import os, sys
from pathlib import Path
assert not any(k in os.environ for k in ('PYTHONPATH','TUSHARE_TOKEN','OPENAI_API_KEY','HTTP_PROXY',
                                          'DINGTALK_WEBHOOK_TOKEN','DINGTALK_WEBHOOK_SECRET','PRIMARY_RC'))
assert os.environ['TRADE_AUDIT_SERVICE'] == 'com.alyx.tradesystem.no-new-low'
assert sys.argv[1:] == ['--date','2026-12-11','--input-by','launchd','--no-push','--save']
with (Path.home()/'calls').open('a') as f:
    print('local-audit',file=f)
sys.exit(9)
""")
    calls, result = run(env, *(["--no-push"] if case == "manual" else []),
                        at="2026-12-11 2319" if case == "earlier" else "2026-12-11 2320",
                        service="other" if case == "bad_service" else SERVICE,
                        rc={"signal": 143, "rc": 3}.get(case, 0))
    if case in ("normal", "rc"):
        assert calls[-2:] == ["notify", "local-audit"]
        assert "月报未生成" in result.stderr
    else:
        assert "local-audit" not in calls


@pytest.mark.parametrize("case", ("normal", "manual", "earlier", "signal", "rc", "bad_service"))
def test_system_health_after_month_even_if_month_failed(env, case):
    home, root, _, _ = env
    text_file(root / "scripts/tools/schedule_audit.py", """from pathlib import Path
with (Path.home()/'calls').open('a') as f: print('audit', file=f)
raise SystemExit(2)
""")
    text_file(root / "scripts/tools/system_health.py", """import os, sys
from pathlib import Path
assert not any(k in os.environ for k in ('PYTHONPATH','TUSHARE_TOKEN','OPENAI_API_KEY','HTTP_PROXY',
                                         'DINGTALK_WEBHOOK_TOKEN','DINGTALK_WEBHOOK_SECRET','PRIMARY_RC'))
assert os.environ['TRADE_AUDIT_SERVICE'] == 'com.alyx.tradesystem.no-new-low'
assert sys.argv[1:] == ['--phase','close','--date','2026-12-11','--input-by','launchd','--no-push','--save']
with (Path.home()/'calls').open('a') as f: print('health', file=f)
raise SystemExit(2)
""")
    calls, result = run(env, *(["--no-push"] if case == "manual" else []),
                        at="2026-12-11 2319" if case == "earlier" else "2026-12-11 2320",
                        service="other" if case == "bad_service" else SERVICE,
                        rc={"signal": 143, "rc": 3}.get(case, 0))
    if case in ("normal", "rc"):
        assert calls[-3:] == ["notify", "audit", "health"]
        assert "运行质量待核" in result.stderr
    else:
        assert "health" not in calls
