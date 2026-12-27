"""信号历史库只使用隔离的本地样本。"""

import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
from backtest.data.calendar import local
from backtest.scorecard.metrics import feedback
from backtest.signals import store

from .conftest import DAYS, A, B

DAY = DAYS[0]


def record(stage="early", codes=(A,), state="complete", rule="v1", name="scan"):
    return {
        "day": DAY,
        "strategy": name,
        "stage": stage,
        "title": "观察",
        "origin": "archive",
        "rule": rule,
        "state": state,
        "n": len(codes) if state in ("complete", "partial") else None,
        "reason": None,
        "batch": "a",
        "source_at": DAY + "T09:40:00+08:00",
        "rows": [
            {
                "code": c,
                "name": "甲",
                "reason": "符合",
                "evidence": "report",
                "rank": 1,
                "available_at": DAY + "T10:00:00+08:00",
                "price": 10,
            }
            for c in codes
        ],
    }


def write(root, records, stamp=0, day=DAY, update=None):
    return store.save(
        root,
        score_id=f"sc-test-{stamp}",
        actor="USER",
        now=local(day, "23:20"),
        day=day,
        context={DAY: {"volume": "放量"}},
        batches=records,
        outcomes=update or {},
    )


def test_history_reuse_version_and_rollback(tmp_path):
    r = record()
    assert write(tmp_path, [r])["signals"] == 1
    assert write(tmp_path, [r])["new_batches"] == 0
    assert write(tmp_path, [record(rule="v2", codes=(A, B))], 1)["signals"] == 2
    with pytest.raises(ValueError):
        write(tmp_path, [r, record("late", codes=(A, A))], 2)
    with closing(store.connect(tmp_path)) as db:
        assert db.execute("select count(*) from signals").fetchone()[0] == 3
        assert db.execute("select count(*) from current_signals").fetchone()[0] == 2
        assert db.execute("select count(*) from runs").fetchone()[0] == 2
        assert db.execute("pragma integrity_check").fetchone()[0] == "ok"
        with pytest.raises(sqlite3.OperationalError):
            db.execute("delete from signals")


def test_empty_pending_failed_and_multi_model(tmp_path):
    rows = [
        record(),
        record("late"),
        record(name="other"),
        record("failed", (), "source_failed"),
        record("partial", (), "partial"),
        record("empty", ()),
        record("rebuilt", name="recalc") | {"origin": "recomputed"},
    ]
    result = write(tmp_path, rows)
    assert result["signals"] == 4
    with closing(store.connect(tmp_path)) as db:
        counts = dict(db.execute("select stage,n from current_batches"))
        assert counts["failed"] is None and counts["empty"] == counts["partial"] == 0
        assert tuple(db.execute("select code,models from overlap").fetchone()) == (A, 2)
    with pytest.raises(ValueError):
        write(tmp_path, [record() | {"n": 2}], 3)


def test_history_no_redirect_or_rewind(tmp_path):
    dest = tmp_path / "other"
    dest.write_bytes(b"")
    (tmp_path / store.FILE).symlink_to(dest)
    with pytest.raises(ValueError):
        write(tmp_path, [record()])
    assert not dest.read_bytes()
    root = tmp_path / "ok"
    root.mkdir()
    write(root, [record()], day=DAYS[1])
    with pytest.raises(ValueError):
        write(root, [record()], 1)


def test_ten_sessions_uses_factors_and_never_bridges_gap():
    days = [
        "2026-12-" + k
        for k in ("01", "02", "03", "04", "07", "08", "09", "10", "11", "14", "15")
    ]
    missing = set()
    m = SimpleNamespace(
        shift=lambda d, h: days[h] if h < len(days) else None,
        daily=lambda d, c: (
            None
            if d in missing
            else SimpleNamespace(
                available=local(d, "20:00"),
                close=6 if d == days[-1] else 10,
                factor=2 if d == days[-1] else 1,
            )
        ),
        status=lambda d, c: None,
    )
    signal = SimpleNamespace(day=days[0], code=A)

    def read():
        return feedback(m, signal, local(days[-1], "23:20"), horizons=(1, 3, 5, 10))

    assert read()["returns"]["10"] == pytest.approx(0.2)
    missing.add(days[7])
    assert read()["states"]["10"] == "missing_data" and read()["returns"]["5"] == 0
    days.pop()
    assert read()["states"]["10"] == "pending"


