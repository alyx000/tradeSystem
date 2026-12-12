"""严格的 SSE 开放日轴与上海时钟。"""

from datetime import UTC, date, datetime, timedelta

from services.board_break_intraday.data import TZ, digest


def stamp(value, *, naive=None):
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        if not naive:
            raise ValueError("时刻缺少时区")
        parsed = parsed.replace(tzinfo=naive)
    return parsed.astimezone(TZ)


def local(day, clock):
    return stamp(day + "T" + clock, naive=TZ)


def sql_stamp(raw):
    # 本库 SQLite CURRENT_TIMESTAMP 的语义为 UTC。
    return stamp(raw, naive=UTC)


def calendar(db, start, end, inputs):
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if (
        first.year < 1900
        or first > last
        or (last - first).days > 3660
        or first.isoformat() != start
        or last.isoformat() != end
    ):
        raise ValueError("无效历史区间")
    # 课程三最长需要前 46 个开放日，仅预热可见的历史，不越过未知日。
    begin = first - timedelta(days=90)
    rows = list(
        db.execute(
            "SELECT date,is_open FROM trade_calendar WHERE exchange='SSE' AND date BETWEEN ? AND ? ORDER BY date",
            (begin.isoformat(), end),
        )
    )
    values = dict(rows)
    if len(rows) != len(values):
        raise ValueError("SSE 日历重复")
    # 预热区只取连续前缀，任何未知日均不可跨越。
    axis = {}
    today = last
    while today >= begin:
        key = today.isoformat()
        if values.get(key) not in (0, 1):
            if today >= first:
                raise ValueError(f"SSE 日历缺失或非法 {key}")
            break
        axis[key] = values[key]
        today -= timedelta(days=1)
    inputs["sqlite:trade_calendar:SSE"] = {"sha256": digest(axis), "rows": len(axis)}
    history = sorted(d for d, open_ in axis.items() if open_)
    days = [d for d in history if d >= start]
    if not days:
        raise ValueError("区间无 SSE 开放日")
    return history, days
