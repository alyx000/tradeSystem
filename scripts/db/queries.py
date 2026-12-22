"""常用查询封装：提供面向业务的 Python API，隔离 SQL 细节。"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime
from typing import Any

from .dual_write import _normalize_stock_code_for_match
from .schema import holding_code_norm_sql


# ──────────────────────────────────────────────────────────────
# 通用辅助
# ──────────────────────────────────────────────────────────────

def _row_to_dict(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    return dict(row)


def _rows_to_list(rows: list[sqlite3.Row]) -> list[dict]:
    return [dict(r) for r in rows]


def _scrub_decommissioned_market_fields(row: dict | None) -> dict | None:
    """读取边界统一剔除已下线的北向净额（口径存疑）。

    沪深交易所 2024-08-16 起停更北向每日净流入，旧库历史行可能已存入口径存疑的假
    净额；全行读取（get_daily_market / range / prev）一律置空，避免经 /api/market/{date}、
    /review/{date}/prefill 等接口继续外泄。不改库内历史归档，仅在服务时置空。
    """
    if row is not None and "northbound_net" in row:
        row["northbound_net"] = None
    return row


def _fts_match_expr(keyword: str) -> str:
    """将关键词转为 FTS5 MATCH 表达式。对中文用短语匹配。"""
    safe = keyword.replace('"', '""')
    return f'"{safe}"'


def _extract_raw_payload_rows(payload_json: str) -> list[dict]:
    try:
        payload = json.loads(payload_json)
    except (TypeError, ValueError, json.JSONDecodeError):
        return []
    rows = payload.get("rows")
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


# ──────────────────────────────────────────────────────────────
# Teachers / Teacher Notes
# ──────────────────────────────────────────────────────────────

def get_or_create_teacher(conn: sqlite3.Connection, name: str,
                          platform: str | None = None,
                          schedule: str | None = None) -> int:
    """获取或创建老师，返回 teacher_id。"""
    row = conn.execute("SELECT id FROM teachers WHERE name = ?", (name,)).fetchone()
    if row:
        return row["id"]
    conn.execute(
        """
        INSERT INTO teachers (name, platform, schedule) VALUES (?, ?, ?)
        ON CONFLICT(name) DO NOTHING
        """,
        (name, platform, schedule),
    )
    row = conn.execute("SELECT id FROM teachers WHERE name = ?", (name,)).fetchone()
    if row is None:  # pragma: no cover - defensive guard for a corrupted schema
        raise sqlite3.IntegrityError(f"failed to create or find teacher: {name}")
    return row["id"]


def insert_teacher_note(conn: sqlite3.Connection, *, teacher_id: int, date: str,
                        title: str, **kwargs: Any) -> int:
    """插入一条老师笔记，返回 note_id。"""
    cols = ["teacher_id", "date", "title"]
    vals: list[Any] = [teacher_id, date, title]
    for k in ("source_type", "input_by", "core_view", "position_advice",
              "obsidian_path", "tags", "key_points", "sectors", "avoid", "raw_content",
              "mentioned_stocks", "source_platform", "source_url", "source_article_id",
              "published_at", "fetched_at", "content_sha256"):
        if k in kwargs and kwargs[k] is not None:
            cols.append(k)
            v = kwargs[k]
            vals.append(json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v)
    placeholders = ", ".join("?" * len(cols))
    sql = f"INSERT INTO teacher_notes ({', '.join(cols)}) VALUES ({placeholders})"
    cur = conn.execute(sql, vals)
    return cur.lastrowid  # type: ignore[return-value]


def check_watchlist_exists(conn: sqlite3.Connection, stock_code: str) -> bool:
    """判断股票代码是否已在关注池中（status != 'removed'）。"""
    row = conn.execute(
        "SELECT id FROM watchlist WHERE stock_code = ? AND status != 'removed'",
        (stock_code,),
    ).fetchone()
    return row is not None


def get_teacher_note_by_id(conn: sqlite3.Connection, note_id: int) -> dict[str, Any] | None:
    """按 id 读取老师笔记（含 teacher_name）。"""
    row = conn.execute(
        "SELECT n.*, t.name AS teacher_name FROM teacher_notes n "
        "JOIN teachers t ON t.id = n.teacher_id WHERE n.id = ?",
        (note_id,),
    ).fetchone()
    return dict(row) if row else None


# 与 db watchlist-add 的 argparse choices 一致
WATCHLIST_TIERS = frozenset({"tier1_core", "tier2_watch", "tier3_sector"})


def validate_mentioned_stocks_entries(stocks: list[Any]) -> None:
    """校验 mentioned_stocks 数组每项为 JSON 对象；否则抛出 ValueError。"""
    for i, stock in enumerate(stocks):
        if not isinstance(stock, dict):
            raise ValueError(
                f"mentioned_stocks[{i}] must be a JSON object, got {type(stock).__name__}"
            )


def normalize_watchlist_tier(raw: Any) -> str:
    """非法或缺省 tier 降级为 tier3_sector（与 CLI watchlist-add 合法值对齐）。"""
    if raw is None or raw == "":
        return "tier3_sector"
    t = str(raw).strip()
    if t in WATCHLIST_TIERS:
        return t
    return "tier3_sector"


def sync_watchlist_from_mentioned_stocks(
    conn: sqlite3.Connection,
    *,
    note_id: int,
    note_date: str,
    title: str,
    teacher_name: str | None,
    stocks: list[Any],
    input_by: str | None = None,
) -> dict[str, list[dict]]:
    """根据笔记中的 mentioned_stocks 写入关注池（已存在则跳过）。返回 added / skipped。"""
    if not isinstance(stocks, list):
        raise ValueError("mentioned_stocks must be a JSON array")
    validate_mentioned_stocks_entries(stocks)
    reason = f"{teacher_name} · {title}" if teacher_name else f"老师观点: {title}"
    added: list[dict] = []
    skipped: list[dict] = []
    for stock in stocks:
        code = (stock.get("code") or "").strip()
        if not code:
            continue
        name = (stock.get("name") or "").strip() or code
        tier = normalize_watchlist_tier(stock.get("tier"))
        sector = stock.get("sector")
        if check_watchlist_exists(conn, code):
            skipped.append({"code": code, "name": name})
            continue
        wl_kwargs: dict[str, Any] = {
            "stock_code": code,
            "stock_name": name,
            "tier": tier,
            "add_date": note_date,
            "add_reason": reason,
            "source_note_id": note_id,
        }
        if sector:
            wl_kwargs["sector"] = sector
        if input_by:
            wl_kwargs["input_by"] = input_by
        wid = insert_watchlist(conn, **wl_kwargs)
        added.append({"watchlist_id": wid, "code": code, "name": name, "tier": tier})
    return {"added": added, "skipped": skipped}


def _teacher_note_like_pattern(keyword: str) -> str:
    """LIKE 字面量：转义 % _ !，配合 ESCAPE '!'。"""
    k = keyword.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return f"%{k}%"


def search_teacher_notes(conn: sqlite3.Connection, keyword: str,
                         teacher_name: str | None = None,
                         date_from: str | None = None,
                         date_to: str | None = None,
                         limit: int = 50,
                         offset: int = 0) -> list[dict]:
    """搜索老师笔记（LIKE 模式，对中文可靠；数据量 <5000 行/年，性能无忧）。"""
    like_pat = _teacher_note_like_pattern(keyword)
    sql = """
        SELECT n.*, t.name as teacher_name
        FROM teacher_notes n
        JOIN teachers t ON n.teacher_id = t.id
        WHERE (n.title LIKE ? ESCAPE '!' OR n.core_view LIKE ? ESCAPE '!' OR n.key_points LIKE ? ESCAPE '!'
               OR n.sectors LIKE ? ESCAPE '!' OR n.avoid LIKE ? ESCAPE '!' OR n.raw_content LIKE ? ESCAPE '!')
    """
    params: list[Any] = [like_pat] * 6
    if teacher_name:
        sql += " AND t.name = ?"
        params.append(teacher_name)
    if date_from:
        sql += " AND n.date >= ?"
        params.append(date_from)
    if date_to:
        sql += " AND n.date <= ?"
        params.append(date_to)
    sql += " ORDER BY n.date DESC LIMIT ? OFFSET ?"
    params.extend([limit, max(0, offset)])
    return _rows_to_list(conn.execute(sql, params).fetchall())


def get_teacher_timeline(conn: sqlite3.Connection, teacher_id: int,
                         date_from: str | None = None,
                         date_to: str | None = None) -> list[dict]:
    """获取指定老师的笔记时间线。"""
    sql = "SELECT * FROM teacher_notes WHERE teacher_id = ?"
    params: list[Any] = [teacher_id]
    if date_from:
        sql += " AND date >= ?"
        params.append(date_from)
    if date_to:
        sql += " AND date <= ?"
        params.append(date_to)
    sql += " ORDER BY date DESC"
    return _rows_to_list(conn.execute(sql, params).fetchall())


def list_teachers(conn: sqlite3.Connection) -> list[dict]:
    return _rows_to_list(conn.execute("SELECT * FROM teachers ORDER BY name").fetchall())


# ──────────────────────────────────────────────────────────────
# Note Attachments
# ──────────────────────────────────────────────────────────────

def insert_attachment(conn: sqlite3.Connection, note_id: int,
                      file_path: str, file_type: str | None = None,
                      description: str | None = None) -> int:
    cur = conn.execute(
        "INSERT INTO note_attachments (note_id, file_path, file_type, description) VALUES (?, ?, ?, ?)",
        (note_id, file_path, file_type, description),
    )
    return cur.lastrowid  # type: ignore[return-value]


# ──────────────────────────────────────────────────────────────
# Calendar Events
# ──────────────────────────────────────────────────────────────

def insert_calendar_event(conn: sqlite3.Connection, **kwargs: Any) -> int:
    cols, vals = [], []
    for k in ("date", "time", "event", "impact", "category", "source",
              "country", "prior", "expected", "actual", "note"):
        if k in kwargs and kwargs[k] is not None:
            cols.append(k)
            vals.append(kwargs[k])
    placeholders = ", ".join("?" * len(cols))
    cur = conn.execute(
        f"INSERT INTO calendar_events ({', '.join(cols)}) VALUES ({placeholders})", vals,
    )
    return cur.lastrowid  # type: ignore[return-value]


def get_calendar_range(conn: sqlite3.Connection, date_from: str, date_to: str,
                       impact: str | None = None,
                       category: str | None = None) -> list[dict]:
    sql = "SELECT * FROM calendar_events WHERE date >= ? AND date <= ?"
    params: list[Any] = [date_from, date_to]
    if impact:
        sql += " AND impact = ?"
        params.append(impact)
    if category:
        sql += " AND category = ?"
        params.append(category)
    sql += " ORDER BY date, time"
    return _rows_to_list(conn.execute(sql, params).fetchall())


def list_raw_interface_rows(
    conn: sqlite3.Connection,
    *,
    interface_name: str,
    biz_date_from: str,
    biz_date_to: str,
) -> list[dict]:
    """按业务日期范围展开 raw_interface_payloads 中的 rows。"""
    rows = conn.execute(
        """
        SELECT payload_json
        FROM raw_interface_payloads
        WHERE interface_name = ?
          AND biz_date >= ?
          AND biz_date <= ?
          AND status IN ('success', 'partial')
        ORDER BY biz_date, inserted_at
        """,
        (interface_name, biz_date_from, biz_date_to),
    ).fetchall()
    out: list[dict] = []
    for row in rows:
        out.extend(_extract_raw_payload_rows(row["payload_json"]))
    return out


def get_latest_raw_interface_rows(
    conn: sqlite3.Connection,
    *,
    interface_name: str,
    biz_date: str,
    inclusive: bool = True,
    exact_date: bool = False,
) -> list[dict]:
    """读取某接口最近一次成功落库的 rows。

    :param exact_date: 仅返回给定事实日的记录，优先于 inclusive。
    :param inclusive: True（默认）取 biz_date <= 给定日期；False 取严格早于（< 给定日期），
        用于需要「前一交易日」语义的场景（如以前收为基准算涨跌停价）。
    """
    cmp_op = "=" if exact_date else ("<=" if inclusive else "<")
    row = conn.execute(
        f"""
        SELECT payload_json
        FROM raw_interface_payloads
        WHERE interface_name = ?
          AND biz_date {cmp_op} ?
          AND status IN ('success', 'partial')
        ORDER BY biz_date DESC, inserted_at DESC
        LIMIT 1
        """,
        (interface_name, biz_date),
    ).fetchone()
    if not row:
        return []
    return _extract_raw_payload_rows(row["payload_json"])


def list_raw_interface_daily_payloads(
    conn: sqlite3.Connection,
    *,
    interface_name: str,
    limit: int,
) -> list[dict]:
    """按日返回某接口最近 limit **天**的 payload 快照（biz_date 新→旧）：
    [{biz_date, status, row_count, rows}]。

    与 list_raw_interface_rows（跨日 flatten、只留 success/partial）不同，本函数保留
    逐日粒度与 status/row_count——供「真空日鉴别」类消费方（如研报覆盖行业趋势）区分
    合法 empty 日与有效日。limit 语义=天数：同一 biz_date 多行（不同 dedupe_key）时按
    inserted_at DESC, id DESC 取最新一份（不能用 MAX(id)——upsert 走 ON CONFLICT DO
    UPDATE 只刷新 inserted_at 不换 id，重采后低 id 的 canonical 行才是最新快照），
    且不让同日多行吃掉天数配额。rows 仅在 status='success' 时解析（不叠 row_count
    条件——row_count 为 NULL/0 的 success 行交给 payload 内容说话，规避 falsy-0
    误杀）；解析失败/空返 []，消费方可据 status+row_count 与空 rows 的组合识别脏 payload。
    """
    fetched = conn.execute(
        """
        SELECT biz_date, status, row_count, payload_json
        FROM raw_interface_payloads
        WHERE id IN (
            SELECT id FROM (
                SELECT id, biz_date,
                       ROW_NUMBER() OVER (
                           PARTITION BY biz_date
                           ORDER BY inserted_at DESC, id DESC
                       ) AS rn
                FROM raw_interface_payloads
                WHERE interface_name = ?
            )
            WHERE rn = 1
            ORDER BY biz_date DESC
            LIMIT ?
        )
        ORDER BY biz_date DESC
        """,
        (interface_name, limit),
    ).fetchall()
    out: list[dict] = []
    for row in fetched:
        status = row["status"]
        rows = _extract_raw_payload_rows(row["payload_json"]) if status == "success" else []
        out.append({"biz_date": row["biz_date"], "status": status,
                    "row_count": row["row_count"], "rows": rows})
    return out


def get_raw_interface_daily_payloads_for_dates(
    conn: sqlite3.Connection,
    *,
    interface_name: str,
    biz_dates: list[str],
) -> list[dict]:
    """按给定业务日读取逐日最新 canonical payload，不扫描无关日期的大 JSON。

    返回结构与 :func:`list_raw_interface_daily_payloads` 相同；同一 ``biz_date`` 仍按
    ``inserted_at DESC, id DESC`` 选最新一份，调用方给出的历史日期不会受“最近 N 日”
    窗口影响。
    """
    dates = sorted(set(biz_dates))
    if not dates:
        return []
    placeholders = ",".join("?" for _ in dates)
    fetched = conn.execute(
        f"""
        SELECT biz_date, status, row_count, payload_json
        FROM (
            SELECT biz_date, status, row_count, payload_json,
                   ROW_NUMBER() OVER (
                       PARTITION BY biz_date
                       ORDER BY inserted_at DESC, id DESC
                   ) AS rn
            FROM raw_interface_payloads
            WHERE interface_name = ?
              AND biz_date IN ({placeholders})
        )
        WHERE rn = 1
        ORDER BY biz_date DESC
        """,
        (interface_name, *dates),
    ).fetchall()
    out: list[dict] = []
    for row in fetched:
        status = row["status"]
        rows = _extract_raw_payload_rows(row["payload_json"]) if status == "success" else []
        out.append({"biz_date": row["biz_date"], "status": status,
                    "row_count": row["row_count"], "rows": rows})
    return out


def raw_interface_biz_dates(
    conn: sqlite3.Connection,
    *,
    interface_name: str,
    since: str,
) -> set[str]:
    """某接口自 since（含）以来已有 payload 的 biz_date 集合。

    注意：这里只回答「该日是否落过 payload」，不判断可用性；「该日数据是否可用」
    须走 list_raw_interface_daily_payloads（最新快照 + 可解析行），两个口径不要混用——
    回补类消费方若拿本函数当完成态，坏 payload/最新为 empty 的日将永远不被重采。
    """
    sql = ("SELECT DISTINCT biz_date FROM raw_interface_payloads "
           "WHERE interface_name = ? AND biz_date >= ?")
    return {row[0] for row in conn.execute(sql, (interface_name, since))}


# ──────────────────────────────────────────────────────────────
# Holdings
# ──────────────────────────────────────────────────────────────

_HOLDING_INSERTABLE = (
    "stock_code", "stock_name", "market", "sector", "shares",
    "entry_date", "entry_price", "current_price", "stop_loss",
    "target_price", "position_ratio", "status", "entry_reason", "note",
    "thesis_id", "input_by",
)

_HOLDINGS_UPDATABLE = frozenset({
    "stock_code", "stock_name", "market", "sector", "shares",
    "entry_date", "entry_price", "current_price", "stop_loss",
    "target_price", "position_ratio", "status", "entry_reason", "note",
    "thesis_id", "input_by",
})


def _active_holdings_by_code(conn: sqlite3.Connection, stock_code: str) -> list[dict]:
    norm = _normalize_stock_code_for_match(stock_code)
    if not norm:
        return []
    rows = conn.execute(
        f"""
        SELECT *
        FROM holdings
        WHERE status = 'active' AND {holding_code_norm_sql('stock_code')} = ?
        ORDER BY (updated_at IS NOT NULL) DESC, updated_at DESC, id DESC
        """,
        (norm,),
    ).fetchall()
    return _rows_to_list(rows)


def holding_thesis_conflicts(conn: sqlite3.Connection, stock_code: str, thesis_id: int | None) -> bool:
    """成交派生持仓前按与 upsert 相同的代码口径核对已有归属。"""
    return conn.execute(
        f"""
        SELECT 1 FROM holdings
         WHERE status = 'active' AND {holding_code_norm_sql('stock_code')} = ?
           AND thesis_id IS NOT NULL AND thesis_id IS NOT ?
         LIMIT 1
        """,
        (_normalize_stock_code_for_match(stock_code), thesis_id),
    ).fetchone() is not None


def close_holding_from_execution(
    conn: sqlite3.Connection, stock_code: str, thesis_id: int | None, *, bind_unlinked: bool,
) -> int:
    """仅关闭同思路或尚未关联的同码持仓。导入可补关联，历史对账保留未关联状态。"""
    return conn.execute(
        f"""
        UPDATE holdings
           SET shares = 0, status = 'closed', input_by = 'system',
               thesis_id = COALESCE(thesis_id, ?), updated_at = datetime('now')
         WHERE status = 'active' AND {holding_code_norm_sql('stock_code')} = ?
           AND (thesis_id IS NULL OR thesis_id = ?)
        """,
        (thesis_id if bind_unlinked else None, _normalize_stock_code_for_match(stock_code), thesis_id),
    ).rowcount


_SYSTEM_INPUT_BY = "system"


def _shanghai_today() -> str:
    import datetime
    from zoneinfo import ZoneInfo
    return datetime.datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()


def is_strict_iso_date(v) -> bool:
    """严格 YYYY-MM-DD 校验（CLI/API 共用）。正则 + 解析双重：Python 3.11+ 的
    fromisoformat 接受 `20260701`/ISO week 等宽格式,单靠它会把非规范值持久化,
    下游按字符串比较 entry_date 时静默失配（收尾门 round4）。"""
    import re
    from datetime import date as _d

    if not isinstance(v, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        return False
    try:
        _d.fromisoformat(v)
        return True
    except ValueError:
        return False


def upsert_holding(conn: sqlite3.Connection, **kwargs: Any) -> int:
    # 写入审计：insert 缺省 "system"(列不留 NULL)；审计强制发生在 CLI(required)/API(缺省 web)
    # 边界。缺省只挂 insert 分支——update 分支仅显式传入时覆盖，否则内部补账路径
    # (dual_write/repair/lifecycle)会把既有行的 manual/web 静默改写成 system。
    # 并发安全(门2 round3 high-2)：update 走条件 UPDATE(WHERE status='active')——先查后写
    # 的窗口内若另一连接把行 close，无条件按缓存 id 更新会篡改/复活 closed 行；条件更新
    # rowcount=0 时 fallback 到 insert(重新开仓语义=新建行)。并发 insert 撞 active 唯一
    # partial index 时重试一次(另一连接刚建了行 → 本次转 update)。
    #
    # entry_date 空值归一(收尾门 round3/4 high)：API body 直传时键可能存在但值为
    # null/空串——setdefault 挡不住(键在)、update 的 None 过滤挡不住空串(会把历史
    # 日期覆盖成 '')。**精确判断 None/空串**(truthiness 会把 False/0 也吞成缺省)：
    # 仅这两种视为未提供 pop 掉(insert 走缺省 today,update 不携带);其余非法形态
    # 由入口层校验拒绝(API 422/CLI argparse),不在此静默转换。
    if "entry_date" in kwargs and kwargs["entry_date"] in (None, ""):
        kwargs.pop("entry_date")
    code = kwargs.get("stock_code")
    target_status = kwargs.get("status")
    for _attempt in (0, 1):
        if code and target_status in (None, "active"):
            active_rows = _active_holdings_by_code(conn, str(code))
            if active_rows:
                holding_id = int(active_rows[0]["id"])
                payload = {k: v for k, v in kwargs.items()
                           if k in _HOLDINGS_UPDATABLE and v is not None}
                if not payload:
                    return holding_id
                if update_holding_if_active(conn, holding_id, **payload):
                    return holding_id
                # 行在窗口内被 close：closed 行不可变，走 insert 新建

        ins = dict(kwargs)
        ins.setdefault("input_by", _SYSTEM_INPUT_BY)
        # entry_date 缺省原子化(收尾门 round2 high):只在真正执行 INSERT 时落上海当日。
        # 入口层"先查 active 再解析缺省"存在 TOCTOU——查行与写入之间另一连接创建了带
        # 真实历史日期的持仓,入口会把解析好的"今天"经 update 覆盖历史日期;挂在 insert
        # 分支则 update 路径永不携带缺省值,历史日期天然不可被缺省请求覆盖。
        # update 保留原值 = payload 只含显式传入字段,本已成立。
        ins.setdefault("entry_date", _shanghai_today())
        cols, vals = [], []
        for k in _HOLDING_INSERTABLE:
            if k in ins and ins[k] is not None:
                cols.append(k)
                vals.append(ins[k])
        placeholders = ", ".join("?" * len(cols))
        try:
            cur = conn.execute(
                f"INSERT INTO holdings ({', '.join(cols)}) VALUES ({placeholders})", vals,
            )
            return cur.lastrowid  # type: ignore[return-value]
        except sqlite3.IntegrityError:
            if _attempt:
                raise
            # 并发 POST/POST：另一连接刚插入同码 active 行，重试转 update 路径
    raise AssertionError("unreachable")


def get_holdings(conn: sqlite3.Connection, status: str | None = "active") -> list[dict]:
    if status:
        return _rows_to_list(
            conn.execute("SELECT * FROM holdings WHERE status = ?", (status,)).fetchall()
        )
    return _rows_to_list(conn.execute("SELECT * FROM holdings").fetchall())


def close_active_holdings_by_code(conn: sqlite3.Connection, stock_code: str,
                                  *, input_by: str) -> int:
    """按归一化代码关闭全部 active 持仓，并记录本次操作方（写入审计）。

    逐行条件更新并按真实 rowcount 计数（门2 round3 med）：无条件 update 会在
    "查到 active → API DELETE 先关闭"的窗口覆盖首次关闭者审计并虚报关闭数。"""
    rows = _active_holdings_by_code(conn, stock_code)
    closed = 0
    for row in rows:
        closed += update_holding_if_active(conn, int(row["id"]),
                                           status="closed", input_by=input_by)
    return closed


def update_holding(conn: sqlite3.Connection, holding_id: int, **kwargs: Any) -> None:
    sets, vals = [], []
    for k, v in kwargs.items():
        if k not in _HOLDINGS_UPDATABLE:
            raise ValueError(f"Invalid column for holdings: {k}")
        sets.append(f"{k} = ?")
        vals.append(v)
    if not sets:
        return
    vals.append(holding_id)
    conn.execute(f"UPDATE holdings SET {', '.join(sets)} WHERE id = ?", vals)


def update_holding_if_active(conn: sqlite3.Connection, holding_id: int, **kwargs: Any) -> int:
    """仅当行仍为 active 时更新，返回 rowcount（0=行不存在或已 closed）。

    条件写死进同一条 UPDATE（`WHERE id=? AND status='active'`）而非先查后写：并发下
    "PUT 查到 active → DELETE 提交 closed → PUT 写入"会绕过任何应用层状态检查，
    让晚到写篡改 closed 行的字段与审计（value-watch 门2 high-1）。"""
    sets, vals = [], []
    for k, v in kwargs.items():
        if k not in _HOLDINGS_UPDATABLE:
            raise ValueError(f"Invalid column for holdings: {k}")
        sets.append(f"{k} = ?")
        vals.append(v)
    if not sets:
        return 0
    vals.append(holding_id)
    cur = conn.execute(
        f"UPDATE holdings SET {', '.join(sets)} WHERE id = ? AND status = 'active'", vals,
    )
    return cur.rowcount


def upsert_holding_quote_snapshot(
    conn: sqlite3.Connection,
    *,
    trade_date: str,
    stock_code: str,
    stock_name: str | None = None,
    close: float | None = None,
    pnl_pct: float | None = None,
    turnover_rate: float | None = None,
    ma5: float | None = None,
    ma10: float | None = None,
    ma20: float | None = None,
    volume_vs_ma5: str | None = None,
) -> int:
    norm = _normalize_stock_code_for_match(stock_code)
    if not norm:
        raise ValueError("stock_code required")
    row = conn.execute(
        f"""
        SELECT id FROM holding_quote_snapshots
        WHERE trade_date = ? AND {holding_code_norm_sql('stock_code')} = ?
        LIMIT 1
        """,
        (trade_date, norm),
    ).fetchone()
    payload = {
        "trade_date": trade_date,
        "stock_code": stock_code,
        "stock_name": stock_name,
        "close": close,
        "pnl_pct": pnl_pct,
        "turnover_rate": turnover_rate,
        "ma5": ma5,
        "ma10": ma10,
        "ma20": ma20,
        "volume_vs_ma5": volume_vs_ma5,
    }
    if row:
        update_cols = {k: v for k, v in payload.items() if k not in ("trade_date",) and v is not None}
        if update_cols:
            sets = ", ".join(f"{k} = ?" for k in update_cols)
            vals = list(update_cols.values()) + [int(row["id"])]
            conn.execute(f"UPDATE holding_quote_snapshots SET {sets} WHERE id = ?", vals)
        return int(row["id"])

    cols = [k for k, v in payload.items() if v is not None]
    vals = [payload[k] for k in cols]
    placeholders = ", ".join("?" * len(cols))
    cur = conn.execute(
        f"INSERT INTO holding_quote_snapshots ({', '.join(cols)}) VALUES ({placeholders})",
        vals,
    )
    return cur.lastrowid  # type: ignore[return-value]


def get_latest_holding_quote_snapshots(
    conn: sqlite3.Connection,
    trade_date: str,
    *, exact_date: bool = False,
) -> dict[str, dict]:
    comparison = "=" if exact_date else "<="
    rows = conn.execute(
        f"""
        SELECT *
        FROM holding_quote_snapshots
        WHERE trade_date {comparison} ?
        ORDER BY trade_date DESC, updated_at DESC, id DESC
        """,
        (trade_date,),
    ).fetchall()
    out: dict[str, dict] = {}
    for row in rows:
        item = dict(row)
        norm = _normalize_stock_code_for_match(item.get("stock_code"))
        if norm and norm not in out:
            out[norm] = item
    return out


def delete_holding(conn: sqlite3.Connection, holding_id: int) -> int:
    """删除持仓，返回受影响行数。"""
    cur = conn.execute("DELETE FROM holdings WHERE id = ?", (holding_id,))
    return cur.rowcount


def replace_holding_tasks(
    conn: sqlite3.Connection,
    *,
    trade_date: str,
    tasks: list[dict[str, Any]],
    source: str = "review_step7",
) -> int:
    conn.execute(
        "DELETE FROM holding_tasks WHERE trade_date = ? AND source = ?",
        (trade_date, source),
    )
    inserted = 0
    for task in tasks:
        stock_code = str(task.get("stock_code") or "").strip()
        action_plan = str(task.get("action_plan") or "").strip()
        if not stock_code or not action_plan:
            continue
        conn.execute(
            """
            INSERT INTO holding_tasks (trade_date, stock_code, stock_name, action_plan, source, status)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                trade_date,
                stock_code,
                task.get("stock_name"),
                action_plan,
                source,
                task.get("status") or "open",
            ),
        )
        inserted += 1
    return inserted