def test_overlapping_windows_query_archived_and_derived_separate(tmp_path):
    from backtest.signals import query

    raw = record(name="board-break")
    late = record("close", name="board-break-close") | {"origin": "supplement"}
    derived = record("other", name="recompute") | {"origin": "recomputed"}
    write(tmp_path, [raw, late, derived])
    assert query.search(tmp_path, overlap=True)["signals"] == 0
    write(
        tmp_path, [raw, late, derived, record("a", name="second", state="partial")], 1
    )
    result = query.search(tmp_path, DAY, "600000", overlap=True, limit=1)
    assert (
        result["signals"] == 3 and result["stocks"] == 1 and len(result["items"]) == 1
    )
    assert result["items"][0]["overlap_models"] == 2
    assert result["batch_states"] == {"complete": 2, "partial": 1}
    assert query.search(tmp_path, code=B)["signals"] == 0
    with pytest.raises(ValueError):
        query.search(tmp_path, code="非法")
    with pytest.raises(ValueError):
        query.search(tmp_path, limit=501)
    write(tmp_path, [record(name="board-break", state="source_failed", codes=())], 2)
    assert query.search(tmp_path)["signals"] is None
    assert query.search(tmp_path)["coverage_status"] == "source_failed"
    assert query.search(tmp_path, strategy="other")["coverage_status"] == "missing_data"
    with closing(store.connect(tmp_path)) as db:
        assert db.execute("select count(*) from signals").fetchone()[0] == 4


def test_store_real_rollback_after_first_statement(tmp_path, monkeypatch):
    write(tmp_path, [record()])
    original = store._revision

    def fail(db, run, b, h):
        original(db, run, b, h)
        raise sqlite3.OperationalError("模拟中断")

    monkeypatch.setattr(store, "_revision", fail)
    with pytest.raises(sqlite3.OperationalError):
        write(tmp_path, [record(codes=(B,))], 1)
    with closing(store.connect(tmp_path)) as db:
        assert [r[0] for r in db.execute("select code from current_signals")] == [A]
        assert db.execute("select count(*) from runs").fetchone()[0] == 1


def test_feedback_update_only_when_change_preserves_snapshot(tmp_path):
    from backtest.signals.query import search

    r = record()
    key = (DAY, A)
    result = {
        "returns": {"1": None, "3": None, "5": None, "10": None},
        "states": {"1": "pending"},
    }
    write(tmp_path, [r], 0, update={key: result})
    assert search(tmp_path)["items"][0]["feedback"]["states"]["1"] == "pending"
    result["returns"]["1"] = 0.0
    result["states"]["1"] = "ok"
    res = write(tmp_path, [r], 1, DAYS[1], update={key: result})
    assert res["new_batches"] == 0
    assert search(tmp_path)["items"][0]["t1"] == 0.0
    with closing(store.connect(tmp_path)) as db:
        assert db.execute("select count(*) from outcomes").fetchone()[0] == 2
        assert db.execute("select count(*) from signals").fetchone()[0] == 1


def test_html_hides_raw_data_and_never_embeds_markup(tmp_path):
    from backtest.signals import page

    r = record()
    r["rows"][0].update(name="</script><img src=x>", evidence="SECRET_EVIDENCE")
    write(tmp_path, [r])
    page.render(tmp_path)
    html = (tmp_path / "signals.html").read_text()
    assert (
        "SECRET_EVIDENCE" not in html
        and "<img" not in html
        and "script-src 'sha256-" in html
    )
    assert "同股多模型" in html and "T+10" in html and "%%" not in html


