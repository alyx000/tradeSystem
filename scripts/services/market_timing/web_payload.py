"""market-timing 复盘网站 payload 构建（只读，供盘面概览面板）。

build_daily_payload：某交易日 6 指数信号 + 市场级上下文（表格/卡片）。
build_history_payload：市场级序列（共振数 / 成交额地量分位 随时间，趋势图）。
非ST收盘跌停读取同日盘后归档；另列择时快照留存的结果，供对照旧报告。
"""
from __future__ import annotations

import sqlite3

from . import limit_down, repo, risk_panel


def _common(rows, key):
    """部分指数重跑可能留下新旧两份市场上下文，不能按行顺序选一份。"""
    value = rows[0].get(key)
    if not all(row.get(key) == value for row in rows):
        return None
    if key == "amount_pctile_20d":
        return value if type(value) in (int, float) and 0 <= value <= 1 else None
    if key == "market_amount_yi":
        return risk_panel.positive(value)
    return value if type(value) is int and value >= 0 else None

# 表格用的逐指数字段（市场级列单独放 context，不在每行重复）。
# JSON 列由 repo.list_signals 解析成结构后原样透出，此处只做「DB 列名 → payload 键名」改名。
_SIGNAL_FIELDS = (
    "index_code", "index_name", "close", "change_pct",
    "swing_pivot_date", "swing_pivot_type", "swing_pivot_price",
    "fib_day_count", "fib_hit", "fib_near",
    "fractal_status", "fractal_low_date", "fractal_low_price", "fractal_confirm_date",
)
_JSON_FIELD_ALIASES = {"ma_state_json": "ma_state", "ma_events_json": "ma_events"}


def build_daily_payload(conn: sqlite3.Connection, date: str) -> dict:
    """某交易日 payload。无数据 → available=False（前端优雅显示"暂无"）。"""
    try:
        rows = repo.list_signals(conn, date=date)
    except sqlite3.OperationalError as exc:
        if str(exc) != "no such table: market_timing_signal":
            raise
        rows = []
    if not rows:
        return {"date": date, "available": False, "resonance_count": 0,
                "context": {}, "signals": []}
    advance, decline = _common(rows, "advance"), _common(rows, "decline")
    if advance is None or decline is None:
        advance = decline = None
    down_fact = limit_down.archive_fact(conn, date)
    context = {
        "market_amount_yi": _common(rows, "market_amount_yi"),
        "amount_pctile_20d": _common(rows, "amount_pctile_20d"),
        "advance": advance,
        "decline": decline,
        "limit_down_count": down_fact["count"],
        "limit_down_fact": down_fact,
        "recorded_limit_down": limit_down.recorded_fact(rows, date),
    }
    signals = []
    for r in rows:
        sig = {k: r.get(k) for k in _SIGNAL_FIELDS}
        # 周/月均线状态（课程方向判断框架）：老数据缺列/损坏 → repo 已归一为 None，
        # 前端按"暂无"处理；events 空态统一给 [] 便于前端直接 map。
        for col, alias in _JSON_FIELD_ALIASES.items():
            sig[alias] = r.get(col)
        sig["ma_events"] = sig["ma_events"] or []
        signals.append(sig)
    return {
        "date": date,
        "available": True,
        "resonance_count": _common(rows, "resonance_count"),
        "context": context,
        "signals": signals,
        "risk_panel": risk_panel.build_panel(conn, date, signals, down_fact),
    }


def build_history_payload(conn: sqlite3.Connection, days: int, end_date: str | None = None) -> dict:
    """市场级序列（按日去重，升序）。共振数 + 成交额地量分位随时间。

    end_date 给定时只取 trade_date <= end_date 的窗口——复盘历史日期时**不得**带出该日之后
    的未来数据（前瞻偏差是复盘工具的大忌）。
    """
    days = max(1, min(days, 120))
    # 用相同的一致性校验处理旧表缺列、单侧缺值和重跑差异。
    where = "WHERE trade_date <= ? " if end_date else ""
    params: list = [end_date] if end_date else []
    params.append(days)
    cols = {row[1] for row in conn.execute("PRAGMA table_info(market_timing_signal)")}
    if "trade_date" not in cols:
        return {"requested_days": days, "series": []}
    resonance = "resonance_count" if "resonance_count" in cols else "NULL"
    amount = "amount_pctile_20d" if "amount_pctile_20d" in cols else "NULL"
    cur = conn.execute(
        f"SELECT trade_date, {resonance}, {amount} "
        "FROM market_timing_signal WHERE trade_date IN ("
        f"SELECT DISTINCT trade_date FROM market_timing_signal {where}"
        "ORDER BY trade_date DESC LIMIT ?) ORDER BY trade_date",
        params,
    )
    groups = {}
    for day, count, pct in cur:
        groups.setdefault(day, []).append({"resonance_count": count, "amount_pctile_20d": pct})
    series = [
        {"date": d, "date_short": d[5:], "resonance_count": _common(rows, "resonance_count"),
         "amount_pctile_20d": _common(rows, "amount_pctile_20d")}
        for d, rows in groups.items()
    ]
    return {"requested_days": days, "series": series}
