"""仅使用合成库验证本地观察和看板，拒绝写库、联网、替代口径与未确认计划。"""
import json
from pathlib import Path
import sqlite3
import subprocess
from datetime import date, timedelta

import pytest

from services.trade_dashboard import report, patterns, cross

ROOT = Path(__file__).resolve().parents[2]
DAY = "2025-06-20"


def quote(day, value, code):
    return dict(trade_date=day, close=value, change_pct=1, code=code, _source="tushare:index_daily")


def snapshot(d, i):
    return dict(
        date=d,
        indices={"shanghai": quote(d, 3500+i, "000001.SH"), "shenzhen": quote(d, 9999+i, "399001.SZ")},
        hk_indices={"hsi": dict(code="HSI", trade_date=d, close=100+i, _source="akshare:stock_hk_index_daily_em"),
                    "hstech": dict(code="3033.HK", trade_date=d, close=3, _source="yfinance:3033.HK")},
        global_indices={"a50": dict(close=100+i, as_of=d, _source="future", instrument_kind="future")},
        risk_indicators={"cn10y": dict(as_of=d, close=1.8-i/1000, _source="akshare:bond_zh_us_rate")},
        forex={"usd_cny": dict(as_of=d, close=7.2, _source="onshore")},
        breadth=dict(_source="tushare:daily", advance=2000, decline=2200, flat=100, total=4300),
        holdings_data=[dict(name="private-value-never-export")],
    )


@pytest.fixture
def data(tmp_path):
    root = tmp_path/"data"
    root.mkdir()
    with sqlite3.connect(root/"trade.db") as conn:
        conn.executescript("""
            CREATE TABLE trade_calendar(date TEXT, is_open INTEGER, exchange TEXT);
            CREATE TABLE daily_market(date TEXT, created_at TEXT, raw_data TEXT);
            CREATE TABLE trade_plans(plan_id TEXT,trade_date TEXT,status TEXT,confirmed_by TEXT,
                                     created_at TEXT,updated_at TEXT,watch_items_json TEXT);
        """)
        for i in range(94):
            d = date.fromisoformat(DAY) - timedelta(days=90-i)
            key = d.isoformat()
            conn.execute("INSERT INTO trade_calendar VALUES(?,?,'SSE')", (key, int(d.weekday()<5)))
            if d.weekday() >= 5:
                continue
            env = dict(date=key, generated_at=key+"T20:00:00+08:00", raw_data=snapshot(key, i))
            conn.execute("INSERT INTO daily_market VALUES(?,?,?)", (key, key+" 12:00:00", json.dumps(env)))
        for status, body in [("confirmed","</script><img src=x>"),("draft","private-draft")]:
            items = json.dumps([dict(subject_type="stock",subject_name=body,subject_code="600000.SH",
                                      trigger_conditions=["复核成交量"])])
            conn.execute("INSERT INTO trade_plans VALUES(?,?,?,?,?,?,?)",
                         ("private-key",DAY,status,"private-person",DAY+" 00:30:00",DAY+" 00:35:00",items))
    return root


def test_dashboard_and_private_output(data, tmp_path, monkeypatch):
    monkeypatch.setattr(report, "OUTPUT", tmp_path/"tmp"/"trade-dashboard")
    out = report.build(data, "2025-06-22", requester="USER")
    assert out["fact"] == DAY and out["status"] == "partial"
    assert out["market"][-1]["advance"] == 2000
    assert out["market"][-1]["down"] is None
    summary = out["cross_asset"]["resonance"]
    assert summary["evaluated"] == 2 and summary["bullish_count"] == 2
    assert sorted(summary["missing"]) == ["cn30y", "hktech", "usdcnh", "xin9"]
    assert out["cross_asset"]["divergence"]["hktech"]["windows"][5]["diverged"] is None
    assert out["plans"][-1]["eligible"] == 1
    path = report.write(out)
    html = path.read_text()
    assert all(s not in html for s in ("private-", "</script><img", "fetch(", "https://"))
    assert "connect-src 'none'" in html and "复核成交量" in html
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert not (path.parent/"latest.html").exists()
    path.unlink()
    path.symlink_to(tmp_path/"other")
    with pytest.raises(ValueError):
        report.write(out)
    assert not (tmp_path/"other").exists()


def test_broken_fact_cannot_fall_back(data):
    with sqlite3.connect(data/"trade.db") as conn:
        conn.execute("DELETE FROM daily_market WHERE date=?", (DAY,))
    with pytest.raises(ValueError):
        report.build(data, DAY, requester="USER")


def test_evidence_gaps_cannot_become_normal_values(data):
    with sqlite3.connect(data/"trade.db") as conn:
        doc = json.loads(conn.execute("SELECT raw_data FROM daily_market WHERE date=?", (DAY,)).fetchone()[0])
        raw = doc["raw_data"]
        raw["breadth"]["status"] = "source_failed"
        raw["hk_indices"]["hsi"]["trade_date"] = "2025-06-19"
        raw["risk_indicators"]["cn10y"]["error"] = "bad response"
        conn.execute("UPDATE daily_market SET raw_data=? WHERE date=?", (json.dumps(doc),DAY))
    out = report.build(data, DAY, requester="USER", codes=["600000.SH"])
    assert out["market"][-1]["breadth"] is None
    assert out["cross_asset"]["status"] == "missing_data"
    assert out["trends"][0]["status"] != "complete"
    assert out["trends"][0]["signals"] is None


