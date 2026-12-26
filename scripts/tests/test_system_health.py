"""两次巡检只使用隔离日历、伪造时钟和脱敏回执。"""
from datetime import date, datetime
import json
from pathlib import Path
import plistlib
import sqlite3
import subprocess

import pytest

from services import system_health as health
from tools import system_health as cli


DAY = "2026-12-25"
NOW = datetime.fromisoformat(DAY + "T23:31:00+08:00")
ROOT = Path(__file__).resolve().parents[2]


def database(root, flags):
    (root / "data").mkdir(exist_ok=True)
    db = sqlite3.connect(root / "data/trade.db")
    db.execute("CREATE TABLE trade_calendar(date,exchange,is_open)")
    db.executemany("INSERT INTO trade_calendar VALUES (?,'SSE',?)", flags)
    db.commit()
    db.close()


@pytest.mark.parametrize("flag", [None, 2, 0, "1"])
def test_calendar_never_guesses(tmp_path, flag, monkeypatch):
    database(tmp_path, [(DAY, flag)])
    monkeypatch.setattr(health, "jobs", lambda *_: pytest.fail("不应读取调度"))
    report = health.inspect(tmp_path, tmp_path, DAY, "pre", NOW)
    assert report["state"] == ("skipped" if flag == 0 else "blocked")


def test_calendar_cross_year_stops_on_gap_and_duplicate(tmp_path):
    database(tmp_path, [("2026-12-31", 1), ("2027-01-01", 0), ("2027-01-02", 0),
                        ("2027-01-03", 0), ("2027-01-04", 1), ("2027-01-05", 1)])
    with sqlite3.connect(tmp_path / "data/trade.db") as db:
        day = date(2027, 1, 4)
        assert health.calendar(db, day) == (1, ["2026-12-31"], 13)
        db.execute("INSERT INTO trade_calendar VALUES ('2027-01-02','SSE',0)")
        assert health.calendar(db, day)[1] == []
        db.execute("INSERT INTO trade_calendar VALUES ('2027-01-04','SSE',1)")
        assert health.calendar(db, day)[0] is None


def test_missing_database_not_created(tmp_path):
    assert health.inspect(tmp_path, tmp_path, DAY, "pre", NOW)["state"] == "blocked"
    assert not (tmp_path / "data").exists()


def test_streaks_preserve_unknown_and_different_reason():
    current = health.row("leaders", "最票", "blocked", "缺口", "sector")
    other = dict(current, cause="calendar")
    good = health.row("leaders", "最票", "ok")
    for previous, count in [([], 1), ([[current]], 2), ([[current], [current]], 3),
                            ([[other], [current]], 1), ([[], [current]], 1)]:
        result = health.compare([current], previous)
        assert result[0]["days"] == count
        assert current.get("days") is None
    assert health.compare([good], [[current]])[0]["recovered"]
    unknown = dict(good, state="unverified")
    assert not health.compare([unknown], [[current]])[0]["recovered"]


def test_no_delivery_or_legacy_archive_as_success():
    event = dict(status="complete", legacy=True, sent=1)
    rows = health.event_rows("course-models.0935", "九点半", event)
    assert any(r["state"] == "unverified" for r in rows)
    event.update(legacy=False, status="partial", sent=None)
    rows = health.event_rows("course-models.0935", "九点半", event)
    assert [r["state"] for r in rows] == ["partial", "unverified"]
    event.update(delivery_failed=True)
    assert health.event_rows("course-models.0935", "九点半", event)[1]["state"] == "failed"
    event.update(delivery_failed=False, sent=1, status_only=True)
    assert health.event_rows("board.tail", "尾盘", event)[1]["state"] == "status_only"


def test_close_missing_start_and_two_different_slots(tmp_path):
    day = NOW.date()
    folder = tmp_path / "data/runs/report-slots/course-models"
    folder.mkdir(parents=True)
    (folder / (DAY + "-0935.log")).write_text(
        DAY+"T09:28:00+08:00 0935 starting\n"+DAY+"T09:35:12+08:00 0935 exit 0\n")
    row = health.process(tmp_path, "course-models", "课程", day, NOW, "09:28、13:53")
    assert row["state"] == "unverified" and "13:53" in row["detail"]
    (folder / (DAY + "-1400.log")).write_text(DAY+"T13:53:00+08:00 1400 expired before start\n")
    assert health.process(tmp_path, "course-models", "课程", day, NOW, "09:28、13:53")["state"] == "failed"
    assert health.process(tmp_path, "monthly-pattern", "月度", day, NOW, "当日无时点")["state"] == "skipped"


