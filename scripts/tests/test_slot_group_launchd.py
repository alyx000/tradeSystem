"""定时服务的并发、时窗、跨日、去重。只用临时目录和假进程。"""
import importlib.util
import os
import plistlib
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / "deploy/launchd"
SPEC = importlib.util.spec_from_file_location("slot_group", DEPLOY / "slot_group.py")
group = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(group)
MARKET = "market-indicators"


class Clock:
    def __init__(self, stamp):
        self.now = datetime.fromisoformat(stamp)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


def check_plist(family, expected):
    prefix = "com.alyx.tradesystem."
    data = plistlib.loads((DEPLOY / (prefix + family + ".plist")).read_bytes())
    assert data["Label"] == prefix + family
    assert data["ProgramArguments"] == [
        "/Users/alyx/tradeSystem/deploy/launchd/slot-group-runner.sh", family,
    ]
    assert not data["RunAtLoad"] and not data.get("KeepAlive") and "StartInterval" not in data
    assert data["StandardOutPath"] == data["StandardErrorPath"]
    assert sorted((d["Weekday"], d["Hour"] * 100 + d["Minute"])
                  for d in data["StartCalendarInterval"]) == sorted(expected)


def test_market_calendar():
    check_plist(MARKET, [(d, t) for d in range(1, 6) for t in (2115, 2130, 2140)] + [(0, 2140)])
    for old in ("sector-correlation", "sector-crowding", "market-timing"):
        assert not (DEPLOY / f"com.alyx.tradesystem.{old}.plist").exists()
        assert os.access(DEPLOY / f"{old}-runner.sh", os.X_OK)


@pytest.mark.parametrize("stamp,expected", [
    ("2026-12-25T21:14", []),
    ("2026-12-25T21:15", ["sector-correlation"]),
    ("2026-12-25T21:29", ["sector-correlation"]),
    ("2026-12-25T21:30", ["sector-crowding"]),
    ("2026-12-25T21:39", ["sector-crowding"]),
    ("2026-12-25T21:40", ["market-timing"]),
    ("2026-12-25T21:55", []),
    ("2026-12-26T21:40", []),
    ("2026-12-27T21:30", []),
    ("2026-12-27T21:40", ["market-timing"]),
])
def test_calendar_windows(stamp, expected):
    assert [s.key for s in group.due(MARKET, datetime.fromisoformat(stamp + "+08:00"))] == expected


def test_delayed_overlap_and_failed_child(tmp_path, monkeypatch):
    clock = Clock("2026-12-25T21:15+08:00")
    starts = []

    class Child:
        pid = 101

        def __init__(self, cmd, **kwargs):
            starts.append((clock.now.strftime("%H:%M"), Path(cmd[-1]).name))
            assert kwargs["cwd"] == tmp_path
            if len(starts) == 2:
                raise OSError("test failure")

        def poll(self):
            return 0 if clock.now.minute >= 41 else None

    monkeypatch.setattr(group.subprocess, "Popen", Child)
    assert group.run(tmp_path, MARKET, clock, clock.advance) != 0
    assert starts == [("21:15", "sector-correlation-runner.sh"),
                      ("21:30", "sector-crowding-runner.sh"), ("21:40", "market-timing-runner.sh")]
    assert group.run(tmp_path, MARKET, clock, clock.advance) == 0
    assert len(starts) == 3
    assert len(list(tmp_path.rglob("*.log"))) == 3


def test_market_process_isolated(tmp_path):
    clock = Clock("2026-12-27T21:40+08:00")
    d = tmp_path / "deploy/launchd"
    d.mkdir(parents=True)
    runner = d / "market-timing-runner.sh"
    runner.write_text('#!/bin/bash\necho "$TZ:$#" >> invoked\nexit 7\n')
    runner.chmod(0o700)
    assert group.run(tmp_path, MARKET, clock, lambda _: time.sleep(.01)) != 0
    assert group.run(tmp_path, MARKET, clock, clock.advance) == 0
    assert (tmp_path / "invoked").read_text().splitlines() == ["Asia/Shanghai:0"]
    assert "exit 7" in next(tmp_path.rglob("*.log")).read_text()


def test_timezone_and_idle_do_not_claim(tmp_path):
    assert group.run(tmp_path, MARKET, Clock("2026-12-25T21:15-05:00")) != 0
    assert group.run(tmp_path, MARKET, Clock("2026-12-26T21:15+08:00")) == 0
    assert not (tmp_path / "data").exists()


def test_direct_start_rejected(tmp_path):
    r = subprocess.run([DEPLOY / "slot-group-runner.sh", MARKET], cwd=tmp_path,
                       env={"HOME": str(tmp_path)}, capture_output=True)
    assert r.returncode != 0


