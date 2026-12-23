"""红利低波指数采集、回撤与原有钉钉账本集成。全程离线。"""
import datetime as dt
import json
from unittest.mock import Mock

import pytest

from db import queries
from db.connection import get_connection
from db.schema import init_schema
from services.value_watch import dividend_indices as di, engine, repo, service
from services.value_watch.config import CSI_LOW_VOL as CSI, SP_LOW_VOL as SP, INDEX_START, INDEX_ANCHOR

DAY = "2026-12-23"


@pytest.fixture
def conn(tmp_path):
    db = get_connection(tmp_path / "indices.db")
    init_schema(db)
    day = dt.date.fromisoformat(INDEX_ANCHOR)
    rows = []
    while day <= dt.date(2026, 12, 25):
        rows.append({"date": day.isoformat(), "is_open": int(len(rows) < 119 or day.isoformat() >= INDEX_START)})
        day += dt.timedelta(days=1)
    queries.upsert_trade_calendar(db, rows)
    yield db
    db.close()


@pytest.fixture
def feeds(conn, monkeypatch):
    dates = [row[0] for row in conn.execute("SELECT date FROM trade_calendar WHERE is_open=1 ORDER BY date")]
    csi = [{"indexCode": CSI, "tradeDate": d.replace("-", ""), "close": 90 if d == DAY else 100}
           for d in dates if d <= DAY]
    detail = {"index_code": SP, "income_method": "价格指数",
              "price_series": [{"trade_date": d, "close": 90 if d == DAY else 100} for d in dates]}
    meta = {"symbol": "^SPCLLHCP", "currency": "CNY", "instrumentType": "INDEX",
            "regularMarketTime": 1798012800, "regularMarketPrice": 90}
    # 固定本机时间，未来时间戳守卫也在隔离时间内运行。
    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 25, 21, 45, tzinfo=tz)
    monkeypatch.setattr(di.dt, "datetime", Clock)

    def get(url, **kwargs):
        r = Mock()
        if "csindex" in url:
            r.json.return_value = {"success": True, "data": csi}
        elif "yahoo" in url:
            r.json.return_value = {"chart": {"result": [{"meta": meta}]}}
        elif "xushilu" in url:
            data = json.dumps([1, json.dumps({"detail": detail}, separators=(",", ":"))], separators=(",", ":"))
            r.content = f"<script>self.__next_f.push({data})</script>".encode()
        else:
            pytest.fail(url)
        return r
    monkeypatch.setattr(di, "_get", get)
    return csi, detail, meta


@pytest.mark.parametrize("code", [CSI, SP])
def test_window_and_calendar(conn, feeds, code):
    bars, status = di.collect(conn, code, DAY)
    assert status == "ok" and len(bars) == 121 and bars[-1]["date"] == DAY
    bars[30]["close"] = 80  # 预热期不得形成一个一直未解除的旧事件
    snap, events = engine.drawdown_events(code, bars, [10])
    assert snap["current_drawdown_pct"] == 10 and [e.occurred_date for e in events] == [DAY]
    conn.execute("DELETE FROM trade_calendar WHERE date=?", (INDEX_ANCHOR,))
    assert di.collect(conn, code, DAY) == (None, "calendar_missing")


def test_csi_rejects_partial_stale_duplicate_wrong(conn, feeds):
    rows = feeds[0]
    first = rows.pop(0)
    assert di.collect(conn, CSI, DAY)[1] == "partial"
    rows.insert(0, first)
    rows.append(first)
    assert di.collect(conn, CSI, DAY)[1] == "source_failed"
    rows.pop()
    rows.pop()
    assert di.collect(conn, CSI, DAY)[1] == "stale_source"
    first["indexCode"] = "512890"
    assert di.collect(conn, CSI, DAY)[1] == "source_failed"


def test_sp_quality(conn, feeds):
    _, detail, meta = feeds
    meta["regularMarketTime"] -= 86400
    assert di.collect(conn, SP, DAY)[1] == "stale_source"
    meta["regularMarketTime"] += 86400
    detail["price_series"][1]["close"] = float("nan")
    assert di.collect(conn, SP, DAY)[1] == "partial"
    meta["regularMarketPrice"] = 88
    assert di.collect(conn, SP, DAY)[1] == "source_failed"
    meta["symbol"] = "^SPCLLHCT"
    assert di.collect(conn, SP, DAY)[1] == "source_failed"


