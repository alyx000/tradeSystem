"""0812 只读日期边界、回放和盘中隔离、入口保护。"""

import json
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from services.course_0812 import service, stocks
from tools import course_0812 as cli

DAY = "2026-12-11"


@pytest.fixture()
def calendar(tmp_path, monkeypatch):
    db = tmp_path / "facts.db"
    with sqlite3.connect(db) as conn:
        conn.execute("create table trade_calendar(date text,is_open integer,exchange text)")
        conn.execute("create table daily_market(date text,raw_data text,created_at text)")
        d = date(2026, 1, 1)
        while d.year == 2026:
            conn.execute(
                "insert into trade_calendar values(?,?,?)",
                (d.isoformat(), int(d.weekday() < 5), "SSE"),
            )
            d += timedelta(days=1)
        for day in ("2026-12-09", "2026-12-10", "2026-12-11"):
            raw = {
                "date": day,
                "generated_at": day + "T20:15:00+08:00",
                "raw_data": {"date": day},
            }
            conn.execute(
                "insert into daily_market values(?,?,?)",
                (day, json.dumps(raw), day + " 12:16:00"),
            )
    now = datetime.fromisoformat("2026-12-14T09:35:30+08:00")
    monkeypatch.setattr(service, "shanghai_now", lambda: now)
    monkeypatch.setattr(stocks, "shanghai_now", lambda: now)
    return {"root": tmp_path / "reports", "db_path": db}


def empty(a, b):
    return {"universe": 0, "candidates": [], "excluded": [], "gaps": []}


def test_nontrading_and_calendar_gap(calendar):
    assert service.run("2026-12-12", **calendar)["status"] == "market_closed"
    with sqlite3.connect(calendar["db_path"]) as conn:
        conn.execute("delete from trade_calendar where date='2026-12-10'")
    assert service.run(DAY, **calendar)["status"] == "source_failed"
    assert not calendar["root"].exists()


def test_preview_has_no_write_and_explicit_actor_for_save(calendar, monkeypatch):
    monkeypatch.setattr(stocks, "select", empty)
    r = service.run(DAY, **calendar)
    assert r["status"] == "partial" and r["stocks"]["counts"]["first"] == 0
    assert not calendar["root"].exists()
    for kwargs in [{"actor": "bad"}, {"live": True, "fetch": True}, {"slot": "1200"}]:
        with pytest.raises(ValueError):
            service.run(DAY, **calendar, **kwargs)
    saved = service.run(DAY, actor="USER", **calendar)
    html = Path(saved["path"])
    assert "断板" in html.read_text() and "补涨" not in html.read_text()
    assert "replay" in html.parts
    assert service.run(DAY, actor="USER", **calendar)["path"] == saved["path"]
    html.write_text("损坏")
    with pytest.raises(ValueError):
        service.run(DAY, actor="USER", **calendar)
    assert html.read_text() == "损坏"


def test_previous_readiness_not_replaced_by_last_available(calendar, monkeypatch):
    monkeypatch.setattr(stocks, "select", empty)
    with sqlite3.connect(calendar["db_path"]) as conn:
        conn.execute("update daily_market set created_at='2026-12-11 03:00:00' where date='2026-12-10'")
    r = service.run(DAY, **calendar)
    assert r["stocks"]["status"] == "source_failed" and r["status"] == "source_failed"


def test_live_weekend_uses_friday_and_thursday_and_reuses_slot(calendar, monkeypatch):
    def prev(a, b):
        assert a["date"] == "2026-12-10" and b["date"] == DAY
        return empty(a, b)

    monkeypatch.setattr(stocks, "select", prev)

    def run(slot):
        return service.run("2026-12-14", slot, live=True, actor="USER", **calendar)

    assert run("0940")["status"] == "outside_window"
    r = run("0935")
    assert "live" in Path(r["path"]).parts
    assert r["prior"] == DAY and r["lead"] == "2026-12-10"
    assert "2026-12-14" not in r["origins"]
    assert run("0935")["reused"]