def test_dated_proxy_and_bond_changes():
    row = snapshot(DAY, 2)
    row["global_indices"]["a50"] = dict(_source="tushare:index_global", name="富时中国A50指数代理（XIN9）",
                                         instrument_kind="index_proxy", as_of=DAY, close=112)
    result = cross.prices(row, DAY)
    assert result["xin9"] == 112
    assert result["cn10y"] == pytest.approx(1.798)
    row["global_indices"]["a50"]["as_of"] = "2025-06-21"
    assert cross.prices(row, DAY)["xin9"] is None


def test_cli_no_ledger_no_connections_no_business_writes(data):
    before = (data/"trade.db").read_bytes()
    guard = """
import runpy,sys,os,pathlib
def check(event,args):
    if event in ('socket.connect','socket.getaddrinfo','os.system','subprocess.Popen'):
        raise AssertionError(event)
    if event=='open' and isinstance(args[0],(str,os.PathLike)):
        if pathlib.Path(args[0]).name in ('.env','config.yaml','trade_system.log'):
            raise AssertionError(event)
sys.addaudithook(check)
runpy.run_path("scripts/tools/trade_dashboard.py",run_name="__main__")
assert not any('tzzb' in name or 'dingtalk' in name for name in sys.modules)
"""
    cmd = ["scripts/project-python","-B","-c",guard,"--data-dir",str(data),"--date",DAY,"--json"]
    for args, expected in (([],2), (["--input-by","USER","--push"],2), (["--input-by","USER"],0)):
        p = subprocess.run(cmd+args, capture_output=True, text=True, cwd=ROOT, timeout=30)
        assert p.returncode == expected, p.stderr[-650:]
    parsed = json.loads(p.stdout)
    assert parsed["fact"] == DAY and parsed["local_only"]
    assert before == (data/"trade.db").read_bytes() and not (data.parent/"tmp").exists()


def test_complete_daily_window_and_factor_gap(tmp_path):
    from tests.backtest.conftest import source, DAYS, A, write_day

    root = source.__wrapped__(tmp_path)
    last = date.fromisoformat(DAYS[-1])
    dates = sorted(last - timedelta(i) for i in range(95) if (last - timedelta(i)).weekday() < 5)[-61:]
    with sqlite3.connect(root/"data/trade.db") as conn:
        for i in range((last-dates[0]).days+1):
            d = dates[0] + timedelta(i)
            if d < date(2026, 11, 25):
                conn.execute("INSERT INTO trade_calendar VALUES(?,?,'SSE')", (d.isoformat(), int(d.weekday()<5)))
    base = root/"data/reports"
    for i, d in enumerate(dates):
        write_day(base, d.isoformat(), [A], price=10 + i/10)
    item, = patterns.observe(root, DAYS[-1], [A])
    assert item["status"] == "complete" and item["end"] == DAYS[-1]
    assert item["signals"] == dict(technical=False, string_yang=False, double_bottom=False)
    (base/"volume-buildup/runs"/dates[40].isoformat()/"cache/factors.pkl").unlink()
    missing, = patterns.observe(root, DAYS[-1], [A])
    assert missing["status"] == "missing_data" and missing["signals"] is None


@pytest.mark.parametrize("case", ["indices-failed", "intraday", "other-date", "envelope-intraday"])
def test_reject_false_closing_evidence(data, case):
    with sqlite3.connect(data/"trade.db") as conn:
        doc = json.loads(conn.execute("SELECT raw_data FROM daily_market WHERE date=?", (DAY,)).fetchone()[0])
        raw = doc["raw_data"]
        if case == "indices-failed":
            raw["indices"]["status"] = "source_failed"
        elif case == "envelope-intraday":
            doc["generated_at"] = DAY+"T11:30:00+08:00"
        else:
            raw["generated_at"] = (DAY+"T11:30:00" if case == "intraday" else "2025-06-19T18:00:00")
        conn.execute("UPDATE daily_market SET raw_data=? WHERE date=?", (json.dumps(doc), DAY))
    with pytest.raises(ValueError):
        report.build(data, DAY, requester="USER")


def test_conflicting_asset_identity_and_units():
    row = snapshot(DAY, 2)
    row["hk_indices"]["hstech"] = dict(code="HSTECH", trade_date=DAY, close=100, instrument_type="etf",
                                       _source="akshare:stock_hk_index_daily_em")
    row["hk_indices"]["hsi"]["unit"] = "HKD"
    row["risk_indicators"]["cn10y"]["name"] = "美国10年期国债收益率"
    assert all(v is None for v in cross.prices(row, DAY).values())


@pytest.mark.parametrize("bad", ["clock", "subject_name", "fact_checks", "invalidations"])
def test_plan_bad_fields_rejected_without_leak(data, bad):
    with sqlite3.connect(data/"trade.db") as conn:
        if bad == "clock":
            conn.execute("UPDATE trade_plans SET created_at=?,updated_at=?", (DAY, DAY))
        else:
            item = dict(subject_code="600000.SH", subject_name="private-subject")
            item[bad] = {"nested":"private-subject"} if bad == "subject_name" else "private-invalid-type"
            conn.execute("UPDATE trade_plans SET watch_items_json=?", (json.dumps([item]),))
    out = report.build(data, DAY, requester="USER")
    assert out["plans"][-1]["eligible"] == 0
    assert "private-" not in json.dumps(out)
