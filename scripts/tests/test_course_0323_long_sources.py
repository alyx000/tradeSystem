"""本地月线、同日行情、财报版本和只读采集边界。"""

import json
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from services.course_0323 import financial_feed as ff
from services.course_0323 import long_sources as ls
from services.monthly_pattern import market, repository

from .test_course_0323_sources import C, D, P, clock


def test_month_to_date_day_alignment_and_units():
    def row(d):
        return {
            "trade_date": d,
            "ts_code": C,
            "adj_factor": 1.2,
            "vol": 31.5,
            "amount": 123,
            "close": 11,
            "open": 10,
            "high": 12,
            "low": 9,
        }

    daily = {k: row(D)[k] for k in ["vol", "amount", "close"]}
    bar = ls.current_month(C, [row(P), row(D)], [P, D], daily)
    assert bar == {"date": D, "close": 11, "factor": 1.2, "volume": 6300, "amount": 246000}
    for pair in (
        [row(P)],
        [row(P), row(D), row(D)],
        [row(P), dict(row(D), ts_code="688169.SH")],
        [row(P), dict(row(D), adj_factor=0)],
        [row(P), dict(row(D), close=11.1)],
    ):
        with pytest.raises(ValueError):
            ls.current_month(C, pair, [P, D], daily)


def test_calendar_follows_open_days_never_fills_holes():
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE trade_calendar(exchange,date,is_open)")
        days = [(date.fromisoformat("2026-11-01") + timedelta(days=i)).isoformat() for i in range(30)]
        conn.executemany(
            "INSERT INTO trade_calendar VALUES ('SSE',?,?)",
            [(d, int(i in (2, 8, 22, 23, 25))) for i, d in enumerate(days)],
        )
        assert ls.month_days(conn, D) == [days[2], days[8], P, D]
        conn.execute("DELETE FROM trade_calendar WHERE date=?", (days[3],))
        with pytest.raises(ValueError):
            ls.month_days(conn, D)


def test_utc_local_cutoff():
    assert ls.observed("2026-11-24 15:59:59", D)
    assert not ls.observed("2026-11-24 16:00:00", D)


def test_cannot_replace_missing_month_with_earlier_data():
    data = [{"date": i} for i in "ABC"]
    assert ls.window(data, ["A", "B", "C"], 2) == data[-2:]
    with pytest.raises(ValueError):
        ls.window(data, ["A", "C", "D"], 2)


@pytest.mark.parametrize("ends", [
    [],
    ["2026-01-30"],
    ["2025-11-28", "2026-01-30"],
    ["2025-12-31", "2025-12-31"],
    ["2026-01-29", "2026-01-30"],
    ["2026-01-30", "2025-12-31"],
    ["2025-12-31", "2026-01-32"],
    ["2025-12-31bad", "2026-01-30"],
    ["2025-12-31", None],
])
def test_reject_invalid_completed_month_window(ends):
    with pytest.raises(market.SourceCoverageError):
        market.validate_consecutive_month_ends(ends, expected_months=2)


def test_completed_checks_continuity_before_loading_bars(monkeypatch):
    ends = ["2025-12-31", "2026-01-30"]
    monkeypatch.setattr(ls, "shanghai_now", lambda: clock("12:00", "2026-02-02"))
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE trade_calendar(exchange, date, is_open)")
        conn.executemany("INSERT INTO trade_calendar VALUES ('SSE', ?, ?)", [
            (f"2026-01-{n:02}", int(n == 30)) for n in range(1, 32)
        ])
        conn.execute("CREATE TABLE monthly_pattern_bar_manifests(month_end)")
        conn.executemany("INSERT INTO monthly_pattern_bar_manifests VALUES (?)", [(v,) for v in ends])
        monkeypatch.setattr(repository, "existing_month_ends", lambda db, dates: set(dates))
        monkeypatch.setattr(repository, "load_month_bar_manifests", lambda db, dates: [
            {"month_end": d, "fetched_at": d} for d in dates
        ])
        checked = []
        monkeypatch.setattr(market, "validate_month_manifest_sequence", checked.append)
        monkeypatch.setattr(repository, "load_effective_month_bars", lambda db, dates: [])
        _, dates, evidence = ls.completed(conn, "2026-02-02", [C], width=2)
        assert dates == ends and evidence["months"] == 2 and len(checked) == 1

        conn.execute("UPDATE monthly_pattern_bar_manifests SET month_end='2025-11-28' WHERE month_end=?", ends[:1])
        with pytest.raises(market.SourceCoverageError):
            ls.completed(conn, "2026-02-02", [C], width=2)
        assert len(checked) == 1


