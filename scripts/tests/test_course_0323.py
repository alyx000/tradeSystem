"""本地命令、历史回放和实时时点间的固定名单交接。"""

import json
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from services.course_0323 import rules, sources
from services.course_0323 import service as s
from tools import course_0323 as cli

from .test_course_0323_sources import (
    C,
    D,
    P,
    clock,
    legacy,
    market_archive,
    realtime,
    reports,
)


@pytest.fixture
def batch(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "shanghai_now", lambda: clock("17:30", "2026-11-25"))
    monkeypatch.setattr(sources, "shanghai_now", lambda: s.shanghai_now())
    monkeypatch.setattr(rules, "MIN_ROWS", 100)
    days = [(date.fromisoformat(D) - timedelta(days=i)).isoformat() for i in range(22, -1, -1)]
    opened = [d for d in days if date.fromisoformat(d).weekday() < 5]
    db = tmp_path / "db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE trade_calendar(exchange TEXT,date TEXT,is_open INTEGER)")
        conn.executemany("INSERT INTO trade_calendar VALUES ('SSE',?,?)", [(d, int(d in opened)) for d in days])
        conn.execute("""CREATE TABLE leader_tracking(stock_code TEXT,stock_name TEXT,sector TEXT,
                        attribute_type TEXT,first_seen_date TEXT,last_seen_date TEXT,is_active INTEGER)""")
        conn.execute("INSERT INTO leader_tracking VALUES ('600001','测试','','',?,?,1)", (P, P))
        conn.commit()
    prices = [10] * (len(opened) - 7) + [10.5, 10.4, 10.3, 10.2, 10.1, 10, 10.5]
    for j, d in enumerate(opened):
        rows = [
            {
                "ts_code": {98: "000001.SZ", 99: "920001.BJ"}.get(i, f"{600001 + i}.SH"),
                "trade_date": d,
                "close": prices[j],
                "pre_close": prices[j - 1],
                "pct_chg": 2,
                "vol": 100 if d != D else 110,
                "amount": 100 if d != D else 120,
            }
            for i in range(100)
        ]
        sw = {x["ts_code"]: {"name": "测试<>&", "sw_l2": "样例"} for x in rows}
        market_archive(tmp_path, d, rows, sw)
    reports(tmp_path, monkeypatch)
    candidate = {
        "ts_code": C,
        "code": C[:6],
        "name": "测试",
        "quote_time": "14:50:15",
        "ma4_prev": 10.15,
        "ma4_today": 10.20,
        "pct_chg": 5.0,
        "today_amount": 110,
        "amount_mas": {"5": 102, "13": 100 + 10 / 13},
    }
    legacy(tmp_path, candidates=[candidate])
    return {"root": tmp_path, "db_path": db}


def test_history_without_live_pool_only_verifies_actual_hits(batch, monkeypatch):
    monkeypatch.setattr(s, "load_former_leader_universe", lambda *_a, **_kw: pytest.fail("禁止重建旧池"))
    report = s.run(D, **batch)
    assert report["status"] == "complete"
    daily = report["days"][0]
    assert daily["previous"] == P
    assert daily["ranking"]["classified"] == 100
    assert daily["hour"]["change_pct"] == 25
    w = daily["wave"]
    assert w["scope"] == "legacy" and w["evaluated"] == 1
    assert w["original"]["scanned"] == 8 and w["items"][C]["amount_cross"]
    assert w["changes"]["amount_above"]["new"] is None
    assert not (batch["root"] / "course-models").exists()


def test_missing_daily_does_not_erase_hour_or_fake_empty(batch):
    (batch["root"] / "volume-buildup/runs" / D / "cache/market.pkl").unlink()
    report = s.run(D, **batch)
    current = report["days"][0]
    assert report["status"] == "partial" and current["hour"]["status"] == "complete"
    assert current["ranking"]["status"] == "source_failed"
    assert current["wave"]["status"] == "source_failed"


def test_bad_original_baseline_is_unknown(batch):
    path = batch["root"] / "ma-breakout" / f"{D}.json"
    data = json.loads(path.read_text())
    data["candidates"][0]["amount_mas"]["5"] = 88
    path.write_text(json.dumps(data))
    w = s.run(D, **batch)["days"][0]["wave"]
    assert w["status"] == "source_failed" and w["evaluated"] == 0
    assert C in w["missing"]


