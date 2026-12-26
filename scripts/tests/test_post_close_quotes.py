"""仅在临时目录的模拟日线与交易日历上验证复用，不访问网络。"""
from datetime import datetime, timedelta
import json
import logging
import os
import stat
from pathlib import Path
import sqlite3
from unittest.mock import Mock

import pytest

from providers import post_close_quotes as cache
from providers.base import DataResult
from providers.tushare_provider import TushareProvider
from providers.tushare_transport import TushareMirrorClient

DAY = "20261225"
NOW = datetime.fromisoformat("2026-12-25T20:20:00+08:00")
FIELDS = "ts_code,trade_date,open,high,low,close,pre_close,pct_chg,vol,amount,name"


def rows():
    return [dict(ts_code=code, code=code, trade_date=DAY, open=9., high=11., low=9., close=11.,
                 pre_close=10., pct_chg=10., vol=22., amount=24.)
            for exchange, size in (("SH", 2100), ("SZ", 2600), ("BJ", 300))
            for i in range(size) for code in [f"{i:06d}.{exchange}"]]


@pytest.fixture
def enabled(monkeypatch, tmp_path):
    monkeypatch.setenv("TRADE_POST_QUOTES_JOB", "today-post")
    monkeypatch.setattr(cache, "FILE", tmp_path / "cache" / "daily.json")
    monkeypatch.setattr(cache, "_now", lambda: NOW)
    db_file = tmp_path / "calendar.db"
    with sqlite3.connect(db_file) as db:
        db.executescript("CREATE TABLE trade_calendar(date, exchange, is_open);"
                         "INSERT INTO trade_calendar VALUES ('2026-12-25','SSE',1);")
    db.close()
    monkeypatch.setattr(cache, "get_readonly_connection", lambda: sqlite3.connect(db_file))
    return Mock(return_value=DataResult(rows(), "tushare:daily", fetched_at=NOW.isoformat()))


