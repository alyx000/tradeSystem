"""竞价回放必须留存按日序列，不得伪造实采回执。"""

from datetime import datetime

import pytest
from services import course_0408_auction_quotes as src

CODE = "600001.SH"
DAY = "2026-12-11"


def raw():
    return {
        "code": CODE,
        "trade_date": DAY,
        "source": "tdx:dated_auction_series",
        "acquired_at": DAY + "T21:00:00+08:00",
        "received_at": DAY + "T21:00:03+08:00",
        "host": "not-for-report",
        "points": [
            {
                "time": "09:" + str(m) + ":03",
                "virtual_price": 9 + m / 100,
                "matched_lots": 200,
                "unmatched_signed_lots": m - 21,
            }
            for m in range(15, 25)
        ],
        "trade": {"time": "09:25", "price": 10, "lots": 20, "source": "tdx:history_transaction"},
        "amount_check": {"volume_shares": 2000, "amount_cny": 20000, "corroboration": "tencent:day:0930"},
    }


def test_replay_selects_known_seconds_and_never_marks_live():
    body = raw()
    body["points"].append(dict(body["points"][-1], time="09:24:45", virtual_price=88))
    result = src.process(body, DAY, CODE, 10)
    assert result["minute_count"] == 10 and result["checkpoints"]["09:24"]["price"] == 9.24
    assert "host" not in result and "not-for-report" not in str(result)
    assert result["trade"]["lots"] == 20 and result["trade"]["amount_cny"] == 20000
    assert result["trade"]["cross_checked"] and result["received_at"].startswith(DAY + "T21:")


@pytest.mark.parametrize("field", ["code", "trade_date", "points", "earlier", "late_point", "quantity"])
def test_invalid_process_does_not_pass(field):
    body = raw()
    if field == "points":
        body["points"].append(body["points"][0])
    elif field == "earlier":
        body["received_at"] = DAY + "T08:00:00+08:00"
    elif field == "late_point":
        body["points"][-1]["time"] = "09:25:01"
    elif field == "quantity":
        body["points"][0]["matched_lots"] = -1
    else:
        body[field] = "wrong"
    with pytest.raises(ValueError):
        src.process(body, DAY, CODE, 10)


def test_late_in_minute_not_a_replay_checkpoint():
    body = raw()
    body["points"][-1]["time"] = "09:24:37"
    result = src.process(body, DAY, CODE, 10)
    assert result["minute_count"] == 10 and "09:24" not in result["checkpoints"]


def test_unconfirmed_amount_stays_missing_but_price_matched_lots_retained():
    body = raw()
    del body["amount_check"]
    row = src.process(body, DAY, CODE, 10)
    assert row["trade"]["lots"] == 20 and row["trade"]["amount_cny"] is None
    assert not row["trade"]["cross_checked"]
    assert src.process(body, DAY, CODE, 10.1)["trade"] is None
    body["amount_check"] = {"volume_shares": 999, "amount_cny": 9990, "corroboration": "tencent:day:0930"}
    assert src.process(body, DAY, CODE, 10)["trade"] is None
    body.pop("amount_check")
    body["amount_conflict"] = True
    assert src.process(body, DAY, CODE, 10)["trade_conflict"]