def test_registered_projection_and_feedback_together(source, tmp_path, monkeypatch):
    import hashlib
    import socket

    from backtest.reports import archive
    from backtest.scorecard import runner
    from backtest.signals import query

    from .test_scanners import volume

    day = DAYS[-1]
    volume(source, DAYS[-2])
    volume(source, day)
    root = tmp_path / "report"
    before = hashlib.sha256((source / "data/trade.db").read_bytes()).digest()
    monkeypatch.setattr(socket.socket, "connect", lambda *args: pytest.fail("不许联网"))
    monkeypatch.setattr(archive, "ROOT", source)
    monkeypatch.setattr(archive, "OUTPUT", root)
    monkeypatch.setattr(runner, "window", lambda *args: DAYS)
    monkeypatch.setattr(archive, "code_identity", lambda: {"commit": "fixture"})
    kwargs = {"now": local(day, "23:20"), "sync_signals": True}
    result = runner.run(source, root, day, 36, "USER", **kwargs)
    assert result["signal_history"]["status"] == "complete"
    assert result["signals"] == result["signal_history"]["signals"]
    assert (root / "signals.html").is_file() and "signals.html" in (
        root / "dashboard.html"
    ).read_text()
    row = query.search(root, DAYS[-2], A, "volume-buildup")["items"][0]
    assert row["t1"] == 0 and row["feedback"]["states"]["10"] == "pending"
    rerun = runner.run(source, root, day, 36, "USER", **kwargs)
    assert rerun["signal_history"]["new_batches"] == 0
    assert hashlib.sha256((source / "data/trade.db").read_bytes()).digest() == before
    with pytest.raises(ValueError, match="标准"):
        runner.run(source, root, day, 36, "USER", ["volume-buildup"], **kwargs)
    with pytest.raises(ValueError, match="标准"):
        runner.run(tmp_path, root, day, 36, "USER", **kwargs)


def test_cli_switch_and_prohibit_push():
    import argparse

    from cli.backtest import register_subparser

    parser = argparse.ArgumentParser()
    register_subparser(parser.add_subparsers())
    args = parser.parse_args(
        ["backtest", "scorecard", "--date", DAY, "--sync-signals", "--input-by", "USER"]
    )
    assert args.sync_signals and args.no_push
    args = parser.parse_args(["backtest", "signals", "--date", DAY, "--overlap"])
    assert args.overlap
    with pytest.raises(SystemExit):
        parser.parse_args(["backtest", "signals", "--push"])


@pytest.mark.parametrize("actor", ["codex_automation", "launchd"])
def test_schedule_scans_only_real_reports(source, actor):
    from backtest.data.point_in_time import Market
    from backtest.signals import courses
    from services.course_model_scanner import _canonical_json_sha256

    from .test_scanners import save

    d = DAYS[-1]
    report = {
        "schema": "course-0811-v1",
        "input_by": actor,
        "live": True,
        "slot": "2015",
        "date": d,
        "previous": DAYS[-2],
        "started_at": local(d, "20:15").isoformat(),
        "collected_at": local(d, "20:19").isoformat(),
        "status": "partial",
        "seeds": [],
        "ladder": {
            "status": "complete",
            "hits": [
                {
                    "name": "甲",
                    "code": A,
                    "broken": False,
                    "already_crossed": False,
                    "yin": 2,
                }
            ],
        },
        "waves": [],
    }
    envelope = {"sha256": _canonical_json_sha256(report), "report": report}
    folder = source / "data/reports/course-models/0811"
    with Market(source, DAY, d) as m:
        save(folder / "replay" / d / "2015.json", envelope, d)
        with pytest.raises(FileNotFoundError):
            courses.ladder(m, d, local(d, "23:00"))
        save(folder / "scheduled" / d / "2015.json", envelope, d)
        a, b = courses.ladder(m, d, local(d, "23:00"))
        assert a["rows"][0]["code"] == A and b["n"] == 0 and b["state"] == "partial"
        report["ladder"]["hits"] = []
        save(folder / "scheduled" / d / "2015.json", envelope, d)
        with pytest.raises(ValueError):
            courses.ladder(m, d, local(d, "23:00"))


