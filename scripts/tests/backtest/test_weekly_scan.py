"""手动扫描复用原模型，不写信号库，不把未计算解释成零命中。"""

from backtest.data.calendar import local
from backtest.strategies import derived, selection
from backtest.strategies.post_sources import Archive, Item

from .conftest import A, B, DAYS
from .test_cli import cli


def test_cli_missing_history_is_not_a_zero(source):
    db = source / "data/trade.db"
    before = db.read_bytes()
    files = set(source.rglob("*"))
    result = cli("weekly-dip", "--date", DAYS[-1], "--source-root", str(source), expect=3)
    assert result["status"] == "source_failed" and result["local_only"]
    assert [r["stage"] for r in result["batches"]] == ["weekly-closed", "weekly-forming"]
    assert all(r["reason"] and r["matches"] is None for r in result["batches"])
    assert db.read_bytes() == before and set(source.rglob("*")) == files


def test_cli_rejects_invalid_date_and_push():
    for args in ([], ["--date", "2026-02-29"], ["--date", DAYS[-1], "--push"]):
        assert cli("weekly-dip", *args, expect=2)["status"] == "error"


def test_separate_weeks_and_point_in_time_risk(source, monkeypatch):
    from backtest.weekly_scan import scan

    def fixture(m, day):
        assert m.db.execute("PRAGMA query_only").fetchone()[0] == 1
        at = local(day, "20:00")
        return {
            stage: Archive(
                "recomputed", "weekly", "complete", at, items,
                {"source_at": at.isoformat(), "universe": 2, "evaluated": 2, "source_gaps": []},
            )
            for stage, items in (
                ("weekly-closed", [Item(A, "甲", "日线确认", A)]),
                ("weekly-forming", [Item(B, "乙", "日线未确认", B)]),
            )
        }

    monkeypatch.setattr(derived, "_scan_weekly", fixture)
    result = scan(source, DAYS[-1])
    closed, forming = result["batches"]
    assert result["status"] == "partial" and closed["selection_risk"]["status"] != "ok"
    assert closed["matches"][0]["code"] == A and forming["matches"][0]["code"] == B
    assert forming["matches"][0]["reason"] == "日线未确认"
    assert closed["evaluated"] == 2 and closed["universe"] == 2

    class Gate:
        audit = {"excluded": {B.split(".")[0]: {"reason": "风险剔除"}}}

        def excludes(self, code, name):
            return code == B

    monkeypatch.setattr(selection, "gate_at", lambda *_: (Gate(), {"status": "ok"}))
    result = scan(source, DAYS[-1])
    closed, forming = result["batches"]
    assert result["status"] == "complete" and len(closed["matches"]) == 1
    assert forming["matches"] == [] and forming["excluded"] == 1
    assert "excluded" not in forming["selection_risk"]

    def one_failed(m, day):
        batches = fixture(m, day)
        items = batches["weekly-forming"].items
        items.append(items[0])
        return batches

    monkeypatch.setattr(derived, "_scan_weekly", one_failed)
    result = scan(source, DAYS[-1])
    closed, forming = result["batches"]
    assert result["status"] == "partial" and closed["status"] == "complete"
    assert closed["matches"][0]["code"] == A
    assert forming["matches"] is None and forming["status"] == "source_failed"