def get_latest_open_holding_tasks(conn: sqlite3.Connection, as_of_date: str) -> dict[str, dict]:
    rows = conn.execute(
        """
        SELECT *
        FROM holding_tasks
        WHERE status = 'open' AND trade_date <= ?
        ORDER BY trade_date DESC, updated_at DESC, id DESC
        """,
        (as_of_date,),
    ).fetchall()
    out: dict[str, dict] = {}
    for row in rows:
        item = dict(row)
        norm = _normalize_stock_code_for_match(item.get("stock_code"))
        if norm and norm not in out:
            out[norm] = item
    return out


def list_holding_tasks(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    date_to: str | None = None,
) -> list[dict]:
    sql = "SELECT * FROM holding_tasks WHERE 1=1"
    params: list[Any] = []
    if status:
        sql += " AND status = ?"
        params.append(status)
    if date_to:
        sql += " AND trade_date <= ?"
        params.append(date_to)
    sql += " ORDER BY trade_date DESC, updated_at DESC, id DESC"
    return _rows_to_list(conn.execute(sql, params).fetchall())


def update_holding_task(conn: sqlite3.Connection, task_id: int, **kwargs: Any) -> None:
    allowed = {"action_plan", "status"}
    sets, vals = [], []
    for k, v in kwargs.items():
        if k not in allowed:
            raise ValueError(f"Invalid column for holding_tasks: {k}")
        sets.append(f"{k} = ?")
        vals.append(v)
    if not sets:
        return
    vals.append(task_id)
    conn.execute(f"UPDATE holding_tasks SET {', '.join(sets)} WHERE id = ?", vals)


