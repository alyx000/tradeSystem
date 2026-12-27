"""margin_index_correlation 复盘网站 payload（只读，供复盘「1.大盘」section）。

build_daily_payload：某交易日两融×指数联动快照（背离/水位趋势/领先滞后/同步相关四维）。
读 margin_index_correlation_daily；无记录 → available=False（前端优雅显示「暂无」）。
"""
from __future__ import annotations

import sqlite3
from datetime import date as _date

from . import repo
from .history import balance_history


def build_daily_payload(conn: sqlite3.Connection, date: str) -> dict:
    """某交易日 payload。无数据 → available=False。"""
    try:
        record = repo.get(conn, date)
    except sqlite3.OperationalError as exc:
        if "no such table: margin_index_correlation_daily" not in str(exc):
            raise
        record = None
    except (ValueError, TypeError, IndexError):
        return {"date": date, "available": False, "status": "source_failed"}
    if not record:
        return {"date": date, "available": False}
    cutoff = record["data_trade_date"]
    meta = record["meta"] if record["meta"] is not None else {}
    try:
        valid = (_date.fromisoformat(date).isoformat() == date
                 and _date.fromisoformat(cutoff).isoformat() == cutoff <= date
                 and isinstance(meta, dict) and meta.get("analysis_trade_date", cutoff) == cutoff)
    except (TypeError, ValueError):
        valid = False
    if not valid:
        return {"date": date, "available": False, "status": "source_failed"}
    return {**record, "available": True,
            "balance_history": balance_history(conn, date, cutoff, meta.get("market_scope"))}
