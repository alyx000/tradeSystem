"""周线交接、预览和命令验收，隔离行情与存储。"""

import json
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import pytest
from services.course_0323 import service
from services.course_0323 import weekly as w
from services.course_0323 import weekly_rules as wr
from tools import course_0323 as cli

from .test_course_0323_sources import clock
from .test_course_0323_weekly_rules import daily

D = "2026-12-11"
TH = "2026-12-10"
C = "600001.SH"


@pytest.fixture
def engine(tmp_path, monkeypatch):
    path = tmp_path / "db"
    with closing(sqlite3.connect(path)) as c:
        c.execute("create table trade_calendar(exchange,date,is_open)")
        for i in range(420):
            d = date(2025, 11, 3) + timedelta(days=i)
            c.execute("INSERT INTO trade_calendar VALUES ('SSE',?,?)", (d.isoformat(), int(d.weekday() < 5)))
        c.commit()
    now = lambda: clock("16:30", "2026-12-12")
    monkeypatch.setattr(w, "shanghai_now", now)
    monkeypatch.setattr(cli, "shanghai_now", now)
    monkeypatch.setattr(cli, "_quotes", lambda *_: pytest.fail("禁取实时"))

    def batch(conn, root, weeks):
        day = weeks[-1][-1]
        info = {"name": "<试>", "industry": "通信", "amount_yi": 11, "pct_chg": 1}
        x = wr.signal(daily())
        a = [
            dict(
                info,
                rank=1,
                code=C,
                through_thursday_sha256="same",
                signal=x,
                missing=None,
                ma4={
                    "amount_above": True,
                    "vol_above": True,
                    "amount_cross": False,
                    "vol_cross": False,
                    "reference_breaks": [],
                },
                wave_dates=[day],
            )
        ]
        if day == TH:
            a.append(dict(a[0], rank=2, code="600002.SH"))
        wr.compare(a)
        return {
            "date": day,
            "status": "complete",
            "gaps": [],
            "stocks": a,
            "wave": [{"date": day, "status": "complete", "scope": "legacy", "hits": [C]}],
            "sources": {},
        }

    monkeypatch.setattr(w, "scan", batch)
    return {"db_path": path, "root": tmp_path}


def test_preview_final_and_dropped_are_separate(engine):
    preview = w.run(TH, **engine)["days"][0]
    assert preview["phase"] == "preview" and preview["comparison"] is None
    assert len(preview["summary"]["double"]) == 2
    report = w.run(D, count=2, **engine)
    assert [x["date"] for x in report["days"]] == ["2026-12-04", D]
    current = report["days"][-1]
    assert current["phase"] == "final" and current["comparison"]["kept"] == [C]
    assert current["comparison"]["dropped"] == ["600002.SH"]
    assert not current["comparison"]["lost"]
    assert current["summary"]["wave_double"] == [C]
    assert not (engine["root"] / "course-models").exists()


def test_history_without_thursday_never_means_zero(engine, monkeypatch):
    normal = w.scan

    def scan(conn, root, weeks):
        if weeks[-1][-1] == TH:
            raise FileNotFoundError("敏感参数")
        return normal(conn, root, weeks)

    monkeypatch.setattr(w, "scan", scan)
    x = w.run(D, **engine)["days"][0]
    assert x["status"] == "partial" and x["comparison"]["status"] == "source_failed"
    assert x["summary"]["double"] == [C] and "敏感参数" not in str(x)


def test_revision_blocks_thursday_comparison(engine, monkeypatch):
    normal = w.scan

    def scan(*args):
        result = normal(*args)
        if result["date"] == TH:
            result["stocks"][0]["through_thursday_sha256"] = "before-revision"
        return result

    monkeypatch.setattr(w, "scan", scan)
    c = w.run(D, **engine)["days"][0]["comparison"]
    assert c["changed_history"] == c["unknown"] == [C]
    assert c["new"] == c["kept"] == c["lost"] == []


def test_broken_end_week_keeps_prior_result(engine, monkeypatch):
    normal = w.scan

    def scan(conn, root, weeks):
        if weeks[-1][-1] == D:
            raise ValueError("不对外显示原始异常")
        return normal(conn, root, weeks)

    monkeypatch.setattr(w, "scan", scan)
    out = w.run(D, count=2, **engine)
    assert out["status"] == "partial" and out["days"][0]["status"] == "complete"
    assert out["days"][1]["status"] == "source_failed" and not out["days"][1].get("summary")


def test_same_date_after_close_and_preview_gate(engine, monkeypatch):
    monkeypatch.setattr(w, "shanghai_now", lambda: clock("14:59", D))
    assert w.run(D, live=True, **engine)["status"] == "outside_window"
    monkeypatch.setattr(w, "shanghai_now", lambda: clock("15:05", D))
    assert w.run(D, live=True, **engine)["days"][0]["phase"] == "final"
    with pytest.raises(ValueError):
        w.run(D, live=False, **engine)
    with pytest.raises(ValueError):
        w.run(D, live=True, count=2, **engine)
    with pytest.raises(ValueError):
        w.run(TH, live=True, **engine)


def test_archive_cli_verified_and_escaped(engine, monkeypatch, capsys):
    actual = w.run
    monkeypatch.setattr(w, "run", lambda *a, **kw: actual(*a, **kw, **engine))
    args = ["--date", D, "--slot", "weekly", "--weeks", "2", "--save", "--input-by", "USER", "--json"]
    assert cli.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    p = Path(result["path"])
    body = p.read_text()
    assert "周线" in body and "&lt;试&gt;" in body and "<试>" not in body
    assert "weekly-2" in str(p) and "replay" in str(p)
    report, sha = service._read(p.parent, D, "weekly", False)
    assert report["input_by"] == "USER" and p.parent.name == sha
    before = p.stat().st_mtime_ns
    assert cli.main(args) == 0 and p.stat().st_mtime_ns == before
    capsys.readouterr()
    p.write_text("损坏")
    assert cli.main(args) == 2 and p.read_text() == "损坏"
    assert json.loads(capsys.readouterr().out)["status"] == "source_failed"


