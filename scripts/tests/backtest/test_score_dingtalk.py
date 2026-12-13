"""正式出口仅用临时 SSE 日历、临时档案与模拟钉钉。"""

import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest
from automations import scorecard_dingtalk as notify
from backtest.data.calendar import local
from backtest.reports import archive
from backtest.scorecard import runner
from pushers.dingtalk_pusher import DingTalkPusher

from .test_scanners import volume
from .test_score_archive import DAYS, D


@pytest.fixture
def ready(source, monkeypatch):
    with sqlite3.connect(source / "data/trade.db") as db:
        for n in range(1, 200):
            d = date(2026, 11, 25) - timedelta(days=n)
            db.execute(
                "INSERT INTO trade_calendar VALUES(?,?,'SSE')",
                (d.isoformat(), int(d.weekday() < 5)),
            )
    for d in DAYS[-3:]:
        volume(source, d)
    source = source.resolve()
    (source / ".git").mkdir()
    flag = source / ".runtime/backtest-scorecard.dingtalk"
    flag.parent.mkdir()
    flag.touch(mode=0o600)
    out = source / "data/reports/backtest"
    monkeypatch.setattr(archive, "ROOT", source)
    monkeypatch.setattr(archive, "OUTPUT", out)
    reply = runner.run(
        source, out, D, 36, "launchd", now=local(D, "23:24"), sync_signals=True
    )
    assert reply["standard"] and reply["status"] == "partial"
    monkeypatch.setattr(notify, "ROOT", source)
    monkeypatch.setattr(notify, "_now", lambda: local(D, "23:26"))
    monkeypatch.setenv(
        "TRADESYSTEM_SCORECARD_SERVICE", "com.alyx.tradesystem.no-new-low"
    )
    monkeypatch.setenv("DINGTALK_WEBHOOK_TOKEN", "FAKE_TOKEN")
    monkeypatch.setenv("DINGTALK_WEBHOOK_SECRET", "FAKE_SECRET")
    calls = []

    def transport(self, url, payload):
        assert "FAKE_TOKEN" in url and "sign=" in url
        calls.append(payload)
        return True

    monkeypatch.setattr(DingTalkPusher, "_post", transport)
    return reply, out / "dingtalk" / (D + ".json"), calls


def test_receipt_dedups_even_after_different_score_id(ready, monkeypatch):
    reply, receipt, calls = ready
    assert notify.deliver(D, reply) == "sent"
    assert notify.deliver(D, reply) == "duplicate"
    # 已封存选股不会因补入原件而改变。用同日程序版本变化模拟另一次计分。
    monkeypatch.setattr(archive, "code_identity", lambda: {"commit": "updated"})
    changed = runner.run(
        notify.ROOT, receipt.parents[1], D, 36, "launchd", now=local(D, "23:25")
    )
    assert changed["score_id"] != reply["score_id"]
    assert notify.deliver(D, changed) == "duplicate"
    assert len(calls) == 1
    msg = calls[0]["markdown"]
    assert "策略日报" in msg["title"] and D in msg["text"]
    assert all(
        term not in msg["text"]
        for term in ("http", "FAKE_", str(notify.ROOT), "600000", "000001")
    )
    raw = receipt.read_text()
    evidence = json.loads(raw)
    assert (
        evidence["status"] == "sent"
        and evidence["score_id"] == reply["score_id"]
        and "FAKE_" not in raw
    )
    assert receipt.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize(
    "mode", ["wrong-service", "too-early", "late", "disabled", "closed"]
)
def test_no_manual_replays_or_old_deliveries(ready, monkeypatch, mode):
    reply, receipt, calls = ready
    if mode == "wrong-service":
        monkeypatch.delenv("TRADESYSTEM_SCORECARD_SERVICE")
    elif mode == "too-early":
        monkeypatch.setattr(notify, "_now", lambda: local(D, "23:19"))
    elif mode == "late":
        monkeypatch.setattr(notify, "_now", lambda: local("2026-12-12", "00:01"))
    elif mode == "disabled":
        (notify.ROOT / ".runtime/backtest-scorecard.dingtalk").unlink()
    else:
        reply = {"date": D, "status": "skipped", "local_only": True}
    assert notify.deliver(D, reply) == "skipped"
    assert not calls and not receipt.exists()