def test_original_turn_needs_its_price_and_previous_ma(batch):
    path = batch["root"] / "ma-breakout" / f"{D}.json"
    obj = json.loads(path.read_text())
    obj["candidates"][0]["ma4_prev"] = 10
    path.write_text(json.dumps(obj))
    w = s.run(D, **batch)["days"][0]["wave"]
    assert w["evaluated"] == 0 and w["changes"] is None
    assert C in w["missing"]
    no_fall = [{"close": 10, "amount": 100} for _ in range(13)] + [{"pre_close": 10, "amount": 120}]
    hit = sources.legacy_snapshot(batch["root"], D)["hits"][C]
    assert not s._matches_original({**hit, "ma4_today": 10.125}, no_fall)


def test_missing_exchange_rejected_even_if_manifest_complete(batch, monkeypatch):
    actual = sources.daily

    def truncated(root, day):
        prices, receipt = actual(root, day)
        if day == D:
            prices.pop("920001.BJ")
            prices["600200.SH"] = prices[C]
        return prices, receipt

    monkeypatch.setattr(sources, "daily", truncated)
    t = s.run(D, **batch)["days"][0]
    assert t["ranking"]["status"] == "source_failed" and t["wave"]["status"] == "source_failed"
    assert t["hour"]["status"] == "complete"


def test_live_quote_name_controls_limit(batch, monkeypatch):
    monkeypatch.setattr(s, "shanghai_now", lambda: clock("14:30:08"))
    row = realtime(name="ST样例", pct_chg=5, price=10.5, pre_close=10)
    result = s.run(
        D,
        "1430",
        live=True,
        quote_fetch=lambda _: SimpleNamespace(success=True, source="sina", data=[row]),
        **batch,
    )
    stock = result["days"][0]["wave"]["items"][C]
    assert stock["turn"] and stock["limit"] and not stock["amount_above"]


def test_gap_between_hits_is_never_retention(batch, monkeypatch):
    with closing(sqlite3.connect(batch["db_path"])) as db:
        db.execute("INSERT INTO leader_tracking VALUES ('600002','样例二','','',?,?,1)", (P, P))
        db.commit()
    for slot in ("1430", "1450", "1455"):
        hhmm = slot[:2] + ":" + slot[2:]
        monkeypatch.setattr(s, "shanghai_now", lambda t=hhmm: clock(t + ":08"))
        rows = [realtime(code="600002.SH", quote_time=hhmm + ":05", price=10, pre_close=10)]
        if slot != "1450":
            rows.append(realtime(quote_time=hhmm + ":04", price=10.5, pre_close=10))
        r = s.run(
            D,
            slot,
            live=True,
            actor="USER",
            quote_fetch=lambda _, q=rows: SimpleNamespace(success=True, source="sina", data=q),
            **batch,
        )
    m = r["days"][0]["wave"]["changes"]["vol_above"]
    assert m["unknown"] == [C] and not m["kept"] and not m["first_seen"]
    assert "命中·前次待核" in Path(r["path"]).read_text()


def test_strict_previous_open_day_without_partial_fallback(batch):
    with closing(sqlite3.connect(batch["db_path"])) as db:
        db.execute("DELETE FROM trade_calendar WHERE date=?", (P,))
        db.commit()
    with pytest.raises(ValueError):
        s.run(D, **batch)
    assert s.run("2026-11-22", **batch)["status"] == "market_closed"


def test_first_hour_alone_never_loads_close(batch, monkeypatch):
    monkeypatch.setattr(sources, "daily", lambda *_: pytest.fail("禁止前视"))
    hour = s.run(D, slot="1030", **batch)
    assert hour["status"] == "complete"
    assert "ranking" not in hour["days"][0] and "wave" not in hour["days"][0]


def test_live_instant_rejects_holidays_wrong_window_or_wrong_actor(batch, monkeypatch):
    monkeypatch.setattr(s, "shanghai_now", lambda: clock("14:32:00"))
    assert s.run(D, slot="1430", live=True, **batch)["status"] == "outside_window"
    with pytest.raises(ValueError):
        s.run(P, slot="1430", live=True, **batch)
    with pytest.raises(ValueError):
        s.run(D, slot="1430", live=True, actor="untrusted", **batch)
    with pytest.raises(ValueError):
        s.run(D, **batch)
    with pytest.raises(ValueError):
        s.run(P, slot="1430", **batch)


