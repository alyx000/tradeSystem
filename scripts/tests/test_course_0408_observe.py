"""回放只使用真实时槽。"""

from datetime import datetime

import pytest
from services import course_0408_observe as observe
from services.intraday_events.evidence import digest
from services.intraday_events.limit_down_book import _write

DAY = "2026-12-11"
PREVIOUS = "2026-12-10"
CODE = "600000.SH"
SEED = {
    "code": CODE,
    "name": "样本",
    "close": 10,
    "high": 11,
    "low": 9,
    "vol": 100,
    "factor": 1,
    "preferred": True,
}
NOW = datetime.fromisoformat(DAY + "T21:00:00+08:00")


def write_slots(root, tamper=None):
    folder = root / "course-opening-auction" / "live" / DAY
    folder.mkdir(parents=True)
    sel = {
        "trade_date": DAY,
        "as_of_date": PREVIOUS,
        "cutoff_at": DAY + "T09:15:00+08:00",
        "members": [{"code": CODE}],
    }
    sel["sha256"] = digest(sel)
    _write(folder / "selection.json", {"trade_date": DAY, "selection": sel})
    for slot, price in zip(observe.SLOTS, (10.6, 9.6, 9.7, 10.3)):
        t = slot + ":02"
        point = {
            "time": t,
            "virtual_price": price,
            "matched_lots": 80,
            "unmatched_signed_lots": 4,
        }
        obs = {"received_at": DAY + "T" + slot + ":03+08:00", "points": [point]}
        record = {
            "schema": "auction-process-live-v1",
            "trade_date": DAY,
            "selection_sha256": sel["sha256"],
            "slot": slot,
            "observations": {CODE: obs},
            "status": "complete",
        }
        if slot == "09:21":
            if tamper == "late":
                obs["received_at"] = DAY + "T09:22:02+08:00"
            if tamper == "future":
                point["time"] = "09:21:05"
            if tamper == "roster":
                record["selection_sha256"] = "invalid"
            if tamper == "day":
                record["trade_date"] = PREVIOUS
        _write(folder / (slot.replace(":", "") + ".json"), record)
    return sel


def test_replay_process_only_is_not_open_confirmation(tmp_path):
    write_slots(tmp_path)
    info = observe.review_weak(tmp_path, DAY, PREVIOUS, [SEED], NOW)
    first = info["rows"][0]
    assert first["rising"] is True and first["listed"] is True
    assert first["open"] is None and first["final_am"] is None
    assert info["status"] == "partial" and info["coverage"]["four"] == 1


@pytest.mark.parametrize("reason", ["late", "future", "roster", "day"])
def test_late_mismatched_or_wrong_day_slot_is_unknown(tmp_path, reason):
    write_slots(tmp_path, reason)
    result = observe.review_weak(tmp_path, DAY, PREVIOUS, [SEED], NOW)
    row = result["rows"][0]
    assert row["rising"] is None and "09:21" not in row["slots"]
    assert result["coverage"]["four"] == 0 and result["status"] == "partial"


def test_after_close_fix_never_supplies_auction_time(tmp_path):
    selection = write_slots(tmp_path)
    final = {
        "status": "matched",
        "price": 10.2,
        "volume_shares": 20,
        "amount_cny": 204,
        "trade_date": DAY,
    }
    _write(
        tmp_path / "course-opening-auction" / (DAY + ".json"),
        {
            "schema": "course-opening-auction-v1",
            "status": "partial",
            "trade_date": DAY,
            "captured_at": DAY + "T20:18:00+08:00",
            "selection": selection,
            "observations": {CODE: final},
        },
    )
    a = observe.review_weak(tmp_path, DAY, PREVIOUS, [SEED], NOW)["rows"][0]
    assert a["final_am"] is None and a["final_pm"] == 10.2 and a["open"] is None
    early = datetime.fromisoformat(DAY + "T09:20:05+08:00")
    b = observe.review_weak(tmp_path, DAY, PREVIOUS, [SEED], early)["rows"][0]
    assert b["final_pm"] is None and b["rising"] is None
    assert set(b["slots"]) == {"09:15", "09:20"}