# ──────────────────────────────────────────────────────────────
# Watchlist
# ──────────────────────────────────────────────────────────────

def insert_watchlist(conn: sqlite3.Connection, **kwargs: Any) -> int:
    cols, vals = [], []
    for k in ("stock_code", "stock_name", "tier", "sector", "add_date",
              "add_reason", "trigger_condition", "entry_condition",
              "entry_mode", "position_plan", "current_price",
              "current_change_pct", "volume_status", "current_status",
              "leader_type", "successor", "role", "status", "note", "source_note_id",
              "input_by"):
        if k in kwargs and kwargs[k] is not None:
            cols.append(k)
            vals.append(kwargs[k])
    placeholders = ", ".join("?" * len(cols))
    cur = conn.execute(
        f"INSERT INTO watchlist ({', '.join(cols)}) VALUES ({placeholders})", vals,
    )
    return cur.lastrowid  # type: ignore[return-value]


def get_watchlist(conn: sqlite3.Connection, tier: str | None = None,
                  status: str = "watching") -> list[dict]:
    sql = "SELECT * FROM watchlist WHERE status = ?"
    params: list[Any] = [status]
    if tier:
        sql += " AND tier = ?"
        params.append(tier)
    sql += " ORDER BY add_date DESC"
    return _rows_to_list(conn.execute(sql, params).fetchall())


