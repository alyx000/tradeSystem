"""Offline tests for the independent 避雷啦 archive."""
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "automations"))
import kaipanla_risk as risk

FIRST = "2026-12-14"
DATA = "2026-12-14|新加入预警|甲|000001|\n2026-12-11|新移除预警|乙||ST\n"


def book(tmp_path, day="2026-12-11", reason="审计风险"):
    wb = Workbook()
    ws = wb.active
    ws.append(["开盘啦——避雷啦潜在风险股票" + day.replace("-", ".")])
    ws.append(["股票名称", "股票代码", "预警类别", "细分类别"])
    ws.append(["丙", "000003", "ST预警", reason])
    ws.append(["丙", "000003", "退市预警", "价格风险"])
    file = tmp_path / f"预警{day.replace('-', '.')}.xlsx"
    wb.save(file)
    return file


def record(root, text=DATA, fact=FIRST, source="2026-12-11", xlsx=None, **kwargs):
    kwargs.setdefault("counts", "2026-12-14:1/0,2026-12-11:0/1" if text == DATA else "2026-12-14:1/0")
    return risk.record(root, fact, fact + "T21:05:00+08:00", source, text, "test", xlsx, **kwargs)


def test_baseline_and_no_change_then_weekend_catchup(tmp_path):
    root = tmp_path / "risk"
    base = record(root, xlsx=book(tmp_path))
    assert base["risk_rows"] == "2" and base["stocks"] == "1"
    assert base["added"] == "1" and base["removed"] == "0"
    assert len(risk.read(root / FIRST / "events.csv")) == 1
    old_hash = risk.digest(root / FIRST / "artifact-sha256.txt")
    assert record(root, xlsx=book(tmp_path)) == base
    anchor = "2026-12-14|新加入预警|甲||\n"
    r = record(root, anchor, "2026-12-15")
    assert r["added"] == r["removed"] == "0"
    assert not (root / "2026-12-15" / "source.xlsx").exists()
    assert r["snapshot_day"] == FIRST
    new = "2026-12-20|新移除预警|甲||\n2026-12-19|新加入预警|乙||\n"
    record(root, new, "2026-12-21", partial=True)
    assert not (root / "2026-12-21").exists()
    r = record(root, anchor, "2026-12-21", counts="2026-12-20:0/1,2026-12-19:1/0,2026-12-14:1/0")
    assert r["added"] == r["removed"] == "1"
    assert risk.digest(root / FIRST / "artifact-sha256.txt") == old_hash


def test_source_refresh_keeps_distinct_reasons(tmp_path):
    root = tmp_path / "risk"
    record(root, xlsx=book(tmp_path))
    new = book(tmp_path, "2026-12-15", "信息披露")
    r = record(root, DATA.splitlines()[0], "2026-12-15", "2026-12-15", new)
    assert r["source_date"] == "2026-12-15"
    assert [v["action"] for v in risk.read(root / "2026-12-15" / "changes.csv")] == ["新增", "移除"]
    assert r["added"] == r["removed"] == "0"


@pytest.mark.parametrize("raw", ["", "2026-12-15|新加入预警|甲||", "2026-12-14|新加入预警|乙||",
                                 "2026-12-16|新加入预警|甲||", "2026-12-14|新加入预警|甲|000002|"])
def test_missing_or_invalid_overlap_blocks_archive(tmp_path, raw):
    root = tmp_path / "risk"
    record(root, xlsx=book(tmp_path))
    with pytest.raises(ValueError):
        record(root, raw, "2026-12-15")
    assert not (root / "2026-12-15").exists()


def test_wrong_source_day_and_tampering_fail_closed(tmp_path):
    root = tmp_path / "risk"
    xlsx = book(tmp_path)
    with pytest.raises(ValueError):
        record(root, source="2026-12-14", xlsx=xlsx)
    record(root, xlsx=xlsx)
    (root / FIRST / "risks.csv").write_text("corrupt")
    with pytest.raises(ValueError, match="哈希"):
        record(root, DATA, "2026-12-15")


def test_partial_cannot_confirm_itself_or_mix_source_versions(tmp_path):
    root = tmp_path / "risk"
    record(root, xlsx=book(tmp_path))
    record(root, DATA.splitlines()[0], "2026-12-15", partial=True)
    with pytest.raises(ValueError, match="空输入"):
        record(root, "", "2026-12-15")
    with pytest.raises(ValueError, match="重叠|覆盖"):
        record(root, "2026-12-15|新加入预警|丁||", "2026-12-15", "2026-12-15",
               book(tmp_path, "2026-12-15"), counts="2026-12-15:1/0")
    with pytest.raises(ValueError, match="清点"):
        record(root, DATA.splitlines()[0], "2026-12-15", counts="2026-12-14:2/0")