@pytest.mark.parametrize(
    "fault",
    [
        "valid",
        "late",
        "undated",
        "wrong_price",
        "duplicate",
        "wrong_day",
        "no_amount",
        "wrong_amount",
        "stale",
        "tomorrow",
        "virtual",
    ],
)
def test_0942_intraday_print_needs_dated_bar_and_amount(monkeypatch, fault):
    class Api:
        def get_transaction_data(self, mkt, digits, offset, count):
            assert (mkt, digits, offset, count) == (1, CODE[:6], 0, 500)
            row = {
                "time": "09:25",
                "vol": 20,
                "price": 12 if fault == "wrong_price" else 10,
                "buyorsell": 8 if fault == "virtual" else 2,
            }
            return [row] * (2 if fault == "duplicate" else 1) + [
                {"time": "09:35" if fault == "stale" else "09:42"}
            ]

    def checked(code, day, trade):
        assert code == CODE and day == DAY
        if fault == "no_amount":
            raise ValueError("腾讯没有同日证据")
        return {
            "corroboration": "tencent:day:0930",
            "volume_shares": 2000,
            "amount_cny": 1 if fault == "wrong_amount" else 20000,
        }

    monkeypatch.setattr(src, "verify_amount", checked)
    day = "2026-12-10" if fault == "wrong_day" else DAY
    proof = {"rows": [{"time": day + " 09:40:00"}], "trade_date": day, "code": CODE, "sha256": "verified"}
    if fault == "undated":
        proof = None
    stamp = datetime.fromisoformat(("2026-12-12" if fault == "tomorrow" else DAY) + "T09:42:08+08:00")
    deadline = datetime.fromisoformat(DAY + "T09:45:00+08:00")
    calls = []

    def clock():
        calls.append(True)
        return deadline if fault == "late" and len(calls) > 1 else stamp

    if fault == "valid":
        result = src.intraday_print(Api(), CODE, DAY, 10, proof, deadline, clock)
        assert result["trade"]["lots"] == 20 and result["trade"]["cross_checked"]
        assert result["received_at"] == stamp.isoformat() and "history" not in result["source"]
    else:
        with pytest.raises(ValueError):
            src.intraday_print(Api(), CODE, DAY, 10, proof, deadline, clock)


def test_minute_source_only_same_day_closed_bars():
    rows = [
        {
            "datetime": DAY + " 09:" + str(m),
            "open": 10,
            "low": 9,
            "high": 12,
            "close": 10.5,
            "vol": 200,
            "amount": 2110,
        }
        for m in range(31, 42)
    ]
    r = src.ten_minutes(rows, CODE, DAY)
    assert len(r) == 10 and r[4]["time"] == DAY + " 09:35:00" and r[-1]["time"] == DAY + " 09:40:00"
    for wrong in [
        rows[1:],
        rows + [rows[2]],
        [],
        [dict(x, datetime=x["datetime"].replace(DAY, "2026-12-10")) for x in rows],
    ]:
        with pytest.raises(ValueError):
            src.ten_minutes(wrong, CODE, DAY)


def test_prints_are_dated_and_match_the_independent_open(monkeypatch):
    actual = []

    def opening(api, mkt, code, day):
        actual.append(day)
        return {"time": "09:25", "price": 10, "lots": 150, "source": "tdx:history_transaction"}

    monkeypatch.setattr(src, "opening_print", opening)
    prior = src.prior_prints(None, CODE, {"2026-12-08": None, "2026-12-09": 10.01, "2026-12-10": 10})
    assert set(prior) == {"2026-12-10"} and len(actual) == 2
    assert not src.prior_prints(
        None,
        CODE,
        {"2026-12-10": 10},
        deadline=datetime.fromisoformat(DAY + "T10:00:00+08:00"),
        now=lambda: datetime.fromisoformat(DAY + "T10:00:01+08:00"),
    )


@pytest.mark.parametrize("conflict", [True, False])
def test_early_amount_mismatch_separate_from_unavailable(monkeypatch, conflict):
    class Api:
        def __init__(self, **kw):
            pass

        def connect(self, *a, **kw):
            return True

        def get_security_bars(self, *a):
            return []

        def get_transaction_data(self, *a):
            return [{"time": "09:25", "vol": 20, "price": 10, "buyorsell": 2}, {"time": "09:42"}]

        def disconnect(self):
            pass

    from services.course_auction_ticks import AmountConflict

    def amount(*a):
        raise AmountConflict() if conflict else ValueError()

    monkeypatch.setattr(src, "auction_nodes", lambda: [("test", 1)])
    monkeypatch.setattr(src, "TdxHq_API", Api)
    monkeypatch.setattr(src, "verify_amount", amount)
    monkeypatch.setattr(src, "ten_minutes", lambda *a: [{"time": DAY + " 09:40:00"}])
    data = src.extras(
        CODE,
        {},
        day=DAY,
        verify_open=10,
        deadline=datetime.fromisoformat(DAY + "T09:45:00+08:00"),
        now=lambda: datetime.fromisoformat(DAY + "T09:42:06+08:00"),
    )
    assert not data["early_print"] and bool(data["early_conflict"]) == conflict
    if conflict:
        assert data["early_conflict"]["source"] == "tencent:day:0930"
        assert data["early_conflict"]["code"] == CODE and data["early_conflict"]["raw"]["vol"] == 20
