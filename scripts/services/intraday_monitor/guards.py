"""上海交易时段、交易日历与实时行情新鲜度守卫。"""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, time, timedelta

from db.connection import get_readonly_connection
from utils.realtime_quote import (
    SHANGHAI_TZ, MAX_QUOTE_AGE, MAX_FUTURE_SKEW,
    shanghai_now, _parse_quote_date, quote_datetime, quote_is_fresh,
)


# launchd 按分钟唤起，进程通常会晚数秒进入 Python。结束边界保留到下一
# 分钟（不含），确保 11:30 / 15:00 这一分钟的 tick 能真正执行。
MORNING = (time(9, 30), time(11, 31))
AFTERNOON = (time(13, 0), time(15, 1))
CLOSE_FINALIZATION = (time(15, 0), time(15, 6))


def is_intraday_session(now: datetime) -> bool:
    local = shanghai_now(now)
    current = local.time().replace(tzinfo=None)
    return MORNING[0] <= current < MORNING[1] or AFTERNOON[0] <= current < AFTERNOON[1]


def is_close_finalization_window(now: datetime) -> bool:
    """允许相对 5 分钟节拍在收盘后补取一次 15:00 终态行情。"""
    local = shanghai_now(now)
    current = local.time().replace(tzinfo=None)
    return CLOSE_FINALIZATION[0] <= current < CLOSE_FINALIZATION[1]


def confirmed_trade_day(day: str, db_path=None) -> bool | None:
    """仅接受上交所明确的 0/1 标记；证据不足时不能认作开市或休市。"""
    try:
        with closing(get_readonly_connection(db_path)) as conn:
            row = conn.execute(
                "SELECT is_open FROM trade_calendar WHERE date = ? AND exchange = 'SSE'",
                (day,),
            ).fetchone()
            if row is None or row["is_open"] not in (0, 1):
                return None
            return row["is_open"] == 1
    except Exception:
        return None


def previous_open_dates(day: str, limit: int, db_path=None) -> list[str] | None:
    """逐个自然日回溯上交所日历，任一缺口或非法标记均阻断整个窗口。"""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        return None
    try:
        cursor_day = date.fromisoformat(day)
        dates = []
        with closing(get_readonly_connection(db_path)) as conn:
            rows = conn.execute(
                "SELECT date, is_open FROM trade_calendar "
                "WHERE exchange = 'SSE' AND date < ? ORDER BY date DESC",
                (cursor_day.isoformat(),),
            )
            for row in rows:
                cursor_day -= timedelta(days=1)
                if row["date"] != cursor_day.isoformat() or row["is_open"] not in (0, 1):
                    return None
                if row["is_open"] == 1:
                    dates.append(row["date"])
                    if len(dates) == limit:
                        return dates[::-1]
    except Exception:
        return None
    return None
