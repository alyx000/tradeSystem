"""隔离已有每分钟时钟，验证 0812 每五分钟触发、限时、禁推与同槽去重。"""

import json
import subprocess
from pathlib import Path

import pytest
from services.course_0812 import service
from tools import course_0812 as cli

RUNNER = Path(__file__).resolve().parents[2] / "deploy/launchd/intraday-summary-runner.sh"
DAY = "2026-12-14"
TICK = ["--tick", DAY, "--slot", "0935", "--save", "--input-by", "launchd", "--no-push"]


@pytest.mark.parametrize(
    "args",
    [
        TICK[:-1],
        TICK + ["--fetch"],
        TICK + ["--live"],
        TICK + ["--push"],
        TICK[:2] + TICK[4:],
        TICK[:4] + TICK[5:],
        TICK[:6] + ["USER", "--no-push"],
        ["--live", "--slot", "0935", "--save", "--input-by", "launchd"],
        ["--date", "2026-12-11", "--save", "--input-by", "launchd"],
        ["--status", "--save", "--input-by", "USER"],
        ["--status", "--fetch"],
        ["--status", "--live"],
        ["--status", "--slot", "0935"],
    ],
)
def test_no_implicit_scheduler_or_outbound(args, monkeypatch):
    monkeypatch.setattr(service, "run", lambda *a, **kw: pytest.fail("非法参数进入采集"))
    with pytest.raises(SystemExit) as caught:
        cli.main(args)
    assert caught.value.code == 2


def test_tick_passes_original_target_and_logs_only_receipt(monkeypatch, capsys):
    def observe(day, slot, **options):
        assert (day, slot) == (DAY, "0935")
        assert options == {"actor": "launchd", "live": True, "fetch": False}
        return {
            "date": day,
            "slot": slot,
            "status": "partial",
            "input_by": "launchd",
            "new_events": [],
            "index_events": [],
            "gaps": ["待核"],
            "stocks": {"expected": 2, "evaluated": 1, "items": ["RAW_NOT_FOR_LOG"]},
            "market": {"indices": {}},
            "path": "/reports/0935/index.html",
        }

    monkeypatch.setattr(service, "run", observe)
    monkeypatch.setattr(cli, "shanghai_now", lambda: service.market.stamp(DAY, "09:35:38"))
    assert cli.main(TICK) == 2
    s = capsys.readouterr().out
    assert "RAW_NOT_FOR_LOG" not in s and s.startswith("[course-0812] ")
    receipt = json.loads(s.removeprefix("[course-0812] "))
    assert receipt["slot"] == "0935" and receipt["status"] == "partial"
    assert receipt["path"].endswith("/0935/index.html") and receipt["evaluated"] == 1


def test_status_only_reads_receipts(monkeypatch, capsys):
    monkeypatch.setattr(service, "run", lambda *a, **kw: pytest.fail("查看记录不应采集"))
    monkeypatch.setattr(service, "status", lambda day: {"date": day, "status": "market_closed"})
    assert cli.main(["--status", "--date", "2026-12-13", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["date"] == "2026-12-13"


def run_at(tmp_path, hhmm, weekday="1"):
    script = (
        RUNNER.read_text()
        .replace("/Users/alyx/tradeSystem", str(tmp_path))
        .replace("$(TZ=Asia/Shanghai /bin/date '+%u')", weekday)
        .replace("$(TZ=Asia/Shanghai /bin/date '+%H%M')", hhmm)
        .replace("$(TZ=Asia/Shanghai /bin/date +%F)", DAY)
    )
    assert f'REPO_ROOT="{tmp_path}"' in script
    executable = tmp_path / "scripts/project-python"
    executable.parent.mkdir(exist_ok=True)
    executable.write_text("""#!/bin/bash
echo "$*" >> calls
case "$*" in
    *course_0812.py*) exit 2 ;;
    *intraday-summary*) exit 9 ;;
esac
exit 0
""")
    executable.chmod(0o700)
    calls = tmp_path / "calls"
    calls.write_text("")
    result = subprocess.run(
        ["/bin/bash", "-c", script],
        cwd=tmp_path,
        env={"HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=8,
        check=False,
    )
    return result, calls.read_text().splitlines()


def test_clock_all_slots_bound_to_closed_window(tmp_path):
    assert len(service.SLOTS) == 48
    for slot in service.SLOTS:
        for offset in (0, 1):
            t = f"{int(slot) + offset:04d}"
            result, calls = run_at(tmp_path, t)
            assert [line for line in calls if "0812" in line] == [
                f"-B scripts/tools/course_0812.py --tick {DAY} --slot {slot} --save --input-by launchd --no-push"
            ], t
            assert any("course_0811.py --tick" in line for line in calls)
            assert "[course-0812]" in result.stdout
            assert result.returncode == (9 if "scripts/main.py intraday-summary run --json" in calls else 0)
            if slot in ("1030", "1430", "1450", "1455"):
                assert any("course_0323.py" in line for line in calls)


@pytest.mark.parametrize(
    "t", ["0925", "0930", "0934", "0937", "1132", "1135", "1200", "1300", "1304", "1459", "1502", "1505"]
)
def test_no_extra_windows(tmp_path, t):
    _, calls = run_at(tmp_path, t)
    assert not any("0812" in line for line in calls)


def test_weekend_precheck(tmp_path):
    result, calls = run_at(tmp_path, "0940", "7")
    assert result.returncode == 0 and not calls