def test_plist_runner():
    launch = ROOT / "deploy/launchd"
    plist = plistlib.loads((launch / "com.alyx.tradesystem.system-preflight.plist").read_bytes())
    assert plist["StartCalendarInterval"] == [
        dict(Weekday=n, Hour=8, Minute=45) for n in range(1, 6)]
    assert not plist["RunAtLoad"] and "KeepAlive" not in plist
    runner = launch / "system-preflight-runner.sh"
    assert plist["ProgramArguments"] == ["/Users/alyx/tradeSystem/deploy/launchd/" + runner.name]
    assert ".env" not in runner.read_text() and "env -i" in runner.read_text()
    subprocess.run(["bash", "-n", runner], check=True)


@pytest.mark.parametrize("phase,hhmm,allowed", [
    ("pre", "08:44", False), ("pre", "08:45", True), ("pre", "09:00", False),
    ("close", "23:19", False), ("close", "23:20", True), ("close", "23:59", True)])
def test_guard(phase, hhmm, allowed):
    now = datetime.fromisoformat(DAY+"T"+hhmm+":00+08:00")
    service = "com.alyx.tradesystem." + ("system-preflight" if phase == "pre" else "no-new-low")
    assert cli.in_window(phase, DAY, service, now) is allowed
    assert not cli.in_window(phase, DAY, "other", now)
    assert not cli.in_window(phase, "2026-12-24", service, now)


def test_coverage_true_empty_vs_missing_and_wrong_date(tmp_path, monkeypatch):
    monkeypatch.setattr(health.task_evidence, "post",
                        lambda *_: dict(same=True, attention={}, nonfinite_blocks=0))
    raw = dict(date=DAY, market_strength=dict(trade_date=DAY, status="complete", coverage=dict(valid_count=5000)),
               limit_up=dict(count=0, stocks=[], _source="tushare:limit_list_d", trade_date=DAY),
               limit_down=dict(count=0, stocks=[], _source="tushare:limit_list_d", trade_date="2026-12-24"))
    monkeypatch.setattr(health.board_data, "archive", lambda *_: (raw, {}))
    monkeypatch.setattr(health, "coverage", lambda *_, **kw: dict(
        expected=4, verified=1, unknown_dates=[], waiting_dates=[], issues=[
            dict(interface="adj_factor", reason="空回包"),
            dict(interface="margin_detail", reason="待披露"), dict(interface="limit_step", reason="未执行")]))
    rows = {v["key"]: v["state"] for v in health.market(tmp_path, None, DAY, NOW, "close")}
    assert rows["limit_up"] == "empty" and rows["limit_down"] == "blocked"
    assert rows["ingest.adj_factor"] == "blocked" and rows["ingest.daily_basic"] == "ok"
    assert rows["ingest.margin_detail"] == "pending" and rows["ingest.limit_step"] == "missing_data"
    raw["market_strength"]["status"] = "partial"
    actual = next(r for r in health.market(tmp_path, None, DAY, NOW, "pre") if r["key"] == "quotes")
    assert actual["state"] == "partial" and not health.needs_attention(actual)


def test_pre_only_uses_prior_open_day_and_keeps_unknown(tmp_path, monkeypatch):
    database(tmp_path, [("2026-12-24", 1), (DAY, 1)])
    seen = []
    monkeypatch.setattr(health, "prerequisites", lambda _, day: seen.append(day) or [])
    monkeypatch.setattr(health, "market", lambda _, db, day, now, phase:
                        seen.append((day, phase, db.execute("pragma query_only").fetchone()[0])) or [])
    monkeypatch.setattr(health, "jobs", lambda *_: [])
    monkeypatch.setattr(health, "receipts", lambda *_: pytest.fail("不得提前检查当日收盘"))
    result = health.inspect(tmp_path, tmp_path, DAY, "pre", NOW)
    assert seen == [("2026-12-24", "pre", 1), "2026-12-24"]
    assert result["previous"] == "2026-12-24" and result["state"] == "attention"
    assert not (tmp_path / "data/reports").exists()