def test_live_fixed_pool_handoff_and_close(batch, monkeypatch):
    def tick(slot, price=13):
        monkeypatch.setattr(s, "shanghai_now", lambda: clock(slot[:2] + ":" + slot[2:] + ":12"))
        q = realtime(
            quote_time=slot[:2] + ":" + slot[2:] + ":03",
            volume=11000,
            amount=110000,
            price=price,
            pre_close=9,
            pct_chg=2,
        )
        return s.run(
            D,
            slot,
            live=True,
            actor="USER",
            quote_fetch=lambda codes: SimpleNamespace(success=True, source="sina", data=[q]),
            **batch,
        )

    a = tick("1430")
    assert a["days"][0]["wave"]["changes"]["vol_cross"]["first_seen"] == [C]
    assert tick("1430", 10)["reused"] is True
    monkeypatch.setattr(s, "load_former_leader_universe", lambda *_a, **_kw: pytest.fail("未执行冻结"))
    b = tick("1450", 10)
    assert b["days"][0]["wave"]["changes"]["vol_cross"]["lost"] == [C]
    c = tick("1455", 13)
    assert c["days"][0]["wave"]["changes"]["vol_cross"]["first_seen"] == []
    monkeypatch.setattr(s, "shanghai_now", lambda: clock("22:00"))
    close = s.run(D, "close", live=True, actor="USER", **batch)
    w = close["days"][0]["wave"]
    assert w["changes"]["amount_above"]["kept"] == [C] and w["scope"] == "frozen"
    assert len(w["parents"]) == 3
    assert close["status"] == "complete"
    original = close["days"][0]["original_check"]
    assert original["scope"] == "legacy" and original["original"]["scanned"] == 8
    assert original["changes"]["amount_above"]["kept"] == [C]
    assert "独立对照原 14:50" in Path(close["path"]).read_text()
    monkeypatch.setattr(s, "shanghai_now", lambda: clock("12:00", "2026-11-25"))
    replay = s.run(D, **batch)["days"][0]
    assert replay["wave"]["changes"] == w["changes"] and replay["original_check"] == original


def test_damage_blocks_reuse_and_freezing_a_new_pool(batch, monkeypatch):
    monkeypatch.setattr(s, "shanghai_now", lambda: clock("14:30:10"))
    first = s.run(
        D,
        "1430",
        live=True,
        actor="USER",
        quote_fetch=lambda _: SimpleNamespace(success=True, source="sina", data=[realtime()]),
        **batch,
    )
    path = Path(first["path"]).with_name("report.json")
    path.write_text(path.read_text().replace("测试", "串档"))
    with pytest.raises(ValueError):
        s.run(D, "1430", live=True, actor="USER", **batch)
    monkeypatch.setattr(s, "shanghai_now", lambda: clock("14:50:10"))
    res = s.run(D, "1450", live=True, actor="USER", quote_fetch=lambda _: pytest.fail("父批次已损坏"), **batch)
    assert res["status"] == "source_failed"
    assert "attempts" in res["path"]


def test_bad_quote_is_saved_apart_and_can_retry(batch, monkeypatch):
    monkeypatch.setattr(s, "shanghai_now", lambda: clock("14:30:10"))

    def fail(_):
        raise RuntimeError("不该显示的凭据")

    failed = s.run(D, "1430", live=True, actor="USER", quote_fetch=fail, **batch)
    assert failed["status"] == "source_failed" and "attempts" in failed["path"]
    assert "不该显示的凭据" not in str(failed)
    retry = s.run(
        D,
        "1430",
        live=True,
        actor="USER",
        quote_fetch=lambda _: SimpleNamespace(success=True, source="sina", data=[realtime()]),
        **batch,
    )
    assert retry["status"] == "complete" and Path(failed["path"]).exists()


def test_late_same_day_close_can_recover_without_losing_hour(batch, monkeypatch):
    monkeypatch.setattr(s, "shanghai_now", lambda: clock("16:30"))
    manifest = batch["root"] / "volume-buildup" / "runs" / D / "report.json"
    tmp = manifest.rename(manifest.with_suffix(".pending"))
    partial = s.run(D, "close", live=True, actor="USER", provider_factory=lambda: None, **batch)
    assert partial["status"] == "partial" and "attempts" in partial["path"]
    assert partial["days"][0]["hour"]["status"] == "complete"
    tmp.rename(manifest)
    with pytest.raises(ValueError):
        sources.daily(batch["root"], D)
    monkeypatch.setattr(s, "shanghai_now", lambda: clock("21:45"))
    retry = s.run(D, "close", live=True, actor="USER", **batch)
    assert retry["status"] == "complete" and retry["path"] != partial["path"]