def test_0408_first_stock_event_not_theme_or_replay(source, monkeypatch):
    from backtest.data.point_in_time import Market
    from backtest.signals import courses

    from .test_scanners import save

    d = DAYS[-1]
    monkeypatch.setattr(courses.receipts, "read_plan", lambda *_: {})
    path = source / "data/reports/course-models/0408/monitor/live" / d / "0942.json"
    save(path, {}, d, "09:43")
    entries = [
        {"code": c, "mode": k, "slot": "09:42", "name": "甲"}
        for c, k in [(A, "volume"), (A, "string"), ("885728.TI", "mainline")]
    ]
    monkeypatch.setattr(
        courses.receipts,
        "read_slot",
        lambda *_: {
            "slot": "09:42",
            "status": "complete",
            "signal_day": DAYS[-2],
            "observed_at": local(d, "09:43").isoformat(),
            "first": entries,
            "matrix": {e["mode"]: [dict(e, condition=True)] for e in entries},
        },
    )
    with Market(source, DAY, d) as m:
        result = courses.events(m, d, local(d, "23:00"), "0408")
        assert result["n"] == 1 and result["state"] == "partial"
        assert result["rows"][0]["code"] == A and result["slots"]["0942"] == "complete"
        assert result["origin"] == "monitor"
        assert {ev["label"] for ev in result["rows"][0]["events"]} == {
            courses.MODES["volume"],
            courses.MODES["string"],
        }


def test_pk_all_matches_verified():
    from backtest.signals.build import horizontal_rankings

    pool = [{"code": c} for c in ("600000", "000001")]
    pk = {
        "status": "ok",
        "order": ["600000", "000001"],
        "ranks": {"600000": 1, "000001": 2},
        "wins": {"600000": 1, "000001": 0},
        "attempted": 1,
        "total": 1,
        "invalid": 0,
        "matches": [
            {"a": "600000", "b": "000001", "winner": "600000", "state": "valid"}
        ],
    }
    doc = {"pk": pk, "scan": {"pk_pool": pool, "pk_pool_count": 2, "candidates": pool}}
    assert horizontal_rankings(doc) == {"600000": (1, 1), "000001": (2, 0)}
    for bad in (
        {"matches": []},
        {"ranks": {"600000": 999}},
        {"wins": None},
        {"status": "melted"},
    ):
        assert horizontal_rankings(doc | {"pk": pk | bad}) == {}


def test_legacy_horizontal_ties_require_exact_original_order_and_shared_rank():
    from backtest.signals.build import horizontal_rankings

    a, b, c = "600003", "600002", "600001"
    pool = [{"code": code, "base_range_pct": width} for code, width in [(a, 2), (b, 2), (c, 3)]]
    pk = {
        "status": "ok", "order": [a, b, c], "ranks": {a: 1, b: 1, c: 3},
        "attempted": 3, "total": 3, "invalid": 0, "wins": {a: 1, b: 1, c: 1},
        "matches": [
            {"a": x, "b": y, "winner": w, "state": "valid"}
            for x, y, w in [(a, b, a), (a, c, c), (b, c, b)]
        ],
    }
    doc = {"pk": pk, "scan": {"pk_pool": pool, "pk_pool_count": 3, "candidates": pool}}
    assert horizontal_rankings(doc) == {a: (1, 1), b: (1, 1), c: (3, 1)}
    assert horizontal_rankings(doc | {"pk": pk | {"order": [b, a, c]}}) == {}
    assert horizontal_rankings(doc | {"pk": pk | {"ranks": {a: 1, b: 2, c: 3}}}) == {}