@pytest.mark.parametrize(
    "args",
    [
        ["--date", D, "--weeks", "2"],
        ["--date", D, "--slot", "weekly", "--days", "4"],
        ["--date", D, "--slot", "weekly", "--weeks", "0"],
        ["--date", D, "--slot", "weekly", "--weeks", "13"],
        ["--live", "--slot", "weekly", "--weeks", "2"],
    ],
)
def test_cli_boundaries(args):
    with pytest.raises(SystemExit):
        cli.main(args)


def test_fixed_close_only_is_not_retention(tmp_path, monkeypatch):
    at = {"items": {C: {"amount_above": False}, "600002.SH": {"amount_above": True}}, "status": "complete"}

    def read(folder, day, slot, live, *, actor):
        assert (day, slot, live, actor) == (D, "1450", True, "USER")
        return {"days": [{"wave": at}]}, "verified"

    monkeypatch.setattr(service, "_read", read)
    part = {
        "items": {C: {}, "600002.SH": {}},
        "changes": {"amount_above": {"hits": [C, "600002.SH"]}},
        "status": "complete",
        "scope": "frozen",
        "gaps": [],
        "parents": [{"slot": "1455", "sha256": "later"}],
    }
    missing = w._retention(tmp_path, D, part)
    assert missing["status"] == "partial" and missing["hits"] is None
    part["parents"].insert(0, {"slot": "1450", "sha256": "verified"})
    kept = w._retention(tmp_path, D, part)
    assert kept["hits"] == ["600002.SH"] and kept["close_hits"] == [C, "600002.SH"]
    part["parents"][0]["sha256"] = "other"
    assert w._retention(tmp_path, D, part)["hits"] is None


def test_no_wave_or_no_price_not_zero(engine):
    from services.course_0323.weekly_report import render, text_report

    r = w.run(D, count=2, **engine)
    d = r["days"][-1]
    d["wave"][0].update(status="source_failed", hits=None)
    d["stocks"][0].update(wave_dates=[], ma4=None)
    d["summary"] = w.summarize(d["stocks"], d["wave"])
    for content in (text_report(r), render(r)):
        assert "周内 14:50 保留交集 待核" in content
        assert "双均额交集 待核" in content
    assert "其中周内二波交集<b>1 / 1" in render(r)
    d["wave"].append({"scope": "legacy", "status": "complete", "hits": [C], "date": TH})
    d["stocks"][0]["wave_dates"] = [TH]
    d["summary"] = w.summarize(d["stocks"], d["wave"])
    assert "保留交集 1 只（完整 1/2 天）" in render(r)
    assert "其中周内二波交集<b>1 / 1" in render(r)


def test_actual_daily_and_weekly_join_and_prior_price_conflict(tmp_path, monkeypatch):
    from services.course_0323 import rules, sources

    from .test_course_0323_sources import legacy, market_archive
    from .test_course_0323_weekly_sources import save

    monkeypatch.setattr(rules, "MIN_ROWS", 100)
    monkeypatch.setattr(sources, "shanghai_now", lambda: clock("22:00", D))
    raw = daily()
    dates = [r["trade_date"] for r in raw]
    weeks = [dates[j : j + 2] for j in range(0, len(raw), 2)]
    codes = [f"{600001 + i}.SH" for i in range(98)] + ["000001.SZ", "920001.BJ"]
    mapping = {c: {"name": "某股", "sw_l2": "行业"} for c in codes}
    combined = []
    for r in raw:
        rows = [{**r, "ts_code": code, "adj_factor": 1.0, "pct_chg": 0, "pre_close": 8} for code in codes]
        combined.extend(rows)
        if r["trade_date"] in dates[-15:]:
            folder = market_archive(tmp_path, r["trade_date"], rows, mapping)
            legacy(tmp_path, r["trade_date"])
    meta = json.loads((folder / "report.json").read_text())
    # 三个局部问题分别覆盖末日窗口、周初窗口最早一根以及异常高低价。
    next(r for r in combined if r["ts_code"] == C and r["trade_date"] == dates[-4])["vol"] += 1
    next(r for r in combined if r["ts_code"] == codes[1] and r["trade_date"] == dates[-15])["amount"] += 3
    next(r for r in combined if r["ts_code"] == codes[2] and r["trade_date"] == dates[-22])["high"] = 6
    save(tmp_path, combined, dates[-1])
    p = folder / "report.json"
    enriched = json.loads(p.read_text())
    enriched["source_receipts"] = meta["source_receipts"]
    enriched["source_sha256"].update(meta["source_sha256"])
    p.write_text(json.dumps(enriched))
    result = w.scan(None, tmp_path, weeks)
    row = next(x for x in result["stocks"] if x["code"] == C)
    assert result["status"] == "partial" and row["signal"] is None and "量价冲突" in row["missing"]
    assert row["ma4"] is not None
    early = next(x for x in result["stocks"] if x["code"] == codes[1])
    bad = next(x for x in result["stocks"] if x["code"] == codes[2])
    assert early["signal"] is None and dates[-15] in early["missing"]
    assert bad["signal"] is None and "量价" in bad["missing"]
    assert sum(bool(x["signal"]) for x in result["stocks"]) == 97
    assert [x["hits"] for x in result["wave"]] == [[], []]