def test_calendar_and_redacted_leader_history(tmp_path):
    folder = tmp_path / "data/reports/daily-leaders/readiness"
    folder.mkdir(parents=True)
    sequence = []
    for i in range(25, 20, -1):
        d = f"2026-12-{i}"
        reason = "概念日线未完整覆盖目录 394/395，缺 886109.TI"
        doc = dict(date=d, state="blocked", attempts=24, input_by="launchd", source="sector_concept",
                   reason=reason, stopped_at=d+"T23:00:01+08:00")
        (folder / (d + ".json")).write_text(json.dumps(doc))
        sequence.append(health.past(tmp_path, d, "close"))
    r = health.compare(sequence[0], sequence[1:])[0]
    assert r["days"] == 5 and reason in r["detail"] and health.needs_attention(r)
    doc["reason"] = "PRIVATE"
    (folder / (d + ".json")).write_text(json.dumps(doc))
    assert "PRIVATE" not in str(health.past(tmp_path, d, "close"))


def test_local_files_private_once_and_history_disjoint(tmp_path, monkeypatch):
    notified = []
    monkeypatch.setattr(cli, "notify", notified.append)
    data = dict(schema="system-health-v1", date=DAY, phase="pre", input_by="USER", previous=None, state="attention",
                rows=health.compare([health.row("calendar", "<标签>", "blocked", "A&B")], []),
                checked_at=NOW.replace(hour=8, minute=46).isoformat())
    preview = cli.save(tmp_path, data)
    assert not notified and not health.past(tmp_path, DAY, "pre")
    assert "&lt;标签&gt;" in preview.read_text() and "A&amp;B" in preview.read_text()
    data["input_by"] = "launchd"
    path = cli.save(tmp_path, data)
    assert preview != path and path.stat().st_mode & 0o077 == 0
    assert health.past(tmp_path, DAY, "pre") == data["rows"]
    assert not health.past(tmp_path, DAY, "close")
    assert (path.parent / "latest-pre.html").read_bytes() == path.read_bytes()
    assert cli.save(tmp_path, data) == path and len(notified) == 1


def test_quiet_success_and_notification_uses_only_public_labels(monkeypatch):
    calls = []
    monkeypatch.setattr(cli.subprocess, "run", lambda a, **k: calls.append(a))
    data = dict(phase="pre", date=DAY, rows=health.compare([health.row("ok", "正常", "ok")], []))
    cli.notify(data)
    assert not calls
    data["rows"] = health.compare([health.row("x", "盘前归档", "blocked", "PRIVATE")], [])
    cli.notify(data)
    assert len(calls) == 1 and calls[0][0] == "/usr/bin/osascript"
    assert "PRIVATE" not in str(calls)


@pytest.mark.parametrize("state,kind", [
    ("quiet", "ok"), ("accepted", "ok"), ("unconfigured", "failed"),
    ("expired", "failed"), ("unknown", "unverified"), ("broken", "unverified")])
def test_intraday_binding_and_quiet_slots(tmp_path, monkeypatch, state, kind):
    from hashlib import sha256
    monkeypatch.setattr(health, "EVENT_SLOTS", [572])
    path = tmp_path / "intraday-events" / DAY / "one"
    path.mkdir(parents=True)
    at = DAY+"T09:32:00+08:00"
    report = dict(trade_date=DAY, scheduled_at=at, started_at=at, captured_at=at, status="partial",
                  input_by="launchd", snapshot=dict(trade_date=DAY, captured_at=at))
    raw = json.dumps(report).encode()
    digest = sha256(raw).hexdigest()
    (path / "report.json").write_bytes(raw)
    (path / "receipt.json").write_text(json.dumps(dict(report, batch="one", sha256=digest)))
    ack = dict(status=state, input_by="launchd", report_sha256=digest, trade_date=DAY,
               batch="other" if state == "broken" else "one", recorded_at=at, content="PRIVATE")
    (path / "delivery.json").write_text(json.dumps(ack))
    rows = health.intraday(tmp_path, DAY)
    assert rows[1]["state"] == kind and "PRIVATE" not in str(rows)
    assert rows[2]["state"] == "unverified"