@pytest.mark.parametrize("quote, reference, expected", [
    (90, 89.99, "ok"),
    (90, 90.01, "ok"),
    (1000, 1000.01, "ok"),
    (3000, 3000.01, "ok"),
    (3000, 2999.99, "ok"),
    (3000, 3000.0099, "ok"),
    (3000, 3000.0101, "source_failed"),
    (3000, 2999.9899, "source_failed"),
    (3000, None, "source_failed"),
    (None, 3000, "source_failed"),
    (float("nan"), 3000, "partial"),
    (3000, float("nan"), "source_failed"),
])
def test_sp_reference_tolerance_keeps_primary_close(conn, feeds, quote, reference, expected):
    _, detail, meta = feeds
    meta["regularMarketPrice"] = quote
    row = next(item for item in detail["price_series"] if item["trade_date"] == DAY)
    row["close"] = reference
    bars, status = di.collect(conn, SP, DAY)
    assert status == expected
    if expected == "ok":
        assert bars[-1] == {"date": DAY, "close": quote}
    else:
        assert bars is None


@pytest.mark.parametrize("reference_close", [90, 90.01])
def test_push_retry_debounce_recovery(conn, feeds, monkeypatch, reference_close):
    row = next(item for item in feeds[1]["price_series"] if item["trade_date"] == DAY)
    row["close"] = reference_close
    monkeypatch.setattr(service.collector, "fetch_sw_index_series", lambda *a: None)
    monkeypatch.setattr(service.collector, "fetch_stock_series", lambda *a: None)
    monkeypatch.setattr(service, "resolve_latest_closed_trade_date", lambda *a, **k: DAY)
    sender = Mock()
    monkeypatch.setattr(service, "DingTalkPusher", lambda **kw: sender)

    def run(date=DAY, persist=True):
        return service.run_daily(conn, None, None, date, persist=persist, push=True)

    assert "标普中国" in run(persist=False)
    assert not repo.get_snapshot(conn, DAY) and not sender.send_markdown.called
    sender.send_markdown.return_value = False
    run()
    assert not repo.load_sent_ledger(conn)
    sender.send_markdown.return_value = True
    run()
    run()
    assert sender.send_markdown.call_count == 4
    assert len(repo.load_sent_ledger(conn)) == 2
    for call in sender.send_markdown.call_args_list:
        body = call.kwargs["content"]
        assert "10.00%" in body and "边风炜" in body and "银行板块" not in body
        assert "100.00" in body and "90.00" in body and "不构成投资建议" in body
    csi, detail, meta = feeds
    detail.clear()  # 后续交易日从快照读取既有序列
    csi.clear()  # 中证失败不影响标普
    for date, price in [("2026-12-24", 95), ("2026-12-25", 101)]:
        meta["regularMarketTime"] += 86400
        meta["regularMarketPrice"] = price
        monkeypatch.setattr(service, "resolve_latest_closed_trade_date", lambda *a, **k: date)
        run(date)
    assert sender.send_markdown.call_count == 5
    assert "解除" in sender.send_markdown.call_args.kwargs["content"]
    assert "SPCLLHCP" in sender.send_markdown.call_args.kwargs["title"]


def test_exact_decimal_boundaries():
    # 三日窗口下，旧高点滚出当天恰好 8%，须等到下一天低于 8% 才解除。
    closes = [{"date": str(i), "close": price} for i, price in enumerate(
        [4000.10, 4000.05, 3600.09, 3680.046, 3680.05])]
    for code in (CSI, SP):
        _, events = engine.drawdown_events(code, closes, [10], basis_window=3)
        assert [(e.kind, e.occurred_date) for e in events] == [("enter", "2"), ("exit", "4")]


def test_future_stamp_and_malformed_calendar(conn, feeds):
    _, _, meta = feeds
    meta["regularMarketTime"] += 2 * 86400 + 7 * 3600
    assert di.collect(conn, SP, "2026-12-25")[1] == "source_failed"
    conn.execute("UPDATE trade_calendar SET date='2026-07-32' WHERE date='2026-07-31'")
    assert di.collect(conn, CSI, DAY)[1] == "calendar_missing"


def test_shared_ledger_preserves_bank_and_stale_sp(conn, feeds, monkeypatch):
    feeds[2]["regularMarketTime"] -= 86400
    monkeypatch.setattr(service.collector, "fetch_sw_index_series",
                        lambda *a: [{"date": INDEX_START, "close": 100}, {"date": DAY, "close": 89}])
    monkeypatch.setattr(service.collector, "fetch_stock_series", lambda *a: None)
    monkeypatch.setattr(service, "resolve_latest_closed_trade_date", lambda *a, **k: DAY)
    sender = Mock()
    monkeypatch.setattr(service, "DingTalkPusher", lambda **kw: sender)
    bank_key = f"v2:drawdown:801780.SI:10:{DAY}"
    repo.upsert_daily(conn, DAY, {}, 2)
    repo.append_sent_events(conn, DAY, [bank_key])
    report = service.run_daily(conn, None, None, DAY, persist=True, push=True)
    assert "stale_source" in report
    sender.send_markdown.assert_called_once()
    assert CSI in sender.send_markdown.call_args.kwargs["title"]
    assert repo.load_sent_ledger(conn) == {bank_key, f"v2:drawdown:{CSI}:10:{DAY}"}
