"""AkShare 宏观日历：空日与来源失败不可混淆。"""
from __future__ import annotations

from unittest.mock import MagicMock

import pandas as pd

from providers.akshare_provider import AkshareProvider
from providers.base import DataResult


def _provider() -> AkshareProvider:
    provider = AkshareProvider({})
    provider._initialized = True
    provider.ak = MagicMock()
    return provider


def test_single_day_exception_is_failure_not_healthy_empty():
    provider = _provider()
    provider.ak.news_economic_baidu.side_effect = RuntimeError("source down")

    result = provider.get_macro_calendar("2026-07-29")

    assert result.success is False
    assert result.data is None
    assert "source down" in result.error


def test_single_day_empty_dataframe_is_healthy_empty():
    provider = _provider()
    provider.ak.news_economic_baidu.return_value = pd.DataFrame()

    result = provider.get_macro_calendar("2026-07-29")

    assert result.success is True
    assert result.data == []


def test_range_uses_verified_public_source(monkeypatch):
    payload = {"events": [], "receipt": {"status": "complete", "covered_dates": ["2026-09-08"]}}
    fetch = MagicMock(return_value=payload)
    monkeypatch.setattr("providers.macro_calendar_source.fetch_calendar_range", fetch)
    result = _provider().get_macro_calendar_range("2026-09-08", "2026-09-08")
    assert result.success
    assert result.data == payload
    assert result.source == "wallstreetcn:macrodatas"
    fetch.assert_called_once_with("2026-09-08", "2026-09-08")


def test_calendar_range_rejects_invalid_source_receipt(monkeypatch):
    fetch = MagicMock(side_effect=ValueError("2026-07-30 覆盖缺失"))
    monkeypatch.setattr("providers.macro_calendar_source.fetch_calendar_range", fetch)
    result = _provider().get_macro_calendar_range("2026-07-29", "2026-07-31")
    assert not result.success and result.data is None
    assert "2026-07-30" in result.error