def sample(period="2026-09-30", ann="2026-10-23", profit=55):
    component = {
        "ts_code": C,
        "ann_date": ann.replace("-", ""),
        "end_date": period.replace("-", ""),
        "status": "ok",
    }
    return {
        "ts_code": C,
        "report_period": period,
        "financial_ann_date": ann,
        "income": dict(component, n_income_attr_p=profit, report_type="1"),
        "balancesheet": {},
        "fina_indicator": dict(component, grossprofit_margin=37.5),
    }


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("""create table monthly_pattern_financial_snapshots(
          stock_code,report_period,financial_ann_date,version_visible_date,version_observed_at,
          snapshot_hash,fina_indicator_json,balancesheet_json,income_json,source_meta_json,created_at,
          unique(stock_code,report_period,financial_ann_date,snapshot_hash))""")
        yield conn


def test_latest_financial_asof_correction_and_future(db):
    repository.save_financial_snapshots(db, [sample(profit=1)], observed_date="2026-10-24")
    repository.save_financial_snapshots(db, [sample(profit=2)], observed_date=P)
    repository.save_financial_snapshots(db, [sample(profit=3)], observed_date="2026-11-25")
    for d, n in (("2026-11-22", 1), (D, 2), ("2026-11-25", 3)):
        data, _ = ff.local(db, d, {C})
        assert data[C]["2026-09-30"]["profit"] == n
    db.execute("UPDATE monthly_pattern_financial_snapshots SET version_visible_date='2026-11-30'")
    assert not ff.local(db, D, {C})[0]
    db.execute("UPDATE monthly_pattern_financial_snapshots SET version_visible_date='2026-10-23'")
    assert ff.local(db, D, {C})[0][C]["2026-09-30"]["profit"] == 2


@pytest.mark.parametrize(
    "key,value",
    [("report_type", "6"), ("ts_code", "688169.SH"), ("end_date", "20260630"), ("f_ann_date", "20261231")],
)
def test_identity_and_consolidated_only(db, key, value):
    raw = sample()
    raw["income"][key] = value
    repository.save_financial_snapshots(db, [raw], observed_date=P)
    assert ff.local(db, D, {C})[0][C]["2026-09-30"]["profit"] is None


def test_hash_mismatch_never_falls_back_to_old_version(db):
    repository.save_financial_snapshots(db, [sample(profit=1)], observed_date="2026-10-24")
    repository.save_financial_snapshots(db, [sample(profit=2)], observed_date=P)
    db.execute(
        "UPDATE monthly_pattern_financial_snapshots SET income_json=? WHERE version_visible_date=?",
        (json.dumps(sample(profit=99)["income"]), P),
    )
    data, receipt = ff.local(db, D, {C})
    assert data[C]["2026-09-30"]["profit"] is None and receipt["invalid"] == 1


def test_same_day_fresh_cannot_backdate(monkeypatch):
    monkeypatch.setattr(ff, "shanghai_now", lambda: clock("22:47"))
    calls = []

    def get(day, periods):
        calls.append((day, periods))
        return SimpleNamespace(success=True, source="tushare:financial_vip", data=[sample()])

    provider = lambda: SimpleNamespace(get_financial_snapshots=get)
    with pytest.raises(ValueError):
        ff.refresh(P, {C}, provider)
    snap = ff.refresh(D, {C}, provider)
    assert calls == [(D, ["2026-09-30"])]
    assert snap["status"] == "complete" and snap["rows"][C]["2026-09-30"]["visible"] == D
    assert snap["rows"][C]["2026-09-30"]["profit"] == 55


