"""模拟盘后同日正式入口。锁内预占、回执绑定、按期复用、跨来源共用限额。"""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest
from services.course_0323 import astra, monitor, review_inputs, service
from services.course_0323 import review_run as run
from services.shape_pilot import pilot, report, review
from tools import course_0323 as cli

from .test_course_0323_review_inputs import CODE, base
from .test_shape_pilot_run import batch, payload

DAY = "2026-12-08"
NOW = datetime.fromisoformat(DAY + "T23:10:00+08:00")
NEXT = "2026-12-09"
REQUEST = review.request


def archive(folder, doc=None, day=DAY):
    data = base() if doc is None else doc
    if doc is None:
        data["weekly"]["status"] = "complete"
    data.update(
        slot="all",
        schema=service.SCHEMA,
        input_by="launchd",
        live=True,
        date=day,
        started_at=day + "T22:46:00+08:00",
        collected_at=day + "T22:48:00+08:00",
        modes={},
        status="partial",
    )
    data["review_preview"] = review_inputs.preview(data)[0]
    service._persist(monitor._official(folder, day), data, "<html>初筛原件</html>")
    return data


def next_month_only(tmp_path, changed=False):
    data = base()
    data["days"][0].update(date=NEXT, wave={"status": "source_failed"})
    data["weekly"] = {"status": "partial", "phase": "preview"}
    data["monthly"]["date"] = NEXT
    if changed:
        data["monthly"]["hits"][0]["history"][2]["volume"] *= 2
    return archive(tmp_path, data, NEXT)


@pytest.fixture
def local(tmp_path, monkeypatch):
    db = tmp_path / "test.db"
    with closing(sqlite3.connect(db)) as c:
        c.execute("CREATE TABLE trade_calendar(exchange,date,is_open)")
        c.executemany("INSERT INTO trade_calendar VALUES('SSE',?,?)", [(DAY, 1), (NEXT, 1)])
        c.commit()
    monkeypatch.setattr(pilot, "now", lambda: NOW)
    monkeypatch.setenv("OPENAI_API_KEY", "fake-only")
    for key in ("SHAPE_PILOT_DISABLED", "COURSE_0323_ASTRA_DISABLED"):
        monkeypatch.delenv(key, raising=False)
    api = Mock(side_effect=TimeoutError("must never leak"))
    monkeypatch.setattr(review, "request", api)
    return api, {"root": tmp_path, "db_path": db}


def reply(kind, proof):
    response = payload()
    response["output"][0]["content"][0]["text"] = json.dumps(
        {"verdict": "存疑", "reason": astra.REASONS[kind]["存疑"][0], "witness": proof["witness"]}
    )
    return response


def test_once_in_lock_group_expenses_and_read_back(tmp_path, local):
    api, args = local
    src = archive(tmp_path)
    ledger = tmp_path / "shape-pilot"
    _, tasks = review_inputs.preview(src)

    def accept(prompt, timeout):
        i = api.call_count - 1
        row, _, expected, proof = tasks[i]
        assert timeout <= 60 and prompt == expected and CODE not in prompt
        assert pilot.budget(pilot.batches_0323(ledger), "2026-12")["reserved"] == review.reserve(prompt)
        return reply(row["kind"], proof)

    api.side_effect = accept
    record = run.execute(DAY, astra=True, **args)
    assert record["status"] == "complete" and record["reviewed"] == 3 and api.call_count == 3
    assert all(r["verdict"] == "存疑" for r in record["rows"])
    assert "fake-only" not in str(record) and "history" not in str(record)
    assert monitor.status(DAY, **args)["astra"]["reviewed"] == 3
    again = run.execute(DAY, astra=True, **args)
    assert again == record and api.call_count == 3
    charges = pilot.batches_0323(ledger)
    totals = report.summary([], (), charges)
    assert totals["metered_usd"] == totals["course_0323_usd"]["metered"] == 0.072
    assert totals["completed"] == 0 and totals["course_0408_usd"]["metered"] == 0
    assert pilot.budget(charges, "2027-01") == {"metered": 0, "reserved": 0}


def test_lost_response_reserves_and_stops_without_retries(tmp_path, local):
    api, args = local
    archive(tmp_path)
    result = run.execute(DAY, astra=True, **args)
    assert result["status"] == "partial" and "must never leak" not in str(result)
    assert [r["status"] for r in result["rows"]] == ["source_failed", "not_run", "not_run"]
    assert pilot.budget([result], "2026-12")["reserved"] > 0
    run.execute(DAY, astra=True, **args)
    assert api.call_count == 1


