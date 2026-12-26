"""0811 本地跨日交接与参数隔离。"""

import json
import sqlite3
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
from providers.base import DataResult
from services import course_0811 as s
from services import course_0811_monitor as m
from services.board_break_intraday.data import normalize_minutes
from tools import course_0811 as cli

D = "2026-12-11"
P = "2026-12-10"
C = "600001.SH"
HIT = {
    "code": C,
    "name": "测试股",
    "yin": 1,
    "first_yin": P,
    "line": 10,
    "floor": 9.5,
    "close": 9.9,
    "broken": False,
    "already_crossed": False,
}


def clock(day, t):
    return datetime.fromisoformat(day + "T" + t).replace(tzinfo=s.SHANGHAI_TZ)


def parent():
    return {
        "gaps": [],
        "discovery": "complete",
        "seeds": [],
        "groups": [],
        "waves": [],
        "feedback": [],
        "followups": [],
        "status": "complete",
        "expected": 1,
        "evaluated": 1,
        "ladder": {"hits": [dict(HIT)], "evaluated": 1, "expected": 1, "status": "complete"},
    }


def minutes(code, day, cutoff, mode, *, verify_rows, fallback_round):
    raw = [
        {
            "ts_code": code,
            "trade_time": f"{day} 09:{31 + i}:00",
            "open": 10,
            "low": 9.9,
            "high": 10.6,
            "close": 10.1 + i * 0.01,
            "vol": (i + 1) * 100,
            "amount": (i + 1) * 1000,
        }
        for i in range(10)
    ]
    block = normalize_minutes(raw, code, day, cutoff)
    verify_rows(block["rows"])
    return dict(block, source="test", raw_sha256="test", requested_at="test")


class Feed:
    def __init__(self):
        self.sina = Mock()
        self.sina.get_realtime_quotes.return_value = DataResult(
            [{"code": C, "quote_date": D, "quote_time": "09:35:04", "open": 9.9, "pre_close": 9.9}], "sina"
        )

    minutes = staticmethod(minutes)


@pytest.fixture
def offline(tmp_path, monkeypatch):
    path = tmp_path / "local.db"
    con = sqlite3.connect(path)
    con.execute("create table trade_calendar(date text, is_open integer, exchange text)")
    start = clock(D, "00:00") - timedelta(days=450)
    for i in range(455):
        day = start + timedelta(days=i)
        con.execute(
            "insert into trade_calendar values (?,?,?)",
            (day.date().isoformat(), int(day.weekday() < 5), "SSE"),
        )
    con.commit()
    con.close()
    monkeypatch.setattr(
        s, "get_readonly_connection", lambda: sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    )
    monkeypatch.setattr(s, "shanghai_now", lambda: clock("2026-12-12", "09:00"))
    monkeypatch.setattr(s.course_0811_close, "scan", Mock(side_effect=lambda *a: parent()))
    mock_provider = Mock()
    mock_provider.get_market_daily_quotes.return_value = DataResult(
        [{"ts_code": C, "trade_date": D, "open": 9.9, "pre_close": 9.9}], "tushare:daily"
    )
    monitor = m.monitor
    monkeypatch.setattr(m, "monitor", lambda *a: monitor(*a, source_factory=Feed))
    return {"root": tmp_path / "reports", "tp": mock_provider, "actor": "USER", "live": False}


def test_strict_calendar_and_closed_day(offline):
    with s.get_readonly_connection() as db:
        assert s.open_days(db, "2026-12-14", 2) == [D, "2026-12-14"]
        assert s.open_days(db, "2026-12-12", 2) == []
        with pytest.raises(ValueError):
            s.open_days(db, "2026-12-16", 2)
    assert s.run("2026-12-06", "2015", **offline)["status"] == "market_closed"
    assert not offline["root"].exists()


