"""本机调度旁路观测只使用临时目录、模拟子进程和模拟响应。"""
import json
import os
from pathlib import Path
import plistlib
import subprocess
import time
from datetime import datetime, timedelta
from unittest.mock import Mock
import pytest

from services import schedule_health as health
from tools import schedule_audit as page
from utils import schedule_meter as meter

ROOT = Path(__file__).resolve().parents[2]
JOB = "ma-breakout"
DAY = "2026-12-25"
NOW = datetime.fromisoformat(DAY + "T22:00:00+08:00")


@pytest.mark.parametrize("rc,manual,broken", [(0, False, False), (75, False, False), (3, True, False), (4, False, True)])
def test_clock_preserves_original_result_and_never_retries(tmp_path, rc, manual, broken):
    deploy = tmp_path / "deploy/launchd"
    deploy.mkdir(parents=True)
    (deploy / "run-clock.sh").write_bytes((ROOT / "deploy/launchd/run-clock.sh").read_bytes())
    if broken:
        (tmp_path / "data").write_text("unavailable")
    runner = (ROOT / "deploy/launchd/ma-breakout-runner.sh").read_text().replace("/Users/alyx/tradeSystem", str(tmp_path))
    p = tmp_path / "scripts/project-python"
    p.parent.mkdir()
    p.write_text(f"#!/bin/bash\necho \"$*\" >> calls\nexit {rc}\n")
    p.chmod(0o700)
    result = subprocess.run(["/bin/bash", "-c", runner], cwd=tmp_path, capture_output=True,
                            env={"HOME": str(tmp_path), "XPC_SERVICE_NAME": "" if manual else health.PREFIX+JOB})
    assert result.returncode == rc
    assert (tmp_path / "calls").read_text().splitlines() == ["scripts/main.py ma-breakout daily"]
    now = datetime.now(health.TZ)
    data = health.summarize(tmp_path, tmp_path, JOB, now.date(), now, None)
    if manual or broken:
        assert data["starts"] is None
    else:
        assert data["starts"] == data["exits"] == 1 and data["code"] == rc
        assert data["failures"] == int(bool(rc))


@pytest.mark.parametrize("case", ["finished", "partial", "wrong_job", "wrong_day", "backwards"])
def test_receipt_clocks_and_health(tmp_path, case):
    folder = tmp_path / "data/runs/schedule" / DAY
    folder.mkdir(parents=True)
    stamp = int((NOW - timedelta(seconds=8)).timestamp())
    if case == "wrong_day":
        stamp -= 86400
    path = folder / f"{JOB}.{stamp}.123.start"
    path.write_text("other" if case == "wrong_job" else JOB)
    if case != "partial":
        path.with_suffix(".end").write_text(f"{stamp+(-3 if case == 'backwards' else 7)} 75")
    data = health.summarize(tmp_path, tmp_path, JOB, NOW.date(), NOW, None)
    issues = health.daily_issues([dict(day=DAY, status="partial", sent=1)], NOW.date(), data)
    assert issues["partial"] == 1 and "delivery" not in issues
    if case == "finished":
        assert issues["process"] == 1 and data["elapsed"] == 7
    elif case == "partial":
        assert issues["unfinished"] == 1 and data["failures"] is None
    else:
        assert data["starts"] is None and data["invalid"] == 1


@pytest.mark.parametrize("job,slot", [("recommend","daily"), ("course-models","0935"),
                                      ("monthly-pattern-monitor","monitor")])
def test_previous_dispatcher_marks_do_not_require_new_launch(tmp_path, job, slot):
    path = tmp_path / "data/runs/report-slots" / job / f"{DAY}-{slot}.log"
    path.parent.mkdir(parents=True)
    name = slot if job == "course-models" else job + " " + (slot if slot != "monitor" else "")
    def prefix(t):
        return t.isoformat() if job == "course-models" else f"[{t.isoformat()}]"
    path.write_text(f"{prefix(NOW)} {name} starting\nPRIVATE\n{prefix(NOW+timedelta(seconds=30))} {name} exit 0\n")
    data = health.summarize(tmp_path, tmp_path, job, NOW.date(), NOW+timedelta(minutes=1), "已加载")
    assert data["elapsed"] == 30 and data["failures"] == 0
    assert "PRIVATE" not in page.execution(data)


def test_installed_clock_and_interval_are_separate(tmp_path):
    path = tmp_path / "Library/LaunchAgents" / (health.PREFIX + JOB + ".plist")
    path.parent.mkdir(parents=True)
    path.write_bytes(plistlib.dumps({"Label": path.stem, "StartCalendarInterval": [
        {"Weekday": 5, "Hour": 21, "Minute": 45}, {"Weekday": 1, "Hour": 20, "Minute": 10}]}))
    assert health.planned(tmp_path, JOB, NOW.date()) == "21:45"
    path.write_bytes(plistlib.dumps({"Label": path.stem, "StartInterval": 180}))
    assert "180" in health.planned(tmp_path, JOB, NOW.date())