_WATCHLIST_UPDATABLE = frozenset({
    "stock_code", "stock_name", "tier", "sector", "add_date",
    "add_reason", "trigger_condition", "entry_condition", "entry_mode",
    "position_plan", "current_price", "current_change_pct", "volume_status",
    "current_status", "leader_type", "successor", "role", "status", "note",
    "source_note_id", "input_by",
})


def update_watchlist_item(conn: sqlite3.Connection, item_id: int, **kwargs: Any) -> None:
    sets, vals = [], []
    for k, v in kwargs.items():
        if k not in _WATCHLIST_UPDATABLE:
            raise ValueError(f"Invalid column for watchlist: {k}")
        sets.append(f"{k} = ?")
        vals.append(v)
    if not sets:
        return
    vals.append(item_id)
    conn.execute(f"UPDATE watchlist SET {', '.join(sets)} WHERE id = ?", vals)


def delete_watchlist_item(conn: sqlite3.Connection, item_id: int) -> int:
    """删除关注池条目，返回受影响行数。"""
    cur = conn.execute("DELETE FROM watchlist WHERE id = ?", (item_id,))
    return cur.rowcount


# ──────────────────────────────────────────────────────────────
# Blacklist
# ──────────────────────────────────────────────────────────────

def insert_blacklist(conn: sqlite3.Connection, stock_code: str, stock_name: str,
                     reason: str | None = None, until: str | None = None) -> int:
    cur = conn.execute(
        "INSERT INTO blacklist (stock_code, stock_name, reason, until) VALUES (?, ?, ?, ?)",
        (stock_code, stock_name, reason, until),
    )
    return cur.lastrowid  # type: ignore[return-value]


def get_blacklist(conn: sqlite3.Connection) -> list[dict]:
    return _rows_to_list(conn.execute("SELECT * FROM blacklist ORDER BY created_at DESC").fetchall())


def delete_blacklist(conn: sqlite3.Connection, item_id: int) -> int:
    """删除黑名单条目，返回受影响行数。"""
    cur = conn.execute("DELETE FROM blacklist WHERE id = ?", (item_id,))
    return cur.rowcount


# ──────────────────────────────────────────────────────────────
# Industry / Macro Info
# ──────────────────────────────────────────────────────────────

def insert_industry_info(conn: sqlite3.Connection, **kwargs: Any) -> int:
    cols, vals = [], []
    for k in ("date", "sector_name", "info_type", "content", "source",
              "input_by", "confidence", "timeliness", "tags"):
        if k in kwargs and kwargs[k] is not None:
            cols.append(k)
            v = kwargs[k]
            vals.append(json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v)
    placeholders = ", ".join("?" * len(cols))
    cur = conn.execute(
        f"INSERT INTO industry_info ({', '.join(cols)}) VALUES ({placeholders})", vals,
    )
    return cur.lastrowid  # type: ignore[return-value]


def insert_macro_info(conn: sqlite3.Connection, **kwargs: Any) -> int:
    cols, vals = [], []
    for k in ("date", "category", "title", "content", "source",
              "input_by", "impact_assessment", "confidence", "tags"):
        if k in kwargs and kwargs[k] is not None:
            cols.append(k)
            v = kwargs[k]
            vals.append(json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v)
    placeholders = ", ".join("?" * len(cols))
    cur = conn.execute(
        f"INSERT INTO macro_info ({', '.join(cols)}) VALUES ({placeholders})", vals,
    )
    return cur.lastrowid  # type: ignore[return-value]


def get_recent_industry_info(conn: sqlite3.Connection,
                             date_from: str | None = None,
                             date_to: str | None = None,
                             limit: int = 50) -> list[dict]:
    """按日期范围获取行业信息，供复盘预填使用（不需要关键词筛选）。"""
    sql = "SELECT * FROM industry_info WHERE 1=1"
    params: list[Any] = []
    if date_from:
        sql += " AND date >= ?"
        params.append(date_from)
    if date_to:
        sql += " AND date <= ?"
        params.append(date_to)
    sql += " ORDER BY date DESC LIMIT ?"
    params.append(limit)
    return _rows_to_list(conn.execute(sql, params).fetchall())


def search_industry_info(conn: sqlite3.Connection, keyword: str,
                         date_from: str | None = None,
                         date_to: str | None = None,
                         limit: int | None = None) -> list[dict]:
    like_pat = f"%{keyword}%"
    sql = """
        SELECT i.* FROM industry_info i
        WHERE (i.sector_name LIKE ? OR i.content LIKE ? OR i.tags LIKE ?)
    """
    params: list[Any] = [like_pat] * 3
    if date_from:
        sql += " AND i.date >= ?"
        params.append(date_from)
    if date_to:
        sql += " AND i.date <= ?"
        params.append(date_to)
    sql += " ORDER BY i.date DESC"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    return _rows_to_list(conn.execute(sql, params).fetchall())


def search_macro_info(conn: sqlite3.Connection, keyword: str,
                      date_from: str | None = None,
                      date_to: str | None = None) -> list[dict]:
    like_pat = f"%{keyword}%"
    sql = """
        SELECT m.* FROM macro_info m
        WHERE (m.title LIKE ? OR m.content LIKE ? OR m.tags LIKE ?)
    """
    params: list[Any] = [like_pat] * 3
    if date_from:
        sql += " AND m.date >= ?"
        params.append(date_from)
    if date_to:
        sql += " AND m.date <= ?"
        params.append(date_to)
    sql += " ORDER BY m.date DESC"
    return _rows_to_list(conn.execute(sql, params).fetchall())


# ──────────────────────────────────────────────────────────────
# Daily Market
# ──────────────────────────────────────────────────────────────

def upsert_daily_market(conn: sqlite3.Connection, data: dict) -> None:
    """插入或替换每日行情数据。"""
    cols = [
        "date",
        "sh_index_open", "sh_index_high", "sh_index_low",
        "sh_index_close", "sh_index_change_pct",
        "sz_index_open", "sz_index_high", "sz_index_low",
        "sz_index_close", "sz_index_change_pct", "total_amount",
        "advance_count", "decline_count",
        "sh_above_ma5w", "sz_above_ma5w", "chinext_above_ma5w",
        "star50_above_ma5w", "avg_price_above_ma5w",
        "limit_up_count", "limit_down_count", "seal_rate", "broken_rate",
        "highest_board", "continuous_board_counts",
        "premium_10cm", "premium_20cm", "premium_30cm", "premium_second_board",
        "premium_capacity", "premium_first_open",
        "northbound_net", "margin_balance",
        "market_breadth", "raw_data",
        "node_signals", "top_volume_stocks", "etf_flow", "hk_indices",
    ]
    vals = []
    for c in cols:
        v = data.get(c)
        if isinstance(v, (list, dict)):
            v = json.dumps(v, ensure_ascii=False)
        vals.append(v)
    placeholders = ", ".join("?" * len(cols))
    conn.execute(
        f"INSERT OR REPLACE INTO daily_market ({', '.join(cols)}) VALUES ({placeholders})",
        vals,
    )


def get_daily_market(conn: sqlite3.Connection, target_date: str) -> dict | None:
    return _scrub_decommissioned_market_fields(
        _row_to_dict(
            conn.execute("SELECT * FROM daily_market WHERE date = ?", (target_date,)).fetchone()
        )
    )


def get_daily_market_range(conn: sqlite3.Connection, date_from: str,
                           date_to: str) -> list[dict]:
    rows = _rows_to_list(
        conn.execute(
            "SELECT * FROM daily_market WHERE date >= ? AND date <= ? ORDER BY date",
            (date_from, date_to),
        ).fetchall()
    )
    return [_scrub_decommissioned_market_fields(r) for r in rows]


def update_premium(conn: sqlite3.Connection, target_date: str,
                   premium_10cm: float | None = None,
                   premium_20cm: float | None = None,
                   premium_30cm: float | None = None,
                   premium_second_board: float | None = None,
                   premium_capacity: float | None = None,
                   premium_first_open: float | None = None) -> None:
    """T+1 回填溢价率。"""
    sets, vals = [], []
    if premium_10cm is not None:
        sets.append("premium_10cm = ?")
        vals.append(premium_10cm)
    if premium_20cm is not None:
        sets.append("premium_20cm = ?")
        vals.append(premium_20cm)
    if premium_30cm is not None:
        sets.append("premium_30cm = ?")
        vals.append(premium_30cm)
    if premium_second_board is not None:
        sets.append("premium_second_board = ?")
        vals.append(premium_second_board)
    if premium_capacity is not None:
        sets.append("premium_capacity = ?")
        vals.append(premium_capacity)
    if premium_first_open is not None:
        sets.append("premium_first_open = ?")
        vals.append(premium_first_open)
    if not sets:
        return
    vals.append(target_date)
    conn.execute(f"UPDATE daily_market SET {', '.join(sets)} WHERE date = ?", vals)


def get_prev_daily_market(conn: sqlite3.Connection, target_date: str) -> dict | None:
    """获取前一交易日的行情（DB 中 date < target_date 的最近一条）。"""
    return _scrub_decommissioned_market_fields(
        _row_to_dict(
            conn.execute(
                "SELECT * FROM daily_market WHERE date < ? ORDER BY date DESC LIMIT 1",
                (target_date,),
            ).fetchone()
        )
    )


