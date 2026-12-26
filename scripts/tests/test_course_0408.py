"""离线归档接入与分流，全部使用合成行情。"""

import hashlib
import io
import json
from datetime import date, timedelta

import pandas as pd
import pytest
from services import course_0408 as service
from services.course_0408_rules import Gap

DAYS = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(26)]
DAY = DAYS[-1]
CODE = "600000.SH"


def test_st_must_use_full_list():
    frame = pd.DataFrame([{"ts_code": CODE, "code": CODE, "trade_date": "20260126"}])
    sample = {"count": 2, "stocks": [{"code": CODE}]}
    with pytest.raises(Gap):
        service.st_codes(frame, DAY, sample)
    sample["count"] = 1
    assert service.st_codes(frame, DAY, sample) == {CODE}
    with pytest.raises(Gap):
        service.st_codes(frame, DAYS[-2], sample)


def test_top30_dedup_and_official_order():
    rows = [
        {
            "code": str(i),
            "rank": i + 1,
            "industry": "甲" if i < 22 else "乙",
            "amount_billion": 50 - i,
        }
        for i in range(30)
    ]
    amounts = {str(i): (50 - i) * 100000 for i in range(30)}
    top = service.concentration(rows, amounts)
    assert top["highest"] == 22 and top["industry"]["甲"] == 22
    with pytest.raises(Gap):
        service.concentration(rows[:29], amounts)
    with pytest.raises(Gap):
        service.concentration(rows, {**amounts, "35": 100000000})
    rows[-1]["code"] = "0"
    with pytest.raises(Gap):
        service.concentration(rows, amounts)


def test_daily_limits_hash_and_date_are_mandatory(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "MIN_ROWS", 1)
    folder = tmp_path / "volume-buildup" / "runs" / DAY
    folder.mkdir(parents=True)
    fp = folder / f"limits-{DAY}.pkl"
    manifest = folder / "report.json"

    def write(date_):
        f = io.BytesIO()
        pd.to_pickle([{"trade_date": date_, "ts_code": CODE, "up_limit": 11, "down_limit": 9}], f)
        fp.write_bytes(f.getvalue())
        sha = hashlib.sha256(f.getvalue()).hexdigest()
        manifest.write_text(json.dumps({"date": DAY, "status": "partial", "source_sha256": {str(fp): sha}}))

    write("20260126")
    result = service.limit_history(tmp_path, [DAY], {}, [])
    assert result[DAY][CODE] == (11, 9)
    for failure in ("wrong_day", "tamper"):
        if failure == "wrong_day":
            write("20260125")
        else:
            fp.write_bytes(b"bad")
        gaps = []
        result = service.limit_history(tmp_path, [DAY], {}, gaps)
        assert not result.get(DAY) and gaps


def test_pattern_gap_is_local_and_no_silent_zero():
    sample = {"code": CODE, "name": "甲", "industry": "行业", "mainline": True}
    rows = [
        {
            "trade_date": d,
            "adj_factor": 1,
            "pre_close": 10,
            "open": 10,
            "close": 10,
            "low": 9,
            "high": 11,
            "vol": 100,
            "pct_chg": 0,
            "amount": 1000,
            "up_limit": 11,
            "down_limit": 9,
        }
        for d in DAYS
    ]
    rows[-1]["vol"] = 200
    rows[-3]["up_limit"] = None
    result = service.patterns([(sample, rows)])
    assert result["weak"]["status"] == "source_failed" and result["weak"]["evaluated"] == 0
    assert result["volume"]["status"] == "complete" and len(result["volume"]["hits"]) == 1
    assert result["string"]["status"] == "complete" and result["string"]["hits"] == []


def test_damaged_window_does_not_disappear_from_denominator():
    sample = {"code": CODE, "name": "甲", "industry": None, "mainline": None}
    result = service.patterns([(sample, [None] * 26)])
    for key in ("weak", "string", "volume"):
        assert result[key]["expected"] == 1 and not result[key]["evaluated"]
        assert result[key]["unknown"] and result[key]["status"] == "source_failed"


