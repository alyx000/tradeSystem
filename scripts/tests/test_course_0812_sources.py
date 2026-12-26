"""0812 证据源、交易日身份与缺档降级。"""

from datetime import datetime
from types import SimpleNamespace

import pytest
from services.board_break_intraday import data
from services.course_0812 import stocks

DAY = "2026-12-11"
CODE = "603040.SH"
PREV = "2026-12-10"


def raw(day=PREV):
    daily = {
        "ts_code": CODE,
        "code": CODE,
        "trade_date": day.replace("-", ""),
        "pre_close": 10,
        "close": 10.60,
        "open": 10,
    }
    sample = {"code": CODE, "name": "甲", "industry": "行业"}
    return {
        "date": day,
        "zhong_prefix_effect": {"evidence": {"quote_source": "tushare:daily", "quotes": [daily]}},
        "market_strength": {
            "trade_date": day,
            "sources": {k: {"status": "success"} for k in ("st", "identity", "quotes")},
            "rows": [sample],
        },
        "limit_up": {"count": 0, "stocks": [], "_source": "tushare:limit_list_d"},
        "limit_down": {"count": 0, "stocks": [], "_source": "tushare:limit_list_d"},
    }


def minute(day=DAY, cutoff="09:35"):
    rows = [
        {
            "time": t,
            "open": 10,
            "high": 10,
            "low": 10,
            "close": 10,
            "vol": 100,
            "amount": 1000,
        }
        for t in data.expected_minutes(day, cutoff)
    ]
    return {
        "rows": rows,
        "status": "complete",
        "volume_unit": "share",
        "amount_unit": "CNY",
        "raw_sha256": "a" * 64,
        "source": "tdx:get_security_bars:1min",
        "requested_at": DAY + "T09:35:15+08:00",
    }


def test_strict_source_and_down_limit(monkeypatch):
    monkeypatch.setattr(data, "baseline", lambda *a: [{"code": CODE, "name": "甲", "height": 3}])
    snap = raw()

    def select():
        return stocks.select({"date": "2026-12-09"}, snap)

    assert select()["candidates"][0]["break_pct"] == 6
    snap["zhong_prefix_effect"]["evidence"]["quotes"][0]["close"] = 9
    snap["limit_down"].update(stocks=[{"code": CODE}], count=1)
    assert select()["candidates"][0]["limit_down"]
    snap["market_strength"]["rows"] = []
    assert select()["gaps"] and not select()["candidates"]
    snap["limit_up"]["error"] = "回包缺失"
    with pytest.raises(ValueError):
        select()


def test_duplicate_wrong_day_or_source():
    snap = raw()
    q = snap["zhong_prefix_effect"]["evidence"]["quotes"]
    q.append(q[0])
    assert stocks.daily(snap, {CODE}) == {}
    q.pop()
    q[0]["trade_date"] = "20261209"
    assert not stocks.daily(snap, {CODE})
    snap["zhong_prefix_effect"]["evidence"]["quote_source"] = "other"
    with pytest.raises(ValueError):
        stocks.daily(snap, {CODE})


@pytest.mark.parametrize(
    "defect",
    [
        "date",
        "zero",
        "negative",
        "unit",
        "dup",
        "hash",
        "leading",
        "target",
        "wrong_stock",
    ],
)
def test_minute_rechecks(defect):
    block = minute()
    field, value = {
        "date": ("time", "2026-12-10 09:31:00"),
        "dup": ("time", DAY + " 09:32:00"),
        "zero": ("vol", 0),
        "negative": ("amount", -5),
        "wrong_stock": ("code", "000001.SZ"),
        "leading": ("open", 9),
        "target": ("high", 0),
        "unit": ("volume_unit", "lots"),
        "hash": ("raw_sha256", "no"),
    }[defect]
    (block if defect in ("unit", "hash") else block["rows"][0])[field] = value
    with pytest.raises(ValueError):
        stocks.evaluate(block, CODE, DAY, "09:35", {"pre_close": 10, "open": 10})