def test_legacy_horizontal_direct_wins_take_priority_over_narrower_range():
    from backtest.signals.build import horizontal_rankings

    a, b, c, d = "600001", "600002", "600003", "600004"
    pool = [
        {"code": code, "base_range_pct": i}
        for i, code in enumerate((a, b, c, d), 1)
    ]
    # 同为一胜，b 直接赢了 a，原榜仍列在振幅更窄的 a 之前。
    pk = {
        "status": "ok", "order": [c, d, b, a], "ranks": {c: 1, d: 2, b: 3, a: 4},
        "attempted": 6, "total": 6, "invalid": 0, "wins": {a: 1, b: 1, c: 2, d: 2},
        "matches": [
            {"a": x, "b": y, "winner": w, "state": "valid"}
            for x, y, w in [(a, b, b), (a, c, a), (a, d, d), (b, c, c), (b, d, d), (c, d, c)]
        ],
    }
    doc = {"pk": pk, "scan": {"pk_pool": pool, "pk_pool_count": 4, "candidates": pool}}
    assert horizontal_rankings(doc) == {c: (1, 2), d: (2, 2), b: (3, 1), a: (4, 1)}


def test_0323_partial_one_part_keeps_other_models(source, monkeypatch):
    from backtest.data.point_in_time import Market
    from backtest.signals import courses

    from .test_scanners import save

    d = DAYS[-1]
    root = source / "data/reports/course-models/0323/scheduled" / d
    with Market(source, DAY, d) as m:
        absent = courses.six(m, d, local(d, "23:30"))
        assert len(absent) == 5 and {b["state"] for b in absent} == {"unarchived"}
        save(root / "all/report.json", {}, d, "23:10")
        result = {
            "days": [{"wave": {"status": "partial", "changes": None}}],
            "schema": "test",
            "started_at": local(d, "22:45").isoformat(),
            "collected_at": local(d, "23:00").isoformat(),
            "monthly": {"status": "partial", "hits": [{"name": "甲", "code": A}]},
            "summary": {"wave": None, "monthly": 1},
        }
        monkeypatch.setattr(courses.receipts, "read_six", lambda *_: (result, "sha"))
        rows = {b["stage"]: b for b in courses.six(m, d, local(d, "23:30"))}
        assert rows["wave"]["state"] == "missing_data" and rows["wave"]["n"] is None
        assert rows["monthly"]["n"] == 1 and rows["monthly"]["rows"][0]["code"] == A
        assert rows["earnings"]["state"] == "source_failed"


def test_0408_frozen_list_not_limited_to_triggered_or_reviewed(source, monkeypatch):
    from backtest.data.point_in_time import Market
    from backtest.signals import courses

    from .test_scanners import save

    d = DAYS[-1]
    root = source / "data/reports/course-models/0408/monitor/prepared" / d
    save(root / "selection.json", {}, d, "08:40")
    plan = {
        "input_by": "launchd",
        "prepared_at": local(d, "08:32").isoformat(),
        "signal": {
            "models": {
                "volume": [{"code": A, "name": "甲"}, {"code": B, "name": "乙"}],
                "weak": [{"code": A, "name": "甲"}],
                "string": [{"code": B, "name": "乙"}],
            },
            "coverage": {
                k: {"status": "complete"}
                for k in ("volume", "weak", "reexpand", "string")
            },
        },
    }
    monkeypatch.setattr(courses.receipts, "read_plan", lambda *_: plan)
    with Market(source, DAY, d) as m:
        rows = courses.prepared(m, d, local(d, "23:20"))
        assert [r["n"] for r in rows] == [1, 2, 1]
        assert [r["origin"] for r in rows] == ["monitor", "supplement", "monitor"]
        assert all(r["basis_day"] == DAYS[-2] and r["day"] == d for r in rows)
        assert rows[0]["prepared_by"] == "launchd"
        assert rows[0]["rows"][0]["code"] == A
        assert rows[0]["rows"][0]["available_at"] == local(d, "09:15").isoformat()
        assert rows[2]["rows"][0]["code"] == B
        assert rows[2]["rows"][0]["available_at"] == local(d, "09:15").isoformat()
        plan["signal"]["coverage"]["string"]["status"] = "partial"
        partial = courses.prepared(m, d, local(d, "23:20"))[2]
        assert (partial["origin"], partial["state"], partial["n"]) == ("monitor", "partial", 1)
        plan["signal"]["coverage"]["string"]["status"] = "complete"
        for mode in ("weak", "string"):
            plan["signal"]["models"][mode] = []
        weak, _, string = courses.prepared(m, d, local(d, "23:20"))
        for empty in (weak, string):
            assert empty["origin"] == "monitor"
            assert empty["state"] == "complete" and empty["n"] == 0
        plan["input_by"] = "USER"
        manual = courses.prepared(m, d, local(d, "23:20"))
        assert all(r["origin"] == "monitor" for r in manual)