def test_missing_history_is_not_a_confirmed_empty_roster(tmp_path):
    r = observe.review_weak(tmp_path, DAY, PREVIOUS, [SEED], NOW)
    assert r["status"] == "source_failed" and r["rows"][0]["listed"] is None
    assert r["coverage"]["open"] == 0


def test_seed_day_not_spliced_and_corporate_action_is_unknown():
    bar = {
        "open": 10,
        "close": 9.7,
        "vol": 90,
        "pre_close": 10,
        "adj_factor": 1,
        "trade_date": DAY,
    }
    assert observe.follow_price(SEED, bar, DAY)["shrink_yin"] is True
    assert observe.follow_price(SEED, dict(bar, trade_date=PREVIOUS), DAY) is None
    assert observe.follow_price(SEED, dict(bar, adj_factor=2), DAY) is None
    assert observe.follow_price(SEED, None, DAY) is None


def test_missing_sources_mean_uncomputed_not_zero(tmp_path):
    cov = observe.review_weak(tmp_path, DAY, PREVIOUS, [SEED], NOW)["coverage"]
    assert cov["listed"] is None and cov["rising"] is None
    assert cov["roster_known"] == cov["rising_known"] == 0
    parent = {
        "volume": {"status": "complete", "hits": []},
        "string": {"status": "complete", "hits": []},
        "mainline": {"themes": [{"name": "题材", "limits": [CODE]}]},
    }
    result = observe._feedback(parent, {"other": {}}, DAY)["themes"][0]
    assert result["positive"] is None and result["repeated"] is None
    changed = observe._feedback(parent, {CODE: {"close": 10, "pre_close": 10, "up_limit": None}}, DAY)[
        "themes"
    ][0]
    assert changed["positive"] == 0 and changed["repeated"] is None


def test_bad_minute_row_does_not_drop_another_stock(monkeypatch, tmp_path):
    other = "600001.SH"

    def batch(root, day, prior, as_of, stage, slot):
        return {
            CODE: {"minute": {"rows": []}},
            other: {
                "reference_day": prior,
                "price": 12,
                "minute": {"rows": [{"time": day + " " + slot + ":00", "close": 12}]},
            },
        }

    monkeypatch.setattr(observe, "_minute", batch)
    result = observe.review_weak(tmp_path, DAY, PREVIOUS, [SEED, dict(SEED, code=other)], NOW)
    assert result["rows"][0]["price_0935"] is None
    assert result["rows"][1]["price_0940"] == 12
    assert any(CODE in g and "09:35" in g for g in result["gaps"])
    assert result["status"] == "partial"


def test_preselection_cannot_be_seen_before_cutoff(tmp_path):
    write_slots(tmp_path)
    now = datetime.fromisoformat(DAY + "T09:14:59+08:00")
    row = observe.review_weak(tmp_path, DAY, PREVIOUS, [SEED], now)["rows"][0]
    assert row["listed"] is None and not row["slots"]


@pytest.mark.parametrize(
    ("status", "finished", "expected"),
    [("source_failed", "09:32:04", None), ("partial", "10:30:01", None), ("complete", "09:32:04", 10.2)],
)
def test_failed_and_late_auction_finals_are_not_live(tmp_path, status, finished, expected):
    sel = write_slots(tmp_path)
    final = {"status": "matched", "trade_date": DAY, "price": 10.2, "amount_cny": 204, "volume_shares": 20}
    _write(
        tmp_path / "course-opening-auction" / (DAY + ".json"),
        {
            "schema": "course-opening-auction-v1",
            "trade_date": DAY,
            "status": status,
            "captured_at": DAY + "T09:32:03+08:00",
            "selection": sel,
            "observations": {CODE: final},
            "latest_attempt": {"finished_at": DAY + "T" + finished + "+08:00"},
        },
    )
    row = observe.review_weak(tmp_path, DAY, PREVIOUS, [SEED], NOW)["rows"][0]
    assert row["final_am"] == expected