def get_avg_amount(conn: sqlite3.Connection, target_date: str, days: int = 5) -> float | None:
    """获取 target_date 之前 N 个交易日的平均成交额。"""
    row = conn.execute(
        "SELECT AVG(total_amount) FROM "
        "(SELECT total_amount FROM daily_market WHERE date < ? "
        "ORDER BY date DESC LIMIT ?)",
        (target_date, days),
    ).fetchone()
    return row[0] if row else None


def get_daily_market_history(conn: sqlite3.Connection, days: int = 20,
                             to_date: str | None = None) -> list[dict]:
    """获取近 N 日 daily_market（不含 raw_data），供大盘概览趋势图使用。

    注（codex review #4b defer）：本接口是「大盘概览」契约，故意不含 premium_capacity /
    premium_first_open。风格赚钱效应趋势图走 /api/style-factors/series（已含全部 premium_* 6 列），
    不复用本接口。触发补列条件：未来 /market/history 的前端消费方需要风格档位 premium 时再加，
    并同步 web types.ts MarketHistoryItem。
    注（口径断点）：premium_first_open 自 2026-07-27（H 修复）起剔除 T 日继续一字的票，
    仅统计真实打开者；跨该日的序列对比会混口径（详见 collectors/premium.py H 修复注释）。
    """
    rows = conn.execute(
        "SELECT date, sh_index_close, sh_index_change_pct, "
        "sz_index_close, sz_index_change_pct, total_amount, "
        "advance_count, decline_count, limit_up_count, limit_down_count, "
        "seal_rate, broken_rate, highest_board, "
        "premium_10cm, premium_20cm, premium_30cm, premium_second_board "
        # 北向净额已下线（口径存疑），不再随大盘概览历史返回。
        "FROM daily_market WHERE date <= ? ORDER BY date DESC LIMIT ?",
        (to_date or date.max.isoformat(), days),
    ).fetchall()
    return _rows_to_list(rows)


def compute_ma5w_flags_from_history(
    conn: sqlite3.Connection,
    *,
    target_date: str,
    sh_close: float | None,
    sz_close: float | None,
) -> dict[str, bool | None]:
    rows = conn.execute(
        """
        SELECT sh_index_close, sz_index_close
        FROM daily_market
        WHERE date < ?
        ORDER BY date DESC
        LIMIT 24
        """,
        (target_date,),
    ).fetchall()

    def _flag(current_close: float | None, key: str) -> bool | None:
        if current_close is None:
            return None
        closes: list[float] = [float(current_close)]
        for row in rows:
            value = row[key]
            if value is not None:
                closes.append(float(value))
            if len(closes) >= 25:
                break
        if len(closes) < 25:
            return None
        weekly_closes = [closes[i] for i in [4, 9, 14, 19, 24]]
        ma5w = sum(weekly_closes) / 5
        return float(current_close) > ma5w

    return {
        "sh_above_ma5w": _flag(sh_close, "sh_index_close"),
        "sz_above_ma5w": _flag(sz_close, "sz_index_close"),
    }


def get_style_factors_series(conn: sqlite3.Connection, metrics: list[str],
                             date_from: str, date_to: str) -> list[dict]:
    """获取风格化因子时间序列。"""
    # 北向净额已下线（口径存疑），从可查风格因子白名单移除。
    allowed = {"premium_10cm", "premium_20cm", "premium_30cm", "premium_second_board",
               "premium_capacity", "premium_first_open",
               "seal_rate", "broken_rate", "limit_up_count", "limit_down_count",
               "highest_board", "total_amount"}
    safe_cols = [m for m in metrics if m in allowed]
    if not safe_cols:
        return []
    cols_str = ", ".join(safe_cols)
    sql = f"SELECT date, {cols_str} FROM daily_market WHERE date >= ? AND date <= ? ORDER BY date"
    rows = _rows_to_list(conn.execute(sql, (date_from, date_to)).fetchall())
    if "premium_first_open" in safe_cols:
        from services.first_open_premium import add_first_open_evidence
        add_first_open_evidence(conn, rows)
    return rows


# ──────────────────────────────────────────────────────────────
# Daily Reviews
# ──────────────────────────────────────────────────────────────

def upsert_daily_review(conn: sqlite3.Connection, target_date: str,
                        data: dict) -> None:
    cols = ["date"]
    vals: list[Any] = [target_date]
    for k in ("market", "step1_market", "step2_sectors", "step3_emotion",
              "step4_style", "step5_leaders", "step6_nodes",
              "step7_positions", "step8_plan", "summary", "completion_status"):
        if k in data:
            cols.append(k)
            v = data[k]
            vals.append(json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v)
    placeholders = ", ".join("?" * len(cols))
    update_parts = ", ".join(f"{c} = excluded.{c}" for c in cols if c != "date")
    sql = (
        f"INSERT INTO daily_reviews ({', '.join(cols)}) VALUES ({placeholders})"
        f" ON CONFLICT(date) DO UPDATE SET {update_parts}"
    )
    conn.execute(sql, vals)


def get_daily_review(conn: sqlite3.Connection, target_date: str) -> dict | None:
    return _row_to_dict(
        conn.execute("SELECT * FROM daily_reviews WHERE date = ?", (target_date,)).fetchone()
    )


def get_prev_daily_review(conn: sqlite3.Connection, target_date: str) -> dict | None:
    """获取前一交易日的复盘（DB 中 date < target_date 的最近一条）。"""
    return _row_to_dict(
        conn.execute(
            "SELECT * FROM daily_reviews WHERE date < ? ORDER BY date DESC LIMIT 1",
            (target_date,),
        ).fetchone()
    )


def extract_review_conclusion_lines(review_row: dict | None, max_lines: int = 2) -> list[str]:
    """从 daily_reviews 行提取 1～2 行结论文案，供盘前简报「昨日复盘要点」。"""
    if not review_row:
        return []
    out: list[str] = []

    def _from_summary_dict(summ: Any) -> None:
        if not isinstance(summ, dict) or len(out) >= max_lines:
            return
        one = str(summ.get("one_sentence") or "").strip()
        tri = str(summ.get("trinity") or "").strip()
        if one:
            out.append(one[:240])
        if tri and len(out) < max_lines:
            out.append(tri[:240])

    def _from_obj(obj: Any) -> None:
        if not isinstance(obj, dict) or len(out) >= max_lines:
            return
        summ = obj.get("summary")
        if isinstance(summ, dict):
            _from_summary_dict(summ)
        elif isinstance(summ, str) and summ.strip() and len(out) < max_lines:
            out.append(summ.strip()[:240])

    for key in ("step8_plan", "summary"):
        if len(out) >= max_lines:
            break
        raw = review_row.get(key)
        if raw is None:
            continue
        if isinstance(raw, str):
            s = raw.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except json.JSONDecodeError:
                out.append(s[:240])
                continue
            _from_obj(obj)
        elif isinstance(raw, dict):
            _from_obj(raw)

    return out[:max_lines]


# ──────────────────────────────────────────────────────────────
# Emotion Cycle / Main Themes
# ──────────────────────────────────────────────────────────────

def upsert_emotion_cycle(conn: sqlite3.Connection, data: dict) -> None:
    cols, vals = [], []
    for k in ("date", "phase", "sub_cycle", "started_date", "days_in_phase",
              "strength_trend", "confidence", "sentiment_leaders",
              "profit_loss_effect", "indicators_snapshot", "note"):
        if k in data and data[k] is not None:
            cols.append(k)
            v = data[k]
            vals.append(json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v)
    placeholders = ", ".join("?" * len(cols))
    update_parts = ", ".join(f"{c} = excluded.{c}" for c in cols if c != "date")
    sql = (
        f"INSERT INTO emotion_cycle ({', '.join(cols)}) VALUES ({placeholders})"
        f" ON CONFLICT(date) DO UPDATE SET {update_parts}"
    )
    conn.execute(sql, vals)


def get_latest_emotion(conn: sqlite3.Connection, to_date: str | None = None) -> dict | None:
    return _row_to_dict(
        conn.execute(
            "SELECT * FROM emotion_cycle WHERE date <= ? ORDER BY date DESC LIMIT 1",
            (to_date or date.max.isoformat(),),
        ).fetchone()
    )


def upsert_main_theme(conn: sqlite3.Connection, data: dict) -> None:
    cols, vals = [], []
    for k in ("date", "theme_name", "status", "phase", "started_date",
              "duration_days", "vs_index", "incremental_or_stock",
              "key_stocks", "continuation_signals", "risk_signals", "note"):
        if k in data and data[k] is not None:
            cols.append(k)
            v = data[k]
            vals.append(json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v)
    placeholders = ", ".join("?" * len(cols))
    update_parts = ", ".join(f"{c} = excluded.{c}" for c in cols if c not in ("date", "theme_name"))
    sql = (
        f"INSERT INTO main_themes ({', '.join(cols)}) VALUES ({placeholders})"
        f" ON CONFLICT(date, theme_name) DO UPDATE SET {update_parts}"
    )
    conn.execute(sql, vals)


def get_active_themes(conn: sqlite3.Connection) -> list[dict]:
    return _rows_to_list(
        conn.execute(
            "SELECT * FROM main_themes WHERE status = 'active' ORDER BY date DESC"
        ).fetchall()
    )


def get_active_themes_as_of(conn: sqlite3.Connection, date: str) -> list[dict]:
    """返回目标日当时仍为 active 的主线。

    每个 theme 先取 ``date <= 目标日`` 的最新状态，再筛 active，
    避免历史 active 与未来记录污染历史复盘。
    """
    return _rows_to_list(
        conn.execute(
            """
            SELECT theme.*
            FROM main_themes AS theme
            JOIN (
                SELECT theme_name, MAX(date) AS latest_date
                FROM main_themes
                WHERE date <= ?
                GROUP BY theme_name
            ) AS latest
              ON latest.theme_name = theme.theme_name
             AND latest.latest_date = theme.date
            WHERE theme.status = 'active'
            ORDER BY theme.date DESC, theme.theme_name ASC
            """,
            (date,),
        ).fetchall()
    )


# ──────────────────────────────────────────────────────────────
# Trades
# ──────────────────────────────────────────────────────────────

