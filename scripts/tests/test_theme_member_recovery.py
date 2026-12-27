"""题材成分的两种回包与逐板补缺。全部外部请求使用本地替身。"""
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from analyzers import theme_launch as tl, tracked_theme_members as tracked
from providers import DataResult, TushareProvider, HithinkProvider
from scripts.tests.test_theme_launch import DAY, PREV, THEME, inputs, calc, calendar, save

OTHER = "885002.TI"
NOW = datetime.fromisoformat(DAY + "T20:00:00+08:00")


def dated_provider(monkeypatch, changes=None):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)

    monkeypatch.setattr("providers.tushare_provider.datetime", Clock)
    tp = TushareProvider()
    rows = inputs()["membership"]["themes"][THEME]["rows"]
    for row in rows:
        row.update(trade_date=DAY.replace("-", ""), is_new=None)
    if changes:
        rows[-1].update(changes)

    def query(api, **kw):
        assert api == "ths_member"
        assert kw["trade_date"] == "20261102" and "trade_date" in kw["fields"]
        return pd.DataFrame(rows[kw["offset"]:kw["offset"] + 2])

    tp.pro = SimpleNamespace(query=Mock(side_effect=query))
    return tp


def test_dated_pages_preserve_raw_evidence_and_revalidate(monkeypatch):
    tp = dated_provider(monkeypatch)
    result = tp.get_theme_member_snapshot(DAY, [THEME])
    assert result.success
    block = result.data["themes"][THEME]
    assert block["pages"] == [2, 1, 0] and block["basis"] == "trade_date"
    assert block["rows"][0]["is_new"] is None
    e = inputs()
    e["membership"] = result.data
    assert calc(e)["rows"][0]["member_count"] == 3
    block["rows"][1]["trade_date"] = "20261030"
    assert calc(e)["rows"][0]["counts"] is None
    assert not tp.get_theme_member_snapshot(PREV, [THEME]).success
    assert tp.pro.query.call_count == 3


@pytest.mark.parametrize("change", [
    dict(trade_date=None), dict(trade_date="20261030"), dict(is_new="N"),
    dict(is_new="Y"), dict(is_new="?"), dict(con_code="600000.SH"),
])
def test_unknown_or_conflicting_evidence_rejected(monkeypatch, change):
    result = dated_provider(monkeypatch, change).get_theme_member_snapshot(DAY, [THEME])
    assert not result.success and not result.data["themes"][THEME]["rows"]


def test_diagnose_missing_status_without_exposing_errors(monkeypatch):
    tp = dated_provider(monkeypatch)
    tp.pro.query.return_value = pd.DataFrame([dict(
        ts_code=THEME, con_code="600000.SH", con_name="甲", is_new=None)])
    tp.pro.query.side_effect = None
    res = tp.get_theme_member_snapshot(DAY, [THEME])
    assert not res.success and "is_new" in res.error
    assert "trade_date" in res.data["themes"][THEME]["error"]
    tp.pro.query.side_effect = ValueError("private upstream message")
    res = tp.get_theme_member_snapshot(DAY, [THEME])
    assert not res.success and "private" not in str(res)


def test_invalid_official_member_does_not_silently_shrink_board():
    p = HithinkProvider()
    day = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    p.get_ths_index_constituents_hithink = Mock(return_value=DataResult(
        dict(thscode=THEME, count=2, timestamp=int(datetime.now().timestamp()), items=[dict(thscode="600000.SH", name="甲"),
                                          dict(thscode="?", name="乙")]), "hithink:ths_stock_list"))
    result = p.get_theme_member_snapshot(day, [THEME])
    assert not result.success and result.data["themes"][THEME]["status"] == "source_failed"