def test_malformed_opinion_metered_and_other_modes_survive(tmp_path, local):
    api, args = local
    data = archive(tmp_path)
    _, tasks = review_inputs.preview(data)
    api.side_effect = [payload()] + [reply(r["kind"], proof) for r, _, _, proof in tasks[1:]]
    result = run.execute(DAY, astra=True, **args)
    assert result["reviewed"] == 2 and result["status"] == "partial" and api.call_count == 3
    assert result["rows"][0]["status"] == "source_failed" and "verdict" not in result["rows"][0]
    assert pilot.budget([result], "2026-12")["metered"] == 72000


@pytest.mark.parametrize("changed", [False, True])
def test_reuse_only_matching_completed_month(tmp_path, local, monkeypatch, changed):
    api, args = local
    data = archive(tmp_path)
    _, tasks = review_inputs.preview(data)
    api.side_effect = [reply(r["kind"], proof) for r, _, _, proof in tasks]
    first = run.execute(DAY, astra=True, **args)
    next_month_only(tmp_path, changed)
    monkeypatch.setattr(pilot, "now", lambda: NOW + timedelta(days=1))
    later = run.execute(NEXT, astra=True, **args)
    assert api.call_count == 3
    assert later["reused"] == int(not changed) and later["attempted"] == 0
    assert pilot.budget([first, later], "2026-12")["metered"] == 72000
    r = later["rows"][0]
    assert ("reuse" in r) is not changed
    if not changed:
        assert r["reuse"]["date"] == DAY and r["reuse"]["verdict"] == "存疑"
    else:
        assert "变" in r["reason"]


@pytest.mark.parametrize("switch", ["SHAPE_PILOT_DISABLED", "COURSE_0323_ASTRA_DISABLED"])
def test_stop_flags_do_not_cancel_initial_scan(tmp_path, local, monkeypatch, switch):
    api, args = local
    archive(tmp_path)
    monkeypatch.setenv(switch, "1")
    r = run.execute(DAY, astra=True, **args)
    assert r["status"] == "skipped" and r["attempted"] == 0
    assert monitor.status(DAY, **args)["slots"]["close"]["status"] == "partial"
    api.assert_not_called()


def test_empty_and_failed_sources_do_not_start_model(tmp_path, local):
    api, args = local
    src = base()
    src["weekly"]["phase"] = "preview"
    src["monthly"]["hits"] = []
    src["summary"]["monthly"] = 0
    src["days"][0]["wave"] = {"status": "source_failed"}
    archive(tmp_path, src)
    r = run.execute(DAY, astra=True, **args)
    assert r["status"] == "partial" and not r["rows"] and r["groups"]["wave"]["count"] is None
    api.assert_not_called()


@pytest.mark.parametrize("minute", ["22:44", "23:55"])
def test_closed_window_or_another_day_rejected(tmp_path, local, monkeypatch, minute):
    api, args = local
    archive(tmp_path)
    monkeypatch.setattr(pilot, "now", lambda: datetime.fromisoformat(DAY + "T" + minute + ":00+08:00"))
    assert run.execute(DAY, astra=True, **args)["status"] == "outside_window"
    assert run.execute("2026-12-04", astra=True, **args)["status"] == "outside_window"
    api.assert_not_called()


def test_do_not_use_manual_or_damaged_input(tmp_path, local):
    api, args = local
    archive(tmp_path)
    (monitor._official(tmp_path, DAY) / "all/index.html").write_text("tampered")
    with pytest.raises(ValueError):
        run.execute(DAY, astra=True, **args)
    api.assert_not_called()


def test_corrupt_or_locked_shared_budget_preserves_primary(tmp_path, local):
    api, args = local
    archive(tmp_path)
    root = tmp_path / "shape-pilot"
    with pilot.locked(root), pytest.raises(BlockingIOError):
        run.execute(DAY, astra=True, **args)
    pilot.save(root / "0408/close" / DAY / "report.json", {"invalid": True})
    with pytest.raises((ValueError, KeyError)):
        run.execute(DAY, astra=True, **args)
    assert monitor.status(DAY, **args)["slots"]["close"]["status"] == "partial"
    api.assert_not_called()