def test_cli_preview_no_writes_or_late_triggers(tmp_path, monkeypatch, capsys):
    root = tmp_path / "tradeSystem"
    root.mkdir()
    database(root, [(DAY, 0)])
    monkeypatch.setattr(cli, "ROOT", root)
    monkeypatch.setattr(cli.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(cli, "notify", lambda _: pytest.fail("休市不提醒"))
    args = ["--date", DAY, "--phase", "close", "--no-push", "--input-by"]
    assert cli.main(args + ["USER", "--save"]) == 0
    assert "skipped" in capsys.readouterr().out
    assert cli.main(args + ["launchd", "--save"]) == 0
    assert not (root / "data/reports").exists()
    with pytest.raises(SystemExit):
        cli.main(["--phase", "pre", "--date", DAY, "--input-by", "USER"])


def test_missing_or_bad_ack_does_not_damage_samples(tmp_path, monkeypatch):
    monkeypatch.setattr(health, "EVENT_SLOTS", [572])
    path = tmp_path / "intraday-events" / DAY / "one"
    path.mkdir(parents=True)
    at = DAY+"T09:32:00+08:00"
    (path / "receipt.json").write_text(json.dumps(dict(input_by="launchd", scheduled_at=at,
                                                       batch="one", sha256="example")))
    monkeypatch.setattr(health, "read_report", lambda *_: {"status": "complete"})
    for status in (None, [], {}, "accepted"):
        if status is not None:
            (path / "delivery.json").write_text(json.dumps(dict(
                status=status, input_by="launchd", trade_date=DAY, recorded_at=at, batch="one", report_sha256="example")))
        result = health.intraday(tmp_path, DAY)
        assert result[0]["state"] == "complete"
        assert result[1]["state"] == "unverified" and health.needs_attention(result[1])


def test_slots_with_different_failures_never_join(tmp_path):
    day = NOW.date()
    folder = tmp_path / "data/runs/report-slots/course-models"
    folder.mkdir(parents=True)
    args = (tmp_path, "course-models", "课程", day, NOW, "09:28、13:53、14:43")
    one = health.process(*args)
    (folder / (DAY + "-0935.log")).write_text(
        DAY+"T09:28:00+08:00 0935 starting\n"+DAY+"T09:35:12+08:00 0935 exit 0\n")
    two = health.process(*args)
    assert health.compare([two], [[one]])[0]["days"] == 1
    (folder / (DAY + "-1400.log")).write_text(
        DAY+"T13:53:00+08:00 1400 starting\n"+DAY+"T14:00:12+08:00 1400 exit 75\n")
    three = health.process(*args)
    assert "退出 75" in three["detail"] and "14:43" in three["detail"]


def test_cross_check_missing_after_first_run_and_bad_json(tmp_path):
    path = tmp_path / "data/reports/system-health"
    path.mkdir(parents=True)
    assert not health.needs_attention(health.counterpart(tmp_path, DAY, "pre"))
    (path / "2026-12-24-pre.json").write_text("{}")
    assert health.needs_attention(health.counterpart(tmp_path, DAY, "pre"))
    (path / (DAY + "-pre.json")).write_text("PRIVATE")
    assert not health.past(tmp_path, DAY, "pre")
    assert health.needs_attention(health.counterpart(tmp_path, DAY, "pre"))


def test_signal_delivery_failed_is_not_platform_rejection():
    info = health.event_rows("no-new-low", "成绩单", dict(status="partial", delivery_failed=True, sent=None))
    assert info[1]["state"] == "unverified" and "发送器返回失败" in info[1]["detail"]


def test_day_factor_missing_or_invalid_stays_blocked(monkeypatch):
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE raw_interface_payloads(id,interface_name,stage,biz_date,target_date,payload_json)")
    db.execute("INSERT INTO raw_interface_payloads VALUES(1,'daily_basic','post_core',?,?,?)",
               (DAY, DAY, json.dumps(dict(rows=[dict(ts_code="000001.SZ"), dict(ts_code="000002.SZ")]))))
    assert health.factor_gap(db, DAY, NOW)
    monkeypatch.setattr(health, "interface_factors", lambda *_, **kw: ({"000001.SZ": 1}, "meta"))
    assert "1 只" in health.factor_gap(db, DAY, NOW)
    monkeypatch.setattr(health, "interface_factors", lambda *_, **kw: ({"000001.SZ": 1, "000002.SZ": 3}, "meta"))
    assert not health.factor_gap(db, DAY, NOW)
    db.close()


def test_morning_archive_in_future(tmp_path):
    d = tmp_path / "daily" / DAY
    d.mkdir(parents=True)
    (d / "pre-market.yaml").write_text(f"date: '{DAY}'\ngenerated_at: '{DAY}T10:00:00'\n")
    rows = health.local_checks(tmp_path, DAY, NOW.replace(hour=8, minute=45))
    assert next(r for r in rows if r["key"] == "morning")["state"] == "missing_data"


def test_score_delivery_flag_shared_between_phases(tmp_path, monkeypatch):
    base = tmp_path / "data/reports"
    monkeypatch.setattr(health.audit, "score", lambda *_: dict(status="complete", sent=None))
    assert "sent" not in health.score_event(base, DAY)
    (tmp_path / ".runtime").mkdir()
    (tmp_path / ".runtime/backtest-scorecard.dingtalk").touch()
    assert health.score_event(base, DAY)["sent"] is None


@pytest.mark.parametrize("phase,service,hhmm", [("pre", "system-preflight", "08:45"), ("close", "no-new-low", "23:30")])
def test_authorized_window_records_once_and_preview_remains_separate(tmp_path, monkeypatch, phase, service, hhmm):
    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromisoformat(DAY + "T" + hhmm + ":01+08:00")

    home = tmp_path.resolve()
    root = home / "tradeSystem"
    root.mkdir()
    database(root, [(DAY, 1)])
    calls = []
    monkeypatch.setattr(cli, "datetime", Fixed)
    monkeypatch.setattr(cli, "ROOT", root)
    monkeypatch.setattr(cli.Path, "home", lambda: home)
    monkeypatch.setenv("TRADE_AUDIT_SERVICE", "com.alyx.tradesystem." + service)
    monkeypatch.setattr(health, "jobs", lambda *_: [])
    monkeypatch.setattr(cli, "notify", calls.append)
    argv = ["--date", DAY, "--phase", phase, "--no-push", "--save", "--input-by"]
    assert cli.main(argv + ["launchd"]) == 0
    folder = root / "data/reports/system-health"
    official = (folder / f"{DAY}-{phase}.json").read_bytes()
    assert json.loads(official)["input_by"] == "launchd"
    assert cli.main(argv + ["launchd"]) == 0 and len(calls) == 1
    assert cli.main(argv + ["USER"]) == 0 and len(calls) == 1
    assert (folder / f"{DAY}-{phase}.json").read_bytes() == official
    assert (folder / f"preview-{DAY}-{phase}.html").is_file()
    assert (folder / f"latest-{phase}.html").is_file()


@pytest.mark.parametrize("count,codes,gaps,expected", [
    (0, [], [], "complete"), (1, ["000001.SZ"], [], "complete"),
    (1, [], [], "blocked"), (True, ["000001.SZ"], [], "blocked"),
    (2, ["000001.SZ"] * 2, [], "blocked"), (0, [], ["missing"], "blocked"),
])
def test_preflight_tail_members(tmp_path, monkeypatch, count, codes, gaps, expected):
    from services.board_break_intraday import service
    parent = dict(schema="board-break-intraday-v1", rules=service.RULES,
                  rules_sha256=service.RULES_HASH, candidate_coverage=True, status="complete",
                  candidate_count=count, candidates=[{"code": c} for c in codes], unverified=gaps)
    monkeypatch.setattr(health.audit.store, "latest", lambda *args: tmp_path)
    monkeypatch.setattr(health.audit.store, "load", lambda *args: (parent, None))
    assert health.prerequisites(tmp_path, DAY)[0]["state"] == expected


def test_wrong_clock_cannot_confirm_morning_run(tmp_path):
    data = dict(schema="system-health-v1", date=DAY, phase="pre", input_by="launchd", state="ok",
                checked_at=NOW.isoformat(), rows=[health.row("calendar", "日历", "ok")])
    path = tmp_path / "wrong.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        health.official(path, DAY, "pre")
