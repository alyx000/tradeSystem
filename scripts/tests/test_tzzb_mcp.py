"""Unit tests for shared TZZB MCP client helpers in automations._tzzb_mcp."""
from __future__ import annotations

import pytest

from automations._tzzb_mcp import (
    ACCOUNT_PARAMS,
    account_arguments,
    parse_tool_payload,
)


def test_parse_tool_payload_accepts_structured_content_and_fenced_json():
    assert parse_tool_payload({"structuredContent": {"ok": True}}) == {"ok": True}
    fenced = {
        "content": [
            {"type": "text", "text": "```json\n{\"items\": [1, 2]}\n```"},
        ]
    }
    assert parse_tool_payload(fenced) == {"items": [1, 2]}


def test_parse_tool_payload_rejects_errors_and_invalid_content():
    with pytest.raises(ValueError, match="TZZB 工具失败"):
        parse_tool_payload({"isError": True, "structuredContent": {"ok": True}})
    with pytest.raises(ValueError, match="TZZB 返回格式未核验"):
        parse_tool_payload({"content": [{"type": "text", "text": "not-json"}]})


def test_account_arguments_deduplicates_and_validates():
    accounts = {key: [] for key in ACCOUNT_PARAMS}
    accounts["fund_key"] = [
        {"param": "fundKey", "id": " A1 "},
        {"param": "fundKey", "id": "A1"},
        {"param": "fundKey", "id": "B2"},
    ]
    assert account_arguments(accounts) == {
        "fundKey": "A1,B2",
        "rzrqFundKey": "",
        "manualId": "",
        "fundId": "",
        "custId": "",
    }


@pytest.mark.parametrize(
    "bad_accounts,match",
    [
        ({}, "TZZB 账户分类未核验"),
        (
            {**{k: [] for k in ACCOUNT_PARAMS}, "fund_key": [{"param": "wrong", "id": "A1"}]},
            "TZZB 账户标识未核验",
        ),
        (
            {**{k: [] for k in ACCOUNT_PARAMS}, "fund_key": [{"param": "fundKey", "id": "A1,B2"}]},
            "TZZB 账户标识未核验",
        ),
    ],
)
def test_account_arguments_rejects_invalid_shapes(bad_accounts, match):
    with pytest.raises(ValueError, match=match):
        account_arguments(bad_accounts)
