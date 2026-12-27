"""日期、时间戳和计价证据。所有读取均使用调用方给出的只读路径。"""
from __future__ import annotations

import calendar
import math
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

from services.board_break_intraday.data import TZ
from services.review_visual_context import load_visual_context

SOURCE_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, sqlite3.Error, OverflowError)


def number(v):
    if isinstance(v, bool) or v is None:
        return None
    try:
        n = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if math.isfinite(n) else None


def positive(v):
    n = number(v)
    return n if n is not None and n > 0 else None


def stamp(s, zone=timezone.utc):
    """SQLite datetime('now') 为 UTC，行情信封未带时区的时间须显式传 TZ。"""
    if not isinstance(s, str) or not re.match(r"^\d{4}-\d\d-\d\d[ T]\d\d:\d\d", s):
        raise ValueError("记录未提供明确时刻")
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=zone)
    return dt.astimezone(TZ)


def before(day, clock=time(9, 15)):
    return datetime.combine(date.fromisoformat(day), clock, TZ)


def compact(s):
    return s.replace("-", "")


def month_start(day):
    """滚动一个自然月，区间为（上月同日，事实日]，月末截至上月末。"""
    end = date.fromisoformat(day)
    prev = end.replace(day=1) - timedelta(days=1)
    clamp = min(end.day, calendar.monthrange(prev.year, prev.month)[1])
    return (prev.replace(day=clamp) + timedelta(days=1)).isoformat()


@dataclass(frozen=True)
class Window:
    report: str
    fact: str
    start: str
    base: str
    days: list[str]
    history: list[str]
    following: str | None

    def prior(self, day):
        i = self.history.index(day)
        if i < 1:
            raise ValueError("上一开放日缺失")
        return self.history[i - 1]


def resolve_window(conn, path, report):
    ctx = load_visual_context(path, report)
    if ctx["status"] != "complete":
        raise ValueError("复核日至事实日的 SSE 日历不完整")
    end = ctx["fact_date"]
    start = month_start(end)
    first = date.fromisoformat(end) - timedelta(days=395)
    rows = conn.execute(
        "SELECT date,is_open,exchange FROM trade_calendar WHERE exchange='SSE' AND date BETWEEN ? AND ? ORDER BY date",
        (first.isoformat(), report),
    )
    opens = []
    # 只取连续核验过的尾段，较早日期缺口不能被跳过。
    cursor = date.fromisoformat(report)
    for d, flag, exchange in reversed(list(rows)):
        if d != cursor.isoformat() or exchange != "SSE" or flag not in (0, 1):
            break
        if flag:
            opens.append(d)
        cursor -= timedelta(days=1)
    history = list(reversed(opens))
    if not history or history[-1] != end or history[0] >= start:
        raise ValueError("近月与期初的逐自然日 SSE 日历未核全")
    days = [d for d in history if d >= start]
    base = history[history.index(days[0]) - 1]
    follow = None
    cursor = date.fromisoformat(end) + timedelta(days=1)
    for d, flag, exchange in conn.execute(
        "SELECT date,is_open,exchange FROM trade_calendar WHERE exchange='SSE' AND date>? ORDER BY date LIMIT 31", (end,)
    ):
        if d != cursor.isoformat() or exchange != "SSE" or flag not in (0, 1):
            break
        if flag:
            follow = d
            break
        cursor += timedelta(days=1)
    return Window(report, end, start, base, days, history, follow)


def usable(item, day):
    """只接受无显式失败、日期与事实日一致的分项。父信封另行校验。"""
    if not isinstance(item, dict) or not item:
        return False
    if any(item.get(k) for k in ("error", "errors", "_error", "_errors", "partial", "_partial", "source_failed")):
        return False
    if any(item.get(k, "ok") not in ("ok", "success", "complete") for k in ("status", "_status")):
        return False
    if any(item.get(k, True) is not True for k in ("success", "_success")):
        return False
    for key in ("date", "trade_date", "as_of", "source_date"):
        if key in item:
            raw = item[key]
            if not isinstance(raw, str):
                return False
            try:
                if raw not in (day, compact(day)) and stamp(raw, TZ).date().isoformat() != day:
                    return False
            except (ValueError, OverflowError):
                return False
    return True