def test_fresh_close_rejects_exchange_loss_and_industry_failure(monkeypatch):
    monkeypatch.setattr(s, "shanghai_now", lambda: clock("17:30"))
    monkeypatch.setattr(rules, "MIN_ROWS", 1)
    rows = [
        {"ts_code": code, "trade_date": D, "amount": 120, "vol": 100, "close": 100, "pre_close": 100, "pct_chg": 0}
        for code in (C, "000001.SZ", "920001.BJ")
    ]
    previous = [x["ts_code"] for x in rows]
    provider = SimpleNamespace(
        get_market_daily_quotes=lambda _: SimpleNamespace(success=True, source="tushare:daily", data=rows)
    )
    (prices, _), (sw, _) = s._fresh_close(D, previous, lambda: provider)
    assert len(prices) == 3 and not sw
    rows.pop()
    assert not s._fresh_close(D, previous, lambda: provider)[0][0]


def test_history_cli_local_html_sha_and_no_mutation(batch, monkeypatch, capsys):
    monkeypatch.setattr(cli, "shanghai_now", s.shanghai_now)
    run = s.run
    monkeypatch.setattr(cli.service, "run", lambda *a, **kw: run(*a, **kw, **batch))
    monkeypatch.setattr(cli, "_quotes", lambda *_: pytest.fail("回放不应联网"))
    assert cli.main(["--date", D, "--no-push"]) == 0
    assert "首小时约" in capsys.readouterr().out
    assert not (batch["root"] / "course-models").exists()
    args = ["--date", D, "--save", "--input-by", "USER", "--json"]
    assert cli.main(args) == 0
    path = Path(json.loads(capsys.readouterr().out)["path"])
    content = path.read_text()
    assert "测试&lt;&gt;&amp;" in content and "测试<>&" not in content
    assert "额严格上穿" in content and "首小时" in content
    assert "https://" not in content and "<script" not in content
    before = path.stat().st_mtime_ns
    assert cli.main(args) == 0 and path.stat().st_mtime_ns == before
    assert s._read(path.parent, D, "close", False)[0]["input_by"] == "USER"
    path.write_text("外部修改")
    with pytest.raises(ValueError):
        s._read(path.parent, D, "close", False)


def test_multiple_days_keep_partial_separate(batch):
    r = s.run(D, count=2, actor="USER", **batch)
    assert r["status"] == "partial"
    assert [b["date"] for b in r["days"]] == [P, D]
    assert r["days"][1]["status"] == "complete"
    assert "逐日对比" in Path(r["path"]).read_text()


@pytest.mark.parametrize(
    "args",
    [
        ["--date", D, "--save"],
        ["--date", D, "--input-by", "USER"],
        ["--live"],
        ["--live", "--slot", "1430", "--days", "2"],
        ["--date", D, "--slot", "1455"],
        ["--date", D, "--push"],
        ["--date", D, "--days", "0"],
        ["--date", D, "--days", "61"],
        ["--date", D, "--save", "--input-by", "launchd"],
        ["--date", D, "--slot", "1030", "--days", "2"],
    ],
)
def test_cli_fails_closed(args, monkeypatch):
    monkeypatch.setattr(cli, "shanghai_now", lambda: clock("15:30", "2026-11-25"))
    monkeypatch.setattr(cli.service, "run", lambda *_a, **_kw: pytest.fail("参数校验须在执行前完成"))
    with pytest.raises(SystemExit) as exc:
        cli.main(args)
    assert exc.value.code == 2


def test_cli_does_not_echo_provider_messages(monkeypatch, capsys):
    def fail(*_args, **_kwargs):
        raise RuntimeError("上游凭据")

    monkeypatch.setattr(cli.service, "run", fail)
    assert cli.main(["--date", "2020-01-01", "--json"]) == 2
    assert json.loads(capsys.readouterr().out) == {"status": "source_failed", "error_type": "RuntimeError"}
