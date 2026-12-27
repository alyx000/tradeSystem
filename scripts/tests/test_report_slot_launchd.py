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
def test_dispatch(tmp_path, family, stamp, mode, monkeypatch):
    deploy = tmp_path / "deploy/launchd"
    deploy.mkdir(parents=True)
    runner = deploy / (family + "-runner.sh")
    runner.write_text('#!/bin/sh\necho "$# $* $TZ" >> called\nexit 12\n')
    runner.chmod(0o700)
    now = datetime.fromisoformat(stamp)
    monkeypatch.setattr(slot, "local_now", lambda: now)
    assert slot.run(tmp_path, family, now) == (0 if mode is None else 12)
    assert slot.run(tmp_path, family, now) == 0
    if mode is None:
        assert not (tmp_path / "data").exists()
        assert not (tmp_path / "called").exists()
    else:
        assert (tmp_path / "called").read_text().splitlines() == [
            f"{int(bool(mode))} {mode} Asia/Shanghai"
        ]


def test_distinct_windows_on_same_sunday(tmp_path, monkeypatch):
    deploy = tmp_path / "deploy/launchd"
    deploy.mkdir(parents=True)
    runner = deploy / "cognition-digest-runner.sh"
    runner.write_text('#!/bin/sh\necho "$1" >> called\n')
    runner.chmod(0o700)
    for hour in (9, 20, 20):
        now = datetime.fromisoformat(f"2026-11-01T{hour:02}:00+08:00")
        monkeypatch.setattr(slot, "local_now", lambda fixed=now: fixed)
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


def test_start_failure_is_auditable(tmp_path, monkeypatch):
    now = datetime.fromisoformat("2026-12-25T07:10+08:00")
    monkeypatch.setattr(slot, "local_now", lambda: now)
    with pytest.raises(FileNotFoundError):
        slot.run(tmp_path, "recommend", now)
    log = tmp_path / "data/runs/report-slots/recommend/2026-12-25-daily.log"
    assert "runner failed to start" in log.read_text()


@pytest.mark.parametrize("family,before,after,mode", [
    ("recommend", "2026-12-25T07:24:59+08:00", "2026-12-25T07:25:00+08:00", "daily"),
    ("recommend", "2026-12-27T20:01+08:00", "2026-12-27T20:16+08:00", "weekly"),
    ("cognition-digest", "2026-11-01T09:01+08:00", "2026-11-01T20:00+08:00", "monthly"),
    ("cognition-digest", "2026-12-01T18:31+08:00", "2026-12-01T18:45+08:00", "recent3d"),
    ("monthly-pattern-monitor", "2026-12-24T19:10+08:00", "2026-12-25T19:10+08:00", "monitor"),
    ("recommend", "2026-12-25T07:10+08:00", "2026-12-24T23:11+00:00", "daily"),
])
def test_recheck_after_claim_rejects_stale_dispatch(tmp_path, monkeypatch, family, before, after, mode):
    instant = datetime.fromisoformat(before)
    current = instant
    original = Path.open
    claim = tmp_path / "data/runs/report-slots" / family / f"{instant.date()}-{mode}.log"

    def delayed_open(path, *args, **kwargs):
        nonlocal current
        stream = original(path, *args, **kwargs)
        if path == claim:
            current = datetime.fromisoformat(after)
        return stream

    monkeypatch.setattr(Path, "open", delayed_open)
    monkeypatch.setattr(slot, "local_now", lambda: current)
    monkeypatch.setattr(slot.subprocess, "run", lambda *a, **kw: pytest.fail("启动了已过窗的业务"))
    assert slot.run(tmp_path, family, instant) == 2
    first = claim.read_text()
    assert first.strip().endswith(" expired before start") and " starting" not in first
    current = instant
    assert slot.run(tmp_path, family, instant) == 0
    assert claim.read_text() == first
    assert list(claim.parent.iterdir()) == [claim]


def test_window_closes_while_start_log_is_flushed(tmp_path, monkeypatch):
    before = datetime.fromisoformat("2026-12-25T07:24:59+08:00")
    after = datetime.fromisoformat("2026-12-25T07:25:00+08:00")
    claim = tmp_path / "data/runs/report-slots/recommend/2026-12-25-daily.log"

    def clock():
        return after if claim.is_file() and claim.stat().st_size else before

    monkeypatch.setattr(slot, "local_now", clock)
    monkeypatch.setattr(slot.subprocess, "run", lambda *a, **kw: pytest.fail("写完启动记录后已过窗"))
    assert slot.run(tmp_path, "recommend", before) == 2
    assert claim.read_text().splitlines()[-1].startswith("runner failed to start ")


def test_delayed_within_window_records_actual_start_and_exit(tmp_path, monkeypatch):
    before = datetime.fromisoformat("2026-12-25T07:10:00+08:00")
    after = datetime.fromisoformat("2026-12-25T07:24:59+08:00")
    monkeypatch.setattr(slot, "local_now", lambda: after)
    calls = []

    def runner(args, cwd, env):
        calls.append((args[-1], env["TRADE_METER_ID"]))
        return slot.subprocess.CompletedProcess(args, 7)

    monkeypatch.setattr(slot.subprocess, "run", runner)
    assert slot.run(tmp_path, "recommend", before) == 7
    assert slot.run(tmp_path, "recommend", after) == 0
    assert calls == [("daily", "2026-12-25.recommend")]
    lines = next(tmp_path.rglob("*.log")).read_text().splitlines()
    assert lines[0] == f"[{after.isoformat()}] recommend daily starting"
    assert lines[-1].endswith(" recommend daily exit 7")
