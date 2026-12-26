"""历史样卡沿用逐日缓存，不引入年度回测任务。"""
from typing import Any


class _CachedFormalProvider:
    """只读内存代理：全部走正式分页与校验接口，避免三模式重复请求同一交易日。"""

    def __init__(self, raw: Any):
        self._raw = raw
        self._daily: dict[str, Any] = {}
        self._lu: dict[str, Any] = {}
        self._basic: dict[str, Any] = {}
        self._adj: dict[str, Any] = {}
        self._susp: dict[str, Any] = {}
        self._limits: dict[str, Any] = {}
        self._cal: dict[str, Any] = {}

    def get_trade_calendar(self, d: str):
        yr = d[:4]
        if yr not in self._cal:
            self._cal[yr] = self._raw.get_trade_calendar(d)
        return self._cal[yr]

    def get_market_daily_quotes(self, d: str):
        if d not in self._daily:
            self._daily[d] = self._raw.get_market_daily_quotes(d)
        return self._daily[d]

    def get_limit_up_list(self, d: str):
        if d not in self._lu:
            self._lu[d] = self._raw.get_limit_up_list(d)
        return self._lu[d]

    def get_daily_basic(self, d: str):
        if d not in self._basic:
            self._basic[d] = self._raw.get_daily_basic(d)
        return self._basic[d]

    def get_adj_factor(self, d: str):
        if d not in self._adj:
            self._adj[d] = self._raw.get_adj_factor(d)
        return self._adj[d]

    def get_suspend_list(self, d: str):
        if d not in self._susp:
            fn = getattr(self._raw, "get_suspend_list", None)
            self._susp[d] = fn(d) if callable(fn) else None
        return self._susp[d]

    def get_stock_limit_prices(self, d: str):
        if d not in self._limits:
            fn = getattr(self._raw, "get_stock_limit_prices", None)
            self._limits[d] = fn(d) if callable(fn) else None
        return self._limits[d]