@pytest.mark.parametrize(
    "bad",
    ["date", "path", "standard", "count", "tamper", "actor", "flag", "link", "fake-id"],
)
def test_only_exact_verified_standard_archive_can_be_announced(ready, bad):
    reply, receipt, calls = ready
    if bad == "date":
        reply["date"] = DAYS[-2]
    elif bad == "path":
        reply["report"] = "/other/report.html"
    elif bad == "standard":
        reply["standard"] = False
    elif bad == "count":
        reply["today_signals"] = 999
    elif bad == "tamper":
        Path(reply["report"]).with_name("scorecard.json").write_text("{}")
    elif bad == "actor":
        reply = runner.run(
            notify.ROOT, receipt.parents[1], D, 36, "USER", now=local(D, "23:25")
        )
    elif bad == "flag":
        (notify.ROOT / ".runtime/backtest-scorecard.dingtalk").chmod(0o666)
    elif bad == "link":
        receipt.parent.symlink_to(notify.ROOT, target_is_directory=True)
    else:
        reply["score_id"] = "../private"
    with pytest.raises((ValueError, OSError)):
        notify.deliver(D, reply)
    assert not calls and not receipt.exists()


@pytest.mark.parametrize("error", ["false", "crash", "uncertain"])
def test_transport_failure_is_not_success_and_not_retried(ready, monkeypatch, error):
    reply, receipt, calls = ready

    def fail(*args):
        calls.append(1)
        assert json.loads(receipt.read_text())["status"] == "sending"
        if error == "crash":
            raise RuntimeError("FAKE_SECRET")
        return False

    monkeypatch.setattr(DingTalkPusher, "send_markdown", fail)
    if error == "uncertain":
        receipt.parent.mkdir()
        receipt.write_text('{"status":"sending"}')
    else:
        assert notify.deliver(D, reply) == "failed"
        assert json.loads(receipt.read_text())["status"] == "failed"
    assert notify.deliver(D, reply) == "unconfirmed"
    assert (
        len(calls) == int(error != "uncertain") and "FAKE_" not in receipt.read_text()
    )


def test_no_credential_or_markdown_log_leaks(ready, monkeypatch, capsys):
    reply, receipt, calls = ready
    monkeypatch.delenv("DINGTALK_WEBHOOK_SECRET")
    assert notify.deliver(D, reply) == "unconfigured"
    assert not calls and not receipt.exists()
    assert "FAKE_" not in str(capsys.readouterr())


@pytest.mark.parametrize("change", ["closed", "gap", "duplicate"])
def test_recheck_sse_when_valid_archive_calendar_changes(ready, change):
    reply, receipt, calls = ready
    with sqlite3.connect(notify.ROOT / "data/trade.db") as db:
        if change == "closed":
            db.execute("UPDATE trade_calendar SET is_open=0 WHERE date=?", (D,))
        elif change == "gap":
            db.execute("DELETE FROM trade_calendar WHERE date=?", (DAYS[-2],))
        else:
            db.execute("INSERT INTO trade_calendar VALUES(?,1,'SSE')", (D,))
    with pytest.raises(ValueError):
        notify.deliver(D, reply)
    assert not receipt.exists() and not calls


def test_reserve_has_one_winner_across_concurrent_runs(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    path = tmp_path.resolve() / "daily.json"
    evidence = {"date": D, "status": "sending"}
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: notify._reserve(path, evidence), range(8)))
    assert results.count(None) == 1 and results.count("unconfirmed") == 7
    assert json.loads(path.read_bytes()) == evidence


def test_view_failure_flag_is_not_a_stale_dashboard_link(ready):
    reply, receipt, calls = ready
    reply["view_errors"] = ["dashboard.html"]
    assert notify.deliver(D, reply) == "sent"
    text = calls[0]["markdown"]["text"]
    assert "看板更新异常" in text and "详情见桌面" not in text and receipt.is_file()
