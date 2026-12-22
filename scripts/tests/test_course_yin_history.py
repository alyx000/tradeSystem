"""大阴线同日取数，数据与发送全部隔离。"""
from datetime import datetime
from unittest.mock import Mock

import pandas as pd
import pytest
from providers.base import DataResult
from providers.tushare_provider import TushareProvider
from services import course_yin_history as h
from utils.realtime_quote import SHANGHAI_TZ

DAY = "2026-12-08"
END = "2026-12-22"
CODE = "000001.SZ"


def provider(day=DAY):
    tp = Mock()
    common = dict(ts_code=CODE, trade_date=day)
    tp.get_market_daily_quotes.return_value = DataResult(
        [dict(common, open=10, close=11, high=11, low=10, vol=100, amount=1000, pre_close=10)], "tushare:daily")
    tp.get_daily_basic.return_value = DataResult(
        [dict(common, close=11, total_mv=50000, turnover_rate_f=12)], "tushare:daily_basic")
    tp.get_adj_factor.return_value = DataResult([dict(common, adj_factor=1)], "tushare:adj_factor")
    tp.get_limit_up_list.return_value = DataResult(
        dict(count=1, trade_date=day, stocks=[dict(code=CODE, name="样本", close=11, limit_times=1)]),
        "tushare:limit_list_d")
    return tp


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(h, "MIN_CODES", 1)
    monkeypatch.setattr(h, "shanghai_now", lambda: datetime(2026, 12, 22, 20, 15, tzinfo=SHANGHAI_TZ))
    monkeypatch.setattr(h, "sleep", lambda _: None)


def load(tp, folder, day=DAY, target=END, live=False):
    src = h.YinHistory(tp, target, live, folder, "USER")
    for method in h.METHODS:
        getattr(src, method)(day)
    return src


def test_closed_data_reused_and_corrupt_file_refetched(tmp_path):
    first = load(provider(), tmp_path)
    file = first.path(DAY)
    assert file.is_file()
    tp = provider()
    second = load(tp, tmp_path, live=True)
    assert not tp.mock_calls and second.audit["reused"] == [DAY]
    file.write_bytes(b"bad")
    load(tp, tmp_path)
    assert len(tp.mock_calls) == 4
    tp = provider()
    file.replace(first.path("2026-12-09"))
    load(tp, tmp_path, "2026-12-09")
    assert len(tp.mock_calls) == 4


def test_target_never_from_disk_even_after_a_closed_scan(tmp_path):
    load(provider(END), tmp_path, END)
    tp = provider(END)
    src = h.YinHistory(tp, END, True, tmp_path, "USER")
    src.get_adj_factor(END)
    tp.get_adj_factor.assert_called_once_with(END)
    tp = provider(END)
    load(tp, tmp_path, END)
    assert len(tp.mock_calls) == 4


@pytest.mark.parametrize("issue", ["duplicate", "day", "factor", "limit", "code", "turnover", "close", "source"])
def test_bad_packet_never_reused(tmp_path, issue):
    tp = provider()
    bars = tp.get_market_daily_quotes.return_value.data
    if issue == "duplicate":
        bars.append(bars[0])
    if issue == "day":
        bars[0]["trade_date"] = END
    if issue == "factor":
        tp.get_adj_factor.return_value.data[0]["adj_factor"] = 0
    if issue == "limit":
        tp.get_limit_up_list.return_value.data["stocks"][0]["close"] = 10
    if issue == "code":
        bars[0]["code"] = "000002.SZ"
    if issue == "turnover":
        tp.get_daily_basic.return_value.data[0]["turnover_rate_f"] = None
    if issue == "close":
        tp.get_daily_basic.return_value.data[0]["close"] = 9
    if issue == "source":
        tp.get_daily_basic.return_value.source = "other"
    src = load(tp, tmp_path)
    assert not src.path(DAY).exists()


@pytest.mark.parametrize("error,retry", [("connection reset", True), ("502 Server Error", True),
                                       ("证券范围不符", False), ("同日记录冲突", False)])
