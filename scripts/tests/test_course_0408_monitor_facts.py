"""信号日固定样本、逐槽联动与事后反馈，全部用隔离的合成数据。"""

import json
from datetime import datetime
from hashlib import sha256

import pytest
from services.course_0408_monitor import facts, metrics
from services.intraday_events.evidence import digest

T = "2026-12-11"
D = "2026-12-14"
CODES = [f"60000{i}.SH" for i in range(1, 8)]
A, B, C, *REST = CODES


def at(slot, day=D):
    return datetime.fromisoformat(f"{day}T{slot}:06+08:00")


def quote(value=10.2):
    return {"price": value, "open": 10.0, "pre_close": 10.0}


def signal():
    catalog = {
        c: {
            "name": c,
            "close": 10,
            "factor": 1,
            "amount": 10 - i,
            "industry": "通信",
            "height": 1 if c == C else 0,
        }
        for i, c in enumerate(CODES)
    }
    return {
        "date": T,
        "status": "partial",
        "sources": {},
        "catalog": catalog,
        "groups": {"industry:通信": CODES, "theme:窄题材": CODES[:6], "broad:宽题材": CODES},
        "models": {
            "weak": [
                {
                    "code": A,
                    "name": "甲",
                    "high": 10.1,
                    "low": 9.5,
                    "close": 10,
                    "factor": 1,
                    "preferred": True,
                }
            ],
            "string": [],
            "volume": [],
            "mainline": [
                {"code": "X", "name": "窄题材", "limits": CODES[:5], "at_least_ten": False, "uncertain": []}
            ],
        },
    }


def test_named_industry_and_automatic_leaders_are_distinct():
    s = signal()
    quotes = {c: quote() for c in CODES}
    item = metrics.link(A, s, quotes, {B})
    assert item["theme"]["leader"] == B and item["theme"]["basis"] == "core"
    assert item["theme"]["expected"] == 4 and item["theme"]["positive"] == 4
    assert item["industry"]["expected"] == 5 and item["theme"]["sync"] is True
    auto = metrics.link(A, s, quotes, set())
    assert auto["theme"]["leader"] == C and auto["theme"]["basis"] == "limit"
    assert auto["theme"]["core_sync"] is None and auto["theme"]["sync"] is True
    del s["groups"]["theme:窄题材"]
    assert metrics.link(A, s, quotes, {B})["theme"] is None
    assert metrics.link(A, s, quotes, {B})["broad"]["leader"] == B


def test_no_self_no_same_morning_leader_change_and_bad_data_is_unknown():
    s = signal()
    quotes = {c: quote() for c in CODES}
    quotes[B] = quote(10.9)
    quotes[C] = quote(9.8)
    link = metrics.link(A, s, quotes, {A})["industry"]
    assert link["leader"] == C and link["sync"] is False
    del quotes[C]
    assert metrics.link(A, s, quotes, {A})["industry"]["sync"] is None
    assert metrics.link(A, s, {A: quote(), C: quote()}, set())["industry"]["positive"] is None
    assert metrics.link(A, s, {A: quote(), C: quote()}, set())["industry"]["sync"] is None
    for v in s["catalog"].values():
        v["height"] = 0
    by_turnover = metrics.link(A, s, quotes, set())["industry"]
    assert (
        by_turnover["leader"] == B and by_turnover["basis"] == "amount" and by_turnover["core_sync"] is None
    )


def test_topic_feedback_keeps_fixed_codes_and_missing_does_not_pass():
    row = signal()["models"]["mainline"][0]
    x = metrics.theme(row, {c: quote(10.4) for c in [A, C, CODES[-1]]})
    assert (x["expected"], x["known"], x["positive"]) == (5, 2, 2)
    assert x["majority"] is None
    assert metrics.theme(row, {})["positive"] is None
    assert metrics.theme(row, {c: quote(9.7) for c in CODES})["majority"] is False


def write_snapshot(root, slot="09:42", field=None):
    folder = root / "intraday-events" / D / ("batch-" + slot)
    folder.mkdir(parents=True)
    scheduled = f"{D}T{slot}:00+08:00"
    captured = at(slot).isoformat()
    raw = [dict(quote(), code=c, name=c, quote_date=D, quote_time=slot + ":03") for c in CODES]
    valid = {c: {"price": 10.2, "name": c, "quote_at": D + "T" + slot + ":03+08:00"} for c in CODES}
    if field == "late":
        raw[0]["quote_time"] = slot + ":59"
    if field == "duplicate":
        raw[0]["code"] = B
    if field == "price":
        raw[0]["price"] = 11
    if field == "date":
        raw[0]["quote_date"] = T
    snapshot = {
        "trade_date": D,
        "captured_at": captured,
        "interval_minutes": 10,
        "source": "sina",
        "valid": len(valid),
        "stocks": valid,
        "raw_rows": raw,
        "raw_sha256": digest(raw),
    }
    rec = {
        "trade_date": D,
        "scheduled_at": scheduled,
        "captured_at": captured,
        "started_at": D + "T" + slot + ":01+08:00",
        "input_by": "launchd",
    }
    report = dict(rec, snapshot=snapshot, status="partial")
    blob = json.dumps(report).encode()
    (folder / "report.json").write_bytes(blob)
    (folder / "receipt.json").write_text(
        json.dumps(
            dict(rec, sha256="wrong" if field == "sha" else sha256(blob).hexdigest(), batch=folder.name)
        )
    )
    return folder


@pytest.mark.parametrize("wrong", ["sha", "late", "duplicate", "price", "date", None])
def test_snapshot_hash_same_market_day_and_no_future(monkeypatch, tmp_path, wrong):
    monkeypatch.setattr(facts, "MIN_ROWS", 4)
    write_snapshot(tmp_path, field=wrong)
    q, proof = facts.snapshot(tmp_path, D, "09:42", at("09:44"))
    assert (A in q) == (wrong is None)
    if not wrong:
        assert proof["valid"] == len(CODES) and q[A]["price"] == 10.2
    assert not facts.snapshot(tmp_path, D, "09:42", at("09:41"))[0]


def test_strict_t1_and_horizons():
    seed = signal()["models"]["weak"][0]

    def bar(day, price, pre):
        return {
            A: {
                "trade_date": day,
                "open": 10.1,
                "close": price,
                "pre_close": pre,
                "adj_factor": 1,
                "vol": 100,
                "up_limit": 11,
            }
        }

    dates = [D, "2026-12-15", "2026-12-16"]
    future = [(d, bar(d, 10.5, 10 if i == 0 else 10.5)) for i, d in enumerate(dates)]
    observed = metrics.horizons(seed, future)
    assert observed["1"]["over_high"] is True and observed["3"]["held"] is True
    assert observed["5"]["status"] == "not_due"
    future[1] = (dates[1], {})
    assert metrics.horizons(seed, future)["3"]["status"] == "missing_data"
    assert metrics.horizons(seed, [(D, bar(T, 10.5, 10))])["1"]["status"] == "missing_data"
    future[0][1][A]["adj_factor"] = 2
    assert metrics.horizons(seed, future)["1"]["status"] == "missing_data"


def test_missing_group_member_can_change_majority():
    data = signal()
    q = {code: quote(10.4 if i < 4 else 9.8) for i, code in enumerate(CODES[:-1])}
    assert metrics.link(A, data, q, {B})["industry"]["sync"] is None
    q[CODES[-1]] = quote(9.7)
    assert metrics.link(A, data, q, {B})["industry"]["sync"] is False
    q[CODES[-1]] = quote(10.1)
    assert metrics.link(A, data, q, {B})["industry"]["sync"] is True
