import hashlib
import json
import pickle
import sqlite3
from datetime import date, timedelta

import pytest
from services.board_break_intraday.data import digest

DAYS = [
    "2026-12-03",
    "2026-12-04",
    "2026-12-07",
    "2026-12-08",
    "2026-12-09",
    "2026-12-10",
    "2026-12-11",
]
A, B = "600000.SH", "000001.SZ"


def write_day(
    base, day, stocks, price=10.0, factor=1.0, suspended=(), high=None, low=None
):
    d = base / "volume-buildup/runs" / day
    (d / "cache").mkdir(parents=True, exist_ok=True)
    manifest = {"date": day, "source_sha256": {}, "source_receipts": []}

    def put(file, cap, kind, rows):
        path = d / file
        raw = pickle.dumps(rows)
        path.write_bytes(raw)
        manifest["source_sha256"][str(path.resolve())] = hashlib.sha256(raw).hexdigest()
        manifest["source_receipts"].append(
            {
                "args": [day],
                "source": "tushare:" + kind,
                "capability": cap,
                "success": True,
                "error": None,
                "fetched_at": day + "T21:00:00+08:00",
            }
        )

    ref = [{"trade_date": day.replace("-", ""), "ts_code": c} for c in stocks]
    put(
        "cache/market.pkl",
        "get_market_daily_quotes",
        "daily",
        [
            dict(
                r,
                open=price,
                high=price + 0.1 if high is None else high,
                low=price - 0.1 if low is None else low,
                close=price,
                vol=10000,
                amount=1000 * price,
                pre_close=price,
            )
            for r in ref
            if r["ts_code"] not in suspended
        ],
    )
    put(
        "cache/factors.pkl",
        "get_adj_factor",
        "adj_factor",
        [dict(r, adj_factor=factor) for r in ref],
    )
    put(
        "limits-" + day + ".pkl",
        "get_stock_limit_prices",
        "stk_limit",
        [dict(r, up_limit=price + 1, down_limit=price - 1) for r in ref],
    )
    put(
        "suspensions-" + day + ".pkl",
        "get_suspend_list",
        "suspend_d",
        [
            dict(r, suspend_type="S", suspend_timing=None)
            for r in ref
            if r["ts_code"] in suspended
        ],
    )
    put(
        "universe.pkl",
        "get_stock_universe_as_of",
        "stock_basic:L+D+P:as_of",
        [
            {
                "ts_code": c,
                "name": "测试",
                "list_date": "20200101",
                "delist_date": None,
                "list_status": "L",
            }
            for c in stocks
        ],
    )
    (d / "report.json").write_text(json.dumps(manifest))