@pytest.mark.parametrize(
    "bad", [[], [sample(), sample()], [sample("2026-06-30")], [sample(ann="2026-12-04")]]
)
def test_empty_malformed_or_wrong_period_never_ok(monkeypatch, bad):
    monkeypatch.setattr(ff, "shanghai_now", lambda: clock("22:47"))
    response = SimpleNamespace(success=True, source="tushare:financial_vip", data=bad)
    fetch = lambda: SimpleNamespace(get_financial_snapshots=lambda *args: response)
    assert ff.refresh(D, {C}, fetch)["status"] == "source_failed"


def part(period="2026-09-30", ann="2026-10-19", profit=15, day=P):
    x = sample(period, ann, profit)
    return ff._extract(x, C, day, day + "T22:47:00+08:00")


def fresh(rows, day=D):
    return {
        "status": "complete",
        "date": day,
        "source": "tushare:financial_vip",
        "periods": ["2026-09-30"],
        "rows": rows,
        "sha256": ff._canonical_json_sha256(rows),
    }


def test_fresh_hole_invalidates_code_and_does_not_restore_cached():
    p = "2026-09-30"
    cache = {C: {p: part()}}
    snap = fresh({})
    ff.link(snap, cache, None, D, codes={C})
    ff.overlay(cache, snap, D)
    assert cache[C][p]["profit"] is None
    assert C in snap["unresolved"]


def test_newer_period_missing_guard_survives_and_previous_isnt_backfilled():
    day = "2026-10-26"
    p = "2026-09-30"
    earlier = part("2026-06-30", "2026-08-14", day=day)
    old = fresh({C: {p: part(day="2026-10-23")}}, "2026-10-23")
    cache = {C: {"2026-06-30": earlier}}
    snap = fresh({C: {"2026-06-30": earlier}}, day)
    snap["periods"] = ["2026-09-30", "2026-06-30"]
    ff.link(snap, cache, old, day, codes={C})
    ff.overlay(cache, snap, day)
    assert cache[C][p]["profit"] is None
    assert snap["status"] == "partial"
    after = fresh({}, "2026-10-27")
    after["periods"] = snap["periods"]
    ff.link(after, {}, snap, "2026-10-27", codes={C})
    assert p in after["unresolved"][C]


def test_identical_capture_keeps_first_visible_and_older_ann_blocked():
    p = "2026-09-30"
    old = fresh({C: {p: part()}}, P)
    cache = {}
    snap = fresh({C: {p: part(day=D)}})
    ff.link(snap, cache, old, D, codes={C})
    ff.overlay(cache, snap, D)
    assert cache[C][p]["visible"] == P
    assert cache[C][p]["observed_at"].startswith(D)
    snap = fresh({C: {p: part(ann="2026-10-13", day=D)}})
    ff.link(snap, {}, old, D, codes={C})
    cache = {}
    ff.overlay(cache, snap, D)
    assert cache[C][p]["profit"] is None


