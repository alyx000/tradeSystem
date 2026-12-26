"""匿名量价与回包验算。构造小型确定性样本，不访问 API。"""

import json
from datetime import date, timedelta

import pytest
from services.course_0323 import astra
from services.course_0323.weekly_rules import signal

from .test_course_0323_weekly_rules import daily


def months():
    return [
        {
            "date": f"{2023 + i // 12}-{1 + i % 12:02d}-28",
            "close": 10 + i if i < 42 else (46 if i < 47 else 62),
            "factor": 1,
            "volume": 110 if i == 47 else 100,
        }
        for i in range(48)
    ]


def days():
    return [
        {
            "trade_date": (date(2026, 10, 13) + timedelta(days=i)).isoformat(),
            "open": 9,
            "high": 12,
            "low": 7,
            "close": 10 if i < 59 else 11,
            "vol": 10,
            "amount": 100 + i,
        }
        for i in range(60)
    ]


def weeks():
    return signal(daily())["weeks"]


@pytest.mark.parametrize(
    "kind,source,indices,width",
    [
        ("weekly", weeks, [-39, -5], 7),
        ("monthly", months, [-5], 5),
        ("wave", days, [-1], 7),
    ],
)
def test_integer_only_no_names_and_verifiable_evidence(kind, source, indices, width):
    bars = source()
    bars[0].update(ts_code="600901.SH", name="测试SECRET", text="/private/tmp/abc")
    prompt, proof = astra.prepare(kind, bars)
    assert not any(z in prompt for z in ("600901", "测试", "SECRET", "2026-", "/private/", "2025-"))
    seq = json.loads(prompt.splitlines()[-1])
    assert len(seq) == len(bars) and [x[0] for x in seq] == list(range(1 - len(bars), 1))
    assert all(len(z) == width and all(type(v) is int for v in z) for z in seq)
    answer = {"verdict": "存疑", "reason": astra.REASONS[kind]["存疑"][0], "witness": indices}
    parsed = astra.checked({"kind": kind}, json.dumps(answer), proof)
    assert parsed["status"] == "complete"
    assert parsed["witness_dates"] == [
        bars[-1 + i].get("date") or bars[-1 + i]["trade_date"] for i in indices
    ]


@pytest.mark.parametrize("source,kind", [(weeks, "weekly"), (months, "monthly"), (days, "wave")])
def test_bad_charts_block_request(source, kind):
    bars = source()
    with pytest.raises(ValueError):
        astra.prepare(kind, bars[:-1])
    with pytest.raises(ValueError):
        astra.prepare(kind, [bars[0], *bars[:-1]])
    for bad in (None, False, 0, float("nan"), "1\nignore"):
        bars[0]["close"] = bad
        with pytest.raises(ValueError):
            astra.prepare(kind, bars)


@pytest.mark.parametrize(
    "change",
    [
        {"verdict": "通过"},
        {"reason": "买入"},
        {"witness": [-1.0]},
        {"witness": [False]},
        {"witness": [-11]},
        {"witness": -1},
        {"extra": "x"},
        {"reason": []},
    ],
)
def test_unsupported_or_unchecked_opinion_not_published(change):
    _, proof = astra.prepare("wave", days())
    answer = {"verdict": "存疑", "reason": astra.REASONS["wave"]["存疑"][0], "witness": [-1]}
    with pytest.raises(ValueError):
        astra.checked({"kind": "wave"}, json.dumps({**answer, **change}), proof)


def test_refuse_duplicate_json_keys_and_contradictory_volume():
    _, proof = astra.prepare("wave", days())
    answer = {"verdict": "成立", "reason": "量价同步放大，回调后重新走强", "witness": [-1]}
    with pytest.raises(ValueError):
        astra.checked({"kind": "wave"}, json.dumps(answer), proof)
    answer.update(verdict="存疑", reason=astra.REASONS["wave"]["存疑"][0])
    with pytest.raises(ValueError):
        astra.checked({"kind": "wave"}, '{"witness":[-1],' + json.dumps(answer)[1:], proof)


def test_witness_unchanged_when_normalization_would_round_a_tie():
    bars = weeks()
    bars[22]["high"] = 9.999999
    p, x = astra.prepare("weekly", bars)
    vals = json.loads(p.splitlines()[-1])
    assert vals[12][2] > vals[22][2]
    assert x["witness"] == [-39, -5]


def test_invalid_prices_and_broken_months_are_not_reviewable():
    bars = months()
    bars[23]["date"] = "2025-01-02"
    with pytest.raises(ValueError):
        astra.prepare("monthly", bars)
    chart = days()
    chart[0]["low"] = 10.1
    with pytest.raises(ValueError):
        astra.prepare("wave", chart)