def test_original_result_hit_isolated_provenance_and_scoped_jobs(enabled, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    provider = TushareProvider()
    provider.pro = TushareMirrorClient("unit-test")
    provider._market_day_records = enabled
    first = provider.get_market_daily_quotes("2026-12-25")
    assert first.success and cache.FILE.exists()
    saved = first.to_dict()
    first.data[0]["close"] = -1
    monkeypatch.setenv("TRADE_POST_QUOTES_JOB", "trend-leader")
    monkeypatch.setattr(cache, "_now", lambda: NOW + timedelta(minutes=59))
    other = TushareProvider()
    other.pro = TushareMirrorClient("unit-test")
    other._market_day_records = enabled
    second = other.get_market_daily_quotes(DAY)
    assert second.data == rows() and second.fetched_at == saved["fetched_at"]
    assert other.get_market_daily_changes(DAY).fetched_at == saved["fetched_at"]
    assert other.get_market_breadth(DAY).fetched_at == saved["fetched_at"]
    assert other.get_top_volume_stocks(DAY).fetched_at == saved["fetched_at"]
    assert enabled.call_count == 1 and caplog.text.count("action=hit") == 4
    assert "unit-test" not in cache.FILE.read_text()
    enabled.return_value = DataResult(rows(), "tushare:daily", fetched_at=NOW.isoformat())
    other._window_listing_pages = {}
    other.get_market_daily_quotes(DAY)
    assert enabled.call_count == 2


@pytest.mark.parametrize("case", ["wrong_day", "unknown", "closed", "other_exchange", "no_calendar",
                                  "manual", "intraday", "weekend", "history", "different_fields", "expired",
                                  "future", "version", "digest", "source", "corrupt", "short", "reordered_time"])
def test_cache_miss_and_bypass_never_use_stale_result(enabled, monkeypatch, case):
    cache.load_or_fetch(DAY, FIELDS, enabled)
    assert cache.FILE.is_file()
    if case == "manual":
        monkeypatch.delenv("TRADE_POST_QUOTES_JOB")
    elif case == "unknown":
        monkeypatch.setenv("TRADE_POST_QUOTES_JOB", "intraday-monitor")
    elif case == "no_calendar":
        monkeypatch.setattr(cache, "get_readonly_connection", Mock(side_effect=sqlite3.OperationalError()))
    elif case in ("closed", "other_exchange"):
        db = cache.get_readonly_connection()
        with db:
            db.execute("UPDATE trade_calendar SET is_open=0" if case == "closed"
                       else "UPDATE trade_calendar SET exchange='SZSE'")
        db.close()
    elif case in ("expired", "future", "intraday", "weekend"):
        clock = {"expired": NOW + cache.AGE, "future": NOW - timedelta(seconds=1),
                 "intraday": NOW.replace(hour=14), "weekend": NOW + timedelta(days=1)}[case]
        monkeypatch.setattr(cache, "_now", lambda: clock)
    elif case == "corrupt":
        cache.FILE.write_text("{")
    else:
        wrapper = json.loads(cache.FILE.read_text())
        data = wrapper["data"]
        if case == "wrong_day":
            data["rows"][0]["trade_date"] = "20261224"
        if case == "version":
            data["key"]["version"] = "old-version"
        if case == "source":
            data["key"]["endpoint"] = "other"
        if case == "short":
            data["rows"].pop()
            data["count"] -= 1
        if case == "reordered_time":
            data["fetched_at"] = (NOW + timedelta(seconds=1)).isoformat()
        wrapper["sha256"] = cache._signature(data) if case != "digest" else "bad"
        cache.FILE.write_bytes(cache._pack(wrapper))
    enabled.return_value = DataResult(None, "tushare", error="timeout")
    result = cache.load_or_fetch("20261224" if case == "history" else DAY,
                                 FIELDS + ",change" if case == "different_fields" else FIELDS, enabled)
    assert result.error == "timeout" and enabled.call_count == 2


@pytest.mark.parametrize("case", ["wrong_code", "bad_exchange", "nan", "missing", "negative", "bool", "duplicate",
                                  "bad_ohlc", "identity", "other_source", "empty", "failed", "extra", "future"])
def test_bad_snapshots_are_not_published_or_retried(enabled, case):
    result = enabled.return_value
    row = result.data[-1]
    if case == "wrong_code":
        row["code"] = "000005.SH"
    if case == "bad_exchange":
        row["ts_code"] = row["code"] = "000001.HK"
    if case == "nan":
        row["pct_chg"] = float("nan")
    if case == "missing":
        del row["amount"]
    if case == "negative":
        row["vol"] = -1
    if case == "bool":
        row["high"] = True
    if case == "duplicate":
        result.data.append(row)
    if case == "bad_ohlc":
        row["low"] = 10
    if case == "identity":
        row["trade_date"] = "20261224"
    if case == "other_source":
        result.source = "other"
    if case == "empty":
        result.data = []
    if case == "failed":
        result.error = "timeout"
    if case == "extra":
        row["credential"] = "invalid-field"
    if case == "future":
        result.fetched_at = (NOW + timedelta(minutes=5)).isoformat()
    assert cache.load_or_fetch(DAY, FIELDS, enabled) is result
    assert not cache.FILE.exists() and enabled.call_count == 1


def test_contention_io_failure_and_source_failure_do_not_double_call(enabled, monkeypatch):
    import fcntl
    with monkeypatch.context() as patch:
        patch.setattr(fcntl, "flock", Mock(side_effect=BlockingIOError()))
        assert cache.load_or_fetch(DAY, FIELDS, enabled).success
        assert enabled.call_count == 1 and not cache.FILE.exists()
    with monkeypatch.context() as patch:
        patch.setattr(cache.os, "replace", Mock(side_effect=PermissionError()))
        assert cache.load_or_fetch(DAY, FIELDS, enabled).success
        assert enabled.call_count == 2 and not cache.FILE.exists()
    enabled.side_effect = TimeoutError("upstream")
    with pytest.raises(TimeoutError):
        cache.load_or_fetch(DAY, FIELDS, enabled)
    assert enabled.call_count == 3 and not cache.FILE.exists()


def test_fifo_not_read_or_replaced(enabled):
    cache.FILE.parent.mkdir()
    os.mkfifo(cache.FILE)
    assert cache.load_or_fetch(DAY, FIELDS, enabled) is enabled.return_value
    assert stat.S_ISFIFO(cache.FILE.stat().st_mode)
    enabled.assert_called_once()


def test_close_failure_does_not_hide_result(enabled, monkeypatch):
    original = os.close

    def close(fd):
        original(fd)
        raise OSError("cache only")

    monkeypatch.setattr(cache.os, "close", close)
    assert cache.load_or_fetch(DAY, FIELDS, enabled) is enabled.return_value
    enabled.assert_called_once()


def test_path_loop_falls_back_once(enabled):
    cache.FILE.parent.symlink_to(cache.FILE.parent)
    assert cache.load_or_fetch(DAY, FIELDS, enabled) is enabled.return_value
    enabled.assert_called_once()


def test_scope_runners_only():
    deploy = Path(__file__).resolve().parents[2] / "deploy/launchd"
    selected = {f.name for f in deploy.glob("*runner.sh") if "TRADE_POST_QUOTES_JOB" in f.read_text()}
    assert selected == {job.removesuffix("-post") + "-runner.sh" for job in cache.JOBS}
    today = (deploy / "today-runner.sh").read_text()
    assert "TRADE_POST_QUOTES_JOB=today-post run_post_step market " in today