@pytest.mark.parametrize(
    "args",
    [
        ["--date", DAY, "--save"],
        ["--date", DAY, "--input-by", "USER"],
        ["--live", "--fetch"],
        ["--live", "--date", DAY],
        ["--date", DAY, "--slot", "1240"],
        ["--date", DAY, "--push"],
        ["--date", DAY, "--save", "--input-by", "codex_automation"],
    ],
)
def test_cli_guards(args):
    with pytest.raises(SystemExit) as exc:
        cli.main(args)
    assert exc.value.code == 2


def test_cli_no_credential_in_failure(monkeypatch, capsys):
    def bad(*args, **kwargs):
        raise RuntimeError("SECRET")

    monkeypatch.setattr(service, "run", bad)
    assert cli.main(["--date", DAY, "--no-push", "--json"]) == 2
    text = capsys.readouterr().out
    assert "SECRET" not in text and json.loads(text)["status"] == "source_failed"


def test_new_events_do_not_repeat_history():
    def current(at):
        return {
            "items": [
                {
                    "code": "000001.SZ",
                    "name": "甲",
                    "path": {"first": {"at": at}, "pullback": None, "recross": None},
                }
            ]
        }

    assert not service.recent(current("09:40"), "09:45")
    assert service.recent(current("09:41"), "09:45")
    assert not service.recent(current("11:30"), "13:05")
    assert service.recent(current("13:01"), "13:05")


def test_index_order_survives_sorted_json_archive():
    from services.course_0812 import report
    from services.index_volume_monitor.rules import INDEX_NAMES

    row = {"observed": 1, "expected": 1, "missing": [], "first_hour": None, "recovery": None, "change_pct": 0}
    market = {"indices": {code: dict(row, name=label) for code, label in INDEX_NAMES.items()}}
    loaded = json.loads(json.dumps(market, sort_keys=True))
    assert report.indices_panel(loaded, "09:35") == report.indices_panel(market, "09:35")


def test_signed_history_all_or_nothing(tmp_path, monkeypatch):
    from services.board_break_intraday import data

    bars = [{"close": 10}] * 240
    path = {
        "origin": "history",
        "window_sha256": data.digest(bars),
        "source": "tdx:get_security_bars:1min",
        "pre_close": 10,
        "requested_at": DAY + "T15:10:00+08:00",
        "raw_sha256": "a" * 64,
    }

    def stage(root, flag):
        stock = {"bars": bars, "code": "600001.SH", "path": path}
        other = {"bars": bars, "code": "600002.SH", "path": path if flag else dict(path, window_sha256="bad")}
        r = {"origins": {"date": DAY}, "stocks": {"items": [stock, other]}}
        folder = root / "course-models" / "0812" / "history" / DAY / "runs" / "1500" / data.digest(r)
        folder.mkdir(parents=True)
        monkeypatch.setattr(service, "_read", lambda *a: r)
        return service._history(root, DAY, r["origins"])

    cached, gaps = stage(tmp_path / "good", True)
    assert len(cached) == 2 and not gaps
    cached, gaps = stage(tmp_path / "bad", False)
    assert cached == {} and gaps


def test_slot_revision_blocks_new_events(tmp_path, monkeypatch):
    from services.board_break_intraday import data

    (tmp_path / "0935").mkdir()
    earlier = {
        "origins": {},
        "stocks": {
            "items": [
                {"code": "a", "path": {"window_sha256": data.digest([1]), "minutes": 1, "pre_close": 10}}
            ]
        },
    }
    monkeypatch.setattr(service, "_read", lambda *a: earlier)
    p = {"first": {"at": "09:39"}, "pullback": None, "recross": None, "pre_close": 10}
    r = {
        "origins": {},
        "date": DAY,
        "slot": "0940",
        "cutoff": "09:40",
        "market": {},
        "stocks": {"items": [{"code": "a", "name": "甲", "path": p, "bars": [1, 2]}]},
    }
    assert len(service._guard(tmp_path, r)[0]) == 1
    earlier["stocks"]["items"][0]["path"]["opening_auction"] = {"vol": 100}
    p["opening_auction"] = {"vol": 101}
    assert not service._guard(tmp_path, r)[0]
    p["opening_auction"]["vol"] = 100
    assert len(service._guard(tmp_path, r)[0]) == 1
    r["stocks"]["items"][0]["bars"][0] = 0
    monkeypatch.setattr(service.market, "fresh_events", lambda *a: ["index"])
    events, indices, issues = service._guard(tmp_path, r)
    assert not events and issues and indices == ["index"]
    earlier["origins"] = {"change": "yes"}
    events, indices, issues = service._guard(tmp_path, r)
    assert not events and not indices and "基准" in issues[0]


