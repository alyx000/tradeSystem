"""显式补齐监控所需的 SSE 年历；不在查规则、预览规则或定时检查时联网补库。"""
from contextlib import closing
from datetime import date, timedelta
import sqlite3

from db.connection import get_db, get_readonly_connection
from .guards import shanghai_now


def _verified_days(year, rows):
    first = date(year, 1, 1)
    expected = {(first + timedelta(days=i)).strftime("%Y%m%d")
                for i in range((date(year + 1, 1, 1) - first).days)}
    by_day = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("exchange") != "SSE":
            raise ValueError("仅接受上交所日历")
        day, flag = row.get("cal_date"), row.get("is_open")
        if day not in expected or day in by_day or type(flag) is not int or flag not in (0, 1):
            raise ValueError("交易日历日期、唯一性或开市标识异常")
        by_day[day] = row
    if by_day.keys() != expected:
        raise ValueError("交易日历未覆盖全年自然日")
    previous = by_day[f"{year}0101"].get("pretrade_date")
    if not isinstance(previous, str) or len(previous) != 8 or not previous.isascii() or not previous.isdigit():
        raise ValueError("年初前交易日缺失或异常")
    anchor = date.fromisoformat(previous)
    if anchor.year != year - 1 or anchor.weekday() >= 5:
        raise ValueError("年初前交易日异常")
    days = {}
    for day, row in sorted(by_day.items()):
        if row.get("pretrade_date") != previous:
            raise ValueError(f"前交易日链不一致：{day}")
        d = date.fromisoformat(day)
        if row["is_open"]:
            if d.weekday() >= 5:
                raise ValueError(f"周末开市标识异常：{day}")
            previous = day
        days[d.isoformat()] = row["is_open"]
    if not 200 <= sum(days.values()) <= 255:
        raise ValueError("全年交易日数量异常")
    return days, anchor.isoformat()


def _missing(conn, year, days, anchor):
    # 年初休市段即使整段引用同一错误日期，也不得与已知的上年收尾记录矛盾。
    for day, flag in conn.execute(
        "SELECT date, is_open FROM trade_calendar WHERE exchange='SSE' AND date >= ? AND date < ?",
        (anchor, f"{year}-01-01"),
    ):
        if flag != int(day == anchor):
            raise ValueError("年初前交易日与本地上年日历冲突")
    missing = days.copy()
    for day, flag, exchange in conn.execute(
        "SELECT date, is_open, exchange FROM trade_calendar WHERE date >= ? AND date < ?",
        (f"{year}-01-01", f"{year + 1}-01-01"),
    ):
        if exchange != "SSE" or day not in missing or missing.pop(day) != flag:
            raise ValueError(f"本地记录与上交所日历冲突：{day}，未覆盖")
    return missing


def sync_calendar(*, year, input_by, provider, dry_run=False, db_path=None, now=None):
    """预览只读；正式写入取得写锁后重新核对，只插入缺失日期。"""
    at = shanghai_now(now)
    if not isinstance(input_by, str) or not input_by.strip() or not input_by.isprintable():
        return {"status": "error", "error": "缺少有效请求者"}
    receipt = dict(year=year, input_by=input_by.strip(), at=at.isoformat(), source="tushare:trade_cal")
    if year not in (at.year, at.year + 1):
        return {**receipt, "status": "error", "error": "仅支持上海当年或下一年"}
    try:
        if not provider or not provider.initialize():
            raise ValueError
        result = provider.get_trade_calendar(f"{year}-01-01")
        if not result.success or result.source != receipt["source"] or not result.data:
            raise ValueError
    except Exception:
        return {**receipt, "status": "error", "error": "未取得 Tushare 上交所交易日历"}
    try:
        days, anchor = _verified_days(year, result.data)
        with closing(get_readonly_connection(db_path)) as conn:
            missing = _missing(conn, year, days, anchor)
        if not dry_run and missing:
            with get_db(db_path) as conn:
                conn.execute("BEGIN IMMEDIATE")
                missing = _missing(conn, year, days, anchor)
                conn.executemany("INSERT INTO trade_calendar(date, is_open, exchange) VALUES (?, ?, 'SSE')",
                                 missing.items())
                if _missing(conn, year, days, anchor):
                    raise ValueError("交易日历写入不完整")
        return {**receipt, "status": "preview" if dry_run else "ok",
                "calendar_days": len(days), "open_days": sum(days.values()),
                "missing": len(missing), "inserted": 0 if dry_run else len(missing)}
    except (sqlite3.Error, TypeError, ValueError) as exc:
        return {**receipt, "status": "error", "error": str(exc)}
