import json

import pytest
from services.course_model_scanner import _canonical_json_sha256

from .conftest import DAYS, A, B
from .test_scanners import D, replay, save


def course(root, day, model, slot, params, summary, **fields):
    clock = slot[:2] + ":" + slot[2:]
    live = slot != "2015"
    body = {
        "schema": f"course-model-{model}-v1",
        "model": model,
        "trade_date": day,
        "generated_at": day + "T" + clock + ":35+08:00",
        "status": "complete",
        "params": params,
        "summary": summary,
        **fields,
    }
    if model != "macd-cyq":
        body["mode"] = params["mode"] = "live" if live else "post"
    scan = {
        "day": day,
        "slot": slot,
        "sample": False,
        "input_by": "codex_automation",
        "status": "complete",
        "models": {model: "complete"},
        "reports": {model: body},
        "card": "样例",
    }
    folder = root / "data/reports/course-models/scheduled/runs" / day / slot
    save(folder / "card.md", "样例", day, clock + ":45")
    save(folder / "scan.json", scan, day, clock + ":45")
    return scan, folder / "scan.json"


def macd(root, day):
    params = {
        "first_wave": {"prior_days": 20, "close_above_high_days": 60},
        "dif_lookback": 60,
        "ma_windows": [5, 10, 20],
        "min_profit_ratio": 95.0,
        "max_conc_70": 25.0,
        "require_dense": False,
        "lookback_calendar_days": 210,
        "turnover_mode": "free",
        "decay": 1.0,
        "max_limit_times": None,
    }
    row = {
        "ts_code": A,
        "name": "测试",
        "close": 10,
        "conditions": {"first_wave": True, "ma_aligned": True, "cyq_passed": True},
    }
    scan, p = course(
        root,
        day,
        "macd-cyq",
        "2015",
        params,
        {"candidate_count": 2, "evaluated_count": 2, "hit_count": 1},
        hits=[row],
        near_misses=[dict(row, ts_code=B)],
    )
    r = scan["reports"]["macd-cyq"]
    sha = _canonical_json_sha256(r)
    parent = {
        "schema": "course-model-archive-v1",
        "input_by": "codex_automation",
        "trade_date": day,
        "model": "macd-cyq",
        "slot": None,
        "report": r,
        "archived_at": day + "T20:15:40+08:00",
        "content_sha256": sha,
    }
    save(
        root
        / "data/reports/course-models/scheduled/close/first-wave-v2/macd-cyq"
        / (day + ".json"),
        parent,
        day,
        "20:15:40",
    )
    return scan, p, sha


def test_same_day_hit_not_near_miss(source):
    scan, p, _ = macd(source, D)
    b = replay(source, "course-macd-cyq")
    assert [s.code for s in b.signals] == [A]
    assert b.signals[0].available_at.hour == 21
    scan["reports"]["macd-cyq"]["hits"][0]["conditions"]["first_wave"] = False
    save(p, scan, D, "20:15:50")
    assert not replay(source, "course-macd-cyq").signals


@pytest.mark.parametrize(
    "corrupt",
    [
        "sample",
        "mode",
        "day",
        "contents",
        "time",
        "unreviewed",
        "count",
        "status",
        "slot",
    ],
)
def test_no_rehearsal_or_unverified_hits(source, corrupt):
    scan, p, _ = macd(source, D)
    doc = scan["reports"]["macd-cyq"]
    if corrupt == "sample":
        scan["sample"] = True
    if corrupt == "mode":
        doc["origin"] = "initial_rebuild"
    if corrupt == "day":
        doc["trade_date"] = DAYS[-2]
    if corrupt == "contents":
        scan["card"] = "篡改"
    if corrupt == "time":
        doc["generated_at"] = D + "T14:15:00+08:00"
    if corrupt == "unreviewed":
        doc["factor_verifications"] = [{"a": 1}]
    if corrupt == "count":
        doc["summary"]["hit_count"] = 2
    if corrupt == "status":
        doc["status"] = "source_failed"
    if corrupt == "slot":
        scan["slot"] = "1400"
    save(p, scan, D, "20:15:50")
    b = replay(source, "course-macd-cyq")
    assert not b.signals and b.batches[0]["status"] == "source_failed"


def macd_child(source, prev, day, slot, sha):
    bucket = "reclaimed_open" if slot == "0935" else "recovered_from_dip"
    clock = slot[:2] + ":" + slot[2:]
    scan, p = course(
        source,
        day,
        "macd-cyq-intraday",
        slot,
        {"slot": slot, "auto_scan_prev": False, "stop_drop_pct": 3},
        {
            "candidate_count": 1,
            "evaluated_count": 1,
            "bucket_counts": {bucket: 1},
            "prev_pool_partial": False,
            "stale_or_missing_count": 0,
        },
        slot_marker=slot,
        prev_trade_date=prev,
        prev_pool_source="archived:" + prev,
        stale_or_missing=[],
        time_basis="live_minute",
        observed_slot=slot,
        items=[
            {
                "name": "测试",
                "ts_code": A,
                "price": 10,
                "state": "ok",
                "bucket": bucket,
                "slot": slot,
                "quote_time": clock + ":03",
            }
        ],
    )
    scan["reports"]["macd-cyq-intraday"]["slot"] = slot
    scan["parent_sha256"] = sha
    save(p, scan, day, clock + ":46")
    return scan, p