def test_full_live_and_replay_boundary(calendar, monkeypatch):
    from types import SimpleNamespace

    from services.board_break_intraday import data

    live_day = "2026-12-14"
    code = "600001.SH"
    stock = {"code": code, "height": 2, "name": "<甲>", "break_pct": 6.0, "limit_down": False}
    monkeypatch.setattr(stocks, "select", lambda *a: dict(empty(*a), universe=1, candidates=[stock]))

    class Source:
        def __init__(self):
            self.sina = self

        def get_realtime_quotes(self, codes):
            return SimpleNamespace(
                success=True,
                source="sina",
                data=[
                    {
                        "name": "甲",
                        "code": code,
                        "quote_date": live_day,
                        "quote_time": "09:35:00",
                        "pre_close": 10,
                        "open": 10,
                    }
                ],
            )

        def minutes(self, symbol, day, cutoff, mode, **kwargs):
            assert day == live_day and symbol == code and mode == "live" and cutoff == "09:35"
            rows = []
            for stamp, close in zip(data.expected_minutes(day, cutoff), [10.1, 10.70, 10.6, 10.4, 10.75]):
                rows.append(
                    {
                        "time": stamp,
                        "open": 10,
                        "high": close,
                        "low": 10,
                        "close": close,
                        "vol": 100,
                        "amount": close * 100,
                    }
                )
            return {
                "status": "complete",
                "rows": rows,
                "raw_sha256": data.digest(rows),
                "source": "tdx:get_security_bars:1min",
                "volume_unit": "share",
                "amount_unit": "CNY",
                "requested_at": day + "T09:35:10+08:00",
            }

    original = stocks.monitor
    monkeypatch.setattr(stocks, "monitor", lambda *a, **kw: original(*a, **kw, source_factory=Source))
    r = service.run(live_day, "0935", live=True, actor="USER", **calendar)
    assert r["stocks"]["evaluated"] == 1
    assert [z["at"] for z in r["new_events"]] == ["09:32", "09:33", "09:35"]
    page = Path(r["path"]).read_text()
    assert "<甲>" not in page and "&lt;甲&gt;" in page and "<svg " in page
    monkeypatch.setattr(stocks, "monitor", lambda *a, **kw: pytest.fail("重复执行"))
    replay = service.run(live_day, "0935", live=True, actor="USER", **calendar)
    assert replay["reused"] and not replay["new_events"] and not replay["index_events"]


@pytest.mark.parametrize("group_status", ["partial", "missing_data"])
def test_event_roster_gap_propagates_to_overall_status(calendar, monkeypatch, group_status):
    monkeypatch.setattr(stocks, "select", empty)
    monkeypatch.setattr(service.market, "inspect", lambda *a: {"status": "complete", "gaps": []})
    monkeypatch.setattr(
        service.market, "event_groups", lambda *a: {"600001.SH": {"at": "10:17", "status": group_status}}
    )
    result = service.run(DAY, **calendar)
    assert result["stocks"]["status"] == "complete"
    assert result["status"] == result["market"]["status"] == "partial"
    assert any("600001.SH" in gap and "10:17" in gap for gap in result["gaps"])


