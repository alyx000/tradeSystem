"""课程扫描的行情恢复边界。全程不连接外网、不写归档、不推送。"""
from datetime import datetime, timedelta
from unittest.mock import Mock, call

import pandas as pd
import pytest

from providers.base import DataResult
from providers.registry import ProviderRegistry
from providers.tushare_provider import TushareProvider
from services import course_0823, course_model_card
from services.course_slot_quotes import fetch_slot_quotes
from utils.realtime_quote import SHANGHAI_TZ

DAY = "2026-12-25"
A, B = "000001.SZ", "600001.SH"
THEME = "881156.TI"
NOW = datetime(2026, 12, 25, 14, 0, 8, tzinfo=SHANGHAI_TZ)


def provider():
    tp = TushareProvider({})
    tp.pro = Mock(_timeout=20)
    tp._initialized = True
    return tp


def factor(code, value=1):
    return dict(ts_code=code, trade_date="20261225", adj_factor=value)


def pages(monkeypatch, second, first=None):
    tp = provider()
    monkeypatch.setattr("utils.market_coverage.check_exchanges", lambda *a: None)
    tp.get_stock_universe_as_of = Mock(return_value=DataResult([{"ts_code": A}, {"ts_code": B}], "test"))
    first = first or [factor(A), factor(A)]
    tp._query_records = Mock(side_effect=lambda api, **kw:
        [] if kw["offset"] else (first if kw["limit"] == 5000 else second))
    return tp


def test_repage_requires_fresh_complete_batch(monkeypatch):
    tp = pages(monkeypatch, [factor(A), factor(B)])
    res = tp.get_adj_factor(DAY)
    assert res.success and res.data == [factor(A), factor(B)] and res.note
    assert [c.kwargs["offset"] for c in tp._query_records.call_args_list] == [0, 2, 0, 2]
    assert tp.get_stock_universe_as_of.call_args.kwargs["exact_day"]


@pytest.mark.parametrize("second", [
    [], [factor(A)], [factor(A, 3), factor(B)], [factor(A), factor(B), factor(A)],
    [factor(A), factor(B, True)], [factor(A), dict(factor(B), trade_date="20261224")],
])
def test_bad_recovery_rejected(monkeypatch, second):
    assert not pages(monkeypatch, second).get_adj_factor(DAY).success


def test_conflicting_duplicates_are_never_resolved_by_requery(monkeypatch):
    tp = pages(monkeypatch, [factor(A), factor(B)], [factor(A), factor(A, 3)])
    assert not tp.get_adj_factor(DAY).success
    assert tp._query_records.call_count == 1


def test_missing_membership_status_allows_registry_fallback(monkeypatch):
    tp = provider()
    tp.pro.query.return_value = pd.DataFrame([dict(ts_code=THEME, con_code=A, con_name="甲", is_new=None)])
    other = Mock(priority=5, name="secondary")
    other.get_theme_member_snapshot.return_value = DataResult({"themes": {}}, "hithink:ths_member:snapshot")
    reg = ProviderRegistry()
    reg.register(tp)
    reg.register(other)
    today = datetime.now(SHANGHAI_TZ).date().isoformat()
    assert reg.call("get_theme_member_snapshot", today, [THEME]).source == "hithink:ths_member:snapshot"


@pytest.mark.parametrize("stale", [False, True])
def test_0823_backup_only_for_missing_same_day_boards(monkeypatch, stale):
    s = course_0823
    monkeypatch.setattr(s, "shanghai_now", lambda: NOW)
    monkeypatch.setattr(s, "BOARDS", [("行业", "test", "primary", 3)])
    codes = [f"88100{i}.TI" for i in range(3)]
    tp = Mock()
    tp.get_test.return_value = DataResult([dict(ts_code=c, trade_date="20261225", name=c, pct_change=i,
                                                company_num=1) for i, c in enumerate(codes)], "primary")
    def snapshot(c):
        return dict(status="complete", pages=[1, 0],
                    rows=[dict(ts_code=c, con_code=A, con_name="甲", is_new="Y")])
    def reply(src, members, day=DAY):
        return DataResult(dict(date=day, fetched_at=day+"T20:16:00+08:00",
                               themes={c:snapshot(c) for c in members}),src+":ths_member:snapshot")
    tp.get_theme_member_snapshot.return_value = reply("tushare", codes[:1])
    backup = Mock(return_value=reply("hithink", codes[1:], "2026-12-24" if stale else DAY))
    monkeypatch.setattr(s, "_backup_members", backup)
    groups, pool, gaps = s.collect_boards(tp, DAY, {}, True)
    assert backup.call_count == 1 and set(backup.call_args.args[1]) == set(codes[1:])
    assert len(pool[A]["boards"]) == (1 if stale else 3)
    assert len(gaps) == (2 if stale else 0)
    assert groups[-1]["origin"].startswith("tushare")
    s.collect_boards(tp, DAY, {}, False)
    assert backup.call_count == 1


