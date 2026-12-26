"""仅构造临时数据及隔离的行情回包。"""

import hashlib
import json
import pickle
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from services.course_0323 import rules
from services.course_0323 import sources as s
from services.index_volume_monitor import bar_archive
from services.intraday_summary.formatter import render_report
from utils.realtime_quote import SHANGHAI_TZ

from .test_intraday_summary_report import _payload

D = "2026-11-24"
P = "2026-11-23"
C = "600001.SH"


def clock(t, d=D):
    return datetime.fromisoformat(d + "T" + t).replace(tzinfo=SHANGHAI_TZ)


def market_archive(folder, day, rows, mapping):
    root = folder / "volume-buildup" / "runs" / day
    (root / "cache").mkdir(parents=True)
    meta = {
        "date": day,
        "run_date": day,
        "coverage": {"target_rows": len(rows)},
        "source_sha256": {},
        "source_receipts": [],
    }
    for file, data, method, src, args in [
        ("cache/market.pkl", rows, "get_market_daily_quotes", "tushare:daily", [day]),
        ("industries.pkl", mapping, "get_stock_sw_industry_map", "tushare:index_member_all", []),
    ]:
        path = root / file
        buf = pickle.dumps(data)
        path.write_bytes(buf)
        meta["source_sha256"][str(path.resolve())] = hashlib.sha256(buf).hexdigest()
        meta["source_receipts"].append(
            {
                "capability": method,
                "args": args,
                "source": src,
                "success": True,
                "fetched_at": clock("21:20", day).isoformat(),
            }
        )
    (root / "report.json").write_text(json.dumps(meta))
    return root


def test_trade_day_and_sha_guard(tmp_path, monkeypatch):
    monkeypatch.setattr(rules, "MIN_ROWS", 1)
    row = {"ts_code": C, "trade_date": D, "amount": 3, "vol": 10, "close": 2, "pre_close": 2, "pct_chg": 0}
    run = market_archive(tmp_path, D, [row], {C: {"name": "甲", "sw_l2": "乙"}})
    assert s.daily(tmp_path, D)[0][C]["amount"] == 3
    assert s.industries(tmp_path, D)[0][C]["sw_l2"] == "乙"
    (run / "cache/market.pkl").write_bytes(b"invalid")
    with pytest.raises(ValueError):
        s.daily(tmp_path, D)
    p = run / "report.json"
    meta = json.loads(p.read_bytes())
    meta["source_receipts"][1]["fetched_at"] = clock("21:20", P).isoformat()
    p.write_text(json.dumps(meta))
    with pytest.raises(ValueError):
        s.industries(tmp_path, D)


def test_reject_industry_pickle_with_global(tmp_path):
    market_archive(tmp_path, D, [], {C: {"name": "甲", "sw_l2": datetime}})
    with pytest.raises(ValueError):
        s.industries(tmp_path, D)


def half(day, slot, amount):
    return {
        "trade_date": day,
        "status": "complete",
        "quote_time": slot + ":02",
        "scanned": 5000,
        "interval": {"amount_yi": amount, "amount_coverage_pct": 100, "up": 2300, "down": 2200, "flat": 500},
        "current_breadth": {"up": 2500, "down": 1800, "flat": 700},
    }


def reports(tmp_path, monkeypatch):
    def parse(text, *, day, slot):
        return json.loads(text)

    monkeypatch.setattr(s, "parse_report", parse)
    for day, amounts in [(P, (60, 40)), (D, (65, 60))]:
        p = tmp_path / "intraday-summary" / day
        p.mkdir(parents=True)
        for slot, amount in zip(["10:00", "10:30"], amounts):
            (p / (slot.replace(":", "") + ".md")).write_text(json.dumps(half(day, slot, amount)))


def test_hour_uses_last_breadth_and_previous_same_window(tmp_path, monkeypatch):
    reports(tmp_path, monkeypatch)
    out = s.first_hour(tmp_path, P, D)
    assert out["status"] == "complete" and out["change_pct"] == pytest.approx(25)
    assert out["today"]["amount_yi"] == 125 and out["today"]["up"] == 2500
    assert out["today"]["up_pct"] == 50
    assert out["indices"] is None
    (tmp_path / "intraday-summary" / P / "1000.md").unlink()
    out = s.first_hour(tmp_path, P, D)
    assert out["status"] == "partial" and out["change_pct"] is None
    assert out["today"]["amount_yi"] == 125 and out["previous"] is None


