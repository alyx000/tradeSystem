#!/usr/bin/env python3
"""开盘啦免鉴权 HTTP 直连提供者离线单元测试（不联网）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from providers.kaipanla_http_provider import (  # noqa: E402
    HIS_ENDPOINT,
    RT_ENDPOINT,
    KaipanlaHttpProvider,
    parse_yclnstr,
    parse_yi_str,
    wan_to_yi,
)


def test_wan_to_yi_and_parse_yi_str() -> None:
    assert wan_to_yi("143401374") == 14340.14
    assert wan_to_yi(86800831) == 8680.08
    assert wan_to_yi("") is None
    assert wan_to_yi(None) is None
    assert wan_to_yi("bad") is None

    assert parse_yi_str("14340亿") == 14340.0
    assert parse_yi_str("13,397.5亿") == 13397.5
    assert parse_yi_str("") is None


def test_parse_yclnstr_increase_and_decrease() -> None:
    inc = parse_yclnstr("14340亿(5.45%,增量741亿)")
    assert inc["predicted_yi"] == 14340.0
    assert inc["predicted_pct"] == 5.45
    assert inc["predicted_delta_yi"] == 741.0
    assert inc["direction"] == "增量"

    dec = parse_yclnstr("13397亿(-1.48%,缩量201亿)")
    assert dec["predicted_yi"] == 13397.0
    assert dec["predicted_pct"] == -1.48
    assert dec["predicted_delta_yi"] == -201.0
    assert dec["direction"] == "缩量"


def test_fetch_market_capacity_realtime_at_1130(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}
    sample = {
        "errcode": "0",
        "info": {
            "last": "143401374",
            "s_zrcs": "135988731",
            "s_zrtj": "135988731",
            "s3_zrtj": "135264938",
            "ycln": "14340亿",
            "yclnstr": "14340亿(5.45%,增量741亿)",
            "date": "2026-12-22",
            "trends": [
                ["09:30", "1114481", "1068508", "1219005", "-9.06", "12366亿(-9.06%,缩量1232亿)", "2", "1", "-0.11"],
                ["11:30", "86800831", "89986930", "87634269", "-1.48", "13397亿(-1.48%,缩量201亿)", "2", "2", "-0.47"],
                ["15:00", "143401374", "135988731", "135264938", "5.45", "14340亿(5.45%,增量741亿)", "1", "1", "-0.58"],
            ],
        },
    }

    def fake_request(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        captured["endpoint"] = endpoint
        captured["params"] = params
        return sample

    monkeypatch.setattr(KaipanlaHttpProvider, "_request_json", fake_request)
    p = KaipanlaHttpProvider()
    res = p.fetch_market_capacity(date="2026-12-22", market_type=0, at_time="11:30", today_iso="2026-12-22")

    assert res["ok"] is True
    assert res["mode"] == "realtime"
    assert captured["endpoint"] == RT_ENDPOINT
    assert captured["params"]["c"] == "HomeDingPan"
    assert "Date" not in captured["params"]

    d = res["data"]
    assert d["as_of_time"] == "11:30"
    assert d["actual_yi"] == 8680.08
    assert d["prev_same_time_yi"] == 8998.69
    assert d["delta_vs_prev_same_yi"] == -318.61
    assert d["delta_vs_prev_same_pct"] == -3.54
    assert d["predicted_yi"] == 13397.0
    assert d["predicted_pct"] == -1.48
    assert d["predicted_delta_yi"] == -201.0


def test_fetch_market_capacity_historical_routing(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}
    sample = {
        "errcode": "0",
        "info": {
            "last": "135988731",
            "s_zrcs": "134664347",
            "s_zrtj": "134664347",
            "s3_zrtj": "136660016",
            "ycln": "13598亿",
            "yclnstr": "13598亿(0.98%,增量132亿)",
            "date": "20261221",
            "trends": [],
        },
    }

    def fake_request(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        captured["endpoint"] = endpoint
        captured["params"] = params
        return sample

    monkeypatch.setattr(KaipanlaHttpProvider, "_request_json", fake_request)
    p = KaipanlaHttpProvider()
    res = p.fetch_market_capacity(date="2026-12-21", market_type=0, today_iso="2026-12-22")

    assert res["ok"] is True
    assert res["mode"] == "historical"
    assert captured["endpoint"] == HIS_ENDPOINT
    assert captured["params"]["c"] == "HisHomeDingPan"
    assert captured["params"]["Date"] == "20261221"
    assert res["data"]["date"] == "2026-12-21"
    assert res["data"]["actual_yi"] == 13598.87


def test_fetch_market_capacity_fail_closed_on_errcode_and_date_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_err(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("开盘啦接口返回错误 (1020): 参数出错")

    monkeypatch.setattr(KaipanlaHttpProvider, "_request_json", fake_err)
    p = KaipanlaHttpProvider()
    res = p.fetch_market_capacity(date="2026-12-22", today_iso="2026-12-22")
    assert res["ok"] is False
    assert res["data"] is None
    assert "1020" in res["error"]

    def fake_mismatch(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        return {"errcode": "0", "info": {"date": "2026-12-21", "last": "135988731", "trends": []}}

    monkeypatch.setattr(KaipanlaHttpProvider, "_request_json", fake_mismatch)
    res2 = p.fetch_market_capacity(date="2026-12-22", today_iso="2026-12-22")
    assert res2["ok"] is False
    assert "日期不匹配" in res2["error"]


def test_fetch_sentiment_snapshot_historical_matches_exact_day(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_request(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        assert endpoint == HIS_ENDPOINT
        assert params["Day"] == "2026-12-21"
        if params["a"] == "ChangeStatistics":
            return {
                "errcode": "0",
                "info": [
                    {"strong": "35", "ztjs": "31", "lbgd": "4", "Day": "2026-12-22", "df_num": "14"},
                    {"strong": "74", "ztjs": "86", "lbgd": "4", "Day": "2026-12-21", "df_num": "1"},
                ],
            }
        return {"errcode": "0", "info": [77, 3, 5, 1, 0]}

    monkeypatch.setattr(KaipanlaHttpProvider, "_request_json", fake_request)
    p = KaipanlaHttpProvider()
    res = p.fetch_sentiment_snapshot(date="2026-12-21", today_iso="2026-12-22")

    assert res["ok"] is True
    assert res["data"]["date"] == "2026-12-21"
    assert res["data"]["strength"] == 74
    assert res["data"]["limit_up_count"] == 86
    assert res["data"]["highest_board"] == 4
    assert res["data"]["ladder"] == [77, 3, 5, 1, 0]