def freeze(base, day, slot, stocks, prev=None, price=10, volume=10000):
    dt = day + "T" + slot + ":03+08:00"
    when = day + "T" + slot + ":00+08:00"
    key = slot.replace(":", "").ljust(32, "0")
    folder = base / "intraday-events" / day / key
    folder.mkdir(parents=True, exist_ok=True)
    rows = [{"code": c, "name": "测试"} for c in stocks]
    ind = {c: {"sw_l1": "银行", "sw_l2": "银行Ⅱ"} for c in stocks}
    ctx = {
        "trade_date": day,
        "previous_date": prev,
        "universe": stocks,
        "frozen_at": day + "T09:32:00+08:00",
        "industry_map": {c: "银行Ⅱ" for c in stocks},
        "sources": {
            "industry": {
                "mapping": ind,
                "source": "tushare:index_member_all",
                "sha256": digest(ind),
            },
            "universe": {"source": "stock_basic", "rows": rows, "sha256": digest(rows)},
        },
    }
    raw = [
        {
            "code": c,
            "quote_date": day,
            "quote_time": slot + ":01",
            "price": price,
            "amount": volume * price,
            "volume": volume,
            "pre_close": price,
            "open": price,
            "high": price + 0.5,
            "low": price - 0.5,
        }
        for c in stocks
    ]
    snap = {
        "trade_date": day,
        "captured_at": dt,
        "interval_minutes": 10,
        "source": "sina",
        "raw_rows": raw,
        "raw_sha256": digest(raw),
        "context_sha256": digest(ctx),
        "valid": len(stocks),
        "expected": len(stocks),
        "stocks": {
            c: {"price": price, "quote_at": day + "T" + slot + ":01+08:00"}
            for c in stocks
        },
    }
    common = {
        "trade_date": day,
        "started_at": when,
        "scheduled_at": when,
        "captured_at": dt,
        "input_by": "test",
        "status": "complete",
    }
    report = {
        **common,
        "context": ctx,
        "schema": "intraday-events-v1",
        "snapshot": snap,
    }
    payload = json.dumps(report).encode()
    (folder / "report.json").write_bytes(payload)
    (folder / "receipt.json").write_text(
        json.dumps(
            {**common, "batch": key, "sha256": hashlib.sha256(payload).hexdigest()}
        )
    )
    return folder


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source"
    base = root / "data/reports"
    base.mkdir(parents=True)
    with sqlite3.connect(root / "data/trade.db") as c:
        c.executescript("""CREATE TABLE trade_calendar(date TEXT,is_open INTEGER,exchange TEXT);
        CREATE TABLE daily_market(date TEXT,raw_data TEXT,created_at TEXT);
        CREATE TABLE raw_interface_payloads(interface_name TEXT,target_date TEXT,payload_json TEXT,payload_hash TEXT,
            inserted_at TEXT,status TEXT,provider TEXT,row_count INTEGER,biz_date TEXT);""")
        for i in range(17):
            day = (date(2026, 11, 25) + timedelta(i)).isoformat()
            opened = int(date.fromisoformat(day).weekday() < 5)
            c.execute("INSERT INTO trade_calendar VALUES(?,?,'SSE')", (day, opened))
        for i, day in enumerate(DAYS):
            stocks = [A] if i == 0 else [A, B]
            write_day(base, day, stocks)
            freeze(base, day, "09:32", stocks, DAYS[i - 1] if i else "2026-12-02")
            freeze(
                base,
                day,
                "09:42",
                stocks,
                DAYS[i - 1] if i else "2026-12-02",
                volume=110000,
            )
            theme = {
                "date": day,
                "fetched_at": day + "T19:59:00+08:00",
                "themes": {
                    "T.TI": {
                        "status": "complete",
                        "pages": [len(stocks) + 1, 0],
                        "rows": [
                            {
                                "ts_code": "T.TI",
                                "con_code": s,
                                "con_name": "原始样本",
                                "is_new": "Y",
                            }
                            for s in stocks
                        ]
                        + [
                            {
                                "ts_code": "T.TI",
                                "con_code": "600018.SH",
                                "con_name": "失效样本",
                                "is_new": "N",
                            }
                        ],
                    }
                },
            }
            raw = {
                "date": day,
                "generated_at": day + "T20:00:00",
                "indices": {
                    "shanghai": {
                        "trade_date": day,
                        "code": "000001.SH",
                        "close": 3000 + i,
                        "_source": "tushare:index_daily",
                    }
                },
                "breadth": {
                    "_source": "tushare:daily",
                    "advance": 3000,
                    "decline": 1000,
                    "flat": 1000,
                    "total": 5000,
                },
                "total_volume": {
                    "total_billion": 12300,
                    "shanghai_billion": 6300,
                    "shenzhen_billion": 6000,
                    "_source": "tushare:index_daily",
                },
                "theme_launch": {
                    "evidence": {
                        "membership": theme,
                        "membership_source": "tushare:ths_member:snapshot",
                    }
                },
            }
            env = {"date": day, "generated_at": day + "T20:01:00", "raw_data": raw}
            c.execute(
                "INSERT INTO daily_market VALUES(?,?,?)",
                (day, json.dumps(env), day + " 12:01:00"),
            )
            payload = json.dumps(
                {
                    "interface_name": "stock_st",
                    "target_date": day,
                    "params": {"trade_date": day.replace("-", "")},
                    "provider": "tushare:stock_st",
                    "rows": [
                        {"ts_code": "600002.SH", "trade_date": day.replace("-", "")}
                    ],
                }
            )
            c.execute(
                "INSERT INTO raw_interface_payloads VALUES('stock_st',?,?,?,?,'success','tushare:stock_st',1,?)",
                (
                    day,
                    payload,
                    hashlib.sha256(payload.encode()).hexdigest(),
                    day + " 12:10:00",
                    day,
                ),
            )
    c.close()
    return root
