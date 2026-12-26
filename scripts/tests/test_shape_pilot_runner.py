"""仅在临时目录执行带假项目解释器的 wrapper，禁止触发真实任务。"""

import subprocess
from pathlib import Path

import pytest

RUNNER = Path(__file__).resolve().parents[2] / "deploy/launchd/pattern-scan-runner.sh"


@pytest.mark.parametrize(
    "original,extra,disabled,stop_0323", [(0, 2, 0, 0), (5, 0, 0, 0), (0, 0, 1, 0), (0, 0, 0, 1)]
)
def test_scan_runs_first_and_owns_exit_status(tmp_path, original, extra, disabled, stop_0323):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / ".env").write_text(
        f"OPENAI_API_KEY=do-not-log\nSHAPE_PILOT_DISABLED={disabled}\nCOURSE_0323_ASTRA_DISABLED={stop_0323}\n"
    )
    interpreter = scripts / "project-python"
    interpreter.write_text(f"""#!/bin/bash
echo "$*" >> calls
if [ "$1" = "scripts/main.py" ]; then exit {original}; fi
test "$OPENAI_API_KEY" = "do-not-log" || exit 93
exit {extra}
""")
    interpreter.chmod(0o700)
    text = RUNNER.read_text().replace("/Users/alyx/tradeSystem", str(tmp_path))
    assert f'REPO_ROOT="{tmp_path}"' in text
    proc = subprocess.run(
        ["/bin/bash", "-c", text],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
        env={"HOME": str(tmp_path)},
        timeout=10,
    )
    assert proc.returncode == original
    assert "do-not-log" not in proc.stdout + proc.stderr
    expected = ["scripts/main.py pattern-scan daily"]
    if not disabled:
        expected.append("-B scripts/tools/shape_pilot.py scheduled --input-by launchd")
        assert "OPENAI_API_KEY=set" in proc.stdout
        assert ("复核存在缺口" in proc.stdout) is bool(extra)
    calls = (tmp_path / "calls").read_text().splitlines()
    assert calls[0] == expected[0]
    extra_calls = [x for x in calls if "course_0408_auction.py" in x]
    assert len(extra_calls) == 1
    assert extra_calls[0].startswith("-B scripts/tools/course_0408_auction.py close --date ")
    assert extra_calls[0].endswith(" --save --input-by launchd --no-push")
    date = extra_calls[0].split("--date ")[1].split(" ")[0]
    six = [f"-B scripts/tools/course_0323.py --tick {date} --slot close --save --input-by launchd --no-push"]
    verify = six[0].replace("--slot close", "--slot review") + ("" if disabled or stop_0323 else " --astra")
    six.append(verify)
    assert calls[-1] == verify
    assert [x for x in calls if "course_0323.py" in x] == six
    monitor = (
        f"-B scripts/tools/course_0408_monitor.py close --date {date} --save --input-by launchd --no-push"
    )
    assert [x for x in calls if x not in extra_calls + six] == expected + [
        monitor + ("" if disabled else " --astra")
    ]
    assert ("[course-0323]" in proc.stdout) is bool(extra)