def test_retry_identical_date_only_and_no_raw_errors(tmp_path, error, retry):
    tp = provider()
    m = tp.get_daily_basic
    m.side_effect = [DataResult(None, "x", error=error+" private"), m.return_value]
    src = load(tp, tmp_path)
    assert [c.args for c in m.call_args_list] == [(DAY,)] * (2 if retry else 1)
    assert src.path(DAY).exists() is retry
    assert "private" not in str(src.audit)


def test_persistent_outage_reported_no_file(tmp_path):
    tp = provider()
    tp.get_adj_factor.return_value = DataResult(None, "x", error="timeout private")
    src = load(tp, tmp_path)
    assert tp.get_adj_factor.call_count == 2 and not src.path(DAY).exists()
    assert "adj_factor" in str(src.audit["failures"]) and "private" not in str(src.audit)


def test_wrong_day_limit_board_rejected():
    tp = TushareProvider({})
    tp.pro = Mock()
    tp.pro.limit_list_d.return_value = pd.DataFrame([dict(ts_code=CODE, name="样本", trade_date="20261209")])
    assert not tp.market_window_reader().get_limit_up_list(DAY).success


def test_no_writes_from_live_preview_or_retrospective(tmp_path):
    load(provider(), tmp_path, live=True)
    load(provider(), tmp_path, target="2026-12-21")
    src = h.YinHistory(provider(), END, False, tmp_path, None)
    for method in h.METHODS:
        getattr(src, method)(DAY)
    assert not list(tmp_path.iterdir())


def test_listing_pages_shared_in_one_scan_only_and_filtered_by_day():
    tp = TushareProvider({})
    tp._initialized = True
    tp.pro = Mock()
    def page(list_status, offset, **kw):
        if offset or list_status == "P":
            return pd.DataFrame()
        if list_status == "L":
            return pd.DataFrame([dict(ts_code=CODE, list_status="L", list_date="20261212", delist_date=None)])
        return pd.DataFrame([dict(ts_code="600001.SH", list_status="D", list_date="20240101", delist_date="20261215")])

    tp.pro.stock_basic.side_effect = page
    scan = tp.market_window_reader()
    assert [r["ts_code"] for r in scan.get_stock_universe_as_of(END, exact_day=True).data] == [CODE]
    assert [r["ts_code"] for r in scan.get_stock_universe_as_of(DAY, exact_day=True).data] == ["600001.SH"]
    assert tp.pro.stock_basic.call_count == 5
    assert tp.get_stock_universe_as_of(DAY, exact_day=True).success
    assert tp.pro.stock_basic.call_count == 10


def test_cache_never_trusts_tampered_totals_or_future_records(tmp_path, monkeypatch):
    src = load(provider(), tmp_path)
    monkeypatch.setattr(h, "shanghai_now", lambda: datetime(2026, 12, 22, 17, tzinfo=SHANGHAI_TZ))
    assert src._read(DAY) is None
    monkeypatch.setattr(h, "shanghai_now", lambda: datetime(2026, 12, 22, 21, tzinfo=SHANGHAI_TZ))
    import gzip
    path = src.path(DAY)
    raw = gzip.decompress(path.read_bytes()).replace(b"50000", b"60000")
    path.write_bytes(gzip.compress(raw))
    assert src._read(DAY) is None


def test_wrong_limit_type_rejected_in_window_only():
    tp = TushareProvider({})
    tp.pro = Mock()
    tp.pro.limit_list_d.return_value = pd.DataFrame([
        dict(ts_code=CODE, name="样本", trade_date=DAY, limit="D", limit_times=1, close=11)])
    assert not tp.market_window_reader().get_limit_up_list(DAY).success