def insert_trade(conn: sqlite3.Connection, **kwargs: Any) -> int:
    cols, vals = [], []
    for k in ("date", "stock_code", "stock_name", "market", "direction",
              "time", "price", "shares", "amount", "market_context",
              "sector", "sector_node", "stock_role", "stock_attribute",
              "leader_type", "entry_mode", "entry_reason",
              "exit_reason", "holding_days", "pnl_pct", "pnl_amount",
              "was_correct", "lesson", "trinity_alignment"):
        if k in kwargs and kwargs[k] is not None:
            cols.append(k)
            vals.append(kwargs[k])
    placeholders = ", ".join("?" * len(cols))
    cur = conn.execute(
        f"INSERT INTO trades ({', '.join(cols)}) VALUES ({placeholders})", vals,
    )
    return cur.lastrowid  # type: ignore[return-value]


def get_trades(conn: sqlite3.Connection, date_from: str | None = None,
               date_to: str | None = None,
               stock_code: str | None = None) -> list[dict]:
    sql = "SELECT * FROM trades WHERE 1=1"
    params: list[Any] = []
    if date_from:
        sql += " AND date >= ?"
        params.append(date_from)
    if date_to:
        sql += " AND date <= ?"
        params.append(date_to)
    if stock_code:
        sql += " AND stock_code = ?"
        params.append(stock_code)
    sql += " ORDER BY date DESC, time DESC"
    return _rows_to_list(conn.execute(sql, params).fetchall())


# ──────────────────────────────────────────────────────────────
# Unified Search (跨实体聚合)
# ──────────────────────────────────────────────────────────────

def unified_search(conn: sqlite3.Connection, keyword: str,
                   types: list[str] | None = None,
                   date_from: str | None = None,
                   date_to: str | None = None) -> dict[str, list[dict]]:
    """跨实体搜索，返回按来源分组的结果。"""
    all_types = {"teacher_notes", "industry_info", "macro_info"}
    search_types = set(types) & all_types if types else all_types
    results: dict[str, list[dict]] = {}

    if "teacher_notes" in search_types:
        results["teacher_notes"] = search_teacher_notes(
            conn, keyword, date_from=date_from, date_to=date_to
        )
    if "industry_info" in search_types:
        results["industry_info"] = search_industry_info(
            conn, keyword, date_from=date_from, date_to=date_to
        )
    if "macro_info" in search_types:
        results["macro_info"] = search_macro_info(
            conn, keyword, date_from=date_from, date_to=date_to
        )

    return results


def stock_mentions(conn: sqlite3.Connection, stock_code: str) -> dict:
    """按股票代码聚合：关注池 + 持仓 + 笔记中出现的记录。"""
    holdings = _rows_to_list(
        conn.execute("SELECT * FROM holdings WHERE stock_code = ?", (stock_code,)).fetchall()
    )
    watchlist_items = _rows_to_list(
        conn.execute("SELECT * FROM watchlist WHERE stock_code = ?", (stock_code,)).fetchall()
    )
    notes = _rows_to_list(
        conn.execute(
            "SELECT n.*, t.name as teacher_name FROM teacher_notes n JOIN teachers t ON n.teacher_id = t.id "
            "WHERE n.raw_content LIKE ? OR n.sectors LIKE ?",
            (f"%{stock_code}%", f"%{stock_code}%"),
        ).fetchall()
    )
    return {"holdings": holdings, "watchlist": watchlist_items, "notes": notes}


# ──────────────────────────────────────────────────────────────
# 通用白名单 UPDATE 工具
# ──────────────────────────────────────────────────────────────

def _safe_update(conn: sqlite3.Connection, table: str, pk_col: str,
                 pk_val: Any, allowed: frozenset[str], **kwargs: Any) -> None:
    sets, vals = [], []
    for k, v in kwargs.items():
        if k not in allowed:
            raise ValueError(f"Invalid column for {table}: {k}")
        sets.append(f"{k} = ?")
        vals.append(v)
    if not sets:
        return
    vals.append(pk_val)
    conn.execute(f"UPDATE {table} SET {', '.join(sets)} WHERE {pk_col} = ?", vals)


_TEACHER_NOTES_UPDATABLE = frozenset({
    "date", "title", "source_type", "input_by", "core_view",
    "position_advice", "obsidian_path", "tags", "key_points",
    "sectors", "avoid", "raw_content",
})

_TEACHER_NOTE_PROVENANCE_FIELDS = frozenset({
    "source_platform", "source_url", "source_article_id",
    "published_at", "fetched_at", "content_sha256",
})

_INDUSTRY_INFO_UPDATABLE = frozenset({
    "date", "sector_name", "info_type", "content", "source",
    "input_by", "confidence", "timeliness", "tags",
})

_MACRO_INFO_UPDATABLE = frozenset({
    "date", "category", "title", "content", "source",
    "input_by", "impact_assessment", "confidence", "tags",
})

_CALENDAR_UPDATABLE = frozenset({
    "date", "time", "event", "impact", "category", "source",
    "country", "prior", "expected", "actual", "note",
})

_TRADES_UPDATABLE = frozenset({
    "date", "stock_code", "stock_name", "market", "direction", "time",
    "price", "shares", "amount", "market_context", "sector",
    "sector_node", "stock_role", "stock_attribute", "leader_type",
    "entry_mode", "entry_reason", "exit_reason", "holding_days",
    "pnl_pct", "pnl_amount", "was_correct", "lesson", "trinity_alignment",
})


def update_teacher_note(conn: sqlite3.Connection, note_id: int, **kw: Any) -> None:
    if _TEACHER_NOTE_PROVENANCE_FIELDS.intersection(kw):
        raise ValueError("teacher note source provenance is immutable")
    if {"date", "raw_content"}.intersection(kw):
        row = conn.execute(
            "SELECT content_sha256 FROM teacher_notes WHERE id = ?", (note_id,)
        ).fetchone()
        if row is not None and str(row["content_sha256"] or "").strip():
            raise ValueError("sourced teacher note date/raw_content are immutable")
    _safe_update(conn, "teacher_notes", "id", note_id, _TEACHER_NOTES_UPDATABLE, **kw)


def update_industry_info(conn: sqlite3.Connection, info_id: int, **kw: Any) -> None:
    _safe_update(conn, "industry_info", "id", info_id, _INDUSTRY_INFO_UPDATABLE, **kw)


def update_macro_info(conn: sqlite3.Connection, info_id: int, **kw: Any) -> None:
    _safe_update(conn, "macro_info", "id", info_id, _MACRO_INFO_UPDATABLE, **kw)


def update_calendar_event(conn: sqlite3.Connection, event_id: int, **kw: Any) -> None:
    _safe_update(conn, "calendar_events", "id", event_id, _CALENDAR_UPDATABLE, **kw)


def update_trade(conn: sqlite3.Connection, trade_id: int, **kw: Any) -> None:
    _safe_update(conn, "trades", "id", trade_id, _TRADES_UPDATABLE, **kw)


# ──────────────────────────────────────────────────────────────
# 异动监管监控 stock_regulatory_monitor
# ──────────────────────────────────────────────────────────────


def upsert_regulatory_monitor(conn: sqlite3.Connection, record: dict[str, Any]) -> None:
    """按 UNIQUE(ts_code, regulatory_type, publish_date) 幂等写入（reason 可随采集补全而更新）。"""
    dj = record.get("detail_json")
    if isinstance(dj, dict):
        dj = json.dumps(dj, ensure_ascii=False)
    conn.execute(
        """
        INSERT INTO stock_regulatory_monitor
        (ts_code, name, regulatory_type, risk_level, reason, publish_date, source, risk_score, detail_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(ts_code, regulatory_type, publish_date) DO UPDATE SET
            name = excluded.name,
            reason = excluded.reason,
            risk_level = excluded.risk_level,
            source = excluded.source,
            risk_score = excluded.risk_score,
            detail_json = excluded.detail_json,
            updated_at = datetime('now')
        """,
        (
            record["ts_code"],
            record["name"],
            int(record["regulatory_type"]),
            int(record.get("risk_level", 1)),
            record["reason"],
            record["publish_date"],
            record["source"],
            record.get("risk_score"),
            dj,
        ),
    )


def batch_upsert_regulatory_monitors(conn: sqlite3.Connection, records: list[dict[str, Any]]) -> int:
    for rec in records:
        upsert_regulatory_monitor(conn, rec)
    return len(records)


def get_regulatory_monitors(
    conn: sqlite3.Connection,
    publish_date: str,
    regulatory_type: int | None = None,
) -> list[dict]:
    if regulatory_type is None:
        rows = conn.execute(
            """
            SELECT * FROM stock_regulatory_monitor
            WHERE publish_date = ?
            ORDER BY regulatory_type, risk_level DESC, ts_code
            """,
            (publish_date,),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM stock_regulatory_monitor
            WHERE publish_date = ? AND regulatory_type = ?
            ORDER BY risk_level DESC, ts_code
            """,
            (publish_date, regulatory_type),
        ).fetchall()
    return _rows_to_list(rows)


def get_regulatory_by_stock(
    conn: sqlite3.Connection,
    ts_code: str,
    *,
    limit: int = 50,
) -> list[dict]:
    rows = conn.execute(
        """
        SELECT * FROM stock_regulatory_monitor
        WHERE ts_code = ?
        ORDER BY publish_date DESC, id DESC
        LIMIT ?
        """,
        (ts_code.upper().strip(), limit),
    ).fetchall()
    return _rows_to_list(rows)


# ──────────────────────────────────────────────────────────────
# 交易所重点提示证券 stk_alert（同花顺/券商 App「重点监控」数据源之一）
# ──────────────────────────────────────────────────────────────


def replace_stk_alert_snapshot(
    conn: sqlite3.Connection,
    snapshot_date: str,
    records: list[dict[str, Any]],
) -> int:
    """按采集日替换当日快照（幂等重跑）。"""
    conn.execute(
        "DELETE FROM stock_regulatory_stk_alert WHERE snapshot_date = ?",
        (snapshot_date,),
    )
    for rec in records:
        dj = rec.get("detail_json")
        if isinstance(dj, dict):
            dj = json.dumps(dj, ensure_ascii=False)
        conn.execute(
            """
            INSERT INTO stock_regulatory_stk_alert
            (ts_code, name, monitor_start, monitor_end, alert_type, snapshot_date, source, detail_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rec["ts_code"],
                rec["name"],
                rec["monitor_start"],
                rec["monitor_end"],
                rec.get("alert_type") or "",
                snapshot_date,
                rec["source"],
                dj,
            ),
        )
    return len(records)


