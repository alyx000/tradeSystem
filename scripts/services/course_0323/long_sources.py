"""按事实日读取认证完成月与本月至今日线。完成月以交易系统原认证为准。"""

import math
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache

from services.course_model_scanner import _canonical_json_sha256
from services.monthly_pattern import market, repository
from utils.realtime_quote import SHANGHAI_TZ, shanghai_now

from . import long_rules as r
from . import sources
from . import weekly_sources as ws


@lru_cache(maxsize=512)
def _when(value):
    # 月线表 fetched_at / 认证派生事实 created_at 取自 SQLite datetime('now')。
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.astimezone(SHANGHAI_TZ)


def observed(value, day):
    local = _when(value)
    return local.date().isoformat() <= day and local <= shanghai_now()


def month_days(conn, day):
    start = date.fromisoformat(day).replace(day=1)
    result = []
    for stamp, flag in conn.execute(
        "SELECT date,is_open FROM trade_calendar WHERE exchange='SSE' AND date BETWEEN ? AND ? ORDER BY date",
        (start.isoformat(), day),
    ):
        if stamp != start.isoformat() or flag not in (0, 1):
            raise ValueError("月内日历不连续")
        if flag:
            result.append(stamp)
        start += timedelta(days=1)
    if start != date.fromisoformat(day) + timedelta(days=1) or not result:
        raise ValueError("月内日历不足")
    return result


def window(data, ends, n):
    rows = data[-n:]
    if len(rows) != n or [x["date"] for x in rows] != ends[-n:]:
        raise ValueError("月线不连续")
    return rows


def completed(conn, day, codes, width=r.MONTHS):
    prev = (date.fromisoformat(day).replace(day=1) - timedelta(days=1)).isoformat()
    return _certified(conn, day, codes, width, prev)


def _certified(conn, day, codes, width, prev):
    end = month_days(conn, prev)[-1]
    dates = [
        row[0]
        for row in conn.execute(
            "SELECT month_end FROM monthly_pattern_bar_manifests WHERE month_end<=? ORDER BY month_end DESC LIMIT ?",
            (prev, width),
        )
    ][::-1]
    market.validate_consecutive_month_ends(dates, expected_months=width)
    if dates[-1] != end or repository.existing_month_ends(conn, dates) != set(dates):
        raise ValueError("最近完整月尚未认证或历史月份缺失")
    manifests = repository.load_month_bar_manifests(conn, dates)
    market.validate_month_manifest_sequence(manifests)
    if any(not observed(item["fetched_at"], day) for item in manifests):
        raise ValueError("当时尚无认证完成月")
    lookup = {c[:6]: c for c in codes}
    if len(lookup) != len(codes):
        raise ValueError("证券代码冲突")
    groups = defaultdict(list)
    derived = 0
    for row in repository.load_effective_month_bars(conn, dates):
        code = lookup.get(row["stock_code"])
        if not code or not observed(row["fetched_at"], day):
            continue
        if row["source"] == "derived_daily_certified":
            derived += 1
        elif row["source"] != "tushare:monthly+adj_factor":
            continue
        groups[code].append(
            {
                "date": row["month_end"],
                "close": row["close"],
                "factor": row["adj_factor"],
                "volume": row["volume"],
            }
        )
    return (
        groups,
        dates,
        {
            "source": "monthly_pattern_bars",
            "from": dates[0],
            "through": end,
            "months": len(dates),
            "derived": derived,
            "manifest_sha256": _canonical_json_sha256(manifests),
            "sha256": _canonical_json_sha256(groups),
        },
    )


def price_history(conn, root, day, codes):
    """业绩只用月末收盘。月初发布间隙可核对确切末日，不能借此认证月 K 或掩盖已知损坏。"""
    try:
        return completed(conn, day, codes, r.POSITION_MONTHS)
    except (*ws.BAD_INPUT, market.SourceCoverageError):
        prev = date.fromisoformat(day).replace(day=1) - timedelta(days=1)
        end = month_days(conn, prev.isoformat())[-1]
        known = conn.execute(
            "SELECT fetched_at FROM monthly_pattern_bar_manifests WHERE month_end=?", (end,)
        ).fetchone()
        if known and observed(known[0], day):
            raise
    earlier = (prev.replace(day=1) - timedelta(days=1)).isoformat()
    rows, dates, receipt = _certified(conn, day, codes, r.POSITION_MONTHS - 1, earlier)
    market_rows, daily = sources.daily(root, end)
    frame, factors = ws._frame(root, [end], codes)
    verified = 0
    for code, bars in rows.items():
        try:
            last = current_month(code, frame[code], [end], market_rows[code])
        except ws.BAD_INPUT:
            continue
        bars.append({k: last[k] for k in ("date", "close", "factor")})
        verified += 1
    receipt["close_only"] = {"date": end, "verified": verified, "daily": daily, "factors": factors}
    return rows, [*dates, end], receipt


def current_month(code, rows, dates, day_bar):
    seq = sorted(rows, key=lambda x: x["trade_date"])
    if [x["trade_date"] for x in seq] != dates or any(x["ts_code"] != code for x in seq):
        raise ValueError("月内日线日期或代码不符")
    last = seq[-1]
    if not all(
        math.isclose(r.finite(last[k], positive=True), day_bar[k], rel_tol=1e-9, abs_tol=1e-7)
        for k in ("close", "vol", "amount")
    ):
        raise ValueError("收盘量价冲突")
    return {
        "date": dates[-1],
        "close": last["close"],
        "factor": r.finite(last["adj_factor"], positive=True),
        "volume": sum(r.finite(b["vol"], positive=True) for b in seq) * 100,
        "amount": sum(r.finite(b["amount"], positive=True) for b in seq) * 1000,
    }


def current(conn, root, day, market_rows):
    dates = month_days(conn, day)
    if dates[-1] != day:
        raise ValueError("观察日并非开放日")
    data, receipt = ws._frame(root, dates, market_rows.keys())
    previews, prices = {}, {}
    for code, bar in market_rows.items():
        rows = data.get(code, [])
        try:
            # 月中停牌可能使累计量不可核，但仍可独立核验今日因子与收盘。
            tail = [b for b in rows if b["trade_date"] == day]
            prices[code] = current_month(code, tail, [day], bar)
            previews[code] = current_month(code, rows, dates, bar)
        except ws.BAD_INPUT:
            continue
    return previews, prices, {**receipt, "dates": dates, "prices": len(prices), "previews": len(previews)}
