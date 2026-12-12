import json
from datetime import date, timedelta
from unittest.mock import Mock

import pytest
from services.shape_pilot import evidence
from services.shape_pilot import review as r
from utils import openai_responses as api


def candidate(kind="wave"):
    dates = [(date(2026, 4, 1) + timedelta(days=i)).isoformat() for i in range(100)]
    bars = [
        {"trade_date": d, "offset": i - 99, "open": 100, "close": 101, "high": 103, "low": 90, "vol": 200}
        for i, d in enumerate(dates)
    ]
    bars[-6]["close"] = 98
    bars[-6]["high"] = 110
    bars[-6]["vol"] = 420
    bars[-2]["low"] = 84
    if kind == "A":
        for bar, vol in zip(bars[-3:], (300, 320, 390)):
            bar["vol"] = vol
    return {
        "kind": kind,
        "code": "600000.SH",
        "name": "绝不外发",
        "industry": "私密",
        "launch": dates[-20],
        "anchor": dates[-10] if kind != "A" else dates[-3],
        "limit": dates[-4],
        "_bars": bars,
        "repairs": 2,
    }


@pytest.mark.parametrize("kind,expected", [("wave", -5), ("range", -5), ("A", -5), ("B", -1)])
def test_blind_input_and_local_witness(kind, expected):
    row = candidate(kind)
    prompt, check = r.prepare(row)
    assert not any(bad in prompt for bad in ("600000.SH", "绝不外发", "私密", "2026-", "mechanical"))
    assert check == expected and "相对" in prompt
    reason = r.REASONS[kind]["存疑"][0]
    answer = json.dumps({"verdict": "存疑", "reason": reason, "witness": expected})
    assert r.parse(row, answer, check)["witness_date"] == row["_bars"][expected - 1]["trade_date"]
    parsed = dict(row, **r.parse(row, answer, check))
    html = evidence.page(parsed, row["_bars"], "sample")
    assert parsed["witness_date"] in html and row["anchor"] in html and "历史样本" in html
    assert "末三根" in html if kind == "A" else "末三根" not in html
    for bad in [
        answer[:-1] + ', "verdict":"存疑"}',
        answer[:-1] + ', "explanation":"private"}',
        answer.replace(str(expected), "false"),
        answer.replace(str(expected), "100"),
        answer.replace("reason", "extra"),
        json.dumps({"verdict": "成立", "reason": reason, "witness": expected}),
        "[]",
        "not json",
    ]:
        with pytest.raises(ValueError):
            r.parse(row, bad, check)


@pytest.mark.parametrize(
    "kind,verdict,reason",
    [
        ("A", "存疑", "增量集中在最后一日"),
        ("wave", "不成立", "低点持续下移"),
        ("wave", "成立", "重心修复后量价同步转强"),
        ("B", "不成立", "明显放量下挫"),
        ("B", "不成立", "价格连续走弱且回调加深"),
        ("B", "成立", "回调重心稳定且缩量连续"),
    ],
)
def test_locally_contradicted_reason_rejected_even_with_correct_witness(kind, verdict, reason):
    row = candidate(kind)
    if kind == "A":
        row["_bars"][-2]["vol"] = 380
    expected = r.prepare(row)[1]
    body = json.dumps({"verdict": verdict, "reason": reason, "witness": expected})
    with pytest.raises(ValueError):
        r.parse(row, body, expected)


def test_cached_token_metering_and_invalid_tier():
    usage = {
        "input_tokens": 2500,
        "output_tokens": 33,
        "input_tokens_details": {"cached_tokens": 1701, "cache_write_tokens": 690},
    }
    assert r.usage({"usage": usage})["micro_usd"] == (2500 - 1701 - 690) * 8 + 681 + 6900 + 1320
    with pytest.raises(ValueError):
        r.usage({"usage": usage, "service_tier": "priority"})
    with pytest.raises(ValueError):
        r.usage({"usage": dict(usage, input_tokens=100)})
    del usage["input_tokens_details"]["cache_write_tokens"]
    assert r.usage({"usage": usage})["micro_usd"] == 7990 + 681 + 1320


def test_uses_shared_official_api_with_cost_and_limit(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "dummy-only")
    monkeypatch.setenv("OPENAI_MAX_OUTPUT_TOKENS", "30000")
    response = {
        "status": "completed",
        "model": r.MODEL,
        "service_tier": "default",
        "output": [
            {"type": "message", "status": "completed", "content": [{"type": "output_text", "text": "body"}]}
        ],
        "usage": {
            "input_tokens": 1500,
            "output_tokens": 500,
            "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 1000},
        },
    }
    post = Mock(return_value=Mock(status_code=200, json=lambda: response))
    monkeypatch.setattr(api.requests, "post", post)
    payload = r.request("匿名", 25)
    assert api.response_text(payload, model=r.MODEL) == "body"
    assert r.usage(payload)["micro_usd"] == 34000
    assert post.call_args.args == ("https://api.openai.com/v1/responses",)
    sent = post.call_args.kwargs["json"]
    assert sent["model"] == "gpt-6.3-astra" and sent["store"] is False
    assert sent["service_tier"] == "default" and sent["max_output_tokens"] == r.OUTPUT_CAP
    assert "dummy-only" not in str(sent) and not post.call_args.kwargs["allow_redirects"]
    assert r.reserve("匿名") >= r.usage(payload)["micro_usd"]


@pytest.mark.parametrize("value", [-1, 1.5, None, True, "45", 1000000])
def test_unknown_charge_never_discounts_reservation(value):
    with pytest.raises(ValueError):
        r.usage({"usage": {"input_tokens": 123, "output_tokens": value}})


@pytest.mark.parametrize("kind,field,column", [("A", "vol", 5), ("range", "high", 2)])
def test_rounding_never_moves_the_witness_to_a_later_date(kind, field, column):
    row = candidate(kind)
    bars = row["_bars"]
    bars[-5][field] = bars[-6][field] - 0.001
    prompt, expected = r.prepare(row)
    exposed = json.loads(prompt.splitlines()[-1])
    assert expected == -5 and exposed[-6][column] > exposed[-5][column]
    bars[-5][field] = bars[-6][field]
    assert r.prepare(row)[1] == -4
    bars[-5][field] -= 1e-12
    with pytest.raises(ValueError, match="证据日"):
        r.prepare(row)
