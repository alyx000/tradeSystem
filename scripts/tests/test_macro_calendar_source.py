from datetime import datetime
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest
import requests

from providers.macro_calendar_source import fetch_calendar_range


def _item(day="2026-09-08", **kwargs):
    return {"id": 1, "title": "美国 CPI", "country": "美国", "importance": 3,
            "public_date": int(datetime.fromisoformat(day + "T20:30:00").replace(tzinfo=ZoneInfo("Asia/Shanghai")).timestamp()), **kwargs}


def _response(items, **kwargs):
    response = Mock()
    response.json.return_value = {"code": 20000, "data": {"items": items, **kwargs}}
    return response


def test_date_timezone_provenance_and_verified_empty():
    session = Mock()
    session.get.side_effect = [_response([_item()]), _response([])]
    data = fetch_calendar_range("2026-09-08", "2026-09-09", session=session)
    assert data["receipt"]["status"] == "complete"
    assert data["receipt"]["covered_dates"] == ["2026-09-08", "2026-09-09"]
    assert data["events"][0]["time"] == "20:30"
    assert data["events"][0]["fetched_at"] == data["receipt"]["fetched_at"]
    assert data["events"][0]["source_id"] == "1"


@pytest.mark.parametrize("response", [
    _response([_item("2026-09-10")]),
    _response([_item(), _item()]),
    _response([], has_more=True),
    _response([], total=2),
    _response([{"title": "bad"}]),
])
def test_invalid_day_not_verified_empty(response):
    session = Mock()
    session.get.return_value = response
    data = fetch_calendar_range("2026-09-08", "2026-09-08", session=session)
    assert data["receipt"]["status"] == "source_failed"
    assert data["receipt"]["covered_dates"] == []
    assert data["events"] == []
    assert session.get.call_count == 2


def test_one_failed_day_preserves_other_day_but_marks_gap():
    session = Mock()
    session.get.side_effect = [_response([_item()]), requests.Timeout(), requests.Timeout()]
    data = fetch_calendar_range("2026-09-08", "2026-09-09", session=session)
    assert data["receipt"]["status"] == "partial"
    assert data["receipt"]["covered_dates"] == ["2026-09-08"]
    assert len(data["events"]) == 1
    assert "attempts=2" in data["receipt"]["errors"][0]


def test_range_is_bounded():
    with pytest.raises(ValueError):
        fetch_calendar_range("2026-09-08", "2026-11-08", session=Mock())


def test_two_same_title_events_keep_distinct_storage_keys():
    session = Mock()
    first = _item()
    second = {**first, "id": 2, "public_date": first["public_date"] + 3600}
    session.get.return_value = _response([first, second])
    result = fetch_calendar_range("2026-09-08", "2026-09-08", session=session)
    assert len({e["event"] for e in result["events"]}) == 2
    assert result["events"][0]["event"] == "美国 CPI"
    assert "21:30" in result["events"][1]["event"]
