"""只读月报仅使用临时回执、模拟来源和本地 HTML。"""
import hashlib
import json
from pathlib import Path
import sqlite3

import pytest

from services import schedule_audit as a
from tools import schedule_audit as cli

DAY = "2026-12-01"
END = a.date.fromisoformat(DAY)
STAMP = DAY + "T23:25:00+08:00"


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    class Fixed(a.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromisoformat("2026-12-26T17:00:00+08:00")
    monkeypatch.setattr(a, "datetime", Fixed)
    monkeypatch.setattr(cli, "datetime", Fixed)


def put(path, value):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(value))


def course_pair(root):
    folder = root / "course-models/scheduled/runs" / DAY / "0935"
    put(folder / "scan.json", dict(day=DAY, slot="0935", input_by="launchd", status="partial",
                                   sample=False, card="example"))
    card = folder / "card.md"
    card.write_text("example")
    return folder, dict(input_by="launchd", attempted_at=DAY+"T09:35:01+08:00", status="sent",
                        http_status=200, errcode=0, card_sha256=hashlib.sha256(card.read_bytes()).hexdigest())


@pytest.mark.parametrize("change", [{}, {"errcode": False}, {"http_status": 200.0}, {"input_by": "USER"},
                                    {"card_sha256": "other"}, {"attempted_at": STAMP}, {"status": "failed"}])
def test_course_status_not_inferred_from_delivery(tmp_path, change):
    folder, r = course_pair(tmp_path)
    put(folder / "receipt.json", dict(r, **change))
    event = a.course(tmp_path, DAY, "0935")
    assert event["status"] == "partial" and event["sent"] == (None if change else 1)
    (folder / "card.md").write_text("changed")
    assert a.course(tmp_path, DAY, "0935")["sent"] is None


@pytest.mark.parametrize("case", ["ok", "page", "code", "count", "hash", "report", "actor", "duplicate", "early", "cutoff", "delayed", "ontime", "late_status"])
def test_board_status_only_legacy_kept_separate(tmp_path, monkeypatch, case):
    folder = tmp_path / "board-break-intraday" / "live" / DAY / "tail"
    put(folder / "one/manifest.json", {})
    cutoff = DAY+"T14:50:00+08:00"
    early = DAY+"T14:49:59+08:00"
    status = "complete" if case in ("delayed", "ontime", "late_status") else "source_failed"
    result = dict(date=DAY, stage="tail", mode="live", status=status, input_by="USER",
                  cutoff=early if case == "cutoff" else cutoff,
                  started_at=early if case == "early" else cutoff, finished_at=DAY+"T14:50:08+08:00")
    monkeypatch.setattr(a.store, "load", lambda _: (result, "key"))
    page = dict(page=True if case == "page" else 1, status="sent",
                platform=dict(http_status=200, errcode=False if case == "code" else 0))
    receipt = dict(manifest_sha256="other" if case == "hash" else "key", report_status=status,
                   input_by="launchd" if case == "actor" else "USER", status="sent",
                   at=DAY+"T15:00:00+08:00" if case in ("ontime", "late_status") else STAMP,
                   message_kind="report" if case in ("report", "delayed", "ontime") else "status", pages=[page], pages_total=1,
                   pages_sent=1.0 if case == "count" else 1, pages_attempted=1, pages_unattempted=0)
    put(tmp_path / "board-break-intraday/delivery" / f"{DAY}-tail-result.json", receipt)
    if case == "duplicate":
        put(folder / "two/manifest.json", {})
    if case in ("duplicate", "early", "cutoff"):
        with pytest.raises(ValueError):
            a.board(tmp_path, DAY, "tail")
        return
    event = a.board(tmp_path, DAY, "tail")
    assert event["status"] == status and event["legacy"] and event["seconds"] == 8
    assert event["sent"] == (1 if case in ("ok", "ontime", "late_status") else None)
    if case == "late_status":
        assert event["status_only"] is True


def test_meter_recalculates_fees_and_does_not_charge_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(a, "get_readonly_connection", lambda _: sqlite3.connect(":memory:"))
    monkeypatch.setattr(a.pilot, "calendar", lambda *args, **kw: ([], 1))
    usage = a.review.usage({"usage": {"input_tokens": 20, "output_tokens": 10}})
    day = a.pilot.START.isoformat()
    run = dict(date=day, run_day=day, input_by="launchd", mode="scheduled", version=a.review.VERSION,
               model=a.review.MODEL, status="partial", ordinal=1, started_at=day+"T22:45:10+08:00",
               rows=[{"usage": usage, "hold": 1500, "input_sha256": "1"*64}, {"status": "not_run"}])
    p = tmp_path / "shape-pilot/scheduled" / day / "report.json"
    put(p, {"sha256": a.pilot.checksum(run), "data": run})
    result = a.shape(tmp_path, day)
    assert result["unmetered"] == 1 and result["usage"][0][1]["micro_usd"] == 600
    for bad in [dict(run, ordinal=2), dict(run, ordinal=21), dict(run, ordinal=True), dict(run, started_at=day+"T22:44:59+08:00"),
                dict(run, started_at=day+"T23:55:00+08:00"), dict(run, rows=[dict(run["rows"][0], hold=0)]),
                dict(run, rows=[dict(run["rows"][0], usage=dict(usage, estimated_writes=1))]),
                dict(run, rows=[dict(run["rows"][0], usage=dict(usage, micro_usd=1))])]:
        put(p, {"sha256": a.pilot.checksum(bad), "data": bad})
        with pytest.raises(ValueError):
            a.shape(tmp_path, day)
    put(p, {"sha256": "bad", "data": run})
    with pytest.raises(ValueError):
        a.shape(tmp_path, day)


