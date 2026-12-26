"""0323 规则只依赖传入的事实，基准日由调用方按严格日历给出。"""

from datetime import date, timedelta

import pytest
from services.course_0323 import rules as r


def quote(i, **extra):
    return {
        "ts_code": f"{600000 + i}.SH",
        "trade_date": "20261211",
        "amount": 200000 - i,
        "close": 10,
        "vol": 100,
        "pre_close": 10,
        "pct_chg": -1 if i == 0 else 1,
        **extra,
    }


def test_rank_first_then_count_risers_and_compare_ten(monkeypatch):
    monkeypatch.setattr(r, "MIN_ROWS", 100)
    raw = [quote(i) for i in range(101)]
    sw = {x["ts_code"]: {"sw_l2": "甲" if i < 6 else "乙", "name": f"样例{i}"} for i, x in enumerate(raw)}
    yesterday = r.leaderboard(r.market_rows(raw, "2026-12-11"), sw)
    raw[100]["amount"] = 210000
    today = r.leaderboard(r.market_rows(raw[::-1], "2026-12-11"), sw)
    out = r.concentration(today, yesterday)
    assert out["status"] == "complete"
    assert out["entered"] == ["600100.SH"] and out["exited"] == ["600009.SH"]
    assert out["retained"] == 9
    assert len(out["stocks"]) == 100 and out["stocks"][0]["amount_yi"] == 2.1
    assert sum(s["count"] for s in out["industries"]) == 100
    assert sum(s["share_pct"] for s in out["industries"]) == pytest.approx(100)
    a = out["industries"][1]
    assert (a["industry"], a["count"], a["up"], a["top10"], a["previous"]["count"]) == ("甲", 6, 5, 6, 6)
    assert a["share_pct"] == pytest.approx(
        sum(x["amount"] for x in raw[:6]) / sum(x["amount"] for x in raw if x != raw[99]) * 100
    )


def test_ranking_ties_and_missing_labels_or_previous(monkeypatch):
    monkeypatch.setattr(r, "MIN_ROWS", 100)
    raw = [quote(i, amount=105001) for i in range(101)]
    rows = r.market_rows(raw[::-1], "2026-12-11")
    now = r.leaderboard(rows, {})
    out = r.concentration(now, None)
    assert out["stocks"][0]["code"] == "600000.SH" and out["stocks"][-1]["code"] == "600099.SH"
    assert out["status"] == "partial" and out["classified"] == 0
    assert out["entered"] is out["retained"] is None
    assert out["industries"][0]["previous"] is None


@pytest.mark.parametrize(
    "extra",
    [
        {"trade_date": "20261210"},
        {"code": "000999.SZ"},
        {"amount": float("nan")},
        {"amount": -1},
        {"ts_code": "?"},
        {"pct_chg": True},
    ],
)
def test_market_fail_closed(extra, monkeypatch):
    monkeypatch.setattr(r, "MIN_ROWS", 1)
    with pytest.raises(ValueError):
        r.market_rows([quote(1, **extra)], "2026-12-11")


def test_market_short_or_duplicate():
    with pytest.raises(ValueError):
        r.market_rows([quote(1)], "2026-12-11")
    with pytest.raises(ValueError):
        r.market_rows([quote(1)] * 4000, "2026-12-11")


DAYS = [(date(2026, 11, 5) + timedelta(days=i)).isoformat() for i in range(14)]


def bars():
    closes = [10] * 7 + [14, 13, 12, 11, 10, 9, 13]
    return [
        {
            "close": c,
            "pre_close": closes[i - 1] if i else c,
            "vol": 100 if i < 13 else 101,
            "amount": 120 if i < 13 else 121,
            "trade_date": DAYS[i],
            "pct_chg": 2,
        }
        for i, c in enumerate(closes)
    ]


def test_price_turn_and_same_day_cross_equality():
    x = bars()
    signal = r.wave_signal("600001.SH", "样例", x, DAYS)
    assert signal["turn"] and signal["amount_above"] and signal["vol_above"]
    assert signal["amount_cross"] and signal["vol_cross"]
    assert signal["amount"]["ma5"] == pytest.approx(120.2)
    assert signal["vol"]["prev_ma13"] == 100
    x[-1]["vol"] = 100
    x[-2]["amount"] = 121
    s = r.wave_signal("600001.SH", "样例", x, DAYS)
    assert s["amount_above"] and not s["amount_cross"]
    assert not s["vol_above"] and not s["vol_cross"]


def test_amount_can_cross_one_line_and_not_the_other():
    x = bars()
    x[0]["amount"] = 500
    x[-2]["amount"] = 122
    x[-1]["amount"] = 130
    s = r.wave_signal("600001.SH", "样例", x, DAYS)
    assert s["amount_above"] and not s["amount_cross"]
    assert s["vol_cross"]


@pytest.mark.parametrize("extra", [{"close": 11}, {"pct_chg": 9.81}])
def test_no_turn_or_limit_excluded(extra):
    x = bars()
    x[-1].update(extra)
    s = r.wave_signal("600001.SH", "样例", x, DAYS)
    assert not any(s[k] for k in r.SIGNALS)


def test_reject_short_misaligned_or_null_history():
    for x in [bars()[:-1], bars()[::-1], bars()]:
        x[3]["vol"] = None
        with pytest.raises(ValueError):
            r.wave_signal("600001.SH", "样例", x, DAYS)
    with pytest.raises(ValueError):
        r.wave_signal("600001.SH", "样例", bars()[1:], DAYS)
    with pytest.raises(ValueError):
        r.wave_signal("600001.SH", "样例", bars()[::-1], DAYS)


def test_noncomparable_reference_marks_raw_signal():
    x = bars()
    x[-2]["pre_close"] = 9.5
    assert r.wave_signal("600001.SH", "样例", x, DAYS)["reference_breaks"] == [DAYS[-2]]


def test_no_false_disappearance_and_first_occurrence():
    def sample(mapping):
        return {c: {k: val for k in r.SIGNALS} for c, val in mapping.items()}

    first = sample({"甲": True, "乙": False, "丙": False, "丁": True, "戊": True})
    middle = sample({"甲": False, "乙": False, "丙": True, "丁": True, "戊": True})
    last = sample({"甲": True, "乙": True, "丙": True, "戊": False})
    movement = r.changes(last, [first, middle])["amount_cross"]
    assert movement["new"] == ["乙", "甲"] and movement["first_seen"] == ["乙"]
    assert movement["lost"] == ["戊"] and movement["kept"] == ["丙"] and movement["unknown"] == ["丁"]
    assert r.changes(last, [])["vol_above"]["new"] is None