def test_replay_clips_after_slot():
    b = minute(cutoff="15:00")
    b["rows"][5].update(close=11, high=11)
    result = stocks.evaluate(b, CODE, DAY, "09:35", {"open": 10, "pre_close": 10})
    assert result["minutes"] == 5 and result["first"] is None


def test_live_reference_scope():
    now = datetime.fromisoformat(DAY + "T09:35:20+08:00")
    q = {
        "code": CODE,
        "quote_date": DAY,
        "quote_time": "09:35:05",
        "open": 10,
        "pre_close": 10,
        "name": "甲",
    }

    def read(rows):
        response = SimpleNamespace(success=True, source="sina", data=rows)
        return stocks.live_refs(response, {CODE}, now)

    assert read([q])[CODE]["pre_close"] == 10
    for bad in [
        {"quote_date": PREV},
        {"quote_time": "09:01:00"},
        {"open": 0},
        {"name": "ST甲"},
    ]:
        assert not read([{**q, **bad}])
    assert not read([q, q])


@pytest.mark.parametrize(
    "stamp",
    [
        "2026-12-10T20:00:00+08:00",
        "2026-12-11T09:31:00+08:00",
        "2026-12-11T09:39:00+08:00",
        "2026-12-11T09:35:00",
    ],
)
def test_receipt_cutoff(stamp):
    block = minute()
    block["requested_at"] = stamp
    with pytest.raises(ValueError):
        stocks.evaluate(
            block,
            CODE,
            DAY,
            "09:35",
            {"open": 10, "pre_close": 10},
            as_of=datetime.fromisoformat(DAY + "T09:36:00+08:00"),
        )


def test_cached_bars_never_feed_live(monkeypatch, tmp_path):
    now = datetime.fromisoformat(DAY + "T09:35:30+08:00")
    monkeypatch.setattr(stocks, "shanghai_now", lambda: now)

    class Feed:
        def __init__(self):
            self.sina = self

        def get_realtime_quotes(self, codes):
            return SimpleNamespace(
                success=True,
                source="sina",
                data=[
                    {
                        "name": "甲",
                        "code": CODE,
                        "quote_date": DAY,
                        "quote_time": "09:35:00",
                        "pre_close": 10,
                        "open": 10,
                    }
                ],
            )

        def minutes(self, *args, **kwargs):
            raise ValueError("sensitive")

    sel = {"universe": 1, "candidates": [{"name": "甲", "code": CODE}], "excluded": [], "gaps": []}
    cached = {CODE: [("history", {"pre_close": 10, "close": 10.60}, minute())]}
    result = stocks.monitor(sel, tmp_path, DAY, "09:35", raw(DAY), live=False, fetch=False, cached=cached)
    assert result["evaluated"] == 1 and result["status"] == "complete"
    result = stocks.monitor(
        sel,
        tmp_path,
        DAY,
        "09:35",
        None,
        live=True,
        fetch=False,
        cached=cached,
        deadline=now.replace(minute=38),
        source_factory=Feed,
    )
    assert result["status"] == "source_failed" and result["counts"]["first"] is None
    assert "sensitive" not in str(result)


def test_error_in_reference_keeps_break_day_candidates(tmp_path):
    sel = {
        "universe": 2,
        "candidates": [{"name": "甲", "code": CODE}],
        "excluded": [{"code": "000001.SZ"}],
        "gaps": ["上游缺口"],
    }
    result = stocks.monitor(
        sel,
        tmp_path,
        DAY,
        "09:35",
        None,
        live=True,
        fetch=False,
        source_factory=lambda: SimpleNamespace(
            sina=SimpleNamespace(get_realtime_quotes=lambda codes: SimpleNamespace(success=False))
        ),
    )
    assert result["items"][0]["code"] == CODE and "gap" in result["items"][0]
    assert result["excluded"] == sel["excluded"] and "上游缺口" in result["gaps"]
    assert result["status"] == "source_failed" and result["counts"]["recross"] is None