def get_stk_alert_rows(conn: sqlite3.Connection, snapshot_date: str) -> list[dict]:
    rows = conn.execute(
        """
        SELECT * FROM stock_regulatory_stk_alert
        WHERE snapshot_date = ?
        ORDER BY monitor_start DESC, ts_code
        """,
        (snapshot_date,),
    ).fetchall()
    return _rows_to_list(rows)


def format_stk_alert_api_rows(raw_rows: list[dict]) -> list[dict]:
    """转为与异动监管 API 一致的字典（regulatory_type=3）。"""
    out: list[dict] = []
    for r in raw_rows:
        ms = r.get("monitor_start")
        me = r.get("monitor_end")
        at = (r.get("alert_type") or "").strip()
        reason_core = at or "交易所重点提示证券"
        reason = f"{reason_core} | 监控期 {ms}～{me}" if ms and me else reason_core
        out.append({
            "id": r["id"],
            "ts_code": r["ts_code"],
            "name": r["name"],
            "regulatory_type": 3,
            "risk_level": 1,
            "reason": reason,
            "publish_date": r["snapshot_date"],
            "source": r["source"],
            "risk_score": None,
            "detail_json": r.get("detail_json"),
            "monitor_start_date": ms,
            "monitor_end_date": me,
            "alert_type": at or None,
        })
    return out


# ──────────────────────────────────────────────────────────────
# 交易日历
# ──────────────────────────────────────────────────────────────

def is_trade_day_from_db(conn: sqlite3.Connection, date: str) -> bool | None:
    """查询 DB 中的交易日历，返回 True/False；无记录时返回 None。"""
    row = conn.execute(
        "SELECT is_open FROM trade_calendar WHERE date = ?", (date,)
    ).fetchone()
    if row is None:
        return None
    return bool(row["is_open"] if isinstance(row, dict) else row[0])


def upsert_trade_calendar(conn: sqlite3.Connection, rows: list[dict]) -> int:
    """批量写入交易日历。rows 格式: [{"date": "2026-01-02", "is_open": 1}, ...]"""
    count = 0
    for r in rows:
        conn.execute(
            "INSERT INTO trade_calendar (date, is_open, exchange, updated_at) "
            "VALUES (?, ?, 'SSE', datetime('now')) "
            "ON CONFLICT(date) DO UPDATE SET is_open=excluded.is_open, updated_at=datetime('now')",
            (r["date"], int(r.get("is_open", 0))),
        )
        count += 1
    conn.commit()
    return count


def get_next_trade_date(conn: sqlite3.Connection, date: str) -> str | None:
    """获取 date 之后最近的交易日（不含 date 本身）。"""
    row = conn.execute(
        "SELECT date FROM trade_calendar WHERE date > ? AND is_open = 1 ORDER BY date LIMIT 1",
        (date,),
    ).fetchone()
    if row is None:
        return None
    return row["date"] if isinstance(row, dict) else row[0]


def get_prev_trade_date_from_db(conn: sqlite3.Connection, date: str) -> str | None:
    """获取 date 之前最近的交易日（不含 date 本身）。"""
    row = conn.execute(
        "SELECT date FROM trade_calendar WHERE date < ? AND is_open = 1 ORDER BY date DESC LIMIT 1",
        (date,),
    ).fetchone()
    if row is None:
        return None
    return row["date"] if isinstance(row, dict) else row[0]


def trade_calendar_year_covered(conn: sqlite3.Connection, year: int) -> bool:
    """检查某年交易日历是否已导入（以该年有 200+ 条记录为标准）。"""
    row = conn.execute(
        "SELECT COUNT(*) FROM trade_calendar WHERE date BETWEEN ? AND ?",
        (f"{year}-01-01", f"{year}-12-31"),
    ).fetchone()
    cnt = row[0] if row else 0
    return cnt >= 200


# ──────────────────────────────────────────────────────────────
# Leader Tracking (最票跟踪)
# ──────────────────────────────────────────────────────────────

def upsert_leader_tracking(
    conn: sqlite3.Connection,
    *,
    stock_code: str,
    stock_name: str,
    sector: str,
    attribute_type: str,
    seen_date: str,
    current_phase: str | None = None,
    notes: str | None = None,
) -> int:
    """根据复盘第5步的最票记录，upsert leader_tracking。

    如果 (stock_code, sector, attribute_type) 已存在：
    - 更新 last_seen_date, consecutive_days, current_phase
    - consecutive_days 仅在连续日期时递增（简化处理：直接+1，不校验日期连续性）
    如果不存在：
    - 插入新记录，first_seen_date = last_seen_date = seen_date
    返回记录 id。
    """
    row = conn.execute(
        "SELECT id, first_seen_date, last_seen_date, consecutive_days, is_active "
        "FROM leader_tracking "
        "WHERE stock_code = ? AND sector = ? AND attribute_type = ?",
        (stock_code, sector, attribute_type),
    ).fetchone()
    if row:
        record_id = row["id"]
        old_first = row["first_seen_date"]
        old_last = row["last_seen_date"]
        old_days = row["consecutive_days"] or 1
        if seen_date < old_last:
            if seen_date < old_first:
                conn.execute(
                    "UPDATE leader_tracking SET first_seen_date = ? WHERE id = ?",
                    (seen_date, record_id),
                )
            return record_id
        new_days = old_days + 1 if seen_date > old_last else old_days
        sets = ["last_seen_date = ?", "consecutive_days = ?", "is_active = 1", "stock_name = ?"]
        vals: list[Any] = [seen_date, new_days, stock_name]
        if current_phase is not None:
            sets.append("current_phase = ?")
            vals.append(current_phase)
        if notes is not None:
            sets.append("notes = ?")
            vals.append(notes)
        vals.append(record_id)
        conn.execute(
            f"UPDATE leader_tracking SET {', '.join(sets)} WHERE id = ?",
            vals,
        )
        return record_id
    else:
        cur = conn.execute(
            """
            INSERT INTO leader_tracking
            (stock_code, stock_name, sector, attribute_type,
             first_seen_date, last_seen_date, consecutive_days,
             current_phase, is_active, notes)
            VALUES (?, ?, ?, ?, ?, ?, 1, ?, 1, ?)
            """,
            (stock_code, stock_name, sector, attribute_type,
             seen_date, seen_date, current_phase, notes),
        )
        return cur.lastrowid  # type: ignore[return-value]


def get_active_leaders(
    conn: sqlite3.Connection,
    *,
    limit: int = 50,
) -> list[dict]:
    """获取所有活跃的最票跟踪记录。"""
    return _rows_to_list(
        conn.execute(
            "SELECT * FROM leader_tracking WHERE is_active = 1 "
            "ORDER BY last_seen_date DESC, consecutive_days DESC LIMIT ?",
            (limit,),
        ).fetchall()
    )


def get_all_leader_tracking(conn: sqlite3.Connection) -> list[dict]:
    """Return all tracking rows for global stock-identity reconciliation."""
    return _rows_to_list(
        conn.execute("SELECT * FROM leader_tracking ORDER BY id").fetchall()
    )


def merge_leader_tracking_identity(
    conn: sqlite3.Connection,
    *,
    record_ids: list[int],
    stock_code: str,
    stock_name: str,
    sector: str,
    attribute_type: str,
) -> int | None:
    """Coalesce legacy display-key rows into one canonical stock-code row."""
    unique_ids = list(dict.fromkeys(int(record_id) for record_id in record_ids))
    if not unique_ids:
        return None
    placeholders = ",".join("?" for _ in unique_ids)
    rows = _rows_to_list(
        conn.execute(
            f"SELECT * FROM leader_tracking WHERE id IN ({placeholders})",
            unique_ids,
        ).fetchall()
    )
    if not rows:
        return None

    primary = next(
        (row for row in rows if str(row.get("stock_code") or "") == stock_code),
        min(rows, key=lambda row: int(row["id"])),
    )
    primary_id = int(primary["id"])
    duplicate_ids = [int(row["id"]) for row in rows if int(row["id"]) != primary_id]
    first_seen_date = min(str(row["first_seen_date"]) for row in rows)
    last_seen_date = max(str(row["last_seen_date"]) for row in rows)
    consecutive_days = max(int(row.get("consecutive_days") or 1) for row in rows)
    latest_rows = sorted(
        rows,
        key=lambda row: (str(row["last_seen_date"]), int(row["id"])),
        reverse=True,
    )
    current_phase = next(
        (row.get("current_phase") for row in latest_rows if row.get("current_phase")),
        None,
    )
    notes = next(
        (row.get("notes") for row in latest_rows if row.get("notes")),
        None,
    )
    is_active = max(int(row.get("is_active") or 0) for row in rows)

    if duplicate_ids:
        duplicate_placeholders = ",".join("?" for _ in duplicate_ids)
        conn.execute(
            f"DELETE FROM leader_tracking WHERE id IN ({duplicate_placeholders})",
            duplicate_ids,
        )
    conn.execute(
        "UPDATE leader_tracking SET stock_code = ?, stock_name = ?, sector = ?, "
        "attribute_type = ?, "
        "first_seen_date = ?, last_seen_date = ?, consecutive_days = ?, "
        "current_phase = ?, is_active = ?, notes = ? WHERE id = ?",
        (
            stock_code,
            stock_name,
            sector,
            attribute_type,
            first_seen_date,
            last_seen_date,
            consecutive_days,
            current_phase,
            is_active,
            notes,
            primary_id,
        ),
    )
    return primary_id


def deactivate_stale_leaders(
    conn: sqlite3.Connection,
    *,
    before_date: str,
) -> int:
    """将 last_seen_date 早于 before_date 的活跃最票标记为失活。"""
    cur = conn.execute(
        "UPDATE leader_tracking SET is_active = 0 "
        "WHERE is_active = 1 AND last_seen_date < ?",
        (before_date,),
    )
    return cur.rowcount


def list_regulatory_monitor_api(conn: sqlite3.Connection, publish_date: str, type_filter: str) -> list[dict]:
    """type_filter: all | 1 | 2 | 3"""
    if type_filter == "3":
        return format_stk_alert_api_rows(get_stk_alert_rows(conn, publish_date))
    if type_filter in ("1", "2"):
        return get_regulatory_monitors(conn, publish_date, int(type_filter))
    merged = get_regulatory_monitors(conn, publish_date, None) + format_stk_alert_api_rows(
        get_stk_alert_rows(conn, publish_date)
    )
    merged.sort(
        key=lambda x: (
            int(x.get("regulatory_type") or 9),
            -(int(x.get("risk_level") or 0)),
            str(x.get("ts_code") or ""),
        )
    )
    return merged