@pytest.mark.parametrize("cross_day", [True, False])
def test_stalled_process_has_bounded_shutdown(tmp_path, monkeypatch, cross_day):
    clock = Clock("2026-12-25T21:40+08:00")
    calls = []

    class Blocked:
        pid = 42

        def poll(self):
            return None

        def terminate(self):
            calls.append("terminate")

        def kill(self):
            calls.append("kill")

        def wait(self, timeout):
            assert timeout <= 3
            raise subprocess.TimeoutExpired("test", timeout)

    def advance(_):
        assert not calls
        clock.advance(86400 if cross_day else 3700)

    monkeypatch.setattr(group.subprocess, "Popen", lambda *a, **kw: Blocked())
    monkeypatch.setattr(group.time, "monotonic", lambda: clock.now.timestamp())
    assert group.run(tmp_path, MARKET, clock, advance) != 0
    assert calls == ["terminate", "kill"]
    assert "exit 124" in next(tmp_path.rglob("*.log")).read_text()


def test_sleep_before_exec_never_runs_stale_slot(tmp_path, monkeypatch):
    before = datetime.fromisoformat("2026-12-25T21:39+08:00")
    times = iter([before, before, before + timedelta(minutes=16), before + timedelta(minutes=16)])
    monkeypatch.setattr(group.subprocess, "Popen", lambda *a, **kw: pytest.fail("expired"))
    assert group.run(tmp_path, MARKET, lambda: next(times)) != 0
    assert "expired before start" in next(tmp_path.rglob("*.log")).read_text()


def test_wake_during_claim_can_start_next_slot(tmp_path, monkeypatch):
    before = datetime.fromisoformat("2026-12-25T21:39+08:00")
    after = before + timedelta(minutes=1)
    times = iter([before, before])
    starts = []

    def launch(cmd, **kwargs):
        starts.append(cmd[-1])
        raise OSError("isolated test")

    monkeypatch.setattr(group.subprocess, "Popen", launch)
    assert group.run(tmp_path, MARKET, lambda: next(times, after)) != 0
    assert starts == ["deploy/launchd/market-timing-runner.sh"]


COURSE = "course-models"


def test_course_calendar():
    check_plist(COURSE, [(d, t) for d in range(1, 6) for t in (928, 1353, 1443, 2008)])


@pytest.mark.parametrize("start,slot,end", [
    ("09:28", "0935", "09:36"), ("13:53", "1400", "14:01"),
    ("14:43", "1450", "14:51"), ("20:08", "2015", "20:30"),
])
def test_course_slot(start, slot, end):
    wake = datetime.fromisoformat("2026-12-25T" + start + "+08:00")
    stop = datetime.fromisoformat("2026-12-25T" + end + "+08:00")
    assert not group.due(COURSE, wake - timedelta(seconds=1))
    assert not group.due(COURSE, stop)
    assert not group.due(COURSE, wake + timedelta(days=1))
    assert group.due(COURSE, wake) == group.due(COURSE, stop - timedelta(seconds=1))
    selected, = group.due(COURSE, wake)
    assert selected.key == slot
    assert selected.command == ("scripts/project-python", "-B", "scripts/automations/course_models_daily.py",
                                "--slot", slot, "--save", "--input-by", "launchd", "--push")


BOARD = "board-break-intraday"


def test_board_calendar_and_stage_boundaries():
    check_plist(BOARD, [(d, t) for d in range(1, 6) for t in (928, 933, 1443)])
    for hhmm, keys in [
        ("09:27", []), ("09:28", ["open-review-5m"]),
        ("09:33", ["open-review-5m", "open-review"]),
        ("09:45", ["open-review"]), ("09:50", []),
        ("14:42", []), ("14:43", ["tail"]), ("15:00", []),
    ]:
        stamp = datetime.fromisoformat("2026-12-25T" + hhmm + "+08:00")
        assert [s.key for s in group.due(BOARD, stamp)] == keys
        assert group.due(BOARD, stamp + timedelta(days=1)) == []
        for s in group.due(BOARD, stamp):
            assert s.command == (
                "scripts/project-python", "-B", "scripts/automations/board_break_tail_wait.py",
                "--stage", s.key, "--input-by", "launchd", "--push",
            )


def test_morning_timer_overlap_and_failure_isolation(tmp_path, monkeypatch):
    clock = Clock("2026-12-25T09:28+08:00")
    started = []

    class Timer:
        pid = 40

        def __init__(self, cmd, *, env, **kwargs):
            self.key = env["TRADE_SLOT_KEY"]
            assert env["TRADE_SLOT_DAY"] == "2026-12-25"
            started.append((self.key, clock.now.strftime("%H:%M:%S")))

        def poll(self):
            if self.key == "open-review-5m":
                return 2 if clock.now.minute >= 42 else None
            return 0 if clock.now.minute >= 41 else None

    monkeypatch.setattr(group.subprocess, "Popen", Timer)
    assert group.run(tmp_path, BOARD, clock, clock.advance) != 0
    assert started == [("open-review-5m", "09:28:00"), ("open-review", "09:33:00")]
    assert group.run(tmp_path, BOARD, clock, clock.advance) == 0
    assert len(started) == 2
    folder = tmp_path / "data/runs/report-slots" / BOARD
    assert "exit 2" in (folder / "2026-12-25-open-review-5m.log").read_text()
    assert "exit 0" in (folder / "2026-12-25-open-review.log").read_text()
