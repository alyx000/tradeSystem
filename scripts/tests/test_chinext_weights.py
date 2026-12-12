import io
import json
from datetime import date, datetime, timedelta, timezone

import pytest
from openpyxl import Workbook

from services import chinext_weights as cw


DAY = date(2026, 10, 30)
NOW = datetime(2026, 11, 29, 8, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def calendar_for_tests(monkeypatch):
    def sessions(first):
        return {(first + timedelta(days=i)).isoformat() for i in range(cw.month_end(first).day)
                if (first + timedelta(days=i)).weekday() < 5}
    monkeypatch.setattr(cw, "verified_sessions", sessions)


def workbook(day=DAY, count=100, disclosed=100, title=None, edits=None):
    book = Workbook()
    sheet = book.active
    sheet.title = title or ("399006_cons" if disclosed == 100 else "399006_cons_2026-11-29")
    sheet.append(["日期", "样本代码", "样本简称", "权重（%）", "所属行业"])
    for index in range(count):
        row = [day.isoformat(), f"300{index:03}", f"公司{index}", "1" if index < disclosed else "--", "工业"]
        for column, replacement in (edits or {}).get(index, {}).items():
            row[column] = replacement
        sheet.append(row)
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


def ts_rows(day=DAY):
    return [dict(index_code="399006.SZ", con_code=f"300{i:03}.SZ",
                 trade_date=day.strftime("%Y%m%d"), weight="1") for i in range(100)]


def test_official_uses_units_header_identity_and_fact_date():
    snapshot, = cw.parse_cni(workbook(), "cni_monthly")
    assert snapshot["fact_date"] == "2026-10-30"
    assert snapshot["member_count"] == snapshot["weight_count"] == 100
    assert snapshot["weight_sum_pct"] == 100 and snapshot["weights_complete"]
    assert snapshot["members"][0] == dict(code="300000.SZ", name="公司0", industry="工业", weight_pct=1)


@pytest.mark.parametrize("edits", [{1: {1: "300000"}}, {0: {1: "600001"}},
                                   {0: {3: "-1"}}, {0: {3: "NaN"}}, {0: {3: "8"}},
                                   {0: {0: "2026-10"}}, {1: {2: None}}])
def test_rejects_invalid_or_conflicting_official_evidence(edits):
    with pytest.raises(ValueError):
        cw.parse_cni(workbook(edits=edits), "cni_monthly")


def test_rejects_wrong_index_and_raw_count():
    with pytest.raises(ValueError):
        cw.parse_cni(workbook(title="399001_cons"), "cni_monthly")
    with pytest.raises(ValueError):
        cw.parse_cni(workbook(count=99), "cni_monthly")


def test_live_disclosure_keeps_all_members_and_unknown_weights():
    snapshot, = cw.parse_cni(workbook(disclosed=10), "cni_current")
    assert snapshot["member_count"] == 100 and snapshot["weight_count"] == 10
    assert snapshot["weight_sum_pct"] == 10 and not snapshot["weights_complete"]
    assert snapshot["members"][-1]["weight_pct"] is None
    with pytest.raises(ValueError):
        cw.parse_cni(workbook(disclosed=10), "cni_monthly")


def test_tushare_is_strict_about_index_month_code_and_names():
    rows = ts_rows()
    group, = cw.parse_ts(rows, "2026-10")
    assert group["members"][0]["name"] is None
    for key, value in (("index_code", "399001.SZ"), ("trade_date", "20260930"),
                       ("con_code", "300000.SH"), ("weight", None)):
        with pytest.raises(ValueError):
            cw.parse_ts([{**rows[0], key: value}, *rows[1:]], "2026-10")


def test_queries_choose_fact_date_scope_and_first_seen_time(tmp_path):
    first = workbook()
    cw.ingest_file(tmp_path, first, "cni_monthly", "USER", NOW)
    cw.ingest_file(tmp_path, first, "cni_monthly", "RETRY", NOW + timedelta(minutes=1))
    later = workbook(date(2026, 11, 27), disclosed=10)
    cw.ingest_file(tmp_path, later, "cni_current", "USER", NOW + timedelta(minutes=2))
    weights = cw.lookup(tmp_path, date(2026, 11, 27))
    assert weights["fact_date"] == DAY.isoformat() and weights["obtained_at"] == NOW.isoformat()
    assert len(list((tmp_path / "raw").iterdir())) == 2
    assert len(json.loads((tmp_path / "snapshots/2026-10-30.json").read_text())["versions"]) == 1
    assert cw.lookup(tmp_path, date(2026, 11, 27), view="members")["weight_count"] == 10
    assert cw.lookup(tmp_path, date(2026, 10, 29)) is None
    assert cw.lookup(tmp_path, DAY, known_by=NOW-timedelta(seconds=1)) is None
    with pytest.raises(ValueError):
        cw.lookup(tmp_path, DAY, known_by=datetime(2026, 11, 29))


def test_revisions_and_rolled_back_values_remain_queryable(tmp_path):
    original = workbook()
    revised = workbook(edits={0:{3:"0.5"},1:{3:"1.5"}})
    for minutes, file in enumerate((original, revised, original)):
        cw.ingest_file(tmp_path, file, "cni_monthly", "USER", NOW + timedelta(minutes=minutes))
    assert [cw.lookup(tmp_path, DAY, known_by=NOW+timedelta(minutes=t))["members"][0]["weight_pct"]
            for t in (0, 1, 2)] == [1, 0.5, 1]
    with pytest.raises(ValueError):
        cw.ingest_file(tmp_path, workbook(date(2026, 12, 1)), "cni_current", "USER", NOW)
    assert cw.lookup(tmp_path, DAY)["weight_sum_pct"] == 100


def test_backfill_skips_complete_month_and_marks_unattempted_after_network_failure(tmp_path):
    cw.ingest_file(tmp_path, workbook(), "cni_monthly", "USER", NOW)
    seen = []
    def fetch(month):
        seen.append(month)
        raise ConnectionError("unavailable")
    result = cw.backfill(tmp_path, "2026-07", "2026-10", "USER", fetch=fetch, clock=lambda: NOW)
    assert seen == ["2026-09"]
    assert result["missing_months"] == ["2026-07", "2026-08", "2026-09"]
    assert result["months"]["2026-10"]["status"] == "cached"
    assert result["months"]["2026-09"]["status"] == "source_failed"
    assert result["months"]["2026-08"]["status"] == "not_attempted"
    assert cw.lookup(tmp_path, DAY)["weight_count"] == 100


def calendar_connection():
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE trade_calendar (date TEXT, is_open INTEGER, exchange TEXT)")
    day = date(2025, 1, 1)
    while day <= date(2026, 12, 31):
        conn.execute("INSERT INTO trade_calendar VALUES(?,?,?)", (day.isoformat(), int(day.weekday() < 5), "SSE"))
        day += timedelta(days=1)
    return conn


def test_daily_keeps_date_scopes_and_limits_backfill(tmp_path):
    today = date(2026, 11, 27)
    def fetch(source):
        return workbook(today, disclosed=10) if source == "cni_current" else workbook()
    seen = []
    def monthly(month):
        seen.append(month)
        return ts_rows(date.fromisoformat(max(cw.verified_sessions(cw.period(month)))))
    result = cw.daily(tmp_path, today, "launchd", fetch=fetch, fetch_month=monthly,
                      clock=lambda: NOW, connect=calendar_connection)
    assert result["status"] == "complete" and result["members_for_date"]
    assert result["monthly_target"] == "2026-10"
    assert len(seen) == 6 and seen[0] == "2026-09"
    assert cw.lookup(tmp_path, today)["fact_date"] == DAY.isoformat()
    assert cw.lookup(tmp_path, today, "members")["weight_count"] == 10
    assert cw.history_batch(tmp_path, "2026-10", today)[0] == "2026-03"
    assert json.loads((tmp_path/"attempts/2026-09.json").read_text())["input_by"] == "launchd"


def test_no_calls_when_closed_or_before_archival(tmp_path):
    def unexpected(*args):
        pytest.fail("休市/盘中不应取数")
    for instant in (NOW, NOW - timedelta(days=2, hours=3)):
        result = cw.daily(tmp_path, instant.astimezone(cw.TZ).date(), "launchd", fetch=unexpected,
                          fetch_month=unexpected, clock=lambda: instant, connect=calendar_connection)
        assert result["status"] == "skipped"
    assert not list(tmp_path.iterdir())


def test_month_end_cannot_use_last_month_or_daily_partial_as_full(tmp_path):
    day = date(2026, 11, 30)
    after_close = NOW + timedelta(days=1)
    def fetch(source):
        return workbook(day, disclosed=10) if source == "cni_current" else workbook()
    def offline(month):
        raise ConnectionError()
    result = cw.daily(tmp_path, day, "launchd", fetch=fetch, fetch_month=offline,
                      clock=lambda: after_close, connect=calendar_connection)
    assert result["status"] == "partial"
    assert result["monthly_target"] == "2026-11" and result["monthly"]["missing_months"] == ["2026-11"]
    assert result["history"]["status"] == "deferred"
    assert cw.lookup(tmp_path, day)["fact_date"] == DAY.isoformat()


def test_tushare_backfill_preserves_each_exact_date_and_raw_payload(tmp_path):
    dates = [date(2026, 9, 1), date(2026, 9, 30)]
    result = cw.backfill(tmp_path, "2026-09", "2026-09", "USER", fetch=lambda m: ts_rows(dates[1])+ts_rows(dates[0]),
                         clock=lambda: NOW)
    assert result["status"] == "complete"
    early = cw.lookup(tmp_path, date(2026, 9, 15))
    end = cw.lookup(tmp_path, dates[1])
    assert early["fact_date"] == "2026-09-01" and end["fact_date"] == "2026-09-30"
    assert early["raw_path"] == end["raw_path"]
    import hashlib
    assert hashlib.sha256((tmp_path/early["raw_path"]).read_bytes()).hexdigest() == early["raw_sha256"]


def test_failed_refresh_and_foreign_month_do_not_erase_evidence(tmp_path):
    cw.ingest_file(tmp_path, workbook(), "cni_monthly", "USER", NOW)
    changed = ts_rows(date(2026, 11, 1))
    result = cw.backfill(tmp_path, "2026-10", "2026-10", "USER", fetch=lambda m: changed,
                         clock=lambda: NOW, refresh=True)
    assert result["status"] == "partial" and not result["missing_months"]
    assert cw.lookup(tmp_path, date(2026, 11, 1))["source"] == "cni_monthly"


def test_cli_show_reports_disclosure_and_absent_members(tmp_path, capsys):
    from tools.chinext_weights import main
    source = tmp_path/"from-cni.xlsx"
    source.write_bytes(workbook(disclosed=10))
    assert main(["import-cni","--file",str(source),"--kind","current","--input-by","USER"], tmp_path) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert len(list((tmp_path/"runs").glob("*.json"))) == 1 and receipt["snapshots"][0]["weight_count"] == 10
    assert main(["show","--as-of","2026-11-29","--view","members","--code","300099","--code","301999"], tmp_path) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["members"][0]["weight_pct"] is None and out["absent_codes"] == ["301999.SZ"]
    assert main(["show","--as-of","2026-11-29"], tmp_path) == 2


def test_concurrent_identical_import_and_integrity_check(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    body = workbook()
    with ThreadPoolExecutor(3) as pool:
        calls = [pool.submit(cw.ingest_file, tmp_path, body, "cni_monthly", "USER", NOW) for _ in range(3)]
        for call in calls:
            assert call.result()[0]["weights_complete"]
    p = tmp_path / "snapshots/2026-10-30.json"
    archive = json.loads(p.read_text())
    assert len(archive["versions"]) == 1
    archive["versions"][0]["members"][0]["weight_pct"] = 9
    p.write_text(json.dumps(archive))
    with pytest.raises(ValueError, match="归档校验失败"):
        cw.lookup(tmp_path, DAY)


def test_out_of_order_duplicate_reappearance_is_visible_at_its_observation(tmp_path):
    a = workbook()
    b = workbook(edits={0: {3:"0.75"}, 1: {3:"1.25"}})
    for body, hours in ((a, 0), (a, 2), (b, 1)):
        cw.ingest_file(tmp_path, body, "cni_monthly", "USER", NOW + timedelta(hours=hours))
    for hours, expected in ((0, 1), (1, 0.75), (2, 1)):
        out = cw.lookup(tmp_path, DAY, known_by=NOW + timedelta(hours=hours))
        assert out["members"][0]["weight_pct"] == expected
        assert datetime.fromisoformat(out["last_observation"]["obtained_at"]) <= NOW + timedelta(hours=hours)


def test_midmonth_cache_does_not_hide_later_month_end_and_source_failures(tmp_path):
    early = date(2026, 9, 15)
    september = "2026-09"
    cw.backfill(tmp_path, september, september, "USER", fetch=lambda m: ts_rows(early),
                clock=lambda: datetime(2026, 9, 16, 1, tzinfo=timezone.utc))
    fetched = []
    def complete(month):
        fetched.append(month)
        return ts_rows(date(2026, 9, 30))
    out = cw.backfill(tmp_path, september, september, "USER", fetch=complete, clock=lambda: NOW)
    assert fetched == [september] and not out["missing_months"]
    assert cw.lookup(tmp_path, DAY)["fact_date"] == "2026-09-30"
    body = workbook(date(2026,11,27), disclosed=10)
    cw.ingest_file(tmp_path, body, "cni_current", "USER", NOW)
    cw.ingest_file(tmp_path, workbook(), "cni_monthly", "USER", NOW)
    def broken(_):
        raise ConnectionError()
    daily = cw.daily(tmp_path, date(2026,11,27), "USER", clock=lambda: NOW, fetch=broken,
                     fetch_month=broken, connect=calendar_connection)
    assert daily["status"] == "partial" and daily["members_for_date"]
    assert daily["history"]["status"] == "partial"


def test_raw_corruption_and_closed_date_are_rejected(tmp_path):
    row, = cw.ingest_file(tmp_path, workbook(), "cni_monthly", "USER", NOW)
    (tmp_path / row["raw_path"]).write_bytes(b"bad")
    with pytest.raises(ValueError, match="原件"):
        cw.lookup(tmp_path, DAY)
    with pytest.raises(ValueError, match="交易日"):
        cw.parse_cni(workbook(date(2026, 10, 31)), "cni_monthly")


def test_corrupt_biff_still_allows_the_independent_monthly_collection(tmp_path):
    called = []
    def transport(source):
        called.append(source)
        return cw.XLS_MAGIC + b"\0" * 25 if source == "cni_current" else workbook()
    result = cw.daily(tmp_path, date(2026,11,27), "USER", fetch=transport, fetch_month=lambda m: [],
                      clock=lambda: NOW, connect=calendar_connection)
    assert called == ["cni_current","cni_monthly"] and result["status"] == "partial"
    assert "error" in result["sources"]["cni_current"]
    assert cw.lookup(tmp_path, date(2026,11,27))["fact_date"] == DAY.isoformat()


def test_user_import_url_bound_to_the_right_source(tmp_path):
    correct = cw.SOURCES["cni_monthly"]
    row, = cw.ingest_file(tmp_path, workbook(), "cni_monthly", "USER", NOW, request_url=correct)
    assert row["request_url"] == correct and row["acquisition"] == "file_import"
    for bad in [correct.replace("399006","399001"), "https://unrelated.example/sheet", cw.SOURCES["cni_current"]]:
        with pytest.raises(ValueError):
            cw.ingest_file(tmp_path, workbook(), "cni_monthly", "USER", NOW, request_url=bad)


def test_historical_observations_without_local_calendar(tmp_path, monkeypatch):
    monkeypatch.setattr(cw, "verified_sessions", lambda first: None)
    month = "2019-11"
    last = date(2019,11,29)
    result = cw.backfill(tmp_path, month, month, "USER", fetch=lambda m: ts_rows(last), clock=lambda: NOW)
    assert result["months"][month]["status"] == "collected" and not result["missing_months"]
    assert cw.month_snapshot(tmp_path, month, DAY)["fact_date"] == "2019-11-29"


@pytest.mark.parametrize("day,count", [(date(2010,6,30),86), (date(2010,7,30),93)])
def test_initial_month_end_count(day, count):
    from decimal import Decimal
    rows = ts_rows(day)[:count]
    for r in rows:
        r["weight"] = "1"
    rows[-1]["weight"] = str(Decimal(101-count))
    snap, = cw.parse_ts(rows, day.strftime("%Y-%m"))
    assert snap["weights_complete"] and snap["member_count"] == count
    with pytest.raises(ValueError, match="成分数量"):
        cw.parse_ts(rows[:-1], day.strftime("%Y-%m"))


def test_latest_partial_revision_of_same_source_supersedes_its_old_full_version(tmp_path):
    title = "399006_cons_2026-11-29"
    cw.ingest_file(tmp_path, workbook(title=title), "cni_current", "USER", NOW)
    cw.ingest_file(tmp_path, workbook(disclosed=10, title=title), "cni_current", "USER", NOW+timedelta(seconds=1))
    assert cw.lookup(tmp_path, DAY, known_by=NOW)["weights_complete"]
    assert cw.lookup(tmp_path, DAY) is None
    assert cw.lookup(tmp_path, DAY, view="members")["weight_count"] == 10


def test_redownload_repairs_damaged_raw_file(tmp_path):
    body = workbook()
    got, = cw.ingest_file(tmp_path, body, "cni_monthly", "USER", NOW)
    path = tmp_path/got["raw_path"]
    path.write_bytes(b"truncated")
    assert cw.month_snapshot(tmp_path, "2026-10", DAY) is None
    cw.ingest_file(tmp_path, body, "cni_monthly", "USER", NOW+timedelta(minutes=1))
    assert path.read_bytes() == body and cw.month_snapshot(tmp_path, "2026-10", DAY)["weights_complete"]


def test_identical_values_from_new_raw_bytes_can_recover_only_after_acquisition(tmp_path):
    from zipfile import ZipFile
    first = workbook()
    second = io.BytesIO(first)
    with ZipFile(second, "a") as package:
        package.comment = b"another official export of identical values"
    history, = cw.ingest_file(tmp_path, first, "cni_monthly", "USER", NOW)
    later, = cw.ingest_file(tmp_path, second.getvalue(), "cni_monthly", "USER", NOW + timedelta(hours=1))
    assert history["raw_sha256"] != later["raw_sha256"]
    (tmp_path/history["raw_path"]).unlink()
    with pytest.raises(cw.RawFileError):
        cw.lookup(tmp_path, DAY, known_by=NOW)
    cw.backfill(tmp_path, "2026-10", "2026-10", "USER", fetch=lambda m:ts_rows(), clock=lambda:NOW, refresh=True)
    assert cw.lookup(tmp_path, DAY, known_by=NOW)["source"] == "tushare"
    found = cw.lookup(tmp_path, DAY)
    assert found["source"] == "cni_monthly" and found["raw_sha256"] == later["raw_sha256"]
    assert found["obtained_at"] == (NOW + timedelta(hours=1)).isoformat()


def test_later_verified_holiday_removes_unverified_source_date(tmp_path, monkeypatch):
    monkeypatch.setattr(cw, "verified_sessions", lambda month: None)
    cw.ingest_file(tmp_path, workbook(), "cni_monthly", "USER", NOW)
    assert cw.lookup(tmp_path, DAY)["fact_calendar_status"] == "source_date_only"
    monkeypatch.setattr(cw, "verified_sessions", lambda month: {"2026-10-29"})
    assert cw.lookup(tmp_path, DAY) is None


def test_targeted_current_only_accepts_exact_day_and_keeps_real_disclosure(tmp_path):
    earlier = DAY - timedelta(days=1)
    def refresh(day):
        return cw.disclosure(tmp_path, DAY, 'USER', fetch=lambda _: workbook(day, disclosed=10),
                             clock=lambda: NOW, connect=calendar_connection)
    assert refresh(earlier)['status'] == 'pending_disclosure'
    assert not (tmp_path / 'snapshots').exists()
    assert refresh(DAY + timedelta(days=3))['status'] == 'date_mismatch'
    assert not (tmp_path / 'snapshots').exists()
    result = refresh(DAY)
    assert result['status'] == 'archived' and result['snapshot']['weight_count'] == 10
    assert result['undisclosed_count'] == 90 and not result['snapshot']['weights_complete']
    assert cw.lookup(tmp_path, DAY, 'members')['members'][-1]['weight_pct'] is None
    assert not cw.lookup(tmp_path, DAY, 'weights')
    assert not cw.lookup(tmp_path, DAY, 'members', NOW - timedelta(hours=1))
    assert refresh(DAY)['status'] == 'archived'
    assert len(cw.archive_at(tmp_path/'snapshots'/f'{DAY}.json')['versions']) == 1