def test_both_directions_of_shared_meter(tmp_path, local, monkeypatch):
    api, args = local
    ledger = tmp_path / "shape-pilot"
    archive(tmp_path)
    api.side_effect = None
    api.return_value = payload()
    monkeypatch.setattr(pilot, "now", lambda: NOW + timedelta(days=6))
    previous = pilot.process(ledger, batch(1), "scheduled", "launchd")
    assert previous["status"] == "complete"
    monkeypatch.setattr(pilot, "now", lambda: NOW)
    costs = [row["max_micro_usd"] for row in base_plan(tmp_path)["rows"]]
    monkeypatch.setattr(review, "MONTHLY_MICRO_USD", min(costs) + 23999)
    current = run.execute(DAY, astra=True, **args)
    assert current["attempted"] == 0 and api.call_count == 1
    assert all("余额" in r["reason"] for r in current["rows"])


def base_plan(root):
    return monitor._sealed(monitor._official(root, DAY) / "all", DAY, "all")[0]["review_preview"]


def test_wrong_model_or_untrusted_receipt_blocks_pilot(tmp_path, local, monkeypatch):
    api, args = local
    archive(tmp_path)
    ledger = tmp_path / "shape-pilot"
    result = run.execute(DAY, astra=True, **args)
    before = api.call_count
    folder = ledger / "0323/close" / DAY
    pilot.save(folder / "report.json", dict(result, model="wrong"))
    assert monitor.status(DAY, **args)["astra"]["status"] == "source_failed"
    monkeypatch.setattr(pilot, "now", lambda: NOW + timedelta(days=6))
    with pytest.raises(ValueError):
        pilot.process(ledger, batch(1), "scheduled", "launchd")
    assert api.call_count == before


@pytest.mark.parametrize(
    "args",
    [
        ["--date", DAY, "--slot", "all", "--astra"],
        ["--date", DAY, "--slot", "review", "--save", "--input-by", "USER", "--no-push", "--astra"],
        ["--live", "--slot", "review", "--save", "--input-by", "USER", "--no-push", "--astra"],
        ["--tick", DAY, "--slot", "1455", "--save", "--input-by", "launchd", "--no-push", "--astra"],
        ["--tick", DAY, "--slot", "close", "--save", "--input-by", "launchd", "--no-push", "--astra"],
        ["--tick", DAY, "--slot", "review", "--save", "--input-by", "USER", "--no-push", "--astra"],
        ["--status", "--astra"],
    ],
)
def test_cli_cannot_charge_outside_review(args):
    with pytest.raises(SystemExit):
        cli.main(args)


@pytest.mark.parametrize(
    "state,exit_code", [("not_run", 2), ("partial", 2), ("source_failed", 2), ("skipped", 0), ("complete", 0)]
)
def test_cli_review_gap_is_visible_even_when_all_six_scans_completed(monkeypatch, capsys, state, exit_code):
    result = {"date": DAY, "status": "complete", "slots": {}, "astra": {"status": state}}
    monkeypatch.setattr(monitor, "status", lambda _: result)
    assert cli.main(["--status", "--json"]) == exit_code
    assert json.loads(capsys.readouterr().out) == result
    if state == "not_run":
        assert cli.main(["--status"]) == 2
        assert "Astra 复核　无正式回执" in capsys.readouterr().out


def test_cli_separate_explicit_review_tick(monkeypatch, capsys):
    calls = Mock(return_value={"status": "market_closed"})
    monkeypatch.setattr(run, "execute", calls)
    args = [
        "--tick",
        DAY,
        "--slot",
        "review",
        "--save",
        "--input-by",
        "launchd",
        "--no-push",
        "--astra",
        "--json",
    ]
    assert cli.main(args) == 0
    calls.assert_called_once_with(DAY, astra=True)
    assert json.loads(capsys.readouterr().out)["status"] == "market_closed"


def test_review_page_escapes_name_binds_primary_and_shows_dispute(tmp_path, local):
    api, args = local
    doc = archive(tmp_path)
    _, tasks = review_inputs.preview(doc)
    api.side_effect = [reply(r["kind"], proof) for r, _, _, proof in tasks]
    record = run.execute(DAY, astra=True, **args)
    assert record["status"] == "complete"
    folder = monitor._official(tmp_path, DAY)
    page = folder / "astra/index.html"
    html = page.read_text()
    assert "测试&lt;&gt;&amp;" in html and "测试<>&" not in html
    assert "存疑" in html and "日线二波" in html and "月线再启动" in html
    assert "../all/index.html" in html and "原件" in (folder / "all/index.html").read_text()
    assert str(page) == monitor.status(DAY, **args)["astra"]["path"]
    page.write_text("tampered")
    assert monitor.status(DAY, **args)["astra"]["status"] == "source_failed"
    assert monitor.status(DAY, **args)["slots"]["close"]["status"] == "partial"
    with pytest.raises(ValueError):
        run.execute(DAY, astra=True, **args)
    assert page.read_text() == "tampered" and api.call_count == 3