def opening_feed(factory):
    raw = [dict(row, ts_code=CODE) for row in minute()["rows"]]
    raw.insert(
        0,
        {
            "ts_code": CODE,
            "time": DAY + " 09:30:00",
            "open": 10.75,
            "high": 10.75,
            "low": 10.75,
            "close": 10.75,
            "vol": 100,
            "amount": 1075,
        },
    )
    feed = factory.__new__(factory)
    feed.has_daily = True
    feed.provider = SimpleNamespace(
        pro=SimpleNamespace(query=lambda *a, **kw: SimpleNamespace(to_dict=lambda mode: raw))
    )
    return feed, raw


def opening_block(factory):
    feed, _ = opening_feed(factory)
    return feed._tushare_minutes(CODE, DAY, "09:35", "live")


def test_mixed_opening_uses_one_whole_backup_window():
    feed, raw = opening_feed(stocks.CourseMinuteSource)
    raw[0].update(high=10.79, low=10.71, close=10.76)
    feed._minute_now = lambda: datetime.fromisoformat(DAY + "T09:35:18+08:00")
    source = "sina:CN_MarketDataService.getKLineData:1min"
    rows = [dict(r, ts_code=CODE, vol=200, amount=2000) for r in minute()["rows"]]
    feed.sina = SimpleNamespace(get_stock_minutes=lambda code, day: stocks.DataResult(rows, source))
    block = feed.minutes(CODE, DAY, "09:35", "live", fallback_round=1)
    assert block["source"] == source and "opening_auction" not in block
    assert all(r["vol"] == 200 for r in block["rows"])
    path = stocks.evaluate(block, CODE, DAY, "09:35", {"open": 10, "pre_close": 10, "source": "sina"})
    assert path["last"]["vwap"] == 10 and not path["first"]
    assert "09:30" in path["fallback_reason"]
    rows.pop()
    with pytest.raises(data.EvidenceError):
        feed.minutes(CODE, DAY, "09:35", "live", fallback_round=1)


def test_rt_min_opening_print_is_separate_from_first_minute():
    assert "opening_auction" not in opening_block(stocks.ClosedMarketSource)
    block = opening_block(stocks.CourseMinuteSource)
    assert len(block["rows"]) == 5 and block["rows"][0]["open"] == 10
    path = stocks.evaluate(block, CODE, DAY, "09:35", {"open": 10.75, "pre_close": 10, "source": "sina"})
    assert path["open_above"] and path["first"] is None
    assert path["opening_auction"]["vol"] == 100 and path["minutes"] == 5
    assert path["last"]["vwap"] == 10.125


@pytest.mark.parametrize("amount", [1078, 1080, 1077.99, 1080.01])
def test_opening_amount_one_cent_tolerance_is_inclusive(amount):
    block = opening_block(stocks.CourseMinuteSource)
    block["opening_auction"].update(open=10.79, high=10.79, low=10.79, close=10.79, amount=amount)
    quote = {"open": 10.79, "pre_close": 10, "source": "sina"}
    if amount in (1078, 1080):
        assert stocks.evaluate(block, CODE, DAY, "09:35", quote)["opening_auction"]["amount"] == amount
    else:
        with pytest.raises(stocks.OpeningError):
            stocks.evaluate(block, CODE, DAY, "09:35", quote)


@pytest.mark.parametrize("bad", ["code", "day", "amount", "open", "zero", "ohlc", "provider", "missing"])
def test_opening_print_rejects_mismatch(bad):
    b = opening_block(stocks.CourseMinuteSource)
    if bad == "provider":
        b["source"] = "tdx:get_security_bars:1min"
    elif bad == "missing":
        del b["opening_auction"]
    else:
        b["opening_auction"].update(
            {
                "code": {"ts_code": "000001.SZ"},
                "day": {"time": PREV + " 09:30:00"},
                "amount": {"amount": 1020},
                "open": {"open": 10},
                "zero": {"vol": 0},
                "ohlc": {"high": 10.76},
            }[bad]
        )
    with pytest.raises(ValueError):
        stocks.evaluate(b, CODE, DAY, "09:35", {"open": 10.75, "pre_close": 10, "source": "sina"})