def test_rechecked_child_requires_strict_previous_parent(source):
    prev = DAYS[-2]
    _, _, sha = macd(source, prev)
    scan, p = macd_child(source, prev, D, "0935", sha)
    assert replay(source, "course-macd-next").signals[0].stage == "macd-next-0935"
    current = scan["reports"]["macd-cyq-intraday"]
    current["items"][0]["bucket"] = "still_broken"
    current["summary"]["bucket_counts"] = {"still_broken": 1}
    save(p, scan, D, "09:35:46")
    assert not replay(source, "course-macd-next").signals
    current["items"][0]["bucket"] = "reclaimed_open"
    current["summary"]["bucket_counts"] = {"reclaimed_open": 1}
    parent_path = (
        source
        / "data/reports/course-models/scheduled/close/first-wave-v2/macd-cyq"
        / (prev + ".json")
    )
    parent = json.loads(parent_path.read_text())
    parent["report"]["hits"][0]["conditions"]["first_wave"] = False
    scan["parent_sha256"] = parent["content_sha256"] = _canonical_json_sha256(
        parent["report"]
    )
    save(parent_path, parent, prev, "20:15:40")
    save(p, scan, D, "09:35:46")
    assert not replay(source, "course-macd-next").signals
    macd(source, prev)
    scan["parent_sha256"] = "0" * 64
    save(p, scan, D, "09:35:46")
    assert not replay(source, "course-macd-next").signals


def amp_live(source):
    r = {
        "ts_code": "300001.SZ",
        "name": "甲",
        "price": 10.0,
        "pre_close": 10,
        "open": 10.0,
        "high": 11.0,
        "low": 9.0,
        "quote_time": "14:50:12",
        "up_limit": 12,
        "hit_limit_up": False,
        "drop_ok": True,
        "amp_ok": True,
        "gain_ok": True,
    }
    scan, p = course(
        source,
        D,
        "amp-20cm",
        "1450",
        {
            "min_amplitude": 8.0,
            "max_drop": 5.0,
            "max_gain": 3.0,
            "exclude_limit_up": True,
        },
        {"hit_count": 1, "evaluated_count": 1, "candidate_count": 1},
        prev_trade_date=DAYS[-2],
        hits=[r],
    )
    from .conftest import write_day

    write_day(source / "data/reports", D, [A, B, r["ts_code"]])
    return scan, p, r


def test_amp_only_live_target_minute(source):
    scan, p, r = amp_live(source)
    assert replay(source, "course-amp-20cm").signals[0].code == r["ts_code"]
    r["quote_time"] = "14:51:00"
    save(p, scan, D, "14:50:50")
    assert not replay(source, "course-amp-20cm").signals


def test_yin_no_watchlist_or_pool_signals_and_intraday_separate(source):
    r = {
        "ts_code": A,
        "name": "甲",
        "signal_date": D,
        "yin_date": DAYS[-2],
        "first_close_confirmed": True,
        "passed": True,
        "state": "ok",
        "close": 10,
        "quote_time": "收盘",
    }
    scan, p = course(
        source,
        D,
        "yin-break",
        "2015",
        {
            "first_close_only": True,
            "watch_days": 40,
            "min_limit_times": 1,
            "max_limit_times": 3,
            "max_mv_billion": 200,
            "min_vol_ratio": 2,
            "min_body_pct": 3,
            "min_break_pct": 5,
        },
        {"breakout_count": 1, "variant_hit_count": 0, "pullback_doji_count": 0},
        breakouts=[r],
        variants=[],
        pullback_dojis=[],
        active_pool=[{"ts_code": B}],
        variant_watchlist=[{"ts_code": B}],
    )
    assert [s.code for s in replay(source, "course-yin-break").signals] == [A]
    assert replay(source, "course-yin-variant").batches[0]["candidates"] == 0
    assert not replay(source, "course-yin-doji").signals
    r["first_close_confirmed"] = False
    save(p, scan, D, "20:15:50")
    assert not replay(source, "course-yin-break").signals


def test_standalone_and_scheduled_are_not_silently_combined(source):
    _, path, _ = macd(source, D)
    parent = (
        source
        / "data/reports/course-models/scheduled/close/first-wave-v2/macd-cyq"
        / (D + ".json")
    )
    record = json.loads(parent.read_text())
    save(
        source / "data/reports/course-models/macd-cyq" / parent.name,
        record,
        D,
        "20:15:42",
    )
    assert len(replay(source, "course-macd-cyq").signals) == 1
    path.unlink()
    assert len(replay(source, "course-macd-cyq").signals) == 1
    save(
        source / "data/reports/course-models/macd-cyq" / parent.name,
        {k: v for k, v in record.items() if k != "input_by"},
        D,
        "20:15:42",
    )
    assert not replay(source, "course-macd-cyq").signals
    record["content_sha256"] = "0" * 64
    save(
        source / "data/reports/course-models/macd-cyq" / parent.name,
        record,
        D,
        "20:15:43",
    )
    assert not replay(source, "course-macd-cyq").signals


def test_intraday_yin_requires_original_price(source):
    from backtest.strategies.course_screens import YIN

    r = {
        "ts_code": A,
        "name": "甲",
        "signal_date": D,
        "yin_date": DAYS[-2],
        "first_close_confirmed": None,
        "passed": True,
        "state": "ok",
        "price": 10,
        "quote_time": "09:35:03",
    }
    scan, p = course(
        source, D, "yin-break", "0935", dict(YIN), {"breakout_count": 1}, breakouts=[r]
    )
    assert replay(source, "course-yin-live").signals
    r["price"] = None
    save(p, scan, D, "09:35:45")
    assert not replay(source, "course-yin-live").signals