# ────── Broker Executions ──────

_BROKER_EXECUTION_FIELDS = (
    "account_id", "broker_code", "biz_date", "exec_time", "stock_code_raw", "stock_code",
    "stock_name", "market", "market_raw", "direction", "direction_raw", "shares", "price",
    "amount", "net_amount", "balance_after", "commission", "stamp_duty", "transfer_fee",
    "exchange_fee", "regulatory_fee", "other_fees", "total_fees", "broker_contract_no",
    "broker_trade_no", "currency", "raw_payload_json", "source_file", "source_format",
    "source_archive_path", "input_by", "import_run_id", "notes", "thesis_id",
    "is_void", "void_reason", "voided_at",
)

_BROKER_EXECUTION_DEFAULTS: dict[str, Any] = {
    "account_id": "default",
    "market": "A股",
    "shares": 0,
    "price": 0,
    "amount": 0,
    "commission": 0,
    "stamp_duty": 0,
    "transfer_fee": 0,
    "exchange_fee": 0,
    "regulatory_fee": 0,
    "other_fees": 0,
    "total_fees": 0,
    "currency": "CNY",
    "is_void": 0,
}


def _broker_row_to_dict(cur: sqlite3.Cursor, row: sqlite3.Row | tuple[Any, ...] | None) -> dict | None:
    if row is None:
        return None
    if isinstance(row, sqlite3.Row):
        return dict(row)
    return {desc[0]: row[index] for index, desc in enumerate(cur.description or [])}


def _broker_rows_to_list(cur: sqlite3.Cursor, rows: list[sqlite3.Row | tuple[Any, ...]]) -> list[dict]:
    return [_broker_row_to_dict(cur, row) or {} for row in rows]


def insert_broker_execution(conn: sqlite3.Connection, **kwargs: Any) -> int:
    cols, placeholders, vals = [], [], []
    for k in _BROKER_EXECUTION_FIELDS:
        cols.append(k)
        if k in _BROKER_EXECUTION_DEFAULTS:
            placeholders.append("COALESCE(?, ?)")
            vals.extend([kwargs.get(k), _BROKER_EXECUTION_DEFAULTS[k]])
        else:
            placeholders.append("?")
            vals.append(kwargs.get(k))
    cur = conn.execute(
        f"INSERT INTO broker_executions ({', '.join(cols)}) "
        f"VALUES ({', '.join(placeholders)})",
        vals,
    )
    return cur.lastrowid  # type: ignore[return-value]


def find_broker_execution_by_dedupe(
    conn: sqlite3.Connection,
    account_id: str,
    biz_date: str,
    stock_code: str,
    direction: str,
    shares: int,
    price: float,
    broker_contract_no: str | None,
    broker_trade_no: str | None,
) -> dict | None:
    cur = conn.execute(
        """
        SELECT * FROM broker_executions
        WHERE account_id = ?
          AND biz_date = ?
          AND stock_code = ?
          AND direction = ?
          AND shares = ?
          AND price = ?
          AND COALESCE(broker_contract_no, '') = COALESCE(?, '')
          AND COALESCE(broker_trade_no, '') = COALESCE(?, '')
        """,
        (
            account_id,
            biz_date,
            stock_code,
            direction,
            shares,
            price,
            broker_contract_no,
            broker_trade_no,
        ),
    )
    return _broker_row_to_dict(cur, cur.fetchone())


def update_broker_execution_archive_path(conn: sqlite3.Connection, import_run_id: str, archive_path: str) -> int:
    cur = conn.execute(
        "UPDATE broker_executions SET source_archive_path = ? WHERE import_run_id = ?",
        (archive_path, import_run_id),
    )
    return cur.rowcount


def update_broker_execution_settled_fees(
    conn: sqlite3.Connection,
    execution_id: int,
    *,
    other_fees: float,
    total_fees: float,
    net_amount: float | None,
    notes: str | None,
    raw_payload_json: str,
) -> int:
    """将 TZZB T+0 未清算（total_fees=0）的有效流水更新为 T+1 清算后的真实费用。"""
    cur = conn.execute(
        """
        UPDATE broker_executions
           SET other_fees = ?,
               total_fees = ?,
               net_amount = ?,
               notes = ?,
               raw_payload_json = ?
         WHERE id = ?
           AND source_format = 'tzzb-json'
           AND COALESCE(is_void, 0) = 0
           AND ABS(COALESCE(total_fees, 0)) < 1e-9
        """,
        (other_fees, total_fees, net_amount, notes, raw_payload_json, execution_id),
    )
    return cur.rowcount


def list_cross_source_executions(
    conn: sqlite3.Connection,
    account_id: str,
    biz_date: str,
    stock_code: str,
    direction: str,
    *,
    is_tzzb_source: bool,
) -> list[dict]:
    """查询同日同股同向的其他来源有效流水（供跨源 1:1 匹配与拆单/汇总歧义检测）。"""
    op = "!=" if is_tzzb_source else "="
    cur = conn.execute(
        f"""
        SELECT * FROM broker_executions
        WHERE account_id = ?
          AND biz_date = ?
          AND stock_code = ?
          AND direction = ?
          AND COALESCE(is_void, 0) = 0
          AND source_format {op} 'tzzb-json'
        ORDER BY id ASC
        """,
        (account_id, biz_date, stock_code, direction),
    )
    return _broker_rows_to_list(cur, cur.fetchall())


def _tzzb_price_key(price: float) -> int:
    """与 TZZB 归一化和导入批次使用相同的四位小数价格键，避免相邻价格被浮点差值合并。"""
    return int(round(price * 10000))


def count_active_tzzb_bucket_rows(
    conn: sqlite3.Connection,
    account_id: str,
    biz_date: str,
    stock_code: str,
    direction: str,
    shares: int,
    price: float,
) -> int:
    """统计库内同 (account, date, code, dir, shares, price) 的有效 TZZB 行数。"""
    rows = conn.execute(
        """
        SELECT price FROM broker_executions
        WHERE account_id = ?
          AND biz_date = ?
          AND stock_code = ?
          AND direction = ?
          AND shares = ?
          AND source_format = 'tzzb-json'
          AND COALESCE(is_void, 0) = 0
        """,
        (account_id, biz_date, stock_code, direction, shares),
    )
    price_key = _tzzb_price_key(price)
    return sum(_tzzb_price_key(row[0]) == price_key for row in rows)


def list_active_tzzb_slot_rows(
    conn: sqlite3.Connection,
    account_id: str,
    biz_date: str,
    stock_code: str,
    direction: str,
    price: float,
    broker_code: str | None,
) -> list[dict]:
    """查询库内同 (account, date, code, dir, price, broker_code) 槽位的有效 TZZB 行。"""
    cur = conn.execute(
        """
        SELECT * FROM broker_executions
        WHERE account_id = ?
          AND biz_date = ?
          AND stock_code = ?
          AND direction = ?
          AND COALESCE(broker_code, '') = COALESCE(?, '')
          AND source_format = 'tzzb-json'
          AND COALESCE(is_void, 0) = 0
        ORDER BY id ASC
        """,
        (account_id, biz_date, stock_code, direction, broker_code),
    )
    price_key = _tzzb_price_key(price)
    return [row for row in _broker_rows_to_list(cur, cur.fetchall()) if _tzzb_price_key(row["price"]) == price_key]


def inherit_broker_execution_thesis_id(
    conn: sqlite3.Connection,
    execution_id: int,
    thesis_id: int,
) -> int:
    """仅在目标有效流水 thesis_id 为空时继承原拆单的唯一 thesis_id。"""
    cur = conn.execute(
        """
        UPDATE broker_executions
           SET thesis_id = ?
         WHERE id = ?
           AND thesis_id IS NULL
           AND COALESCE(is_void, 0) = 0
        """,
        (thesis_id, execution_id),
    )
    return cur.rowcount


def list_bound_tzzb_broker_codes(
    conn: sqlite3.Connection,
    account_id: str,
) -> list[str]:
    """查询指定本地账户已绑定的上游 TZZB 账户标识（broker_code = 'tzzb:<fund_key>'）。"""
    rows = conn.execute(
        """
        SELECT DISTINCT broker_code FROM broker_executions
        WHERE account_id = ?
          AND source_format = 'tzzb-json'
          AND COALESCE(is_void, 0) = 0
          AND broker_code LIKE 'tzzb:%'
        ORDER BY broker_code ASC
        """,
        (account_id,),
    ).fetchall()
    return [str(r[0]) for r in rows if r and r[0]]


def void_broker_execution(conn: sqlite3.Connection, execution_id: int, reason: str) -> int:
    """将指定流水标记为作废（不物理删除，保留追溯）。"""
    cur = conn.execute(
        """
        UPDATE broker_executions
           SET is_void = 1,
               void_reason = ?,
               voided_at = datetime('now')
         WHERE id = ?
           AND COALESCE(is_void, 0) = 0
        """,
        (reason, execution_id),
    )
    return cur.rowcount


def list_broker_executions(
    conn: sqlite3.Connection,
    date_from: str | None = None,
    date_to: str | None = None,
    account_id: str | None = None,
    include_void: bool = False,
) -> list[dict]:
    sql = "SELECT * FROM broker_executions WHERE 1=1"
    params: list[Any] = []
    if not include_void:
        sql += " AND COALESCE(is_void, 0) = 0"
    if date_from:
        sql += " AND biz_date >= ?"
        params.append(date_from)
    if date_to:
        sql += " AND biz_date <= ?"
        params.append(date_to)
    if account_id:
        sql += " AND account_id = ?"
        params.append(account_id)
    sql += " ORDER BY biz_date DESC, exec_time DESC, id DESC"
    cur = conn.execute(sql, params)
    return _broker_rows_to_list(cur, cur.fetchall())


def count_broker_executions(conn: sqlite3.Connection, *, include_void: bool = False) -> int:
    sql = "SELECT COUNT(*) FROM broker_executions"
    if not include_void:
        sql += " WHERE COALESCE(is_void, 0) = 0"
    row = conn.execute(sql).fetchone()
    return int(row[0] if row else 0)