@pytest.mark.parametrize("change", ["none", "partial", "date", "duplicate", "missing", "other_source", "normal_pct"])
def test_suspended_phantom_board_requires_evidence(tmp_path, change):
    tp = provider()
    code = "603360.SH"
    board = tp.get_limit_up_list.return_value.data
    board["count"] = 2
    board["stocks"].append(dict(code=code, name="停牌样本", close=13.13, limit_times=2,
                                pct_chg=10 if change == "normal_pct" else -100))
    halt = dict(ts_code=code, trade_date="20261209" if change == "date" else DAY,
                suspend_timing="09:30-10:00" if change == "partial" else None, suspend_type="S")
    tp.get_suspend_list.return_value = DataResult(
        [] if change == "missing" else [halt] * (2 if change == "duplicate" else 1),
        "other" if change == "other_source" else "tushare:suspend_d")
    from services.course_model_yin_break import _MarketDayCache
    src = h.YinHistory(tp, END, False, tmp_path, "USER")
    cache = _MarketDayCache(src)
    rows = cache.get_limit_up_list(DAY)
    if change != "none":
        assert not rows and cache.source_errors
        return
    assert [r["code"] for r in rows] == [CODE] and not cache.source_errors
    assert src.audit["suspended_board"] == [[DAY, code]]
    other = provider()
    warm = load(other, tmp_path, live=True)
    assert not other.mock_calls and warm.audit["suspended_board"] == [[DAY, code]]


@pytest.mark.parametrize("other_bad_bar", [False, True])
def test_conflict_isolated_from_cold_turnover(tmp_path, other_bad_bar):
    tp = provider()
    if other_bad_bar:
        bars = tp.get_market_daily_quotes.return_value.data
        bars.append(dict(bars[0], ts_code="600002.SH", high=1))
    tp.get_daily_basic.return_value.data[0]["close"] = 10
    src = h.YinHistory(tp, END, False, tmp_path, "USER")
    from services.course_model_yin_break import _MarketDayCache
    cache = _MarketDayCache(src)
    assert not cache.get_turnover_pair_map(DAY)
    assert not cache.get_mv_billion_map(DAY)
    assert cache.source_errors and not src.path(DAY).exists()


def test_warm_intraday_uses_only_closes_before_target_and_still_requires_live_quote(tmp_path, monkeypatch):
    from services import course_model_yin_break as yin

    days = [f"2026-12-{i:02d}" for i in (7, 8, 9, 10, 11, 14, 15, 16, 17, 18, 21, 22)]
    clock = datetime(2026, 12, 22, 14, 0, 6, tzinfo=SHANGHAI_TZ)
    monkeypatch.setattr(yin, "resolve_open_dates_ending_at", lambda *_a, **_kw: (days, {}))
    monkeypatch.setattr(h, "shanghai_now", lambda: clock)
    for d in days[:-1]:
        p = provider(d)
        if d == days[-2]:
            p.get_market_daily_quotes.return_value.data[0].update(open=12, high=12, low=10, vol=300)
            p.get_daily_basic.return_value.data[0]["turnover_rate_f"] = 36
        load(p, tmp_path, d)
    events = []
    tp = TushareProvider({})
    def factors(day):
        assert day == END and events[0] == "cutoff"
        events.append("factor")
        return provider(day).get_adj_factor(day)

    tp.get_adj_factor = factors
    tp.get_market_daily_quotes = tp.get_daily_basic = tp.get_limit_up_list = Mock(
        side_effect=AssertionError("盘中不得取当日日线或重取已核验历史"))
    sina = Mock()
    def quotes(codes):
        assert events == ["cutoff"] and CODE in codes
        events.append("quote")
        return DataResult([dict(code=CODE, price=12.1, high=12.1, low=11, open=11, pre_close=11,
                                volume=60000, quote_date=END, quote_time="14:00:05")], "sina")

    sina.get_realtime_quotes.side_effect = quotes
    result = yin.scan_yin_break(tp, END, mode="live", watch_days=5, now=clock,
                                sina_provider=sina, before_live=lambda: events.append("cutoff"),
                                history_root=tmp_path, history_actor="codex_automation")
    assert events == ["cutoff", "quote", "factor"]
    assert result["status"] == "complete" and result["breakouts"][0]["ts_code"] == CODE
    assert sorted(result["history_audit"]["reused"]) == days[:-1]
    assert not result["history_audit"]["saved"]