@pytest.mark.parametrize("placeholder", [True, False])
def test_page_retry_only_repairs_known_interruption(tmp_path, local, monkeypatch, placeholder):
    api, args = local
    doc = archive(tmp_path)
    _, tasks = review_inputs.preview(doc)
    api.side_effect = [reply(r["kind"], proof) for r, _, _, proof in tasks]
    page = monitor._official(tmp_path, DAY) / "astra/index.html"
    dashboard = tmp_path / "course-models/0408/monitor/index.html"
    dashboard.parent.mkdir(parents=True)
    dashboard.write_text("old")
    if placeholder:
        run.review_report.publish(page, run.review_report.render({"date": DAY}))
    with monkeypatch.context() as patch:
        patch.setattr(run.review_report, "publish", Mock(side_effect=OSError("interrupted")))
        with pytest.raises(OSError):
            run.execute(DAY, astra=True, **args)
    assert api.call_count == 3
    for expense in (dashboard, tmp_path / "shape-pilot/index.html"):
        assert "0.072000" in expense.read_text()
    assert monitor.status(DAY, **args)["astra"]["status"] == "source_failed"
    assert run.execute(DAY, astra=True, **args)["reviewed"] == 3
    assert monitor.status(DAY, **args)["astra"]["status"] == "complete"
    assert "存疑" in page.read_text() and api.call_count == 3


@pytest.mark.parametrize("broken", ["primary", "proof", "page"])
def test_invalid_prior_month_cannot_be_reused_or_rebilled(tmp_path, local, monkeypatch, broken):
    api, args = local
    src = archive(tmp_path)
    _, tasks = review_inputs.preview(src)
    api.side_effect = [reply(r["kind"], proof) for r, _, _, proof in tasks]
    run.execute(DAY, astra=True, **args)
    if broken == "proof":
        path = tmp_path / "shape-pilot/0323/close" / DAY / "report.json"
        record = pilot.read(path)
        record["rows"][1]["witness"] = [-29]
        pilot.save(path, record)
    else:
        label = "all" if broken == "primary" else "astra"
        (monitor._official(tmp_path, DAY) / label / "index.html").write_text("changed")
    next_month_only(tmp_path)
    monkeypatch.setattr(pilot, "now", lambda: NOW + timedelta(days=1))
    later = run.execute(NEXT, astra=True, **args)
    assert later["reused"] == later["attempted"] == 0 and api.call_count == 3
    assert later["status"] == "partial" and "待核" in later["rows"][0]["reason"]


def test_0323_reservation_blocks_other_users_of_monthly_limit(tmp_path, local, monkeypatch):
    from .test_course_0408_monitor_astra import submit

    api, args = local
    archive(tmp_path)
    ledger = tmp_path / "shape-pilot"
    r = run.execute(DAY, astra=True, **args)
    cost = pilot.budget([r], "2026-12")["reserved"]
    assert cost > 0
    monkeypatch.setattr(review, "MONTHLY_MICRO_USD", cost + 10)
    monkeypatch.setattr(pilot, "now", lambda: NOW + timedelta(days=6))
    assert pilot.process(ledger, batch(1), "scheduled", "launchd")["rows"][0]["status"] == "not_run"
    assert all(x["status"] == "not_run" for x in submit(ledger)["rows"])
    assert api.call_count == 1


def test_same_evening_both_shared_cost_pages_are_current(tmp_path, local):
    api, args = local
    archive(tmp_path)
    second = tmp_path / "course-models/0408/monitor/index.html"
    second.parent.mkdir(parents=True)
    second.write_text("old")
    doc = run.execute(DAY, astra=True, **args)
    for page in (second, tmp_path / "shape-pilot/index.html"):
        assert f"{doc['reserved_usd']:.6f}" in page.read_text()
    assert api.call_count == 1


def test_partial_empty_candidates_never_look_fully_covered(tmp_path, local):
    api, args = local
    src = base()
    src["weekly"].update(stocks=[], summary={"evaluated": 99, "double": []})
    src["monthly"].update(hits=[])
    src["days"][0]["wave"].update(items={}, changes={"amount_above": {"hits": []}})
    src["summary"].update(wave=0, weekly=0, monthly=0)
    archive(tmp_path, src)
    doc = run.execute(DAY, astra=True, **args)
    assert doc["status"] == "partial" and "原筛选部分覆盖" in run.review_report.line(doc)
    api.assert_not_called()