@pytest.mark.parametrize("state", ["unarchived", "source_failed"])
def test_0408_weak_and_string_missing_or_invalid_stay_monitors(
    source, monkeypatch, state
):
    from backtest.data.point_in_time import Market
    from backtest.signals import courses

    from .test_scanners import save

    d = DAYS[-1]
    monkeypatch.setattr(courses, "START", d)
    if state == "source_failed":
        path = source / "data/reports/course-models/0408/monitor/prepared" / d
        save(path / "selection.json", {}, d, "08:40")
    with Market(source, d, d) as m:
        rows = [
            b for b in courses.read(m, local(d, "23:20")) if b["stage"] == "prepared"
        ]
    assert [r["origin"] for r in rows] == ["monitor", "supplement", "monitor"]
    assert all(r["state"] == state and r["n"] is None for r in rows)


@pytest.mark.parametrize("actor,child_actor", [
    ("codex_automation", "codex_automation"), ("codex_automation", "launchd"), ("launchd", "launchd"),
])
def test_0823_parent_late_invalid(source, actor, child_actor):
    from backtest.data.point_in_time import Market
    from backtest.signals import courses

    from .test_scanners import save

    d = DAYS[-1]
    prior = DAYS[-2]
    path = source / "data/reports/course-models/0823/scheduled"
    parent = {
        "date": prior,
        "input_by": actor,
        "status": "complete",
        "live": True,
        "schema": "course-0823-v3-astra",
        "slot": "2015",
        "records": [],
        "hits": [],
        "collected_at": local(prior, "20:25").isoformat(),
    }
    sha = store.fingerprint(parent)
    child = parent | {
        "input_by": child_actor,
        "date": d,
        "slot": "0935",
        "items": [],
        "evaluated": 0,
        "expected": 0,
        "previous": prior,
        "parent_sha256": sha,
        "collected_at": local(d, "09:36").isoformat(),
    }
    save(
        path / d / "0935.json",
        {"report": child, "sha256": store.fingerprint(child)},
        d,
        "09:37",
    )
    with Market(source, DAY, d) as m:
        save(path / prior / "2015.json", {"report": parent, "sha256": sha}, prior)
        assert courses.platform(m, d, local(d, "23:20"), "0935")["n"] == 0
        save(path / prior / "2015.json", {"report": parent, "sha256": sha}, d, "08:00")
        with pytest.raises(ValueError):
            courses.platform(m, d, local(d, "23:20"), "0935")


def test_window_rolls_without_discarding_earliest_day(tmp_path):
    from backtest.signals.query import search

    first = record()
    write(tmp_path, [first])
    for i, d in enumerate(DAYS[1:], start=1):
        b = record()
        b.update(day=d, batch=d, source_at=local(d, "09:40").isoformat())
        b["rows"][0].update(available_at=local(d, "10:00").isoformat())
        store.save(
            tmp_path,
            score_id=f"sc-day-{i}",
            actor="launchd",
            day=d,
            now=local(d, "23:20"),
            context={d: {"volume": "缩量"}},
            batches=[b],
            outcomes={},
        )
    assert search(tmp_path)["signals"] == len(DAYS)
    found = search(tmp_path, day=DAY)
    assert found["items"][0]["context"]["volume"] == "放量"
    assert found["library"]["as_of"] == DAYS[-1]
    assert search(tmp_path, day=DAYS[-1])["items"][0]["context"]["volume"] == "缩量"


