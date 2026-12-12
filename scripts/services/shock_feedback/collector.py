"""从本地 `raw_interface_payloads` 读取严重异常波动事件。

只读，不触发采集：事件由 `cmd_post` 的 `post_extended` 每日落库。本模块的职责是
把多份 payload（同一事件会被多天的回溯采集重复带回）折叠成唯一事件集。
"""
from __future__ import annotations

import datetime
import sqlite3

from db import queries as Q
from services.shock_feedback import constants as C


def _shift_days(date: str, days: int) -> str:
    return (datetime.date.fromisoformat(date) + datetime.timedelta(days=days)).isoformat()


def _collection_count(conn: sqlite3.Connection, date_from: str, date_to: str) -> int:
    """区间内该接口跑过几次采集。

    `status` 必须含 `'empty'`：`ingest_service._store_payload` 写的是
    `"success" if rows else "empty"`，即「采集成功但当天无个股触发」落的是 `empty`
    （真实库 125 行），而 `'partial'` 从未被写入过。只认 success 会把一整段安静窗口
    误判成采集中断，每晚推一条假的「数据源失败」告警——这正是四态契约要杜绝的伪装。
    行数是否为空由 `load_events` 表达，本查询只回答「采集跑过没有」。
    """
    row = conn.execute(
        """
        SELECT COUNT(*) AS n
        FROM raw_interface_payloads
        WHERE interface_name = ?
          AND biz_date >= ?
          AND biz_date <= ?
          AND status IN ('success', 'empty', 'partial')
        """,
        (C.RAW_INTERFACE_NAME, date_from, date_to),
    ).fetchone()
    return int(row["n"]) if row else 0


def has_source(conn: sqlite3.Connection, *, target_date: str, lookback_days: int) -> bool:
    """窗口内是否存在该接口的采集记录。

    区分「窗口内确实没有个股触发严重异动」（合法 empty）与「采集从没跑过」（source_failed）——
    两者的事件集都是空的，只有这个查询能把它们分开。
    """
    return _collection_count(conn, _shift_days(target_date, -lookback_days), target_date) > 0


def has_fresh_source(conn: sqlite3.Connection, *, target_date: str) -> bool:
    """目标日当天是否跑过采集。

    单看 `has_source` 不够：窗口内留着前几天的旧 payload 时，即使目标日 `post` 采集
    整个失败，事件集仍能从历史 payload 拼出来，报告会以 `ok` 呈现，而当日新触发的票
    静默缺席——恰恰是最该告警的失败模式。目标日无采集证据时须降级为 `partial` 并显式
    列出缺口，不能当作「今天没有新触发」。
    """
    return _collection_count(conn, target_date, target_date) > 0


def load_events(
    conn: sqlite3.Connection,
    *,
    target_date: str,
    lookback_days: int = C.DEFAULT_LOOKBACK_DAYS,
    reason: str = C.DEFAULT_REASON,
) -> list[dict]:
    """取回看窗口内、指定 reason 的严重异动事件，按触发日升序。

    去重键是 `(code, 触发日)` 而非 code：同一只票在窗口内二次触发是独立事件
    （如万邦医药 2026-07-13 与 2026-08-13），合并会丢掉后一次的反馈。

    biz_date 下界故意不设——同一事件会被后续多天的回溯采集重复带回，且早期事件
    可能只存在于较晚的 payload 里；按 biz_date 裁窗口会漏事件。窗口过滤统一按
    事件自身的触发日（`trade_date_norm`）做。
    """
    window_start = _shift_days(target_date, -lookback_days)
    rows = Q.list_raw_interface_rows(
        conn,
        interface_name=C.RAW_INTERFACE_NAME,
        biz_date_from="0001-01-01",
        biz_date_to=target_date,
    )
    events: dict[tuple[str, str], dict] = {}
    for row in rows:
        if row.get("reason") != reason:
            continue
        code = row.get("code") or row.get("ts_code")
        trigger = row.get("trade_date_norm")
        if not code or not trigger:
            continue
        if not (window_start <= trigger <= target_date):
            continue
        events[(code, trigger)] = {
            "code": code,
            "name": row.get("name") or "",
            "trigger_date": trigger,
            "market": row.get("trade_market") or "",
            "reason": reason,
            "period": row.get("period_norm") or "",
        }
    return sorted(events.values(), key=lambda e: (e["trigger_date"], e["code"]))