def test_archived_list_and_truncated_post_sample():
    frame = [{"ts_code": k, "code": k, "trade_date": "20260126"} for k in (CODE, "600002.SH")]
    assert service.st_codes(frame, DAY, {"count": 2, "stocks": [{"code": CODE}]}) == {CODE, "600002.SH"}


def test_only_verified_same_day_retry_can_supply_bars(tmp_path, monkeypatch):
    run = tmp_path / "tgb-wide-range" / "runs" / DAY
    run.mkdir(parents=True)
    monkeypatch.setattr(service, "MIN_ROWS", 1)

    def seal(where, receipt, successful):
        where.mkdir(exist_ok=True)
        (where / "verification.txt").write_text(f"run_date={DAY}\n" + receipt)
        (where / "report.md").write_text("合成回执")
        if successful:
            (where / "candidates.csv").write_text("code\n")
            pd.to_pickle(
                [{"code": "600001.SH", "ts_code": "600001.SH", "trade_date": "20260126"}],
                where / "stock_st.pkl",
            )
            pd.to_pickle([{"ts_code": CODE, "name": "甲"}], where / "basic.pkl")
            bars = [
                {
                    "trade_date": d,
                    "ts_code": CODE,
                    "close": 10.0,
                    "open": 10.0,
                    "high": 11.0,
                    "low": 9.0,
                    "pre_close": 10.0,
                    "pct_chg": 0.0,
                    "vol": 100.0,
                    "adj_factor": 1.0,
                    "amount": 1000.0,
                }
                for d in DAYS
            ]
            pd.to_pickle(bars, where / "daily.pkl")
        (where / "SHA256SUMS").write_text(
            "".join(
                f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n"
                for p in where.iterdir()
                if p.is_file()
            )
        )

    seal(run, "status=source_failed\n", False)
    success = (
        f"market_date={DAY}\nstatus=partial\nmarket_rows=1\nhistory_calendar_complete=true\n"
        f"verified_at={DAY}T23:10:00+08:00\ncandidates=0\n"
    )
    seal(run / "retry-a", success, True)
    raw = {"stock_st": {"count": 1, "stocks": [{"code": "600001.SH"}]}}
    sources, gaps = {}, []
    names, history, _ = service.load_quotes(tmp_path, DAYS, raw, sources, gaps, 1)
    assert names[CODE] == "甲" and len(history[CODE]) == 26
    assert "source_failed" in sources["attempts"] and "retry-a" in sources["quote_archive"]
    assert any("重试" in g for g in gaps)
    seal(run / "retry-b", success, True)
    with pytest.raises(Gap):
        service.load_quotes(tmp_path, DAYS, raw, {}, [], 1)


def test_conflicting_limit_is_isolated_by_membership(tmp_path, monkeypatch):
    import sqlite3

    conn = sqlite3.connect(":memory:")
    monkeypatch.setattr(service, "rankings", lambda *_: [{"code": k, "name": k} for k in ("甲", "乙")])
    monkeypatch.setattr(
        service, "_stored", lambda raw, name, day: (None, {CODE} if name == "甲" else {"600001.SH"})
    )
    monkeypatch.setattr(service.evidence, "limit_rows", lambda *_: [{"code": "600001.SH"}])
    quotes = {k: {"close": 11, "up_limit": 11, "amount": 4000, "pre_close": 10} for k in (CODE, "600001.SH")}
    main, _, _ = service._mainline(
        conn, tmp_path / "data/reports", DAY, {"limit_cpt_list": {}}, {}, quotes, [], {}
    )
    conn.close()
    a, b = main["themes"]
    assert a["uncertain"] == [CODE] and not a["limits"]
    assert b["limits"] == ["600001.SH"] and not b["uncertain"]
    assert main["status"] == "partial"
