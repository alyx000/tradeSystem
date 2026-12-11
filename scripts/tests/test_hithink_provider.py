"""HithinkProvider 单元测试（纯离线 mock，覆盖凭据加载、限频重试、分页与校验）。"""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from providers.hithink_provider import (
    HithinkProvider,
    date_to_shanghai_midnight_ms,
    load_hithink_api_key,
    normalize_thscode,
    normalize_trade_date,
)


class _FakeResp:
    def __init__(self, status_code=200, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def test_load_api_key_priority_and_credentials_file(tmp_path, monkeypatch):
    cred = tmp_path / "credentials.env"
    cred.write_text("# comment\nHITHINK_FINANCE_API_KEY='file-key-123'\n", encoding="utf-8")
    monkeypatch.delenv("HITHINK_FINANCE_API_KEY", raising=False)

    assert load_hithink_api_key({"credentials_file": str(cred)}) == "file-key-123"
    monkeypatch.setenv("HITHINK_FINANCE_API_KEY", "env-key-456")
    assert load_hithink_api_key({"credentials_file": str(cred)}) == "env-key-456"
    assert load_hithink_api_key({"api_key": "cfg-key-789", "credentials_file": str(cred)}) == "cfg-key-789"


def test_initialize_graceful_when_missing_key(tmp_path, monkeypatch):
    monkeypatch.delenv("HITHINK_FINANCE_API_KEY", raising=False)
    p = HithinkProvider({"credentials_file": str(tmp_path / "missing.env")})
    assert p.initialize() is False
    res = p.get_hot_stock_list_history("2026-12-11")
    assert not res.success
    assert "未配置" in res.error


def test_rate_limit_retry_and_secret_not_leaked():
    calls = []
    sleeps = []
    secret = "sk-super-secret-never-leak"

    def fake_req(url, params=None, headers=None, timeout=None):
        calls.append((url, params, headers))
        if len(calls) == 1:
            return _FakeResp(429, {}, {"Retry-After": "0.5"})
        if len(calls) == 2:
            return _FakeResp(200, {"code": 4001, "message": "rate limit"})
        return _FakeResp(
            200,
            {
                "code": 0,
                "message": "success",
                "data": {"date": "2026-12-11", "date_ms": 1, "item": [{"thscode": "000158.SZ", "name": "常山北明", "rank": 1}]},
            },
        )

    p = HithinkProvider({"api_key": secret, "_request_fn": fake_req, "_sleep": sleeps.append})
    assert p.initialize() is True
    res = p.get_hot_stock_list_history("2026-12-11")
    assert res.success
    assert len(calls) == 3
    assert sleeps == [0.5, 1.6]
    assert res.data["items"][0]["thscode"] == "000158.SZ"

    # Auth failure never leaks API key
    p_bad = HithinkProvider(
        {
            "api_key": secret,
            "_request_fn": lambda *a, **kw: _FakeResp(200, {"code": 2003, "message": "Invalid API key"}),
            "_sleep": lambda _: None,
        }
    )
    bad_res = p_bad.get_hot_stock_list_history("2026-12-11")
    assert not bad_res.success
    assert secret not in bad_res.error
    assert "2003" in bad_res.error


def test_auction_snapshot_batches_over_100_and_dedups():
    seen_batches = []

    def fake_req(url, params=None, headers=None, timeout=None):
        codes = params["thscodes"].split(",")
        seen_batches.append(len(codes))
        return _FakeResp(
            200,
            {
                "code": 0,
                "message": "success",
                "request_id": f"req-{len(seen_batches)}",
                "data": {
                    "timestamp": 1796952305000,
                    "auction_phase": "closed",
                    "data_status": "ready",
                    "total": len(codes),
                    "item": [{"thscode": c, "name": f"S{c[:6]}", "auction_price": 10.0} for c in codes],
                },
            },
        )

    codes = [f"60{i:04d}.SH" for i in range(105)] + ["600000.SH", "920185.BJ"]
    p = HithinkProvider({"api_key": "k", "_request_fn": fake_req, "_sleep": lambda _: None})
    res = p.get_auction_snapshot(codes, stage="final")
    assert res.success
    assert seen_batches == [100, 6]
    assert res.data["total"] == 106
    assert res.data["items"][-1]["thscode"] == "920185.BJ"


def test_limit_break_pool_pagination_and_total_check():
    day = "2026-12-11"
    expected_ms = date_to_shanghai_midnight_ms(day)

    def fake_req(url, params=None, headers=None, timeout=None):
        assert params["date_ms"] == expected_ms
        page = params["page"]
        if page == 1:
            return _FakeResp(
                200,
                {
                    "code": 0,
                    "data": {
                        "timestamp": 1796980000000,
                        "pagination": {"total": 2, "pages": 2, "size": 200, "page": 1},
                        "item": [{"thscode": "600001.SH", "name": "甲"}],
                    },
                },
            )
        return _FakeResp(
            200,
            {
                "code": 0,
                "data": {
                    "timestamp": 1796980000000,
                    "pagination": {"total": 2, "pages": 2, "size": 200, "page": 2},
                    "item": [{"thscode": "000001.SZ", "name": "乙"}],
                },
            },
        )

    p = HithinkProvider({"api_key": "k", "_request_fn": fake_req, "_sleep": lambda _: None})
    res = p.get_limit_break_pool(day)
    assert res.success
    assert res.data["total"] == 2
    assert len(res.data["items"]) == 2
    assert res.data["trade_date"] == day

    # Mismatch total must fail
    p_bad = HithinkProvider(
        {
            "api_key": "k",
            "_request_fn": lambda *a, **kw: _FakeResp(
                200,
                {
                    "code": 0,
                    "data": {
                        "timestamp": 1,
                        "pagination": {"total": 5, "pages": 1, "size": 200, "page": 1},
                        "item": [{"thscode": "600001.SH", "name": "甲"}],
                    },
                },
            ),
            "_sleep": lambda _: None,
        }
    )
    bad = p_bad.get_limit_break_pool(day)
    assert not bad.success
    assert "未核齐" in bad.error


def test_normalize_helpers():
    assert normalize_trade_date("20261211") == "2026-12-11"
    assert normalize_trade_date("2026-12-11") == "2026-12-11"
    assert normalize_thscode("920185.bj") == "920185.BJ"
    with pytest.raises(ValueError):
        normalize_trade_date("2026-13-40")
    with pytest.raises(ValueError):
        normalize_thscode("bad")