def test_replay_immutable_dedup_and_no_future(offline):
    root = offline["root"] / "replay"
    first = s.run(P, "2015", **offline)
    assert first["status"] == "complete"
    sha = s.read_report(root, P, "2015", False)[1]
    assert s.run(P, "2015", **offline)["status"] == "already_archived"
    s.course_0811_close.scan.assert_called_once()
    a = s.run(D, "0935", **offline)
    assert a["status"] == "complete" and len(a["alerts"]) == 2
    assert a["alerts"][0]["at"] == "09:31"
    stored, _ = s.read_report(root, D, "0935", False)
    assert stored["parent_sha256"] == sha and stored["items"][0]["minutes"] == 5
    assert s.run(D, "0940", **offline)["alerts"] == []
    assert (root / D / "0935.md").read_text().count("上攻梯量") == 2
    assert not (offline["root"] / "scheduled").exists()
    with pytest.raises(ValueError):
        s.read_report(root, D, "0935", True)


def test_tampering_no_substitution(offline):
    path = Path(s.run(P, "2015", **offline)["path"]).with_suffix(".json")
    obj = json.loads(path.read_text())
    obj["report"]["ladder"]["hits"][0]["line"] = 1
    path.write_text(json.dumps(obj))
    report = s.run(D, "0935", **offline)
    assert report["status"] == "source_failed"
    offline["tp"].get_market_daily_quotes.assert_not_called()
    assert s.run(D, "2015", **offline)["status"] == "partial"
    assert s.read_report(offline["root"] / "replay", D, "2015", False)[0]["ladder"]["hits"]
    assert s.run("2026-12-09", "0935", **offline)["status"] == "source_failed"


def test_preview_and_window(offline, monkeypatch):
    preview = dict(offline, actor=None)
    assert "首阴日" in s.run(P, "2015", **preview)["markdown"]
    assert not offline["root"].exists()
    with pytest.raises(ValueError):
        s.run("2026-12-12", "2015", **preview)
    with pytest.raises(ValueError):
        s.run(D, "0936", **preview)
    with pytest.raises(ValueError):
        s.run(D, "0935", **dict(offline, live=True))
    live = dict(offline, live=True, actor="launchd")
    monkeypatch.setattr(s, "shanghai_now", lambda: clock(D, "09:37"))
    assert s.run(D, "0935", **live)["status"] == "outside_window"
    assert not offline["root"].exists()


def test_replay_cannot_feed_production(offline, monkeypatch):
    s.run(P, "2015", **offline)
    monkeypatch.setattr(s, "shanghai_now", lambda: clock(D, "09:35:10"))
    report = s.run(D, "0935", **dict(offline, live=True, actor="launchd"))
    assert report["status"] == "source_failed"
    assert "/scheduled/" in report["path"]


def test_formal_and_stale_reference(offline, monkeypatch):
    monkeypatch.setattr(s, "shanghai_now", lambda: clock(P, "20:30"))
    assert s.run(P, "2015", **dict(offline, live=True, actor="codex_automation"))["status"] == "complete"
    for slot, now, expected in (("0935", "09:35:10", "complete"), ("0950", "09:50:23", "source_failed")):
        monkeypatch.setattr(s, "shanghai_now", lambda now=now: clock(D, now))
        monkeypatch.setattr(m, "shanghai_now", s.shanghai_now)
        r = s.run(D, slot, **dict(offline, live=True, actor="launchd"))
        assert r["status"] == expected


def test_multiple_identities_price_scaling_and_no_signal_on_ex_date():
    p = parent()
    wave = dict(
        HIT, theme="题材", theme_code="885001.TI", rank=1, watch_ma=[144], next_line=10, next_mean_vol=10
    )
    p["waves"] = [wave]
    p["followups"] = [dict(HIT)]
    pool = m.watchlist(p)
    assert len(pool) == 1
    block = minutes(C, D, "09:35", "history", verify_rows=m._check_window, fallback_round=1)
    r = m.inspect(pool[C], block, {"open": 9.9, "pre_close": 9.9}, 10.5)
    assert r["waves"][0]["signal"] == "09:35"
    assert r["first_touch"] == "09:31" and r["opened"]
    assert {x["key"] for x in r["alerts"]} == {"ladder-breakout", "ladder-attack", "wave-885001.TI"}
    r = m.inspect(pool[C], block, {"open": 9.9, "pre_close": 4.95}, None)
    assert r["ladder"]["line"] == 5 and r["waves"][0]["volume_ratio"] is None
    assert not r["waves"][0]["signal"]