def test_live_supplement_has_no_effect_on_events_or_replay(calendar, monkeypatch):
    monkeypatch.setattr(stocks, "select", empty)
    monkeypatch.setattr(
        service.market,
        "inspect",
        lambda *a: {"status": "partial", "snapshots": {}, "gaps": ["09:35 事前题材时点缺失或校验失败"]},
    )
    supplement = {
        "status": "partial",
        "slot": "09:32",
        "unique_members": 1,
        "rows": [{"name": "<不作排名>", "price_valid": 0, "expected": 1, "up": None, "median_pct": None}],
    }
    monkeypatch.setattr(service.groups, "observe", lambda *a: supplement)
    result = service.run("2026-12-14", "0935", live=True, actor="launchd", **calendar)
    assert result["status"] == "partial" and result["market"]["supplemental_groups"] == supplement
    assert not result["market"]["snapshots"] and not result["market"]["event_groups"]
    assert not result["new_events"] and not result["index_events"]
    assert "未冻结" in result["gaps"][0]
    page = Path(result["path"]).read_text()
    assert "盘中补核" in page and "&lt;不作排名&gt;" in page and "<td>待核</td>" in page
    assert "supplemental_groups" not in service.run(DAY, "0935", **calendar)["market"]


@pytest.mark.parametrize(
    "clock,allowed",
    [
        ("09:35:05", False),
        ("09:35:06", True),
        ("09:36:59", True),
        ("09:37:00", False),
        ("09:40:08", False),
        ("13:05:10", False),
    ],
)
def test_launchd_fresh_start_only(calendar, monkeypatch, clock, allowed):
    day = "2026-12-14"
    monkeypatch.setattr(service, "shanghai_now", lambda: service.market.stamp(day, clock))
    monkeypatch.setattr(stocks, "select", empty)
    r = service.run(day, "0935", live=True, actor="launchd", **calendar)
    assert ("path" in r) == allowed
    assert calendar["root"].exists() == allowed
    if not allowed:
        assert r["status"] == "outside_window"
    with pytest.raises(ValueError):
        service.run(DAY, "0935", actor="launchd", **calendar)


def test_launchd_reuses_live_across_actors_and_reports_missed_slots(calendar, monkeypatch):
    day = "2026-12-14"
    when = service.market.stamp(day, "09:35:29")
    monkeypatch.setattr(service, "shanghai_now", lambda: when)
    monkeypatch.setattr(stocks, "select", empty)
    before = service.status(day, **calendar)
    assert before["pending"] == ["0935"] and not before["missing"]
    assert not calendar["root"].exists()
    r = service.run(day, "0935", live=True, actor="launchd", **calendar)
    assert r["input_by"] == "launchd" and Path(r["path"]).parent.name == "0935"
    assert "自动复核" in Path(r["path"]).read_text()
    when = when.replace(minute=36)
    with monkeypatch.context() as m:
        m.setattr(service, "_collect", lambda *a: pytest.fail("重复取数"))
        for actor in ("USER", "launchd"):
            x = service.run(day, "0935", live=True, actor=actor, **calendar)
            assert x["reused"] and not x["new_events"] and not x["index_events"]
            assert x["input_by"] == "launchd" and x["path"] == r["path"]
    when = when.replace(minute=40)
    service.run(day, "0940", live=True, actor="USER", **calendar)
    m = service.run(day, "0940", live=True, actor="launchd", **calendar)
    assert m["input_by"] == "USER" and m["reused"]
    when = when.replace(minute=49)
    view = service.status(day, **calendar)
    assert view["scheduled"] == 1 and view["manual"] == ["0940"]
    assert view["missing"] == ["0945"] and view["status"] == "partial"
    assert view["expected"] == 3 and view["latest"] == r["path"]
    Path(r["path"]).write_text("损坏")
    damaged = service.status(day, **calendar)
    assert damaged["invalid"] == ["0935"] and not damaged["scheduled"]


def test_launchd_failed_source_has_only_one_attempt(calendar, monkeypatch):
    day = "2026-12-14"
    first = service.run(day, "0935", live=True, actor="launchd", **calendar)
    assert first["stocks"]["status"] == "source_failed"
    monkeypatch.setattr(service, "_collect", lambda *a: pytest.fail("重复失败请求"))
    second = service.run(day, "0935", live=True, actor="launchd", **calendar)
    assert second["reused"] and second["path"] == first["path"]
    status = service.status(day, **calendar)
    assert status["scheduled"] == 1 and status["source_failed"] == ["0935"]
    assert not status["missing"]


