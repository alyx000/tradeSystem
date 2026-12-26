"""共享调度的日历、时窗与去重。所有业务入口均由临时脚本替代。"""
import importlib.util
import plistlib
from datetime import datetime
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / "deploy/launchd"
PROD = Path("/Users/alyx/tradeSystem")
SPEC = importlib.util.spec_from_file_location("report_slot", DEPLOY / "report_slot.py")
slot = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(slot)


@pytest.mark.parametrize("family,expected", [
    ("recommend", [("Weekday", i, 7, 10) for i in range(1, 6)] + [("Weekday", 0, 20, 0)]),
    ("cognition-digest", [("Weekday", i, 18, 30) for i in range(1, 6)]
     + [("Weekday", 0, 20, 0), ("Day", 1, 9, 0)]),
    ("monthly-pattern-monitor", [("Weekday", i, 19, 10) for i in range(1, 6)]),
])
def test_installed_contract(family, expected):
    label = "com.alyx.tradesystem." + family
    config = plistlib.loads((DEPLOY / (label + ".plist")).read_bytes())
    assert config["Label"] == label
    assert not config["RunAtLoad"] and not config.get("KeepAlive")
    assert "StartInterval" not in config
    assert config["ProgramArguments"] == [
        str(PROD / "scripts/project-python"), "-I", "-B",
        str(PROD / "deploy/launchd/report_slot.py"), family,
    ]
    assert config["StartCalendarInterval"] == [
        {key: day, "Hour": hour, "Minute": minute} for key, day, hour, minute in expected
    ]
    assert config["StandardOutPath"] == config["StandardErrorPath"]
    assert not list(DEPLOY.glob(label + "-*.plist"))


@pytest.mark.parametrize("family,stamp,mode", [
    ("recommend", "2026-12-25T07:10+08:00", "daily"),
    ("recommend", "2026-12-25T07:09+08:00", None),
    ("recommend", "2026-12-25T07:25+08:00", None),
    ("recommend", "2026-12-26T07:10+08:00", None),
    ("recommend", "2026-12-27T20:00+08:00", "weekly"),
    ("recommend", "2026-12-28T20:00+08:00", None),
    ("cognition-digest", "2026-11-01T09:00+08:00", "monthly"),
    ("cognition-digest", "2026-11-01T20:00+08:00", "weekly"),
    ("cognition-digest", "2026-11-01T18:30+08:00", None),
    ("cognition-digest", "2026-12-01T09:14+08:00", "monthly"),
    ("cognition-digest", "2026-12-01T18:30+08:00", "recent3d"),
    ("cognition-digest", "2026-12-02T09:00+08:00", None),
    ("cognition-digest", "2026-12-01T19:50+08:00", None),
    ("monthly-pattern-monitor", "2026-12-25T19:10+08:00", ""),
    ("monthly-pattern-monitor", "2026-12-25T19:24+08:00", ""),
    ("monthly-pattern-monitor", "2026-12-25T19:25+08:00", None),
    ("monthly-pattern-monitor", "2026-12-26T19:10+08:00", None),
])
def test_dispatch(tmp_path, family, stamp, mode):
    deploy = tmp_path / "deploy/launchd"
    deploy.mkdir(parents=True)
    runner = deploy / (family + "-runner.sh")
    runner.write_text('#!/bin/sh\necho "$# $* $TZ" >> called\nexit 12\n')
    runner.chmod(0o700)
    now = datetime.fromisoformat(stamp)
    assert slot.run(tmp_path, family, now) == (0 if mode is None else 12)
    assert slot.run(tmp_path, family, now) == 0
    if mode is None:
        assert not (tmp_path / "data").exists()
        assert not (tmp_path / "called").exists()
    else:
        assert (tmp_path / "called").read_text().splitlines() == [
            f"{int(bool(mode))} {mode} Asia/Shanghai"
        ]


def test_distinct_windows_on_same_sunday(tmp_path):
    deploy = tmp_path / "deploy/launchd"
    deploy.mkdir(parents=True)
    runner = deploy / "cognition-digest-runner.sh"
    runner.write_text('#!/bin/sh\necho "$1" >> called\n')
    runner.chmod(0o700)
    for hour in (9, 20, 20):
        now = datetime.fromisoformat(f"2026-11-01T{hour:02}:00+08:00")
        assert slot.run(tmp_path, "cognition-digest", now) == 0
    assert (tmp_path / "called").read_text().splitlines() == ["monthly", "weekly"]


@pytest.mark.parametrize("family,local", [
    ("monthly-pattern-monitor", "2026-12-25T19:10-05:00"),
    ("cognition-digest", "2026-11-01T09:00-03:00"),  # 上海周日 20:00，不能串到周报
    ("recommend", "2026-12-25T07:10+00:00"),
])
def test_mismatched_host_clock_never_claims(tmp_path, family, local):
    assert slot.run(tmp_path, family, datetime.fromisoformat(local)) == 2
    assert not (tmp_path / "data").exists()


def test_start_failure_is_auditable(tmp_path):
    now = datetime.fromisoformat("2026-12-25T07:10+08:00")
    with pytest.raises(FileNotFoundError):
        slot.run(tmp_path, "recommend", now)
    log = tmp_path / "data/runs/report-slots/recommend/2026-12-25-daily.log"
    assert "runner failed to start" in log.read_text()