def test_price_only_fallback_must_match_last_session(monkeypatch):
    class Db:
        def execute(self, *a):
            return SimpleNamespace(fetchone=lambda: None)

    monkeypatch.setattr(ls, "month_days", lambda conn, day: ["2026-11-30"])

    def certified(conn, day, codes, width, calendar_end):
        if width == 36:
            assert calendar_end == "2026-11-30"
            raise ValueError("上月尚未认证")
        assert calendar_end == "2026-10-31" and width == 35 and day == "2026-12-01"
        return {C: []}, ["2026-10-30"], {"months": 35}

    monkeypatch.setattr(ls, "_certified", certified)

    def quotes(root, day):
        assert day == "2026-11-30"
        return {C: {"close": 8, "vol": 110, "amount": 200}}, {"sha256": "a"}

    monkeypatch.setattr(ls.sources, "daily", quotes)
    bar = {"ts_code": C, "trade_date": "2026-11-30", "close": 8, "vol": 110, "amount": 200, "adj_factor": 1.1}
    monkeypatch.setattr(ls.ws, "_frame", lambda root, dates, codes: ({C: [bar]}, {"sha256": "b"}))
    rows, dates, receipt = ls.price_history(Db(), None, "2026-12-01", {C})
    assert rows[C] == [{"date": "2026-11-30", "close": 8, "factor": 1.1}]
    assert dates[-1] == "2026-11-30" and receipt["close_only"]["date"] == "2026-11-30"
    bar["trade_date"] = "2026-11-29"
    rows, _, _ = ls.price_history(Db(), None, "2026-12-01", {C})
    assert rows[C] == []


def test_price_fallback_does_not_mask_manifest_conflict(monkeypatch):
    class Db:
        def execute(self, *a):
            return SimpleNamespace(fetchone=lambda: ("2026-12-01 00:00:01",))

    monkeypatch.setattr(ls, "month_days", lambda conn, day: ["2026-11-30"])
    monkeypatch.setattr(ls, "completed", lambda *a: (_ for _ in ()).throw(ValueError("conflict")))
    monkeypatch.setattr(ls.sources, "daily", lambda *a: pytest.fail("不能替换已有认证"))
    with pytest.raises(ValueError):
        ls.price_history(Db(), None, "2026-12-01", {C})


def test_reporting_window_shrinks_must_not_use_stale_base():
    h1, q3 = "2026-06-30", "2026-09-30"
    old_base = part(h1, "2026-08-28", 100, "2026-09-02")
    revision = part(h1, "2026-08-28", 160, "2026-10-30")
    prev = fresh({C: {h1: revision}}, "2026-10-30")
    # 11 月请求期间只剩三季报。月库追平前禁止用 150-100 计算第三季度。
    for day in ("2026-11-02", "2026-11-03", "2026-11-04"):
        today = fresh({C: {q3: part(profit=150, day=day)}}, day)
        base = old_base if day < "2026-11-04" else revision
        stored = {C: {h1: dict(base)}}
        ff.link(today, stored, prev, day, codes={C})
        ff.overlay(stored, today, day)
        if day < "2026-11-04":
            assert h1 in today["unresolved"][C]
            with pytest.raises(ValueError):
                ff.r.single(stored[C], q3)
        else:
            assert not today["unresolved"]
            assert ff.r.single(stored[C], q3) == -10
        prev = today


def test_previous_code_outside_quote_universe_not_counted_but_identity_survives():
    p = "2026-09-30"
    other = "600002.SH"
    prev = fresh({C: {p: part()}, other: {p: part()}}, P)
    today = fresh({C: {p: part(day=D)}})
    ff.link(today, {}, prev, D, codes={C})
    assert today["status"] == "complete" and not today["unresolved"]
    assert other in today["inactive"] and "profit" not in today["inactive"][other][p]
    day = "2026-11-25"
    new = fresh({C: {p: part(day=day)}}, day)
    ff.link(new, {}, today, day, codes={C, other})
    assert other in new["unresolved"]


def test_new_visible_monthly_snapshot_can_clear_old_identity():
    p, q3 = "2026-06-30", "2026-09-30"
    prev = fresh({C: {p: part(p, "2026-08-28", 160, "2026-10-30")}}, "2026-10-30")
    today = fresh({C: {q3: part(profit=150, day=D)}})
    stored = {C: {p: part(p, "2026-11-02", 161, "2026-11-04")}}
    ff.link(today, stored, prev, D, codes={C})
    ff.overlay(stored, today, D)
    assert not today["unresolved"]
    assert ff.r.single(stored[C], q3) == -11