def test_status_calendar_and_time_boundaries(calendar, monkeypatch):
    assert service.status(DAY, **calendar)["status"] == "not_scheduled"
    assert service.status("2026-12-12", **calendar)["status"] == "market_closed"
    day = "2026-12-14"
    for t, n in (("09:34", 0), ("11:30", 24), ("12:59", 24), ("13:05", 25), ("15:00", 48), ("15:04", 48)):
        monkeypatch.setattr(service, "shanghai_now", lambda at=t: service.market.stamp(day, at))
        r = service.status(day, **calendar)
        assert r["expected"] == n and len(r["missing"]) + len(r["pending"]) == n
    assert not calendar["root"].exists()
    with sqlite3.connect(calendar["db_path"]) as conn:
        conn.execute("delete from trade_calendar where date='2026-12-10'")
    assert service.status(day, **calendar)["status"] == "source_failed"


def test_interrupted_tick_is_not_retried_or_counted_as_a_missed_wakeup(calendar, monkeypatch):
    day = "2026-12-14"
    now = service.market.stamp(day, "09:35:12")
    monkeypatch.setattr(service, "shanghai_now", lambda: now)

    def crash(*args):
        raise TimeoutError

    monkeypatch.setattr(service, "_collect", crash)
    with pytest.raises(TimeoutError):
        service.run(day, "0935", live=True, actor="launchd", **calendar)
    now = now.replace(minute=36)
    monkeypatch.setattr(service, "_collect", lambda *a: pytest.fail("中断后重复请求"))
    duplicate = service.run(day, "0935", live=True, actor="launchd", **calendar)
    assert duplicate["status"] == "interrupted"
    now = now.replace(minute=39)
    state = service.status(day, **calendar)
    assert state["interrupted"] == ["0935"] and not state["missing"] and state["scheduled"] == 0


def test_launchd_start_record_is_validated(calendar, monkeypatch):
    day = "2026-12-14"
    monkeypatch.setattr(stocks, "select", empty)
    r = service.run(day, "0935", live=True, actor="launchd", **calendar)
    mark = Path(r["path"]).parent.parent / "started" / "0935.json"
    assert mark.exists()
    mark.write_text("坏档")
    assert service.status(day, **calendar)["invalid"] == ["0935"]
    with pytest.raises(ValueError):
        service.run(day, "0935", live=True, actor="launchd", **calendar)


def test_one_session_48_automatic_receipts_despite_double_wakeups(calendar, monkeypatch):
    day = "2026-12-14"
    calls = []

    def baseline(lead, prior):
        calls.append((lead["date"], prior["date"]))
        return empty(lead, prior)

    monkeypatch.setattr(stocks, "select", baseline)
    monkeypatch.setattr(service, "shanghai_now", lambda: now)
    for slot in service.SLOTS:
        now = service.market.stamp(day, slot[:2] + ":" + slot[2:]) + timedelta(seconds=10)
        args = {"actor": "launchd", "live": True, **calendar}
        first = service.run(day, slot, **args)
        assert first["input_by"] == "launchd" and first["slot"] == slot
        now += timedelta(minutes=1)
        again = service.run(day, slot, **args)
        assert again["reused"] and not again["new_events"] and not again["index_events"]
        assert first["path"] == again["path"]
    assert calls == [("2026-12-10", DAY)] * 48
    now += timedelta(minutes=3)
    result = service.status(day, **calendar)
    assert result["scheduled"] == result["expected"] == 48
    assert not any(result[k] for k in ("missing", "invalid", "manual", "interrupted", "pending"))
    assert result["partial"] == list(service.SLOTS) and result["latest"].endswith("/1500/index.html")


def test_tick_respects_nonblocking_day_lock(calendar, monkeypatch):
    day = "2026-12-14"
    monkeypatch.setattr(service, "_collect", lambda *a: pytest.fail("日锁占用时进入采集"))
    folder = calendar["root"] / "course-models" / "0812" / "live" / day
    with service.store.lock(folder, day), pytest.raises(BlockingIOError):
        service.run(day, "0935", live=True, actor="launchd", **calendar)
    assert not (folder / "started").exists()
