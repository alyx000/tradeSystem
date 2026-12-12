"""ETF 份额记录的交易日期与展示口径。"""
from __future__ import annotations

import json
import math
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta


def etf_trade_date(value) -> str | None:
    if isinstance(value, datetime):
        value = value.date()
    text = str(value).strip()
    if len(text) == 8 and text.isdigit():
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    if len(text) != 10:
        return None
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def latest_etf_share_pair(records, requested_date: str):
    """取请求日及之前的最近两个披露日，同日冲突不足以证明份额变化。"""
    by_date = {}
    for raw_date, share, size in records:
        day = etf_trade_date(raw_date)
        if day and day <= requested_date:
            by_date.setdefault(day, []).append((share, size))

    dates = sorted(by_date)[-2:]
    if len(dates) != 2:
        raise ValueError("份额历史不足两个披露日")
    pair = []
    for day in dates:
        entries = by_date[day]
        shares = {float(str(share).replace(",", "")) for share, _ in entries}
        if len(shares) != 1 or not all(map(math.isfinite, shares)):
            raise ValueError(f"{day} 份额同日冲突或非有限值")
        pair.append((day, shares.pop(), entries[0][1]))
    return pair


def etf_share_value(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def label_etf_flow(rows, requested_date: str, *, previous_session: str | None = None) -> list[dict]:
    """兼容旧归档，且只从真实日期推断滞后。"""
    if isinstance(rows, str):
        try:
            rows = json.loads(rows)
        except ValueError:
            return []
    requested_date = etf_trade_date(requested_date)
    if not requested_date or not isinstance(rows, list):
        return []

    result = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        row = dict(row)
        for key in ("shares_change_billion", "total_shares_billion", "fund_size_billion"):
            if key in row:
                row[key] = etf_share_value(row[key])
        as_of = etf_trade_date(row.get("as_of_date"))
        prev = etf_trade_date(row.get("prev_date"))
        if not (as_of and prev and prev < as_of <= requested_date):
            result.append({**row, "as_of_date": None, "prev_date": None, "is_lagged": None,
                           "date_label": "份额日期未核验"})
            continue
        lagged = as_of != requested_date
        suffix = ""
        if lagged:
            suffix = "（T-1滞后）" if as_of == previous_session else "（披露滞后）"
        result.append({**row, "as_of_date": as_of, "prev_date": prev, "is_lagged": lagged,
                       "date_label": f"截至 {as_of}{suffix}"})
    return result


def etf_previous_session(requested_date: str, *, conn=None, db_path=None) -> str | None:
    """交易日历优先。日期相邻或只跨周末时，可在日历无反证时识别 T-1。"""
    from utils.trade_date import verified_previous_session

    requested_date = etf_trade_date(requested_date)
    if not requested_date:
        return None
    requested_day = date.fromisoformat(requested_date)
    if requested_day.weekday() >= 5:
        return None
    candidate = requested_day - timedelta(days=1)
    while candidate.weekday() >= 5:
        candidate -= timedelta(days=1)
    adjacent = candidate.isoformat()

    def resolve(read_conn):
        previous = verified_previous_session(read_conn, requested_date)
        if previous:
            return previous
        closed = read_conn.execute(
            "SELECT 1 FROM trade_calendar WHERE date IN (?, ?) AND is_open = 0 AND exchange = 'SSE'",
            (adjacent, requested_date),
        ).fetchone()
        return None if closed else adjacent

    try:
        if conn is not None:
            return resolve(conn)
        from db.connection import get_readonly_connection

        with closing(get_readonly_connection(db_path)) as read_conn:
            return resolve(read_conn)
    except (sqlite3.Error, ValueError):
        return adjacent
