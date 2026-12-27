"""按现有归档的名义日期还原余额，可能含事后补录。不采集、不补写。"""
from __future__ import annotations

from datetime import date, timedelta
import json
import math
import sqlite3

FULL = "BSE+SSE+SZSE"
SCOPES = (FULL, "SSE+SZSE")


def open_days(conn, end, n):
    """只保留截至截止日的连续 SSE 日历，缺自然日就停止。"""
    try:
        day = date.fromisoformat(end)
        if day.isoformat() != end:
            return []
        rows = conn.execute(
            "SELECT date,is_open FROM trade_calendar WHERE exchange='SSE' AND date<=? "
            "ORDER BY date DESC LIMIT ?", (end, n * 2 + 31))
        days = []
        for offset, (key, flag) in enumerate(rows):
            if key != (day - timedelta(days=offset)).isoformat() or flag not in (0, 1):
                break
            if flag:
                days.append(key)
            if len(days) == n:
                break
        return days[::-1] if days and days[0] == end else []
    except (TypeError, ValueError, OverflowError, sqlite3.OperationalError):
        return []


def positive(value):
    if type(value) in (float, int) and 0 < value < math.inf:
        return value
    return None


def _point(snapshot, day, balance, meta):
    try:
        values = json.loads(balance)
        info = json.loads(meta)
        scope = info["market_scope"]
        if scope not in SCOPES or info.get("analysis_trade_date", day) != day:
            return None
        if info.get("source") == "akshare:margin" and scope == FULL:
            return None
        amounts = {}
        for key in ("total", "sse", "szse"):
            item = values.get(key)
            amounts[key + "_yi"] = positive(item.get("latest_yi")) if isinstance(item, dict) else None
        if amounts["total_yi"] is None:
            return None
        return dict(trade_date=day, snapshot_date=snapshot, market_scope=scope, **amounts)
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def balances(conn, asof, days, *, scope=None):
    """限定快照日和真实交易日。未指定口径时同日优先保留沪深北。"""
    if not days:
        return {}
    try:
        rows = conn.execute(
            """SELECT date,data_trade_date,balance_json,meta_json
               FROM margin_index_correlation_daily
               WHERE date BETWEEN ? AND ? ORDER BY date""",
            (days[0], asof))
    except sqlite3.OperationalError:
        return {}
    valid = set(days)
    points = {}
    latest_invalid = False
    for snapshot, day, balance, meta in rows:
        latest_invalid = True
        try:
            if (date.fromisoformat(snapshot).isoformat() != snapshot
                    or day not in valid or day > snapshot):
                continue
        except (TypeError, ValueError):
            continue
        latest_invalid = False
        point = _point(snapshot, day, balance, meta)
        if not point and scope is None:
            # 真实日已披露却无法解析，不能退回前一天并当作正常滞后。
            points.setdefault(day, {})
        if not point or (scope is not None and point["market_scope"] != scope):
            continue
        if points.get(day, {}).get("market_scope") == FULL and point["market_scope"] != FULL:
            continue
        points[day] = point
    # 面板按最近一次披露核验，最新事实日不合法时不回退到旧窗口。
    return {} if scope is None and latest_invalid else points


def balance_history(conn, asof, cutoff, scope, n=60):
    """以请求日已有快照的两融真实末日截止，缺日或口径不同均断线。"""
    scope = scope if scope in SCOPES else None
    days = open_days(conn, cutoff, n) if scope else []
    points = balances(conn, asof, days, scope=scope)
    if points.get(cutoff, {}).get("snapshot_date") != asof:
        points = {}
    series = []
    for day in days:
        point = points.get(day)
        if not point:
            point = dict(trade_date=day, snapshot_date=None, market_scope=None,
                         total_yi=None, sse_yi=None, szse_yi=None)
        series.append(point)
    covered = sum(p["total_yi"] is not None for p in series)
    return dict(available=bool(covered), days=n, scope=scope, series=series, covered=covered,
                status="complete" if covered == n else "partial" if covered else "missing_data")
