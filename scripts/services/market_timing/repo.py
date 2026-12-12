"""market_timing_signal 表读写（一指数一天一行快照）。

upsert 按 PK(trade_date, index_code)：同日重跑刷新(refreshed)、不产生重复行。
日线底分型生命周期由 scanner 从 bars 无状态推导；本层只负责同日同指数幂等落库与查询。
"""
from __future__ import annotations

import json
import sqlite3

# JSON 文本列：DB 存字符串、业务层始终持结构。序列化/反序列化在本层收口——
# 否则每个消费者（formatter / web_payload / 未来的 API 路由）都要各自写一份
# 「str-or-dict 多态容错解析」，改口径就得同步改 N 处。
# **只含本次新增的两列**。既有 `fractal_json` 曾被顺手纳入以求「统一」，但那会把
# `list_signals`（含 CLI `market-timing signals --json`）里该字段的类型从转义字符串
# 悄悄改成嵌套对象——是新功能不需要、却对外破坏契约的改动（门2 codex medium）。
# 精准修改优先于 DRY：新列走结构化往返，老列保持原样。
_JSON_COLUMNS = ("ma_state_json", "ma_events_json")

# upsert 写入列（updated_at 由 SQL 单独写 datetime('now')；created_at 用表默认）
_COLUMNS = (
    "trade_date", "index_code", "index_name", "close", "change_pct",
    "swing_pivot_date", "swing_pivot_type", "swing_pivot_price",
    "fib_day_count", "fib_hit", "fib_near",
    "fractal_status", "fractal_low_date", "fractal_low_price", "fractal_confirm_date", "fractal_json",
    "resonance_count", "market_amount_yi", "amount_pctile_20d",
    "limit_down_count", "advance", "decline",
    "ma_state_json", "ma_events_json", "data_source",
)


def dumps_or_none(value):
    """结构 → JSON 文本；None / 空列表 → None（DB 落 NULL 表「无」，不落 "null"/"[]"）。"""
    if value is None or value == []:
        return None
    return json.dumps(value, ensure_ascii=False)


def loads_or_none(raw):
    """JSON 文本 → 结构；空/损坏 → None（老数据缺列、手工写入的脏值都不炸调用方）。"""
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _rows(cur) -> list[dict]:
    cols = [c[0] for c in cur.description]
    out = []
    for r in cur.fetchall():
        d = dict(zip(cols, r))
        for c in _JSON_COLUMNS:
            if c in d:
                d[c] = loads_or_none(d[c])
        out.append(d)
    return out


def upsert_signal(conn: sqlite3.Connection, row: dict) -> None:
    """按 (trade_date, index_code) upsert。冲突即刷新所有列(refreshed)。

    JSON 列接受结构或已序列化文本（内存行与 DB 行形状一致，dry_run 路径无需特判）。
    """
    placeholders = ",".join("?" for _ in _COLUMNS)
    updates = ",".join(f"{c}=excluded.{c}" for c in _COLUMNS if c not in ("trade_date", "index_code"))
    sql = (
        f"INSERT INTO market_timing_signal ({','.join(_COLUMNS)}, updated_at) "
        f"VALUES ({placeholders}, datetime('now')) "
        f"ON CONFLICT(trade_date, index_code) DO UPDATE SET {updates}, updated_at=datetime('now')"
    )
    values = []
    for c in _COLUMNS:
        v = row.get(c)
        values.append(dumps_or_none(v) if (c in _JSON_COLUMNS and not isinstance(v, str)) else v)
    conn.execute(sql, values)


def list_signals(
    conn: sqlite3.Connection, *, date: str | None = None, index_code: str | None = None, limit: int = 50
) -> list[dict]:
    """只读查询：指定 date 返回当日全部指数；否则返回最近 limit 行。"""
    where, params = [], []
    if date:
        where.append("trade_date=?")
        params.append(date)
    if index_code:
        where.append("index_code=?")
        params.append(index_code)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    sql = f"SELECT * FROM market_timing_signal{clause} ORDER BY trade_date DESC, index_code"
    if not date:
        sql += f" LIMIT {int(limit)}"
    return _rows(conn.execute(sql, params))