def test_same_calendar_month_end_correction_never_rebilled(tmp_path, local, monkeypatch):
    api, args = local
    src = archive(tmp_path)
    _, tasks = review_inputs.preview(src)
    api.side_effect = [reply(r["kind"], proof) for r, _, _, proof in tasks]
    run.execute(DAY, astra=True, **args)
    new = base()
    new["days"][0].update(date=NEXT, wave={"status": "source_failed"})
    new["weekly"] = {"status": "partial", "phase": "preview"}
    new["monthly"].update(date=NEXT, through="2026-11-30")
    hit = new["monthly"]["hits"][0]
    hit["history"][-1]["date"] = hit["date"] = "2026-11-30"
    archive(tmp_path, new, NEXT)
    monkeypatch.setattr(pilot, "now", lambda: NOW + timedelta(days=1))
    later = run.execute(NEXT, astra=True, **args)
    assert later["reused"] == later["attempted"] == 0 and api.call_count == 3
    assert "变化" in later["rows"][0]["reason"]


def test_official_adapter_only_anonymous_numbers_no_store_no_live_request(tmp_path, local, monkeypatch):
    _, args = local
    doc = archive(tmp_path)
    _, tasks = review_inputs.preview(doc)
    transport = Mock(
        side_effect=[
            Mock(status_code=200, json=Mock(return_value=reply(r["kind"], proof))) for r, _, _, proof in tasks
        ]
    )
    monkeypatch.setattr(review.api.requests, "post", transport)
    monkeypatch.setattr(review, "request", REQUEST)
    monkeypatch.setenv("OPENAI_MAX_OUTPUT_TOKENS", "4096")
    result = run.execute(DAY, astra=True, **args)
    assert result["reviewed"] == 3 and transport.call_count == 3
    for call in transport.call_args_list:
        assert call.args == ("https://api.openai.com/v1/responses",)
        assert call.kwargs["allow_redirects"] is False
        body = call.kwargs["json"]
        assert body["model"] == "gpt-6.3-astra" and body["store"] is False
        assert body["max_output_tokens"] == 2048 and "tools" not in body
        assert not any(
            s in str(body) for s in ("600001.SH", "测试<", "2026-", "fake-only", "/Users/", "/private/")
        )


def test_charge_stops_when_window_changes(tmp_path, local, monkeypatch):
    api, args = local
    data = archive(tmp_path)
    _, tasks = review_inputs.preview(data)

    def first(*_):
        monkeypatch.setattr(pilot, "now", lambda: NOW.replace(hour=23, minute=55))
        return reply("weekly", tasks[0][3])

    api.side_effect = first
    result = run.execute(DAY, astra=True, **args)
    assert api.call_count == 1 and result["attempted"] == result["reviewed"] == 1
    assert all("时窗" in row["reason"] for row in result["rows"][1:])


def test_invalid_model_does_not_confirm_usage_and_skips_following_calls(tmp_path, local):
    api, args = local
    archive(tmp_path)
    api.side_effect = None
    api.return_value = dict(payload(), model="other")
    result = run.execute(DAY, astra=True, **args)
    assert result["reserved_usd"] > 0 and result["metered_usd"] == result["reviewed"] == 0
    assert api.call_count == 1 and "other" not in str(result)


def test_block_missing_key_and_closed_day(tmp_path, local, monkeypatch):
    api, args = local
    archive(tmp_path)
    monkeypatch.delenv("OPENAI_API_KEY")
    result = run.execute(DAY, astra=True, **args)
    assert result["attempted"] == 0 and result["status"] == "partial"
    with closing(sqlite3.connect(args["db_path"])) as c:
        c.execute("UPDATE trade_calendar SET is_open=0")
        c.commit()
    assert run.execute(DAY, astra=True, **args)["status"] == "market_closed"
    api.assert_not_called()


def test_historical_replay_never_uses_astra(tmp_path, local, monkeypatch):
    api, _ = local
    source = base()
    source["live"] = False
    source.update(slot="all", input_by="USER", schema=service.SCHEMA)
    service._persist(tmp_path / "course-models/0323/replay" / DAY, source, "历史")
    monkeypatch.setattr(monitor, "replay", lambda *a, **k: dict(source, status="partial"))
    assert cli.main(["--date", DAY, "--slot", "all", "--no-push", "--json"]) == 2
    assert not (tmp_path / "shape-pilot").exists()
    api.assert_not_called()