@pytest.mark.parametrize(
    "extra",
    [
        {"status": "partial"},
        {"quote_time": "10:36:50"},
        {"quote_time": "10:29:01"},
        {"interval": {"amount_yi": -1, "amount_coverage_pct": 100}},
        {"interval": {"amount_yi": 1, "amount_coverage_pct": 90}},
    ],
)
def test_bad_current_interval_never_zero(tmp_path, monkeypatch, extra):
    reports(tmp_path, monkeypatch)
    path = tmp_path / "intraday-summary" / D / "1030.md"
    path.write_text(json.dumps({**half(D, "10:30", 70), **extra}))
    out = s.first_hour(tmp_path, P, D)
    assert out["status"] == "source_failed" and out["change_pct"] is None


def test_index_quality_separates_late_and_conflicting(tmp_path, monkeypatch):
    reports(tmp_path, monkeypatch)
    bars = {
        t: {"amount": "10", "captured_at": (clock(t) + timedelta(minutes=1)).isoformat()}
        for t in bar_archive.ENDS[:12]
    }
    bars["10:30"]["captured_at"] = clock("11:02").isoformat()
    snap = {
        "amount_unit": "CNY",
        "indices": {c: {"bars": bars, "conflicts": {"09:45": {}}} for c in bar_archive.INDEX_NAMES},
    }
    monkeypatch.setattr(s, "load_archive", lambda *_: snap)
    out = s.first_hour(tmp_path, P, D)
    assert out["status"] == "complete"
    assert {v["timely"] for v in out["indices"].values()} == {10}
    assert {v["valid"] for v in out["indices"].values()} == {11}


def test_real_markdown_coverage_not_only_rounded_amount(tmp_path):
    directory = tmp_path / "intraday-summary" / D
    directory.mkdir(parents=True)

    def write(slot, previous, common):
        raw = _payload(slot)
        raw.update(trade_date=D, previous_slot=previous, scanned=5000)
        raw["current_breadth"].update(up=2400, down=2300, flat=300)
        raw["interval"].update(
            up=2000, down=common - 2100, flat=100, up_ratio_pct=2000 / common * 100, amount_coverage_pct=99.98
        )
        (directory / (slot.replace(":", "") + ".md")).write_text(render_report(raw))

    write("10:00", "09:30", 4999)
    write("10:30", "10:00", 5000)
    actual = s._hour(tmp_path, D)
    assert [h["common"] for h in actual["halves"]] == [4999, 5000]
    assert actual["sample_status"] == "partial"
    assert actual["halves"][0]["reported_amount_coverage_pct"] == 100
    write("10:00", "09:30", 4750)
    with pytest.raises(ValueError):
        s._hour(tmp_path, D)


def realtime(**extra):
    return {
        "code": C,
        "quote_date": D,
        "quote_time": "14:30:01",
        "volume": 50000,
        "amount": 800000,
        "pre_close": 11,
        "price": 12,
        "pct_chg": 9.09,
        "name": "样例",
        **extra,
    }


def test_sina_unit_time_duplicate_and_missing():
    when = clock("14:30:05")

    def check(*rows):
        response = SimpleNamespace(success=True, source="sina", data=list(rows))
        return s.live_quotes(response, [C], clock("14:30"), when)

    bar = check(realtime())[C]
    assert (bar["amount"], bar["vol"], bar["trade_date"]) == (800, 500, D)
    for row in [
        {"quote_date": P},
        {"quote_time": "14:20:00"},
        {"quote_time": "14:32:00"},
        {"quote_time": "14:29:59"},
        {"volume": None},
        {"amount": 0},
        {"price": float("inf")},
    ]:
        assert check(realtime(**row)) == {}
    assert check(realtime(), realtime()) == {}
    assert check() == {}


def legacy(root, d=D, candidates=(), **extra):
    directory = root / "ma-breakout"
    directory.mkdir(exist_ok=True)
    snapshot = {
        "date": d,
        "snapshot_at": clock("14:50:10", d).isoformat(),
        "windows": [5, 13],
        "data_scope": "intraday_snapshot",
        "status": "ok",
        "truncated": False,
        "insufficient_count": 0,
        "leader_lookback_days": 60,
        "source_errors": [],
        "leader_unresolved_count": 0,
        "leader_universe_count": 8,
        "realtime_requested_count": 8,
        "realtime_valid_count": 8,
        "scanned_count": 8,
        "matched_count": len(candidates),
        "candidates": candidates,
    }
    (directory / f"{d}.json").write_text(json.dumps({**snapshot, **extra}))


def test_empty_is_valid_but_bad_summary_is_not(tmp_path):
    legacy(tmp_path)
    assert s.legacy_snapshot(tmp_path, D)["hits"] == {}
    for extra in [
        {"windows": [5, 10]},
        {"status": "partial"},
        {"date": P},
        {"matched_count": 2},
        {"truncated": True},
        {"snapshot_at": clock("14:55").isoformat()},
        {"scanned_count": 7},
    ]:
        legacy(tmp_path, **extra)
        with pytest.raises(ValueError):
            s.legacy_snapshot(tmp_path, D)
