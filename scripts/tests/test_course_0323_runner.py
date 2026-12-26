"""用模拟日期和临时解释器运行包装脚本。绝不调用真实扫描、推送、付费复核。"""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "deploy/launchd/intraday-summary-runner.sh"


@pytest.mark.parametrize(
    "t,slot,primary",
    [
        ("1029", None, False),
        ("1030", "1030", True),
        ("1032", "1030", True),
        ("1035", "1030", True),
        ("1036", None, False),
        ("1430", "1430", True),
        ("1431", "1430", True),
        ("1432", None, True),
        ("1449", None, False),
        ("1450", "1450", False),
        ("1451", "1450", False),
        ("1452", None, False),
        ("1455", "1455", False),
        ("1456", "1455", False),
        ("1457", None, False),
        ("1500", None, True),
    ],
)
def test_tick_slots_unchanged_exit(tmp_path, t, slot, primary):
    script = (
        RUNNER.read_text()
        .replace("/Users/alyx/tradeSystem", str(tmp_path))
        .replace("$(TZ=Asia/Shanghai /bin/date '+%u')", "1")
        .replace("$(TZ=Asia/Shanghai /bin/date '+%H%M')", t)
        .replace("$(TZ=Asia/Shanghai /bin/date +%F)", "2026-12-14")
    )
    assert f'REPO_ROOT="{tmp_path}"' in script
    executable = tmp_path / "scripts/project-python"
    executable.parent.mkdir()
    executable.write_text("""#!/bin/bash
echo "$*" >> calls
if [ "$1" = scripts/main.py ]; then exit 8; fi
exit 2
""")
    executable.chmod(0o700)
    proc = subprocess.run(
        ["/bin/bash", "-c", script],
        cwd=tmp_path,
        env={"HOME": str(tmp_path)},
        text=True,
        capture_output=True,
        check=False,
        timeout=8,
    )
    assert proc.returncode == (8 if primary else 0)
    calls = (tmp_path / "calls").read_text().splitlines() if (tmp_path / "calls").exists() else []
    ours = [c for c in calls if "0323" in c]
    assert ours == (
        [
            f"-B scripts/tools/course_0323.py --tick 2026-12-14 --slot {slot} --save --input-by launchd --no-push"
        ]
        if slot
        else []
    )
    if slot == "1030":
        assert calls.index(ours[0]) > calls.index("scripts/main.py intraday-summary run --json")
    if slot:
        assert "[course-0323]" in proc.stdout