def quote(code, t):
    return dict(code=code, quote_date=DAY, quote_time=t, price=10)


def quotes(rows, second):
    provider = Mock()
    provider.get_realtime_quotes.side_effect = [DataResult(rows, "sina"), second]
    clock = Mock(return_value=NOW)

    def fetch(codes):
        return fetch_slot_quotes(provider, codes, NOW.replace(second=6), clock=clock, wait_until=lambda *_: None)

    return fetch, provider.get_realtime_quotes, clock


def test_retry_only_stale_within_minute():
    q, query, clock = quotes([quote(A, "14:00:03"), quote(B, "13:59:58")],
                      DataResult([quote(B, "14:00:08")], "sina"))
    r = q([A, B])
    assert query.call_args_list == [call([A, B]), call([B])]
    assert [v["quote_time"] for v in r.data] == ["14:00:03", "14:00:08"]


@pytest.mark.parametrize("second", [DataResult(None, "sina", error="fail"),
    DataResult([quote(A, "14:01:00")], "sina"),
    DataResult([quote(A, "14:00:08")] * 2, "sina"), DataResult([quote(B, "14:00:08")], "sina")])
def test_partial_requote_does_not_invent_coverage(second):
    q, query, clock = quotes([quote(A, "13:59:58"), quote(B, "14:00:03")], second)
    r = q([A, B])
    assert query.call_count == 2
    assert [v["quote_time"] for v in r.data] == ["", "14:00:03"]


def test_no_requote_across_minute_or_duplicate():
    q, query, clock = quotes([quote(A, "13:59:58")] * 2, None)
    assert len(q([A]).data) == 2 and query.call_count == 1
    q, query, clock = quotes([quote(A, "13:59:58")], None)
    clock.side_effect = [NOW, NOW, NOW + timedelta(minutes=1)]
    assert not q([A]).data[0]["quote_time"] and query.call_count == 1


def test_late_quote_cannot_enter_slot():
    q, query, clock = quotes([quote(A, "14:00:08")], None)
    clock.side_effect = [NOW, NOW + timedelta(minutes=1)]
    assert not q([A]).success and query.call_count == 1


def test_missing_quote_recovered_without_replacing_good_row():
    q, query, clock = quotes([quote(A, "14:00:01")],
                      DataResult([quote(B, "14:00:07"), quote(A, "14:00:08")], "sina"))
    assert [r["quote_time"] for r in q([A, B]).data] == ["14:00:01", "14:00:07"]
    assert query.call_args == call([B])


def test_card_names_failure_not_raw_errors():
    report = dict(trade_date=DAY, summary={"source_error_count":162},
                  history_audit={"failures":[[DAY,"adj_factor","private"]]})
    notes = "".join(course_model_card._gap_notes(report))
    assert "复权因子" in notes and "162" in notes and "private" not in notes


def test_history_records_recheck_date_without_raw_provider_note(monkeypatch):
    from services.course_yin_history import YinHistory
    tp = pages(monkeypatch, [factor(A), factor(B)])
    src = YinHistory(tp, DAY, False, None, None)
    assert src._fetch('get_adj_factor', DAY).success
    assert src.audit['factor_rechecks'] == [DAY] and not src.audit['failures']


def test_recovery_cannot_miss_listed_stock(monkeypatch):
    tp = pages(monkeypatch, [factor(A), factor(B)])
    tp.get_stock_universe_as_of.return_value.data.append(dict(ts_code='600456.SH'))
    assert not tp.get_adj_factor(DAY).success