def batch(tmp_path, *, bad=False):
    e = inputs()
    e["ranking"]["data"].append(dict(e["ranking"]["data"][0], ts_code=OTHER, name="题材乙", rank=2))
    first = e["membership"]
    first["themes"][OTHER] = dict(status="source_failed", pages=[3], rows=[])
    second = deepcopy(first["themes"][THEME])
    for row in second["rows"]:
        row["ts_code"] = OTHER
    backup = dict(date=PREV if bad else DAY, fetched_at=DAY + "T20:02:00+08:00", themes={OTHER: second})
    reg = SimpleNamespace(call=Mock(return_value=DataResult(first, tl.SOURCE)),
                          call_specific=Mock(return_value=DataResult(backup, tl.HITHINK_SOURCE)))
    raw = dict(date=DAY, limit_cpt_list=e["ranking"], limit_up=e["limit_up"], indices=e["indices"])
    save(tmp_path, PREV, dict(limit_up=e["previous_limit_up"]))
    output = tl.collect(reg, DAY, raw, daily_dir=tmp_path, db_path=calendar(tmp_path), now=NOW)
    reg.call_specific.assert_called_once_with("hithink", "get_theme_member_snapshot", DAY, [OTHER])
    assert first["themes"][OTHER]["status"] == "source_failed"
    return output


def test_partial_receipt_fills_only_missing_and_traces_actual_sources(tmp_path):
    block = batch(tmp_path)
    assert [r["member_count"] for r in block["rows"]] == [3, 3]
    assert tl.validate(block, DAY) == block
    ev = block["evidence"]
    assert ev["membership_source"] == "mixed"
    assert ev["membership"]["fetched_at"] == DAY + "T20:02:00+08:00"
    for code, source in ((THEME, tl.SOURCE), (OTHER, tl.HITHINK_SOURCE)):
        receipt, members = tracked._stored({"theme_launch": block}, code, DAY, True)
        assert receipt["source"] == source and len(members) == 3
    del ev["membership"]["themes"][OTHER]["source"]
    assert tl.validate(block, DAY)["status"] == "source_failed"
    assert not tracked._stored({"theme_launch": block}, OTHER, DAY)[1]


def test_failed_recovery_preserves_first_and_never_publishes_zero(tmp_path):
    block = batch(tmp_path, bad=True)
    assert block["status"] == "partial"
    assert block["rows"][0]["counts"]["10+20"] == 3
    assert block["rows"][1]["counts"] is None


@pytest.mark.parametrize("fields", [
    dict(timestamp=int(NOW.timestamp()) - 86400), dict(timestamp=None),
    dict(thscode=OTHER), dict(total=2), dict(count=0),
])
def test_reject_stale_or_conflicting_hithink_envelope(monkeypatch, fields):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)
    monkeypatch.setattr("providers.hithink_provider.datetime", Clock)
    h = HithinkProvider()
    data = dict(timestamp=int(NOW.timestamp()) * 1000, item=[{"thscode": "600000.SH", "name": "甲"}])
    h._get = Mock(return_value=(data, {}))
    valid = h.get_theme_member_snapshot(DAY, [THEME])
    assert valid.success and tl._members(valid.data, THEME, DAY) == {"600000.SH": "甲"}
    valid.data["themes"][THEME]["response_timestamp"] = 0
    with pytest.raises(ValueError):
        tl._members(valid.data, THEME, DAY)
    data.update(fields)
    assert not h.get_theme_member_snapshot(DAY, [THEME]).success


def test_single_source_rejects_overridden_item_time_and_mixed_source_forgery(tmp_path):
    block = batch(tmp_path)
    receipt, _ = tracked._stored({"theme_launch": block}, OTHER, DAY, True)
    receipt["themes"][OTHER]["fetched_at"] = DAY + "T19:00:00+08:00"
    with pytest.raises(ValueError):
        tl.member_sources(receipt["source"], receipt)
    ev = block["evidence"]
    ev["membership_source"] = tl.SOURCE
    assert tl.validate(block, DAY)["status"] == "source_failed"


def test_both_sources_failed_keeps_sanitized_cause_and_identifiers(tmp_path):
    e = inputs()
    failed = DataResult(None, "registry", error="is_new 缺失 trade_date 不可用 private-message 同花顺应答日期未核验")
    reg = SimpleNamespace(call=Mock(return_value=failed))
    raw = dict(date=DAY, limit_cpt_list=e["ranking"])
    out = tl.collect(reg, DAY, raw, daily_dir=tmp_path, db_path=calendar(tmp_path), now=NOW)
    assert tl.validate(out, DAY) == out and out["status"] == "source_failed"
    assert all(word in out["gaps"][0] for word in (THEME, "is_new", "trade_date", "同花顺应答日期未核验"))
    assert "private-message" not in str(out)
