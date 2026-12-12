"""仅在临时目录执行带假项目解释器的 wrapper，禁止触发真实任务。"""

import subprocess
from pathlib import Path

import pytest

RUNNER = Path(__file__).resolve().parents[2] / "deploy/launchd/pattern-scan-runner.sh"


@pytest.mark.parametrize("original,extra,disabled", [(0, 2, 0), (5, 0, 0), (0, 0, 1)])
def test_scan_runs_first_and_owns_exit_status(tmp_path, original, extra, disabled):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / ".env").write_text(f"OPENAI_API_KEY=do-not-log\nSHAPE_PILOT_DISABLED={disabled}\n")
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
    assert (tmp_path / "calls").read_text().splitlines() == expected
