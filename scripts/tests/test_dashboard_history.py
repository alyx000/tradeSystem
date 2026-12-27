"""看板交易日窗口、事前确认及非重叠样本。"""
from datetime import date,timedelta
import sqlite3
import json

import pytest
from db.connection import get_readonly_connection
from services.trade_dashboard import sources, market, timeline

CODE, FULL = "600001", "600001.SH"
BASE, FIRST = "2025-06-06", "2025-06-09"


@pytest.mark.parametrize("day,start", [
    ("2025-01-09", "2024-12-10"), ("2024-03-31", "2024-03-01"),
    ("2025-03-31", "2025-03-01"), ("2025-05-19", "2025-04-20"),
])
def test_date_window(day, start):
    assert sources.month_start(day) == start


def test_closed_day_requires_continuous_sse_calendar(tmp_path):
    path = tmp_path / "synthetic.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE trade_calendar(date TEXT, is_open INT, exchange TEXT)")
    for i in range(81):
        d = date(2025, 5, 1) + timedelta(days=i)
        db.execute("INSERT INTO trade_calendar VALUES (?,?,?)", (d.isoformat(), int(d.weekday() < 5), "SSE"))
    db.commit()
    ro = get_readonly_connection(path)
    weekend = sources.resolve_window(ro, path, "2025-06-22")
    assert (weekend.fact, weekend.start, weekend.base) == ("2025-06-20", "2025-05-21", "2025-05-20")
    assert weekend.following == "2025-06-23"
    with pytest.raises(sqlite3.OperationalError):
        ro.execute("DELETE FROM trade_calendar")
    db.execute("UPDATE trade_calendar SET exchange='SZSE' WHERE date='2025-06-02'")
    db.commit()
    with pytest.raises(ValueError):
        sources.resolve_window(ro, path, "2025-06-22")
    db.close()
    ro.close()


def test_confirmation_uses_subject_fields_and_cutoff_utc():
    class Conn:
        def execute(self, *args):
            early, cutoff = FIRST+" 01:14:59", FIRST+" 01:15:00"
            items = [dict(subject_type="stock", subject_code=FULL, trigger_conditions=["放量"], invalidations=["量缩"]),
                     dict(subject_type="sector", subject_code=FULL)]
            p = dict(status="confirmed", confirmed_by="user", created_at=early, updated_at=early,
                     watch_items_json=json.dumps(items))
            return [dict(p, plan_id="original"), dict(p, plan_id="revised", updated_at=cutoff),
                    dict(p, plan_id="late", created_at=cutoff), dict(p, plan_id="draft", status="draft"),
                    dict(p, plan_id="anonymous", confirmed_by=""), dict(p, plan_id="broken", watch_items_json="{}")]

    rows = timeline.plans(Conn(), FIRST)
    assert [r["eligible"] for r in rows] == [True, False, False, False, False, False]
    assert [v["code"] for v in rows[0]["items"]] == [CODE, None]
    assert rows[0]["items"][0]["trigger"] == "放量"


def history_fixture():
    days = [(date(2025, 1, 1)+timedelta(days=i)).isoformat() for i in range(55)]
    rows = {d:dict(day=d, timely=True, close=100+i, sh=1, sz=2, flow=3, breadth=45, up=52, height=3)
            for i,d in enumerate(days)}
    return days, rows


def test_history_no_overlap_and_no_reselection_for_missing_feedback():
    days, rows = history_fixture()
    result = market.analogues(days, rows)
    assert result["valid"] == len(days)-8 and len(result["selected"]) == 6
    blocks = {len(days)-1, len(days)-2}
    picked = [v["day"] for v in result["selected"]]
    for d in picked:
        i = days.index(d)
        segment = set(range(i-1, i+6))
        assert not blocks & segment
        blocks |= segment
    assert sum(result["discarded"].values()) + len(picked) == result["total"]
    first = days.index(picked[0])
    rows[days[first+3]]["close"] = None
    rows[days[first+5]]["close"] = 25
    alternate = market.analogues(days, rows)
    assert [x["day"] for x in alternate["selected"]] == picked
    assert alternate["stats"][1]["n"] == 5
    assert alternate["selected"][0]["weakest"] is None
    assert alternate["selected"][0]["path"][5] < -70
    rows[days[-2]]["timely"] = False
    assert not market.analogues(days, rows)["selected"]


def test_history_rejects_missing_features_or_stale_indices():
    days, rows = history_fixture()
    rows[days[1]]["breadth"] = None
    rows[days[2]]["sh"] = 20
    rows[days[3]]["timely"] = False
    result = market.analogues(days, rows)
    assert result["selected"][0]["day"] == days[5]
    assert result["discarded"]["距离超过 1"] == 1
    row = dict(close=3500, code="000001.SH", _source="tushare:index_daily", trade_date=BASE)
    raw = dict(indices=dict(shanghai=row))
    assert not market._index(raw, "shanghai", "000001.SH", FIRST, {})
    assert market._index(raw, "shanghai", "000001.SH", BASE, {})["close"] == 3500