def test_aggregate_only_fixed_counts_no_payload_or_environment(tmp_path, monkeypatch):
    from utils import openai_responses as ai
    from providers import tushare_transport as transport
    from pushers.dingtalk_pusher import DingTalkPusher
    from collections import Counter
    monkeypatch.setattr(meter, "_counts", Counter())
    monkeypatch.setattr(meter, "_owner", None)
    monkeypatch.setattr(meter, "ROOT", tmp_path)
    monkeypatch.setattr(meter.atexit, "register", Mock())
    today = datetime.now(health.TZ).date().isoformat()
    monkeypatch.setenv("TRADE_METER_ID", today+"."+JOB)
    monkeypatch.setenv("OPENAI_API_KEY", "PRIVATE")
    data = dict(model=ai.ASTRA_MODEL, usage={"input_tokens": 15, "output_tokens": 2})
    response = Mock(status_code=200)
    response.json.return_value = data
    monkeypatch.setattr(ai.requests, "post", Mock(return_value=response))
    assert ai.request_payload("PRIVATE", model=ai.ASTRA_MODEL, timeout=1) == data
    response.json.return_value = {"code": 0, "data": {"fields": ["x"], "items": [[1]]}}
    transport.TushareMirrorClient("PRIVATE").query("daily")
    response.json.return_value = {"errcode": 0}
    monkeypatch.setattr(transport.requests.Session, "post", Mock(return_value=response))
    assert DingTalkPusher({})._post("PRIVATE", {"text": "PRIVATE"})
    meter.count("PRIVATE")
    meter._save()
    path = tmp_path / "data/runs/schedule" / today / (JOB+".counts")
    assert "PRIVATE" not in path.read_text()
    counts = health._counts(path)
    assert counts["tushare"] == counts["ai"] == counts["ding_ack"] == counts["priced"] == 1
    assert counts["micro_usd"] == 230 and counts["output_tokens"] == 2
    path.write_text(json.dumps({"priced": 1}))
    with pytest.raises(ValueError):
        health._counts(path)


def test_all_direct_launchers_covered_without_instrumenting_disabled_or_independent():
    from services.schedule_audit import LABELS
    for job in LABELS.keys() - health.PASSIVE - health.GROUPS - health.EVENING.keys():
        file = "today" if job in ("today-pre", "today-post") else job
        assert "run-clock.sh" in (ROOT / "deploy/launchd" / f"{file}-runner.sh").read_text()


def test_unreadable_clock_is_not_a_crash_and_unloaded_is_distinct(tmp_path):
    file = tmp_path / "Library/LaunchAgents" / (health.PREFIX + JOB + ".plist")
    file.parent.mkdir(parents=True)
    file.write_text('<?xml version="1.0"?><plist><dict>')
    data = health.summarize(tmp_path, tmp_path, JOB, NOW.date(), NOW, "未加载")
    assert data["plan"] is None
    assert health.daily_issues([], NOW.date(), data) == {"schedule": 1, "unloaded": 1}
    unknown = health.summarize(tmp_path, tmp_path, JOB, NOW.date(), NOW, None)
    assert "unloaded" not in health.daily_issues([], NOW.date(), unknown)


@pytest.mark.parametrize("body,issue", [
    ("expired before start", "expired"), ("starting\nstart failed OSError", "start_failed"),
    ("starting\nrunner failed to start failed", "start_failed"), ("???", "invalid"),
])
def test_planned_but_not_started_has_distinct_evidence(tmp_path, body, issue):
    folder = tmp_path / "data/runs/report-slots/course-models"
    folder.mkdir(parents=True)
    (folder / f"{DAY}-0935.log").write_text(f"{NOW.isoformat()} 0935 {body}\n")
    stats = health.summarize(tmp_path, tmp_path, "course-models", NOW.date(), NOW, None)
    assert issue in stats["problems"] and not stats["today_open"] and not stats["starts"]


def test_independent_responses_adapter_preserves_price_in_empty_workdir(tmp_path):
    import sys
    # 模拟 llm_cli 使用绝对脚本而非以包名导入，不读取网络或本机配置。
    snippet = """
from pathlib import Path
import os, sys
from datetime import datetime
from zoneinfo import ZoneInfo
sys.path.insert(0, sys.argv[1])
import schedule_meter as m
import openai_responses as api
m.ROOT = Path.cwd()
os.environ["TRADE_METER_ID"] = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()+".trend-leader"
api._observe_request()
api._observe_request(api.ASTRA_MODEL, dict(model=api.ASTRA_MODEL,usage=dict(input_tokens=10,output_tokens=2)))
"""
    subprocess.run([sys.executable, "-I", "-B", "-c", snippet, str(ROOT / "scripts/utils")],
                   check=True, cwd=tmp_path, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"})
    assert health._counts(next(tmp_path.rglob("*.counts")))["micro_usd"] == 180


def test_group_keeps_bad_counts_and_prioritizes_current_slot_failure(tmp_path):
    clock = tmp_path / "data/runs/report-slots/evening-scans"
    clock.mkdir(parents=True)
    yesterday = NOW - timedelta(days=1, minutes=10)
    (clock / "2026-12-24-value-watch.log").write_text(
        f"{yesterday.isoformat()} value-watch starting\n{yesterday.isoformat()} value-watch exit 0\n")
    (clock / f"{DAY}-value-watch.log").write_text(f"{NOW.isoformat()} value-watch starting\nstart failed OSError\n")
    (clock / f"{DAY}-string-yang.log").write_text("corrupt")
    folder = tmp_path / "data/runs/schedule" / DAY
    folder.mkdir(parents=True)
    (folder / "value-watch.counts").write_text("{")
    (folder / "trend-leader.counts").write_text('{"ai": 2}')
    h = health.summarize(tmp_path, tmp_path, "evening-scans", NOW.date(), NOW, "已加载")
    assert h["counts"] == {"ai": 2} and h["invalid"] == 2 and h["bad_counts"] == 1
    assert h["problems"]["invalid"] == h["problems"]["meter_invalid"] == h["problems"]["start_failed"] == 1
    rendered = page.execution(h)
    assert "价值观察 当日启动失败" in rendered and "价值观察 计量记录异常" in rendered
    assert "价值观察 12-24" not in rendered and "仅列可核验部分" in rendered