def test_0812_sealed_slot_event_and_rejected_tampered_page(source):
    from backtest.data.point_in_time import Market
    from backtest.signals import courses

    from .test_scanners import save

    d = DAYS[-1]
    slot = "0935"
    folder = source / "data/reports/course-models/0812/live" / d
    start = local(d, "09:35:07").isoformat()
    marker = {
        "trade_date": d,
        "input_by": "launchd",
        "slot": slot,
        "started_at": start,
        "schema": "course-0812-v1",
    }
    save(
        folder / "started/0935.json",
        marker | {"sha256": store.fingerprint(marker)},
        d,
        "09:35:07",
    )
    part = {
        "items": [
            {
                "code": A,
                "name": "甲",
                "path": {
                    "first": {"at": "09:32"},
                    "pullback": None,
                    "recross": {"at": "09:35"},
                },
            }
        ]
    }
    report = {
        "date": d,
        "prior": DAYS[-2],
        "slot": slot,
        "input_by": "launchd",
        "schema": "course-0812-v1",
        "mode": "live",
        "started_at": start,
        "finished_at": local(d, "09:35:30").isoformat(),
        "cutoff": "09:35",
        "stocks": part,
        "status": "complete",
        "new_events": courses.receipts.recent(part, "09:35"),
    }
    page = folder / slot / "index.html"
    sha = save(page, "归档", d, "09:36")
    save(
        folder / slot / "report.json",
        {
            "report": report,
            "html_sha256": sha,
            "sha256": store.fingerprint(report),
        },
        d,
        "09:36",
    )
    with Market(source, DAY, d) as m:
        result = courses.events(m, d, local(d, "23:00"), "0812")
        assert result["state"] == "partial" and result["n"] == 1
        assert len(result["rows"][0]["events"]) == 2
        page.write_text("已损坏")
        result = courses.events(m, d, local(d, "23:00"), "0812")
        assert result["state"] == "source_failed" and result["n"] is None


def test_shape_review_separate_and_0408_unchecked_keep_unknown(source):
    from backtest.data.point_in_time import Market
    from backtest.signals import courses

    from .test_scanners import save

    d = DAYS[-1]
    root = source / "data/reports/shape-pilot"
    base = {
        "date": d,
        "input_by": "launchd",
        "run_day": d,
        "model": courses.review.MODEL,
        "status": "partial",
        "started_at": local(d, "22:48").isoformat(),
        "finished_at": local(d, "22:57").isoformat(),
    }
    six = base | {
        "version": courses.review.VERSION,
        "mode": "scheduled",
        "sources": {k: {"status": "complete"} for k in courses.sources.GROUPS},
        "rows": [
            {
                "name": "甲",
                "code": A,
                "kind": "board_break",
                "status": "complete",
                "verdict": "不成立",
            }
        ],
    }

    def seal(path, doc):
        save(
            path / "report.json",
            {"data": doc, "sha256": courses.pilot.checksum(doc)},
            d,
            "23:00",
        )

    seal(root / "scheduled" / d, six)
    group = {
        "signal_date": d,
        "items": [
            {"code": A, "name": "甲", "id": 1},
            {"code": B, "name": "乙", "id": 2},
        ],
        "opinions": [{"id": 1, "verdict": "成立"}],
        "total": 3,
        "selected": 2,
        "source_status": "complete",
    }
    other = base | {
        "mode": "close",
        "version": "0408-astra-v1",
        "rows": [group | {"kind": k} for k in courses.receipts.OPINION_STAGES["close"]],
    }
    seal(root / "0408/close" / d, other)
    with Market(source, DAY, d) as m:
        checks = courses.reviews(m, d, local(d, "23:20"))
        assert {b["origin"] for b in checks} == {"review"}
        assert (
            next(b for b in checks if b["stage"] == "board_break")["rows"][0]["ai"]
            == "不成立"
        )
        checks = courses.opinions(m, d, local(d, "23:20"), "close")
        assert len(checks) == 2 and checks[0]["state"] == "partial"
        string = next(b for b in checks if b["stage"] == "string")
        assert string["origin"] == "review"
        assert [r["ai"] for r in string["rows"]] == ["成立", None]
        assert [r["ai"] for r in checks[0]["rows"]] == ["成立", None]
        assert checks[0]["rows"][1]["review_status"] == "unverified"