def test_zero_trade_is_a_break_in_the_sequence():
    block = minutes(C, D, "09:35", "history", verify_rows=m._check_window, fallback_round=1)
    block["rows"][2].update(vol=0, amount=0, low=1)
    m._check_window(block["rows"])
    r = m.inspect(dict(HIT, ladder=HIT, waves=[]), block, {"open": 9.9, "pre_close": 9.9}, None)
    assert r["traded_minutes"] == 4 and not r["ladder"]["attack"] and not r["ladder"]["breach"]
    block["rows"][2]["vol"] = 100
    with pytest.raises(ValueError):
        m._check_window(block["rows"])


def test_limit_at_open_precedes_first_minute_touch():
    block = minutes(C, D, "09:35", "history", verify_rows=m._check_window, fallback_round=1)
    stock = dict(HIT, waves=[])
    at_open = m.inspect(stock, block, {"open": 10.6, "pre_close": 9.9}, 10.6)
    first_minute = m.inspect(stock, block, {"open": 10.0, "pre_close": 9.9}, 10.6)
    assert at_open["first_touch"] == "09:30" and at_open["opened"]
    assert first_minute["first_touch"] == "09:31"


def test_early_breach_never_confirms_breakout():
    block = minutes(C, D, "09:35", "history", verify_rows=m._check_window, fallback_round=1)
    r = m.inspect(dict(HIT, ladder=HIT, waves=[]), block, {"open": 9.4, "pre_close": 9.9}, None)
    assert [a["key"] for a in r["alerts"]] == ["ladder-breach"]
    assert r["ladder"]["order"] == "先破位后越线"


@pytest.mark.parametrize(
    "args",
    [
        ["--date", P, "--save"],
        ["--date", D, "--input-by", "USER"],
        ["--tick"],
        ["--tick", "--save", "--input-by", "USER"],
        ["--date", P, "--push"],
        ["--date", P, "--save", "--input-by", "launchd"],
        ["--date", "2026-12-12"],
        ["--tick", "--slot", "0935", "--save", "--input-by", "launchd"],
    ],
)
def test_cli_guards(args, monkeypatch):
    monkeypatch.setattr(cli, "shanghai_now", lambda: clock("2026-12-12", "08:00"))
    monkeypatch.setattr(cli, "_init_tushare_provider", lambda: pytest.fail("不应请求行情"))
    with pytest.raises(SystemExit):
        cli.main(args)


