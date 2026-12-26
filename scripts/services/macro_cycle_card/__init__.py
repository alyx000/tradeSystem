"""「中美利率与美元周期」只读宏观参照卡服务包。

边界约束：
- 仅做只读宏观与跨资产对照，不改 20:00 盘后主任务，不写 SQLite 业务表，不推送，不输出买卖建议；
- 所有外部网络与本地只读 SQLite 源独立失败隔离，缺失不补零、不跨缺口推断；
- 可选本地原子归档至 `data/reports/macro-cycle-card/<YYYY-MM-DD>/`，强制要求 `--input-by` 与 SHA256 校验。
"""
from __future__ import annotations

from .analyzer import (
    ASHARE_TRANSMISSION_GROUPS,
    DXY_REFERENCE_LEVELS,
    analyze_macro_cycle_card,
)
from .archive import (
    DEFAULT_ARCHIVE_ROOT,
    SCHEMA_VERSION,
    archive_macro_cycle_card,
    load_archived_macro_cycle_card,
)
from .renderer import render_macro_cycle_html, render_macro_cycle_markdown
from .sources import (
    DEFAULT_DB_PATH,
    collect_macro_cycle_inputs,
    load_local_ashare_sector_history,
    parse_akshare_bond_zh_us_rate,
    parse_akshare_cpi,
    parse_akshare_money_supply,
    parse_sina_forex_kline,
    parse_sina_global_futures_kline,
    parse_tushare_cn_cpi,
    parse_tushare_cn_m,
    parse_tushare_cn_ppi,
    parse_tushare_us_tycr,
    parse_yahoo_chart_daily,
)

__all__ = [
    "ASHARE_TRANSMISSION_GROUPS",
    "DEFAULT_ARCHIVE_ROOT",
    "DEFAULT_DB_PATH",
    "DXY_REFERENCE_LEVELS",
    "SCHEMA_VERSION",
    "analyze_macro_cycle_card",
    "archive_macro_cycle_card",
    "collect_macro_cycle_inputs",
    "load_archived_macro_cycle_card",
    "load_local_ashare_sector_history",
    "parse_akshare_bond_zh_us_rate",
    "parse_akshare_cpi",
    "parse_akshare_money_supply",
    "parse_sina_forex_kline",
    "parse_sina_global_futures_kline",
    "parse_tushare_cn_cpi",
    "parse_tushare_cn_m",
    "parse_tushare_cn_ppi",
    "parse_tushare_us_tycr",
    "parse_yahoo_chart_daily",
    "render_macro_cycle_html",
    "render_macro_cycle_markdown",
]