def test_same_code_new_name_and_same_day_first_export(tmp_path):
    root = tmp_path / "risk"
    today = book(tmp_path, FIRST)
    r = record(root, DATA.splitlines()[0], source=FIRST, xlsx=today)
    assert r["added"] == "1"
    r = record(root, "2026-12-14|新加入预警|甲改名|000001|", "2026-12-15", FIRST)
    assert r["added"] == r["removed"] == "0"


def test_selection_reads_only_sealed_observed_versions(tmp_path):
    from services.selection_warnings import warnings_as_of
    root = tmp_path / "risk"
    record(root, xlsx=book(tmp_path))
    def check(when):
        return warnings_as_of(root, risk.shanghai(when + "+08:00"))
    assert not check("2026-12-14T20:15:00")[0]
    active, status = check("2026-12-14T21:06:00")
    assert status["status"] == "complete" and set(active) == {"000001", "000003"}
    assert {x["category"] for x in active["000003"]} == {"ST预警","退市预警"}
    record(root, "2026-12-15|新移除预警|甲|000001|\n" + DATA.splitlines()[0],
           "2026-12-15", counts="2026-12-15:0/1,2026-12-14:1/0")
    assert "000001" in check("2026-12-15T09:35:00")[0]
    assert set(check("2026-12-15T21:06:00")[0]) == {"000003"}
    (root / "2026-12-15/events.csv").write_text("bad")
    restored, status = check("2026-12-15T21:07:00")
    assert restored == active and status["status"] == "partial"


def test_version_replaces_warnings_and_uncoded_removal_is_not_guessed(tmp_path):
    from services.selection_warnings import warnings_as_of
    root = tmp_path / "risk"
    record(root, xlsx=book(tmp_path))
    record(root, "2026-12-15|新移除预警|丙||\n" + DATA.splitlines()[0],
           "2026-12-15", counts="2026-12-15:0/1,2026-12-14:1/0")
    active, status = warnings_as_of(root, risk.shanghai("2026-12-15T22:00:00+08:00"))
    assert "000003" in active and status["status"] == "partial"
    record(root, "2026-12-15|新移除预警|丙||", "2026-12-16", "2026-12-16",
           book(tmp_path, "2026-12-16", "新版本"), counts="2026-12-15:0/1")
    latest, status = warnings_as_of(root, risk.shanghai("2026-12-16T22:00:00+08:00"))
    assert set(latest) == {"000003"} and any(x["reason"]=="新版本" for x in latest["000003"])


def test_local_gate_works_without_announcements_and_removal_does_not_clear_history(tmp_path,monkeypatch):
    import json
    from services import selection_risk as gate
    from services.selection_disclosures import HISTORY, RECENT
    from tools.selection_risk import report

    path = tmp_path / "selection-risk/disclosures.json"
    monkeypatch.setattr(gate, "PATH", path)
    root = tmp_path / "kaipanla-daily/risk"
    day="2026-01-12"
    text="2026-01-12|新加入预警|甲|000001|\n2026-01-11|新移除预警|乙||ST"
    record(root, text, day, "2026-01-11", book(tmp_path,"2026-01-11"),counts="2026-01-12:1/0,2026-01-11:0/1")
    no_cninfo = gate.SelectionRisk(day)
    assert no_cninfo.audit["status"] == "partial"
    assert no_cninfo.excludes("000003.SZ") and no_cninfo.excludes("000001")
    assert "审计风险" in report(no_cninfo)
    record(root, "2026-01-13|新移除预警|甲|000001|\n" + text.splitlines()[0], "2026-01-13", "2026-01-11",
           counts="2026-01-13:0/1,2026-01-12:1/0")
    path.parent.mkdir()
    path.write_text(json.dumps({"events":[{"code":"000001","time":"2020-01-01T12:00:00+08:00","id":"123",
                               "title":"关于控股股东被立案调查"}],"checked_at":"2026-01-13T20:00:00+08:00",
                               "errors":{},"through":dict.fromkeys(HISTORY+RECENT,"2026-01-13")}))
    merged = gate.SelectionRisk("2026-01-13")
    assert merged.excludes("000001.SZ") and "000001" not in merged.warnings
    assert merged.blocked["000001"]["reason"]=="历史立案"


@pytest.mark.parametrize("initial_code", ["000001", ""])
def test_same_day_addition_and_later_identity_survive_empty_delta(tmp_path, initial_code):
    from services.selection_warnings import warnings_as_of
    root = tmp_path / "risk"
    record(root, f"{FIRST}|新加入预警|甲|{initial_code}|", source=FIRST, xlsx=book(tmp_path, FIRST))
    record(root, f"{FIRST}|新加入预警|甲|000001|", "2026-12-15", FIRST)
    rows, info = warnings_as_of(root, risk.shanghai("2026-12-15T22:00:00+08:00"))
    assert info["status"] == "complete"
    assert set(rows) == {"000001", "000003"}