@pytest.mark.parametrize(
    "t,summary,course",
    [
        ("0925", False, False),
        ("0930", True, False),
        ("0935", True, True),
        ("0940", False, True),
        ("0947", False, False),
        ("1130", True, True),
        ("1135", True, False),
        ("1245", False, False),
        ("1300", True, False),
        ("1305", True, True),
        ("1456", False, True),
        ("1501", True, True),
        ("1505", True, False),
    ],
)
def test_minute_runner_preserves_old_windows(tmp_path, t, summary, course):
    runner = Path(__file__).resolve().parents[2] / "deploy/launchd/intraday-summary-runner.sh"
    program = (
        runner.read_text()
        .replace("/Users/alyx/tradeSystem", str(tmp_path))
        .replace("$(TZ=Asia/Shanghai /bin/date '+%u')", "5")
        .replace("$(TZ=Asia/Shanghai /bin/date '+%H%M')", t)
    )
    executable = tmp_path / "scripts/project-python"
    executable.parent.mkdir()
    executable.write_text('#!/bin/bash\necho "$*" >> called\n[[ "$*" != *0811* ]]\n')
    executable.chmod(0o700)
    result = subprocess.run(
        ["/bin/bash", "-c", program],
        cwd=tmp_path,
        env={"HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    calls = (tmp_path / "called").read_text() if (tmp_path / "called").exists() else ""
    assert calls.count("intraday-summary run") == int(summary)
    assert calls.count("course_0811.py --tick --save --input-by launchd --no-push") == int(course)


def test_track_expiry_and_no_rerank_when_intermediate_missing(offline):
    root = offline["root"] / "replay"
    old = {
        "date": P,
        "code": "885123.TI",
        "name": "样本题材",
        "limit_count": 10,
        "top": [{"code": str(i)} for i in range(5)],
    }
    s.course_0811_close.scan.side_effect = lambda *_: dict(parent(), seeds=[old])
    s.run(P, "2015", **offline)
    active, gaps, blocked, uncertain = s.active_groups(root, [P, D, "2026-12-14"], False)
    assert active[old["code"]] == old and len(gaps) == 1
    assert not blocked and not uncertain
    dates = [(clock(P, "00:00") + timedelta(days=i)).date().isoformat() for i in range(121)]
    assert s.active_groups(root, dates, False) == ({}, [], set(), [])
    s.course_0811_close.scan.side_effect = lambda *_: dict(parent(), groups=[old])
    s.run(D, "2015", **offline)
    (root / P / "2015.json").unlink()
    active, gaps, blocked, uncertain = s.active_groups(root, [P, D, "2026-12-14"], False)
    assert not active and gaps and blocked == {old["code"]} and not uncertain
    assert s.active_groups(root, [P, D], False)[3] == [P]


def test_cli_missed_and_lunch_slots_do_nothing(monkeypatch):
    monkeypatch.setattr(cli, "ClosedMarketSource", lambda: pytest.fail("跳过时不初始化行情源"))
    for t in ("09:30", "09:35:05", "10:07", "11:35", "13:00", "15:05"):
        monkeypatch.setattr(cli, "shanghai_now", lambda t=t: clock(D, t))
        assert cli.main(["--tick", "--save", "--input-by", "launchd"]) == 0


def test_missing_and_corrupt_slot_preserve_observations(offline):
    s.run(P, "2015", **offline)
    r = s.run(D, "0940", **offline)
    assert r["alerts"] == [] and r["evaluated"] == 1
    root = offline["root"] / "replay"
    assert s.read_report(root, D, "0940", False)[0]["items"][0]["ladder"]["breakout"] == "09:31"
    (root / D / "0935.json").write_text("broken")
    preview = dict(offline, actor=None)
    r = s.run(D, "0940", **preview)
    assert r["status"] == "partial" and r["evaluated"] == 1
    assert "暂停提醒" in r["markdown"] and "09:31" in r["markdown"]


def test_only_current_window_including_open_and_lunch(tmp_path):
    signals = [
        {"at": t, "key": t, "label": t} for t in ("09:30", "09:35", "11:30", "13:01", "13:05", "13:06")
    ]
    report = {"date": D, "items": [dict(HIT, alerts=signals)]}
    for slot, expected in (("0935", ["09:30", "09:35"]), ("1305", ["13:01", "13:05"]), ("1310", ["13:06"])):
        result = s.alerts(tmp_path, dict(report, slot=slot), True)
        assert [e["at"] for e in result] == expected


def test_first_ties_need_all_five_qualified():
    codes = [str(i) for i in range(5)]
    group = {"code": "A", "name": "题材", "top": [{"code": c} for c in codes]}
    rows = [
        {
            "code": c,
            "name": c,
            "change_pct": 1,
            "first_touch": "09:35",
            "up_limit": 11,
            "waves": [
                {
                    "theme_code": "A",
                    "signal": "09:32" if c in ("1", "2") else None,
                    "qualified_known": True,
                    "watch_ma": [144],
                    "volume_ratio": 2,
                }
            ],
        }
        for c in codes
    ]
    result = m.groups_at_cutoff([group], rows)[0]
    assert result["first_reclaim"] == {"at": "09:32", "codes": ["1", "2"]}
    assert result["first_touch"]["codes"] == result["strongest"] == codes
    rows[0]["waves"][0]["volume_ratio"] = None
    assert m.groups_at_cutoff([group], rows)[0]["first_reclaim"] is None
    rows[0]["waves"] = []
    del rows[1]["up_limit"]
    result = m.groups_at_cutoff([group], rows)[0]
    assert result["reclaim_coverage"] == 4 and result["first_reclaim"] is result["first_touch"] is None


def test_source_change_only_compares_shared_minutes(offline):
    s.run(P, "2015", **offline)
    s.run(D, "0935", **offline)
    root = offline["root"] / "replay"
    report, _ = s.read_report(root, D, "0935", False)
    prior = report["items"][0]
    current = dict(
        prior,
        source="tdx:test",
        ladder=dict(prior["ladder"], reverse="09:38"),
        alerts=[{"at": "09:38", "key": "ladder-reverse", "label": "倒梯量"}],
    )
    update = dict(report, slot="0940", items=[current])
    assert s.alerts(root, update, False)[0]["at"] == "09:38"
    assert "source_discrepancy" not in current
    current["ladder"]["attack"] = None
    assert not s.alerts(root, update, False)
    assert "上攻梯量 09:33 / —" in current["source_discrepancy"]
    assert "倒梯量" not in current["source_discrepancy"]
    assert current["ladder"]["reverse"] == "09:38"


def test_source_initialization_follows_local_checks(offline):
    factory = Mock(side_effect=AssertionError("不应访问行情"))
    lazy = dict(offline, tp=None, provider_factory=factory)
    assert s.run("2026-12-06", "2015", **lazy)["status"] == "market_closed"
    assert s.run(D, "0935", **lazy)["status"] == "source_failed"
    s.run(P, "2015", **offline)
    assert s.run(P, "2015", **lazy)["status"] == "already_archived"
    factory.assert_not_called()


def test_long_window_gap_does_not_remove_fixed_seat():
    p = parent()
    p["ladder"]["hits"] = []
    p["waves"] = [dict(HIT, theme="题材", theme_code="A", rank=1, gap="ValueError")]
    stock = m.watchlist(p)[C]
    block = minutes(C, D, "09:35", "history", verify_rows=m._check_window, fallback_round=1)
    r = m.inspect(stock, block, {"open": 9.9, "pre_close": 9.9}, 10.5)
    assert r["opened"] and not r["waves"][0]["qualified_known"]
    assert not r["alerts"] and r["waves"][0]["signal"] is None


def test_followup_minutes_use_previous_traded_close():
    block = minutes(C, D, "09:35", "history", verify_rows=m._check_window, fallback_round=1)
    for b in block["rows"]:
        b["open"] = 10.4
    r = m.inspect(dict(HIT, waves=[], followup=HIT), block, {"open": 9.9, "pre_close": 9.9}, None)
    assert r["followup"]["red_minutes"] == 5 and r["followup"]["green_minutes"] == 0
    assert not r["alerts"]


def test_guard_all_slots_and_correct_schedule_identity(monkeypatch):
    run = Mock(return_value={"status": "complete"})
    monkeypatch.setattr(cli.service, "run", run)
    monkeypatch.setattr(cli, "load_dotenv", lambda _: None)
    times = [clock(D, "09:35") + timedelta(minutes=5 * i, seconds=6) for i in range(24)]
    times += [clock(D, "13:05") + timedelta(minutes=5 * i, seconds=6) for i in range(24)]
    assert s.SLOTS == tuple(t.strftime("%H%M") for t in times)
    for t in times:
        monkeypatch.setattr(cli, "shanghai_now", lambda t=t: t)
        assert cli.main(["--tick", "--save", "--input-by", "launchd", "--no-push"]) == 0
        assert run.call_args.args == (D, t.strftime("%H%M"))
        assert run.call_args.kwargs["live"] and run.call_args.kwargs["actor"] == "launchd"


@pytest.mark.parametrize("stage", ["before_review", "no_review", "review_failure"])
def test_close_collection_once_and_local_only(offline, monkeypatch, stage):
    """同一 20:15 入口的相邻任务有无复核、复核失败，都只产生一份独立本地观察。"""
    from automations import course_models_daily as job

    monkeypatch.setattr(job, "ROOT", offline["root"] / "scheduled")
    monkeypatch.setattr(job, "shanghai_now", lambda: clock(D, "20:15:10"))
    monkeypatch.setattr(s, "shanghai_now", job.shanghai_now)
    monkeypatch.setattr(job, "load_dotenv", lambda *_: None)
    monkeypatch.setattr(job, "_init_tushare_provider", lambda: offline["tp"])
    monkeypatch.setattr(job.scanner, "load_verified_calendar_map", lambda *_: {D: True, P: True})
    monkeypatch.setattr(job, "scan", lambda *_: ({}, None))
    monkeypatch.setattr(job, "render", lambda *a, **kw: ("旧卡片", "原文"))
    monkeypatch.setattr(job, "combinations", lambda *_: {})
    monkeypatch.setattr(s, "run", Mock(wraps=s.run))
    review_inputs = []

    def adjacent(*args, **kwargs):
        if stage != "no_review":
            review_inputs.append((kwargs["before_review"](), s.run.call_count))
        if stage == "review_failure":
            raise RuntimeError("上游复核不可用")
        return {"status": "complete"}

    monkeypatch.setattr(job.course_0823, "run", adjacent)
    monkeypatch.setattr(job, "dispatched", lambda *args: True)
    monkeypatch.setattr(job.shape_review, "network_settings", lambda: {})
    monkeypatch.setattr(job.shape_review, "review_batch", Mock(return_value={}))
    monkeypatch.setattr(job, "_run_yin_break_tracker", Mock(return_value={"status": "complete"}))
    monkeypatch.setattr(job, "deliver", Mock(return_value={"status": "sent", "http_status": 200, "errcode": 0}))
    monkeypatch.setattr(job, "confirmed", lambda *args: True)
    assert job.main(["--slot", "2015", "--save", "--input-by", "launchd", "--push"]) == 0
    assert review_inputs == ([] if stage == "no_review" else [(None, 1)])
    s.run.assert_called_once()
    job.deliver.assert_called_once()
    assert job.deliver.call_args.args[2] == "原文"
    report, _ = s.read_report(offline["root"] / "0811" / "scheduled", D, "2015", True)
    assert report["ladder"]["hits"] == [HIT]
    output = job.ROOT / "runs" / D / "2015"
    assert (output / "card.md").read_text() == "原文"
    assert "course_0811" not in json.loads((output / "scan.json").read_text())


@pytest.mark.parametrize("exit_code", [0, 7])
def test_summary_only_records_exit_status(tmp_path, exit_code):
    launch = Path(__file__).resolve().parents[2] / "deploy/launchd"
    clock = tmp_path / "deploy/launchd/run-clock.sh"
    clock.parent.mkdir(parents=True)
    clock.write_bytes((launch / "run-clock.sh").read_bytes())
    executable = tmp_path / "scripts/project-python"
    executable.parent.mkdir()
    executable.write_text(f"#!/bin/bash\nexit {exit_code}\n")
    executable.chmod(0o700)
    program = ((launch / "intraday-summary-runner.sh").read_text()
               .replace("/Users/alyx/tradeSystem", str(tmp_path))
               .replace("$(TZ=Asia/Shanghai /bin/date '+%u')", "5")
               .replace("$(TZ=Asia/Shanghai /bin/date '+%H%M')", "0930"))
    result = subprocess.run(["/bin/bash", "-c", program], cwd=tmp_path, capture_output=True,
                            env={"HOME": str(tmp_path), "XPC_SERVICE_NAME": "com.alyx.tradesystem.intraday-summary"})
    assert result.returncode == exit_code
    end, = (tmp_path / "data/runs/schedule").glob("*/intraday-summary.*.end")
    assert int(end.read_text().split()[1]) == exit_code