def test_log_counts_and_absent_metrics_are_distinct(tmp_path):
    f = tmp_path / "safe.log"
    assert a.quote_log(f, [DAY]) == ({}, None)
    header = DAY+" 20:10:00,012 [INFO] provider: "
    row = header + "[post-close-quotes] day=20261201 job=today-post action="
    f.write_text("\n".join([row+"miss", row+"stored", row+"hit", row+"busy",
                            row.replace("20261201", "20261130")+"hit",
                            row.replace("20:10", "14:10")+"hit", header+"[market_daily_quotes] 20261201 已返回"]))
    assert a.quote_log(f, [DAY]) == ({"today-post": dict(hits=1, requests=3, rejected=0)}, 1)


def test_missing_unknown_partial_and_escaped_local_report(tmp_path):
    base = tmp_path / "data/reports"
    folder, receipt = course_pair(base)
    put(folder / "receipt.json", receipt)
    key = tmp_path / "Library/LaunchAgents/com.alyx.tradesystem.course-models.plist"
    key.parent.mkdir(parents=True)
    key.touch()
    cfg = tmp_path / ".codex/automations/one/automation.toml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text('name="交易系统每周缓存清理"\nstatus="ACTIVE"\nprompt="PRIVATE"')
    assert a.open_days(tmp_path, END) == ([], [DAY])
    con = sqlite3.connect(tmp_path / "data/trade.db")
    con.executescript("CREATE TABLE trade_calendar (date,exchange,is_open);"
                      "INSERT INTO trade_calendar VALUES ('2026-12-01','SSE',1);")
    con.close()
    data = a.report(tmp_path, END, tmp_path)
    assert data["inventory"] == {"launchd": 1, "Codex": 1}
    assert data["usage"] is data["requests"] is None
    assert data["tasks"][0]["states"] == {"partial": 1} and data["tasks"][0]["gaps"] == 3
    assert data["tasks"][1]["runs"] is None
    data["tasks"][0]["label"] = "<script>bad()</script>"
    out = cli.render(data, "USER")
    assert "PRIVATE" not in out and "<script>bad()" not in out and "&lt;script&gt;" in out
    assert "https://" not in out and "未核验" in out and "待观测" in out
    assert cli.save(tmp_path, END, out).read_text() == out


def test_strict_sample_only_and_no_duplicate_cohort(tmp_path, monkeypatch):
    from backtest.scorecard import storage
    h = {"n": 2, "days": 1, "mean_daily": .012}
    row = dict(cohort="all", origin="archive", stage="day", title="demo", id="a", daily=[dict(day=DAY, batch="test")],
               scopes={"strict": {"horizons": {"1": h}}, "observed": {"horizons": {"1": {"mean_daily": 99}}}})
    doc = dict(date=DAY, days=[DAY], status="partial", today_status="partial", start=DAY,
               rows=[row, dict(row, cohort="pk3"), dict(row, origin="recomputed")])
    monkeypatch.setattr(storage, "read", lambda *_: json.dumps(doc))
    data = a.downstream(tmp_path, dict(score_id="test", day=DAY, status="partial"))
    assert len(data["rows"]) == 1 and data["rows"][0]["mean"] == .012 and data["rows"][0]["linked"] == 1
    h["n"] = 0
    assert a.downstream(tmp_path, dict(score_id="test", day=DAY, status="partial"))["rows"][0]["mean"] is None


def test_manual_preview_does_not_write_and_wrong_actor_is_blocked(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    args = ["--date", DAY, "--no-push", "--input-by"]
    assert cli.main(args+["USER"]) == 0
    assert json.loads(capsys.readouterr().out)["unknown_dates"] == [DAY]
    assert not (tmp_path / "data").exists()
    with pytest.raises(SystemExit):
        cli.main(args+["launchd", "--save"])
    assert not (tmp_path / "data").exists()


@pytest.mark.parametrize("case", ["match", "bad_digest", "wrong_id", "early", "view_errors"])
def test_score_receipt_bound_to_actual_message(tmp_path, monkeypatch, case):
    from backtest.scorecard import brief, storage
    meta = dict(schema="s", date=DAY, status="partial", today_status="partial", start=DAY, signals=1, today_signals=1,
                score_id="sc-20261201-id", created_at=STAMP,
                request=dict(lookback=36, standard=True, input_by="launchd", strategies=["example"]))
    root = tmp_path / "backtest"
    (root / "scorecards" / meta["score_id"]).mkdir(parents=True)
    monkeypatch.setattr(storage, "load", lambda *_: meta)
    monkeypatch.setattr(storage, "read", lambda *_: json.dumps(dict(meta, strategies=["example"])))
    monkeypatch.setattr(brief, "render_brief", lambda _: "详情见桌面「回测看板」。")
    body = "看板更新异常，请核对日期。" if case == "view_errors" else "详情见桌面「回测看板」。"
    receipt = dict(date=DAY, status="sent", channel="dingtalk", started_at=STAMP, finished_at=STAMP,
                   score_id=meta["score_id"], text_sha256=hashlib.sha256(body.encode()).hexdigest())
    if case == "bad_digest":
        receipt["text_sha256"] = "a"*64
    if case == "wrong_id":
        receipt["score_id"] = "other"
    if case == "early":
        receipt["started_at"] = DAY+"T22:00:00+08:00"
    put(root / "dingtalk" / (DAY+".json"), receipt)
    assert a.score(tmp_path, DAY)["sent"] == (1 if case in ("match", "view_errors") else None)
