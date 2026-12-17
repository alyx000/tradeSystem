"""Selection time must not vary between preparing a report and sending it."""

from datetime import datetime, timedelta
from unittest.mock import Mock

import pandas as pd

from services import selection_risk
from tools import volume_buildup_recent as recent
from tools.volume_buildup import stage_c


def test_same_day_repeat_binds_cutoff_but_still_rechecks_sources(monkeypatch, tmp_path):
    class Clock(datetime):
        tick = datetime(2026, 12, 17, 21, 36, tzinfo=selection_risk.TZ)

        @classmethod
        def now(cls, tz=None):
            return cls.tick.astimezone(tz)

    monkeypatch.setattr(selection_risk, "datetime", Clock)
    monkeypatch.setattr(selection_risk, "PATH", tmp_path / "risk" / "empty.json")
    warnings = Mock(return_value=({}, {"status": "complete"}))
    monkeypatch.setattr(selection_risk, "warnings_as_of", warnings)
    day, code = "2026-12-17", "600001.SH"
    df = pd.DataFrame([dict(ts_code=code, trade_date=day, close=10.)])

    def build():
        report = dict(date=day, rows=[dict(code=code, current_stages=["A"], current_status="今日命中")],
                      counts=dict(union_observed=1))
        return recent.final_universe(report, df, {(day, code): 9.})

    first = build()
    Clock.tick += timedelta(seconds=51, microseconds=123)
    second = build()
    assert recent.encode(first) == recent.encode(second)
    assert first["selection_risk"]["selection_cutoff"] == day + "T21:35:00+08:00"
    assert first["counts"]["current_A"] == 1
    warnings.return_value = ({"600001": ["risk"]}, {"status": "complete"})
    changed = build()
    assert changed["counts"]["current_A"] == 0
    assert recent.encode(changed) != recent.encode(first)


def test_c_uses_each_observation_date_and_the_same_clock(monkeypatch):
    risk = Mock()
    risk.return_value.excludes.return_value = False
    monkeypatch.setattr(selection_risk, "SelectionRisk", risk)
    for day in ("2026-12-16", "2026-12-17"):
        code = "600001.SH"
        row = {key: 10. for key in stage_c.FIELDS}
        df = pd.DataFrame([dict(row, ts_code=code, trade_date=day)])
        limits = {day: [dict(ts_code=code, trade_date=day, up_limit=10., down_limit=9.)]}
        stage_c.scan_day([day], df, [{"code": code}], limits)
        risk.assert_called_with(day, cutoff="21:35:00")


def test_removed_warning_does_not_restore_earlier_ab_hits(monkeypatch):
    first, second = "2026-12-15", "2026-12-16"
    code = "600001.SH"
    def warnings(root, until):
        assert until.strftime("%H:%M:%S") == "21:35:00"
        active = {"600001": [{"category": "ST预警"}]} if str(until.date()) == first else {}
        return active, {"status": "complete"}

    monkeypatch.setattr(selection_risk, "warnings_as_of", warnings)
    original = [{"code": code, "stage": s, "name": "甲"} for s in ("A", "B")]
    earlier = recent.filter_prior_hits(first, {"candidates": original})
    later = recent.filter_prior_hits(second, {"candidates": original})
    assert earlier["candidates"] == []
    assert "600001" in earlier["prior_risk"]["excluded"]
    assert later["candidates"] == original and len(original) == 2
