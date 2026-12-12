"""Schema 版本管理 + YAML 历史数据导入。"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml

from .dual_write import _extract_market_row
from .schema import (
    TEACHER_NOTE_PROVENANCE_COLUMNS,
    ensure_factor_score_request_audit_schema,
    ensure_teacher_note_provenance_indexes,
    holding_code_norm_sql,
    init_schema,
    teacher_note_provenance_indexes_healthy,
)

logger = logging.getLogger(__name__)

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = SCRIPTS_DIR.parent

# 与 migrate() 中「当前最新」一步一致；新增迁移时递增本常量，并把上一步的
# set_schema_version(conn, CURRENT_SCHEMA_VERSION) 改为字面量 N（保留历史链）。
CURRENT_SCHEMA_VERSION = 40

_TEACHER_NOTE_PROVENANCE_COLUMN_DDL = (
    ("source_platform", "TEXT"),
    ("source_url", "TEXT"),
    ("source_article_id", "TEXT"),
    ("published_at", "TEXT"),
    ("fetched_at", "TEXT"),
    ("content_sha256", "TEXT"),
)

def get_schema_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def set_schema_version(conn: sqlite3.Connection, version: int) -> None:
    conn.execute(f"PRAGMA user_version = {version}")


def _repair_teacher_note_provenance(
    conn: sqlite3.Connection,
    *,
    target_version: int | None = None,
) -> None:
    """Atomically add v40 provenance columns/indexes without committing callers.

    A healthy v40 database takes the read-only fast path.  Drift repair and the
    version transition use a SAVEPOINT so an index conflict cannot leave a
    half-added column or a falsely advanced ``user_version``.
    """
    columns = {
        row[1] for row in conn.execute("PRAGMA table_info(teacher_notes)").fetchall()
    }
    current_version = get_schema_version(conn)
    schema_healthy = (
        TEACHER_NOTE_PROVENANCE_COLUMNS.issubset(columns)
        and teacher_note_provenance_indexes_healthy(conn)
    )
    version_healthy = target_version is None or current_version >= target_version
    if schema_healthy and version_healthy:
        return

    conn.execute("SAVEPOINT schema_v40")
    try:
        for column, column_type in _TEACHER_NOTE_PROVENANCE_COLUMN_DDL:
            if column not in columns:
                conn.execute(
                    f"ALTER TABLE teacher_notes ADD COLUMN {column} {column_type}"
                )
        if not ensure_teacher_note_provenance_indexes(conn, repair_invalid=True):
            raise sqlite3.OperationalError(
                "teacher_notes provenance columns are incomplete after v40 repair"
            )
        if target_version is not None and current_version < target_version:
            set_schema_version(conn, target_version)
        conn.execute("RELEASE SAVEPOINT schema_v40")
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT schema_v40")
        conn.execute("RELEASE SAVEPOINT schema_v40")
        raise


def activate_teacher_note_provenance_v40(conn: sqlite3.Connection) -> None:
    """Activate or repair only teacher-note provenance schema v40.

    This intentionally runs no historical migration blocks and no
    version-independent fallback repair.  It does not commit or roll back the
    caller transaction; the backup-gated CLI owns that transaction boundary.
    """
    current_version = get_schema_version(conn)
    if current_version == 39:
        _repair_teacher_note_provenance(conn, target_version=40)
        return
    if current_version == 40:
        _repair_teacher_note_provenance(conn)
        return
    raise sqlite3.OperationalError(
        "teacher-note provenance v40 activation requires schema version 39 or 40; "
        f"current={current_version}"
    )


def _ensure_broker_executions_columns(conn: sqlite3.Connection) -> None:
    """v23 兜底：旧版 v23（首发版本）实施时表只有 33 列，缺 broker_code/notes。
    在已有表上补列。新建表的库则跳过（列已经在 init_schema 里完整建出）。
    """
    cols = {row[1] for row in conn.execute("PRAGMA table_info(broker_executions)").fetchall()}
    if not cols:
        return  # 表不存在（不应该出现，因为 init_schema 已建）
    if "broker_code" not in cols:
        conn.execute("ALTER TABLE broker_executions ADD COLUMN broker_code TEXT")
    if "notes" not in cols:
        conn.execute("ALTER TABLE broker_executions ADD COLUMN notes TEXT")
    if "is_void" not in cols:
        conn.execute("ALTER TABLE broker_executions ADD COLUMN is_void INTEGER NOT NULL DEFAULT 0 CHECK(is_void IN (0, 1))")
    if "void_reason" not in cols:
        conn.execute("ALTER TABLE broker_executions ADD COLUMN void_reason TEXT")
    if "voided_at" not in cols:
        conn.execute("ALTER TABLE broker_executions ADD COLUMN voided_at TEXT")


def _ensure_thesis_columns(conn: sqlite3.Connection) -> None:
    """v24 兜底：旧 v23 库 broker_executions / holdings 没有 thesis_id 列。
    init_schema 用 CREATE TABLE IF NOT EXISTS 不会动既有表（memory:
    feedback_real_db_vs_in_memory），必须逐列 PRAGMA 探查 + ALTER ADD COLUMN。
    TODO: 若 v25 升级仍频繁出意外，再加 db migrate --dry-run 预演（U5 决议）。
    """
    be_cols = {row[1] for row in conn.execute("PRAGMA table_info(broker_executions)").fetchall()}
    if be_cols and "thesis_id" not in be_cols:
        conn.execute("ALTER TABLE broker_executions ADD COLUMN thesis_id INTEGER")

    hd_cols = {row[1] for row in conn.execute("PRAGMA table_info(holdings)").fetchall()}
    if hd_cols and "thesis_id" not in hd_cols:
        conn.execute("ALTER TABLE holdings ADD COLUMN thesis_id INTEGER")


def _ensure_value_watch_daily(conn: sqlite3.Connection) -> None:
    """value-watch 快照表兜底：老库版本门跳过迁移块时补建（同 market_timing_signal 模式）。"""
    from .schema import _SQL_VALUE_WATCH_DAILY

    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='value_watch_daily'"
    ).fetchone()
    if row is None:
        conn.executescript(_SQL_VALUE_WATCH_DAILY)
        conn.commit()


def _ensure_holdings_audit_columns(conn: sqlite3.Connection) -> None:
    """holdings 写入审计兜底：老库补 input_by 列（spec value-watch v8 审计补齐）。

    CREATE TABLE IF NOT EXISTS 不会动既有表，逐列 PRAGMA 探查 + ALTER。"""
    hd_cols = {row[1] for row in conn.execute("PRAGMA table_info(holdings)").fetchall()}
    if hd_cols and "input_by" not in hd_cols:
        conn.execute("ALTER TABLE holdings ADD COLUMN input_by TEXT")


def _ensure_daily_market_premium_columns(conn: sqlite3.Connection) -> None:
    """v30 兜底：为既有 daily_market 补 premium_capacity / premium_first_open 列。
    init_schema 的 CREATE TABLE IF NOT EXISTS 不会给已存在的老表补列
    （memory: feedback_real_db_vs_in_memory），故 PRAGMA 探查 + ALTER（列已存在则跳过）。
    """
    cols = {row[1] for row in conn.execute("PRAGMA table_info(daily_market)").fetchall()}
    for col in ("premium_capacity", "premium_first_open"):
        if cols and col not in cols:
            conn.execute(f"ALTER TABLE daily_market ADD COLUMN {col} REAL")


def _ensure_margin_index_correlation_daily(conn: sqlite3.Connection) -> None:
    """v36 兜底：确保 margin_index_correlation_daily 表存在(版本无关)。

    防"DB 已标记到 v36 但表缺失"的半迁移/恢复/drift 态——版本门会跳过 v36 块，导致表永不
    创建，运行期 repo.get 报 no such table，复盘 web 端点 /market/margin-index-correlation
    每次返 500 而非约定的 available=false（codex 门2 web 后端审查）。健康库纯只读探查直接返回。
    """
    exists = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='margin_index_correlation_daily'"
    ).fetchone()
    if exists:
        return
    from .schema import _SQL_MARGIN_INDEX_CORRELATION_DAILY
    conn.executescript(_SQL_MARGIN_INDEX_CORRELATION_DAILY)
    conn.commit()  # 仅在确需修复时才提交


def _ensure_sector_crowding_daily(conn: sqlite3.Connection) -> None:
    """sector_crowding_daily 兜底：确保板块拥挤度快照表存在（版本无关）。

    该表不占 schema 版本号：CREATE IF NOT EXISTS 只对 fresh 库生效，存量 v40 库的
    版本门会跳过所有 init_schema 路径导致表永不创建（门1 review 高优先级——pytest
    tmp_path 全绿掩盖真实库 no such table，正对应 feedback_real_db_vs_in_memory）。
    不递增 CURRENT_SCHEMA_VERSION：避免触碰 v39→v40 显式迁移门禁，沿用
    _ensure_market_timing_signal / _ensure_new_high_tables 的版本无关兜底先例。
    """
    exists = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='sector_crowding_daily'"
    ).fetchone()
    if exists:
        return
    from .schema import _SQL_SECTOR_CROWDING_DAILY
    conn.executescript(_SQL_SECTOR_CROWDING_DAILY)
    conn.commit()  # 仅在确需修复时才提交


def _normalized_schema_sql(value: Any) -> str:
    """Normalize sqlite_master SQL for exact schema-object fingerprints."""
    normalized = "".join(str(value or "").split()).casefold()
    normalized = normalized.replace("ifnotexists", "")
    return normalized.rstrip(";")


def ensure_monthly_pattern_derived_fact_schema(
    conn: sqlite3.Connection,
) -> bool:
    """只确保派生事实两表、两索引和四个防改触发器。

    本函数不提交事务，也不检查或迁移任何 raw 月线表。调用方可把它放进
    ``BEGIN IMMEDIATE``，令 DDL 与派生事实写入共同提交或回滚。已有数据时，
    表结构或 append-only 触发器任一异常都 fail-closed；只有空表允许重建。
    """
    from .schema import (
        _SQL_MONTHLY_PATTERN_DERIVED_FACT_RUNS,
        _SQL_MONTHLY_PATTERN_DERIVED_FACTS_NO_DELETE_TRIGGER,
        _SQL_MONTHLY_PATTERN_DERIVED_FACTS_NO_UPDATE_TRIGGER,
        _SQL_MONTHLY_PATTERN_DERIVED_MONTH_FACTS,
        _SQL_MONTHLY_PATTERN_DERIVED_RUNS_NO_DELETE_TRIGGER,
        _SQL_MONTHLY_PATTERN_DERIVED_RUNS_NO_UPDATE_TRIGGER,
        _SQL_MONTHLY_PATTERN_INDEXES,
    )

    fact_table = "monthly_pattern_derived_month_facts"
    run_table = "monthly_pattern_derived_fact_runs"
    expected_tables = {fact_table, run_table}
    expected_triggers = {
        "trg_monthly_pattern_derived_runs_no_update": (
            run_table,
            _SQL_MONTHLY_PATTERN_DERIVED_RUNS_NO_UPDATE_TRIGGER,
        ),
        "trg_monthly_pattern_derived_runs_no_delete": (
            run_table,
            _SQL_MONTHLY_PATTERN_DERIVED_RUNS_NO_DELETE_TRIGGER,
        ),
        "trg_monthly_pattern_derived_facts_no_update": (
            fact_table,
            _SQL_MONTHLY_PATTERN_DERIVED_FACTS_NO_UPDATE_TRIGGER,
        ),
        "trg_monthly_pattern_derived_facts_no_delete": (
            fact_table,
            _SQL_MONTHLY_PATTERN_DERIVED_FACTS_NO_DELETE_TRIGGER,
        ),
    }
    expected_index_sql = {
        "idx_monthly_pattern_derived_facts_stock_month": next(
            sql
            for sql in _SQL_MONTHLY_PATTERN_INDEXES
            if "idx_monthly_pattern_derived_facts_stock_month" in sql
        ),
        "idx_monthly_pattern_derived_runs_created": next(
            sql
            for sql in _SQL_MONTHLY_PATTERN_INDEXES
            if "idx_monthly_pattern_derived_runs_created" in sql
        ),
    }
    existing_tables = {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name IN (?, ?)",
            (fact_table, run_table),
        ).fetchall()
    }

    def _row_count() -> int:
        return sum(
            int(conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0])
            for name in expected_tables
            if name in existing_tables
        )

    def _tables_are_healthy() -> bool:
        if existing_tables != expected_tables:
            return False
        fact_info = conn.execute(f'PRAGMA table_info("{fact_table}")').fetchall()
        run_info = conn.execute(f'PRAGMA table_info("{run_table}")').fetchall()
        fact_columns = {str(row[1]) for row in fact_info}
        run_columns = {str(row[1]) for row in run_info}
        required_fact_columns = {
            "month_end",
            "stock_code",
            "stock_name",
            "fact_status",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "amount",
            "anchor_adj_factor",
            "trading_days",
            "first_trade_date",
            "last_trade_date",
            "source_payload_hash",
            "fact_hash",
            "formula_version",
            "replacement_reason",
            "raw_crosscheck_status",
            "source_meta_json",
            "first_run_id",
            "created_at",
        }
        required_run_columns = {
            "run_id",
            "input_by",
            "status",
            "receipt_hash",
            "request_json",
            "counts_json",
            "receipt_json",
            "created_at",
        }
        fact_pk = {str(row[1]): int(row[5]) for row in fact_info}
        run_pk = {str(row[1]): int(row[5]) for row in run_info}
        foreign_keys = conn.execute(
            f'PRAGMA foreign_key_list("{fact_table}")'
        ).fetchall()
        table_sql = {
            str(row[0]): str(row[1] or "")
            for row in conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='table' "
                "AND name IN (?, ?)",
                (fact_table, run_table),
            ).fetchall()
        }
        return (
            required_fact_columns.issubset(fact_columns)
            and required_run_columns.issubset(run_columns)
            and fact_pk.get("month_end") == 1
            and fact_pk.get("stock_code") == 2
            and run_pk.get("run_id") == 1
            and any(
                str(row[2]) == run_table
                and str(row[3]) == "first_run_id"
                and str(row[4]) == "run_id"
                for row in foreign_keys
            )
            and "fact_statusin('certified_bar','certified_no_trade')"
            in _normalized_schema_sql(table_sql.get(fact_table))
            and "statusin('complete','partial','failed')"
            in _normalized_schema_sql(table_sql.get(run_table))
            and _normalized_schema_sql(table_sql.get(fact_table))
            == _normalized_schema_sql(_SQL_MONTHLY_PATTERN_DERIVED_MONTH_FACTS)
            and _normalized_schema_sql(table_sql.get(run_table))
            == _normalized_schema_sql(_SQL_MONTHLY_PATTERN_DERIVED_FACT_RUNS)
        )

    changed = False
    if not _tables_are_healthy():
        if _row_count():
            raise RuntimeError(
                "月线派生事实表结构不完整且已有审计数据，拒绝自动重建；"
                "请先导出并人工修复"
            )
        conn.execute(f'DROP TABLE IF EXISTS "{fact_table}"')
        conn.execute(f'DROP TABLE IF EXISTS "{run_table}"')
        conn.execute(_SQL_MONTHLY_PATTERN_DERIVED_FACT_RUNS)
        conn.execute(_SQL_MONTHLY_PATTERN_DERIVED_MONTH_FACTS)
        existing_tables = expected_tables
        changed = True

    row_count = _row_count()
    trigger_rows = {
        str(row[0]): (str(row[1] or ""), str(row[2] or ""))
        for row in conn.execute(
            "SELECT name, tbl_name, sql FROM sqlite_master "
            "WHERE type='trigger' AND name IN (?, ?, ?, ?)",
            tuple(expected_triggers),
        ).fetchall()
    }
    invalid_triggers = [
        name
        for name, (table_name, expected_sql) in expected_triggers.items()
        if name not in trigger_rows
        or trigger_rows[name][0] != table_name
        or _normalized_schema_sql(trigger_rows[name][1])
        != _normalized_schema_sql(expected_sql)
    ]
    if invalid_triggers and row_count:
        raise RuntimeError(
            "月线派生事实防改触发器缺失或被篡改，且已有审计数据，拒绝自动修复"
        )
    for name in invalid_triggers:
        conn.execute(f'DROP TRIGGER IF EXISTS "{name}"')
        conn.execute(expected_triggers[name][1])
        changed = True

    index_rows = {
        str(row[0]): str(row[1] or "")
        for row in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='index' "
            "AND name IN (?, ?)",
            tuple(expected_index_sql),
        ).fetchall()
    }
    for name, expected_sql in expected_index_sql.items():
        if (
            name not in index_rows
            or _normalized_schema_sql(index_rows[name])
            != _normalized_schema_sql(expected_sql)
        ):
            conn.execute(f'DROP INDEX IF EXISTS "{name}"')
            conn.execute(expected_sql)
            changed = True
    return changed


def _ensure_monthly_pattern_tables(conn: sqlite3.Connection) -> None:
    """确保月线模式独立表及其索引存在，不跨越 teacher_notes v40 门禁。

    这组表不依赖 v40 的 teacher_notes provenance 字段，因此沿用
    sector_crowding_daily 等独立能力的版本无关兜底；CURRENT_SCHEMA_VERSION
    仍保持 40。健康库只读探查后直接返回，不提交调用方事务。
    """
    if ensure_monthly_pattern_derived_fact_schema(conn):
        conn.commit()
    required_tables = {
        "monthly_pattern_bars",
        "monthly_pattern_bar_manifests",
        "monthly_pattern_derived_month_facts",
        "monthly_pattern_derived_fact_runs",
        "monthly_pattern_financial_snapshots",
        "monthly_pattern_runs",
        "monthly_pattern_pool",
    }
    required_indexes = {
        "idx_monthly_pattern_bars_stock_month",
        "idx_monthly_pattern_derived_facts_stock_month",
        "idx_monthly_pattern_derived_runs_created",
        "idx_monthly_pattern_financial_stock_period",
        "idx_monthly_pattern_runs_signal_status",
        "idx_monthly_pattern_pool_open",
        "idx_monthly_pattern_pool_status_seen",
    }
    required_triggers = {
        "trg_monthly_pattern_derived_runs_no_update",
        "trg_monthly_pattern_derived_runs_no_delete",
        "trg_monthly_pattern_derived_facts_no_update",
        "trg_monthly_pattern_derived_facts_no_delete",
    }
    existing_tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name LIKE 'monthly_pattern_%'"
        ).fetchall()
    }
    existing_indexes = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' "
            "AND name LIKE 'idx_monthly_pattern_%'"
        ).fetchall()
    }
    existing_triggers = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' "
            "AND name LIKE 'trg_monthly_pattern_%'"
        ).fetchall()
    }
    run_columns = (
        {
            row[1]
            for row in conn.execute(
                "PRAGMA table_info(monthly_pattern_runs)"
            ).fetchall()
        }
        if "monthly_pattern_runs" in existing_tables
        else set()
    )
    financial_columns = (
        {
            row[1]
            for row in conn.execute(
                "PRAGMA table_info(monthly_pattern_financial_snapshots)"
            ).fetchall()
        }
        if "monthly_pattern_financial_snapshots" in existing_tables
        else set()
    )
    derived_fact_info = (
        conn.execute(
            "PRAGMA table_info(monthly_pattern_derived_month_facts)"
        ).fetchall()
        if "monthly_pattern_derived_month_facts" in existing_tables
        else []
    )
    derived_run_info = (
        conn.execute(
            "PRAGMA table_info(monthly_pattern_derived_fact_runs)"
        ).fetchall()
        if "monthly_pattern_derived_fact_runs" in existing_tables
        else []
    )
    required_derived_fact_columns = {
        "month_end",
        "stock_code",
        "stock_name",
        "fact_status",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "amount",
        "anchor_adj_factor",
        "trading_days",
        "first_trade_date",
        "last_trade_date",
        "source_payload_hash",
        "fact_hash",
        "formula_version",
        "replacement_reason",
        "raw_crosscheck_status",
        "source_meta_json",
        "first_run_id",
        "created_at",
    }
    required_derived_run_columns = {
        "run_id",
        "input_by",
        "status",
        "receipt_hash",
        "request_json",
        "counts_json",
        "receipt_json",
        "created_at",
    }
    derived_fact_columns = {row[1] for row in derived_fact_info}
    derived_run_columns = {row[1] for row in derived_run_info}
    derived_fact_pk = {row[1]: row[5] for row in derived_fact_info}
    derived_run_pk = {row[1]: row[5] for row in derived_run_info}
    derived_fact_foreign_keys = (
        conn.execute(
            "PRAGMA foreign_key_list(monthly_pattern_derived_month_facts)"
        ).fetchall()
        if derived_fact_info
        else []
    )
    derived_fact_sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' "
        "AND name='monthly_pattern_derived_month_facts'"
    ).fetchone()
    derived_run_sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' "
        "AND name='monthly_pattern_derived_fact_runs'"
    ).fetchone()
    derived_fact_sql = str(derived_fact_sql_row[0] if derived_fact_sql_row else "")
    derived_run_sql = str(derived_run_sql_row[0] if derived_run_sql_row else "")
    derived_fact_schema_invalid = bool(derived_fact_info) and not (
        required_derived_fact_columns.issubset(derived_fact_columns)
        and derived_fact_pk.get("month_end") == 1
        and derived_fact_pk.get("stock_code") == 2
        and any(
            row[2] == "monthly_pattern_derived_fact_runs"
            and row[3] == "first_run_id"
            and row[4] == "run_id"
            for row in derived_fact_foreign_keys
        )
        and "fact_status IN ('certified_bar', 'certified_no_trade')"
        in derived_fact_sql
    )
    derived_run_schema_invalid = bool(derived_run_info) and not (
        required_derived_run_columns.issubset(derived_run_columns)
        and derived_run_pk.get("run_id") == 1
        and "status IN ('complete', 'partial', 'failed')" in derived_run_sql
    )
    needs_derived_schema_rebuild = (
        derived_fact_schema_invalid or derived_run_schema_invalid
    )
    needs_input_by = bool(run_columns) and "input_by" not in run_columns
    needs_financial_revision_history = bool(financial_columns) and not {
        "version_visible_date",
        "version_observed_at",
        "snapshot_hash",
    }.issubset(financial_columns)
    if (
        required_tables.issubset(existing_tables)
        and required_indexes.issubset(existing_indexes)
        and required_triggers.issubset(existing_triggers)
        and not needs_input_by
        and not needs_financial_revision_history
        and not needs_derived_schema_rebuild
    ):
        return

    from .schema import (
        _SQL_MONTHLY_PATTERN_BAR_MANIFESTS,
        _SQL_MONTHLY_PATTERN_BARS,
        _SQL_MONTHLY_PATTERN_DERIVED_FACT_RUNS,
        _SQL_MONTHLY_PATTERN_DERIVED_FACTS_NO_DELETE_TRIGGER,
        _SQL_MONTHLY_PATTERN_DERIVED_FACTS_NO_UPDATE_TRIGGER,
        _SQL_MONTHLY_PATTERN_DERIVED_MONTH_FACTS,
        _SQL_MONTHLY_PATTERN_DERIVED_RUNS_NO_DELETE_TRIGGER,
        _SQL_MONTHLY_PATTERN_DERIVED_RUNS_NO_UPDATE_TRIGGER,
        _SQL_MONTHLY_PATTERN_FINANCIAL_SNAPSHOTS,
        _SQL_MONTHLY_PATTERN_INDEXES,
        _SQL_MONTHLY_PATTERN_POOL,
        _SQL_MONTHLY_PATTERN_RUNS,
    )

    if needs_derived_schema_rebuild:
        derived_row_count = sum(
            conn.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0]
            for table_name in (
                "monthly_pattern_derived_month_facts",
                "monthly_pattern_derived_fact_runs",
            )
            if table_name in existing_tables
        )
        if derived_row_count:
            raise RuntimeError(
                "月线派生事实表结构不完整且已有审计数据，拒绝自动重建；"
                "请先导出并人工修复"
            )
        conn.execute("DROP TABLE IF EXISTS monthly_pattern_derived_month_facts")
        conn.execute("DROP TABLE IF EXISTS monthly_pattern_derived_fact_runs")

    if needs_financial_revision_history:
        legacy_visible_sql = (
            "version_visible_date"
            if "version_visible_date" in financial_columns
            else "NULL"
        )
        legacy_observed_sql = (
            "version_observed_at"
            if "version_observed_at" in financial_columns
            else "NULL"
        )
        legacy_hash_sql = (
            "snapshot_hash" if "snapshot_hash" in financial_columns else "NULL"
        )
        conn.execute("SAVEPOINT monthly_pattern_financial_v2")
        try:
            conn.execute(
                "ALTER TABLE monthly_pattern_financial_snapshots "
                "RENAME TO monthly_pattern_financial_snapshots_legacy"
            )
            conn.execute(
                "DROP INDEX IF EXISTS idx_monthly_pattern_financial_stock_period"
            )
            conn.execute(_SQL_MONTHLY_PATTERN_FINANCIAL_SNAPSHOTS)
            legacy_rows = conn.execute(
                f"""
                SELECT stock_code, report_period, financial_ann_date,
                       {legacy_visible_sql} AS legacy_visible_date,
                       {legacy_observed_sql} AS legacy_observed_at,
                       {legacy_hash_sql} AS legacy_snapshot_hash,
                       fina_indicator_json, balancesheet_json, income_json,
                       source_meta_json, created_at
                FROM monthly_pattern_financial_snapshots_legacy
                """
            ).fetchall()
            migrated_rows = []
            for row in legacy_rows:
                payload = {
                    "fina_indicator": json.loads(row[6] or "{}"),
                    "balancesheet": json.loads(row[7] or "{}"),
                    "income": json.loads(row[8] or "{}"),
                }
                revision_sensitive = any(
                    str(component.get("update_flag") or "").strip() == "1"
                    or (
                        name in {"balancesheet", "income"}
                        and str(component.get("report_type") or "").strip()
                        in {"4", "4.0"}
                    )
                    for name, component in payload.items()
                    if isinstance(component, dict)
                )
                version_visible_date = row[3] or (
                    max(row[2], date.today().isoformat())
                    if revision_sensitive else row[2]
                )
                version_observed_at = row[4] or (
                    (
                        str(row[10]).replace(" ", "T", 1) + "Z"
                        if row[10]
                        else ""
                    )
                    or datetime.now().astimezone().isoformat(
                        timespec="microseconds"
                    )
                )
                snapshot_hash = row[5] or hashlib.sha256(
                    json.dumps(
                        payload,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
                ).hexdigest()
                migrated_rows.append(
                    (
                        row[0],
                        row[1],
                        row[2],
                        version_visible_date,
                        version_observed_at,
                        snapshot_hash,
                        row[6],
                        row[7],
                        row[8],
                        row[9],
                        row[10],
                    )
                )
            conn.executemany(
                """
                INSERT INTO monthly_pattern_financial_snapshots (
                    stock_code, report_period, financial_ann_date,
                    version_visible_date, version_observed_at, snapshot_hash,
                    fina_indicator_json, balancesheet_json, income_json,
                    source_meta_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                migrated_rows,
            )
            conn.execute("DROP TABLE monthly_pattern_financial_snapshots_legacy")
            conn.execute("RELEASE SAVEPOINT monthly_pattern_financial_v2")
        except Exception:
            conn.execute("ROLLBACK TO SAVEPOINT monthly_pattern_financial_v2")
            conn.execute("RELEASE SAVEPOINT monthly_pattern_financial_v2")
            raise

    for sql in (
        _SQL_MONTHLY_PATTERN_BARS,
        _SQL_MONTHLY_PATTERN_BAR_MANIFESTS,
        _SQL_MONTHLY_PATTERN_DERIVED_FACT_RUNS,
        _SQL_MONTHLY_PATTERN_DERIVED_MONTH_FACTS,
        _SQL_MONTHLY_PATTERN_FINANCIAL_SNAPSHOTS,
        _SQL_MONTHLY_PATTERN_RUNS,
        _SQL_MONTHLY_PATTERN_POOL,
    ):
        conn.executescript(sql)
    if needs_input_by:
        conn.execute(
            "ALTER TABLE monthly_pattern_runs "
            "ADD COLUMN input_by TEXT NOT NULL DEFAULT 'legacy' "
            "CHECK(TRIM(input_by) <> '')"
        )
    for sql in _SQL_MONTHLY_PATTERN_INDEXES:
        conn.execute(sql)
    conn.executescript(_SQL_MONTHLY_PATTERN_DERIVED_RUNS_NO_UPDATE_TRIGGER)
    conn.executescript(_SQL_MONTHLY_PATTERN_DERIVED_RUNS_NO_DELETE_TRIGGER)
    conn.executescript(_SQL_MONTHLY_PATTERN_DERIVED_FACTS_NO_UPDATE_TRIGGER)
    conn.executescript(_SQL_MONTHLY_PATTERN_DERIVED_FACTS_NO_DELETE_TRIGGER)
    conn.commit()  # 仅在确需创建表/索引时才提交


def _ensure_new_high_tables(conn: sqlite3.Connection) -> None:
    """v38 兜底：确保前复权历史新高两张派生表存在（版本无关）。"""
    names = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name IN ('stock_adjusted_high_watermark', 'daily_new_high_stats')"
        ).fetchall()
    }
    if {"stock_adjusted_high_watermark", "daily_new_high_stats"}.issubset(names):
        return
    from .schema import _SQL_DAILY_NEW_HIGH_STATS, _SQL_STOCK_ADJUSTED_HIGH_WATERMARK

    conn.executescript(_SQL_STOCK_ADJUSTED_HIGH_WATERMARK)
    conn.executescript(_SQL_DAILY_NEW_HIGH_STATS)
    conn.commit()  # 仅在确需修复时才提交


def _ensure_market_timing_signal(conn: sqlite3.Connection) -> None:
    """v32 兜底：确保 market_timing_signal 表存在(版本无关)。

    防"DB 已标记到 v32 但表缺失"的半迁移态——版本门会跳过 v32 块，导致表永不创建、
    运行期报 no such table。复用 schema 真源 SQL 不重复。

    健康库（表已存在）走**纯只读探查后直接返回**：不做 DDL、不 commit，
    保持 migrate() 对调用方未提交事务的无副作用（executescript/commit 会隐式提交，
    migrate() 被 services/CLI 广泛调用，不能凭空给调用方加事务边界）。
    """
    exists = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='market_timing_signal'"
    ).fetchone()
    if exists:
        return
    from .schema import _SQL_MARKET_TIMING_SIGNAL
    conn.executescript(_SQL_MARKET_TIMING_SIGNAL)
    conn.commit()  # 仅在确需修复时才提交


def _ensure_market_timing_quote_columns(conn: sqlite3.Connection) -> None:
    """v33 兜底：为既有 market_timing_signal 补 close / change_pct 列。

    CREATE IF NOT EXISTS 不给老表补列（memory: feedback_real_db_vs_in_memory）；
    表不存在时直接返回（由 _ensure_market_timing_signal 用新 schema 建表，已含这两列）。
    健康库（列已存在）只 PRAGMA 探查、不 DDL/不 commit；仅缺列时才 ALTER + commit。
    """
    cols = {row[1] for row in conn.execute("PRAGMA table_info(market_timing_signal)").fetchall()}
    if not cols:
        return
    for col in ("close", "change_pct"):
        if col not in cols:
            conn.execute(f"ALTER TABLE market_timing_signal ADD COLUMN {col} REAL")
            conn.commit()  # 仅在确需修复时才提交


def _ensure_market_timing_ma_columns(conn: sqlite3.Connection) -> None:
    """版本无关兜底：为既有 market_timing_signal 补周/月均线状态两列。

    ma_state_json（5周/5月线位置与方向快照）+ ma_events_json（当日事件，出处
    老师《交易系统》课程第一课方向判断体系）。表不存在时直接返回（由
    _ensure_market_timing_signal 用新 schema 建表，已含这两列）。
    健康库只 PRAGMA 探查、不 DDL/不 commit；仅缺列时才 ALTER + commit。
    """
    cols = {row[1] for row in conn.execute("PRAGMA table_info(market_timing_signal)").fetchall()}
    if not cols:
        return
    for col in ("ma_state_json", "ma_events_json"):
        if col not in cols:
            conn.execute(f"ALTER TABLE market_timing_signal ADD COLUMN {col} TEXT")
            conn.commit()  # 仅在确需修复时才提交


def _ensure_volume_concentration_gain_column(conn: sqlite3.Connection) -> None:
    """v34 兜底：为既有 daily_volume_concentration 补 gain_universe_json 列。

    CREATE IF NOT EXISTS 不给老表补列（memory: feedback_real_db_vs_in_memory）；
    表不存在时直接返回（首次跑 init_schema 已含该列）。
    健康库（列已存在）只 PRAGMA 探查、不 DDL/不 commit；仅缺列时才 ALTER + commit。
    """
    cols = {row[1] for row in conn.execute("PRAGMA table_info(daily_volume_concentration)").fetchall()}
    if not cols:
        return
    if "gain_universe_json" not in cols:
        conn.execute("ALTER TABLE daily_volume_concentration ADD COLUMN gain_universe_json TEXT")
        conn.commit()  # 仅在确需修复时才提交


def _ensure_cognition_instance_feedback_columns(conn: sqlite3.Connection) -> None:
    """v37 兜底：为 cognition_instances 补观点结构化与反馈闭环列。

    新库由 schema.py 真源创建；老库 CREATE IF NOT EXISTS 不会补列，因此必须
    PRAGMA 探查后逐列 ALTER。健康库只读探查，不额外 commit。
    """
    cols = {row[1] for row in conn.execute("PRAGMA table_info(cognition_instances)").fetchall()}
    if not cols:
        return
    added = False
    for col in (
        "viewpoint_claims_json",
        "factor_snapshot_json",
        "hypothesis_json",
        "feedback_detail_json",
    ):
        if col not in cols:
            conn.execute(f"ALTER TABLE cognition_instances ADD COLUMN {col} TEXT")
            added = True
    if "feedback_action" not in cols:
        conn.execute(
            "ALTER TABLE cognition_instances ADD COLUMN feedback_action TEXT NOT NULL "
            "DEFAULT 'none' CHECK(feedback_action IN "
            "('none', 'keep', 'watch', 'refine', 'promote', 'deprecate', 'merge'))"
        )
        added = True
    if added:
        conn.commit()


def _ensure_factor_score_request_audit(conn: sqlite3.Connection) -> None:
    """v39 开发期兜底：已标 v39 的早期库也要补逐请求审计表。"""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master "
        "WHERE type = 'table' AND name = 'daily_review_factor_score_requests'"
    ).fetchone()
    if exists:
        return
    ensure_factor_score_request_audit_schema(conn)
    conn.commit()


def _rebuild_trade_thesis_trade_mode_check(conn: sqlite3.Connection) -> None:
    """v27: SQLite CHECK 不能 ALTER,需重建 trade_thesis 以加入 sentiment_relay."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='trade_thesis'"
    ).fetchone()
    ddl = (row[0] if row else "") or ""
    if not ddl:
        init_schema(conn)
        return
    if "sentiment_relay" in ddl:
        return

    conn.commit()
    foreign_keys_enabled = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.execute("DROP TABLE IF EXISTS trade_thesis__v27")
        conn.execute(
            """
            CREATE TABLE trade_thesis__v27 (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                stock_code TEXT NOT NULL,
                stock_name TEXT NOT NULL,
                account_id TEXT NOT NULL,
                opened_at TEXT NOT NULL CHECK(opened_at GLOB '????-??-??'),
                closed_at TEXT CHECK(closed_at IS NULL OR closed_at GLOB '????-??-??'),
                status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open', 'closed')),
                entry_reason TEXT NOT NULL,
                failure_condition TEXT NOT NULL,
                target_price REAL,
                stop_loss REAL,
                trade_mode TEXT NOT NULL CHECK(trade_mode IN (
                    'break', 'dip', 'trend', 'scalp', 'swing', 'arbitrage',
                    'gap_jump', 'sentiment_relay', 'other'
                )),
                mode_note TEXT,
                market_region TEXT NOT NULL DEFAULT 'a-share' CHECK(market_region IN ('a-share', 'hk', 'us')),
                sector TEXT NOT NULL,
                planned_position_pct REAL NOT NULL,
                plan_id TEXT,
                notes TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                input_by TEXT NOT NULL,
                reopen_count INTEGER NOT NULL DEFAULT 0,
                last_reopened_at TEXT
            )
            """
        )
        columns = (
            "id, stock_code, stock_name, account_id, opened_at, closed_at, status, "
            "entry_reason, failure_condition, target_price, stop_loss, trade_mode, "
            "mode_note, market_region, sector, planned_position_pct, plan_id, notes, "
            "created_at, updated_at, input_by, reopen_count, last_reopened_at"
        )
        conn.execute(
            f"INSERT INTO trade_thesis__v27 ({columns}) "
            f"SELECT {columns} FROM trade_thesis"
        )
        conn.execute("DROP TABLE trade_thesis")
        conn.execute("ALTER TABLE trade_thesis__v27 RENAME TO trade_thesis")
        init_schema(conn)
        conn.commit()
    finally:
        if foreign_keys_enabled:
            conn.execute("PRAGMA foreign_keys=ON")

    violations = conn.execute("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise sqlite3.IntegrityError(f"foreign_key_check failed after v27: {violations}")


def _close_duplicate_active_holdings(conn: sqlite3.Connection) -> int:
    """清理历史重复 active 持仓：同归一化代码只保留最新一条。"""
    norm_expr = holding_code_norm_sql("stock_code")
    dup_norms = conn.execute(
        f"""
        SELECT {norm_expr} AS norm_code, COUNT(*) AS cnt
        FROM holdings
        WHERE status = 'active'
        GROUP BY {norm_expr}
        HAVING COUNT(*) > 1
        """
    ).fetchall()
    closed = 0
    for row in dup_norms:
        rows = conn.execute(
            f"""
            SELECT id
            FROM holdings
            WHERE status = 'active' AND {norm_expr} = ?
            ORDER BY (updated_at IS NOT NULL) DESC, updated_at DESC, id DESC
            """,
            (row["norm_code"],),
        ).fetchall()
        keep_id = rows[0]["id"]
        for dup in rows[1:]:
            conn.execute("UPDATE holdings SET status = 'closed' WHERE id = ?", (dup["id"],))
            closed += 1
        logger.info(
            "Closed duplicate active holdings for %s: kept id=%s, closed=%d",
            row["norm_code"], keep_id, max(len(rows) - 1, 0),
        )
    return closed


def migrate(conn: sqlite3.Connection, *, activate_v40: bool = False) -> None:
    """Apply routine migrations without implicitly activating schema v40.

    Existing databases may only cross the v39 -> v40 boundary through the
    explicit, backup-gated ``db migrate`` command.  A brand-new database is a
    separate initialization path and is created directly at the current
    schema.  Existing v40 databases are only validated here; drift repair is
    likewise reserved for the explicit migration path.
    """
    version = get_schema_version(conn)
    application_tables = conn.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' LIMIT 1"
    ).fetchone()
    if version == 0 and application_tables is not None and not activate_v40:
        raise sqlite3.OperationalError(
            "unversioned non-empty database requires explicit `db migrate` with "
            "a verified backup"
        )
    is_fresh_database = version == 0 and application_tables is None

    if version < 1:
        logger.info("Applying schema v1: initial tables + FTS + triggers")
        init_schema(conn)
        set_schema_version(conn, 1)
        conn.commit()
        version = get_schema_version(conn)

    if version < 2:
        logger.info("Applying schema v2: daily_market.premium_30cm")
        cols = {row[1] for row in conn.execute("PRAGMA table_info(daily_market)").fetchall()}
        if "premium_30cm" not in cols:
            conn.execute("ALTER TABLE daily_market ADD COLUMN premium_30cm REAL")
        set_schema_version(conn, 2)
        conn.commit()

    if version < 3:
        logger.info("Applying schema v3: daily_market node_signals/top_volume_stocks/etf_flow/hk_indices")
        cols = {row[1] for row in conn.execute("PRAGMA table_info(daily_market)").fetchall()}
        for col, coltype in [
            ("node_signals", "TEXT"),
            ("top_volume_stocks", "TEXT"),
            ("etf_flow", "TEXT"),
            ("hk_indices", "TEXT"),
        ]:
            if col not in cols:
                conn.execute(f"ALTER TABLE daily_market ADD COLUMN {col} {coltype}")
        set_schema_version(conn, 3)
        conn.commit()
        version = get_schema_version(conn)

    if version < 4:
        logger.info("Applying schema v4: dedupe active holdings + unique normalized index")
        closed = _close_duplicate_active_holdings(conn)
        conn.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS idx_holdings_active_norm_unique "
            f"ON holdings ({holding_code_norm_sql()}) WHERE status = 'active'"
        )
        set_schema_version(conn, 4)
        conn.commit()
        logger.info("Schema v4 complete: closed duplicate active holdings=%d", closed)
        version = get_schema_version(conn)

    if version < 5:
        logger.info("Applying schema v5: raw fact layer + ingest audit tables")
        init_schema(conn)
        set_schema_version(conn, 5)
        conn.commit()
        version = get_schema_version(conn)

    if version < 6:
        logger.info("Applying schema v6: planning layer tables")
        init_schema(conn)
        set_schema_version(conn, 6)
        conn.commit()
        version = get_schema_version(conn)

    if version < 7:
        logger.info("Applying schema v7: knowledge assets table")
        init_schema(conn)
        set_schema_version(conn, 7)
        conn.commit()
        version = get_schema_version(conn)

    if version < 8:
        logger.info("Applying schema v8: mark permission-like ingest errors as non-retryable")
        conn.execute(
            """
            UPDATE ingest_errors
            SET retryable = 0
            WHERE retryable = 1
              AND (
                    error_message LIKE '%权限不足%'
                 OR error_message LIKE '%积分不足%'
                 OR error_message LIKE '%token不对%'
              )
            """
        )
        set_schema_version(conn, 8)
        conn.commit()

    if version < 9:
        logger.info("Applying schema v9: holding_tasks table")
        init_schema(conn)
        set_schema_version(conn, 9)
        conn.commit()
        version = get_schema_version(conn)

    if version < 10:
        logger.info("Applying schema v10: holding_quote_snapshots table")
        init_schema(conn)
        set_schema_version(conn, 10)
        conn.commit()

    if version < 11:
        logger.info("Applying schema v11: stock_regulatory_monitor table")
        init_schema(conn)
        set_schema_version(conn, 11)
        conn.commit()
        version = get_schema_version(conn)

    if version < 12:
        logger.info(
            "Applying schema v12: stock_regulatory_monitor UNIQUE(ts_code,type,date) + 可更新 reason"
        )
        tbls = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                ("stock_regulatory_monitor",),
            ).fetchall()
        }
        if tbls:
            conn.execute("DROP TRIGGER IF EXISTS stock_regulatory_monitor_updated")
            conn.execute(
                """
                CREATE TABLE stock_regulatory_monitor__v12 (
                    id INTEGER PRIMARY KEY,
                    ts_code TEXT NOT NULL,
                    name TEXT NOT NULL,
                    regulatory_type INTEGER NOT NULL CHECK(regulatory_type IN (1, 2)),
                    risk_level INTEGER NOT NULL DEFAULT 1 CHECK(risk_level IN (1, 2, 3)),
                    reason TEXT NOT NULL,
                    publish_date TEXT NOT NULL CHECK(publish_date GLOB '????-??-??'),
                    source TEXT NOT NULL,
                    risk_score REAL,
                    detail_json TEXT,
                    created_at TEXT DEFAULT (datetime('now')),
                    updated_at TEXT DEFAULT (datetime('now')),
                    UNIQUE(ts_code, regulatory_type, publish_date)
                )
                """
            )
            conn.execute(
                """
                INSERT INTO stock_regulatory_monitor__v12 (
                    ts_code, name, regulatory_type, risk_level, reason,
                    publish_date, source, risk_score, detail_json, created_at, updated_at
                )
                SELECT s.ts_code, s.name, s.regulatory_type, s.risk_level, s.reason,
                       s.publish_date, s.source, s.risk_score, s.detail_json,
                       s.created_at, s.updated_at
                FROM stock_regulatory_monitor s
                INNER JOIN (
                    SELECT ts_code, regulatory_type, publish_date, MAX(id) AS mid
                    FROM stock_regulatory_monitor
                    GROUP BY ts_code, regulatory_type, publish_date
                ) k ON s.id = k.mid
                """
            )
            conn.execute("DROP TABLE stock_regulatory_monitor")
            conn.execute(
                "ALTER TABLE stock_regulatory_monitor__v12 RENAME TO stock_regulatory_monitor"
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS stock_regulatory_monitor_updated
                AFTER UPDATE ON stock_regulatory_monitor BEGIN
                    UPDATE stock_regulatory_monitor SET updated_at = datetime('now') WHERE id = new.id;
                END
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_regulatory_monitor_date "
                "ON stock_regulatory_monitor(publish_date)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_regulatory_monitor_code "
                "ON stock_regulatory_monitor(ts_code)"
            )
        else:
            init_schema(conn)
        set_schema_version(conn, 12)
        conn.commit()
        version = get_schema_version(conn)

    if version < 13:
        logger.info("Applying schema v13: stock_regulatory_stk_alert (交易所重点提示/重点监控)")
        init_schema(conn)
        set_schema_version(conn, 13)
        conn.commit()

    if version < 14:
        logger.info("Applying schema v14: teacher_notes.mentioned_stocks + watchlist.source_note_id")
        tn_cols = {row[1] for row in conn.execute("PRAGMA table_info(teacher_notes)").fetchall()}
        if "mentioned_stocks" not in tn_cols:
            conn.execute("ALTER TABLE teacher_notes ADD COLUMN mentioned_stocks TEXT")
        wl_cols = {row[1] for row in conn.execute("PRAGMA table_info(watchlist)").fetchall()}
        if "source_note_id" not in wl_cols:
            conn.execute("ALTER TABLE watchlist ADD COLUMN source_note_id INTEGER")
        conn.execute("DROP TRIGGER IF EXISTS teacher_notes_fts_insert")
        conn.execute("DROP TRIGGER IF EXISTS teacher_notes_fts_delete")
        conn.execute("DROP TRIGGER IF EXISTS teacher_notes_fts_update")
        # IF NOT EXISTS 不会升级已有 FTS 列；必须 DROP 后重建，否则触发器引用 mentioned_stocks 会报错
        conn.execute("DROP TABLE IF EXISTS teacher_notes_fts")
        init_schema(conn)
        conn.execute("INSERT INTO teacher_notes_fts(teacher_notes_fts) VALUES('rebuild')")
        set_schema_version(conn, 14)
        conn.commit()

    if version < 15:
        logger.info(
            "Applying schema v15: market_observations.source_type allows teacher_note"
        )
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='market_observations'"
        ).fetchone()
        ddl = (row["sql"] if row else "") or ""
        if ddl and "'teacher_note'" not in ddl:
            conn.execute("DROP INDEX IF EXISTS idx_market_observations_trade_date")
            conn.execute("DROP INDEX IF EXISTS idx_market_observations_source_type")
            conn.execute(
                """
                CREATE TABLE market_observations__v15 (
                    observation_id TEXT PRIMARY KEY,
                    trade_date TEXT NOT NULL CHECK(trade_date GLOB '????-??-??'),
                    source_type TEXT NOT NULL CHECK(source_type IN (
                        'review', 'knowledge_asset', 'manual', 'system_prefill',
                        'agent_assisted', 'teacher_note'
                    )),
                    title TEXT,
                    market_facts_json TEXT,
                    sector_facts_json TEXT,
                    stock_facts_json TEXT,
                    judgements_json TEXT,
                    source_refs_json TEXT,
                    source_agent TEXT,
                    created_by TEXT,
                    input_by TEXT,
                    created_at TEXT DEFAULT (datetime('now')),
                    updated_at TEXT DEFAULT (datetime('now'))
                )
                """
            )
            conn.execute(
                "INSERT INTO market_observations__v15 SELECT * FROM market_observations"
            )
            conn.execute("DROP TABLE market_observations")
            conn.execute(
                "ALTER TABLE market_observations__v15 RENAME TO market_observations"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_market_observations_trade_date "
                "ON market_observations(trade_date)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_market_observations_source_type "
                "ON market_observations(source_type)"
            )
        init_schema(conn)
        set_schema_version(conn, 15)
        conn.commit()

    if version < 16:
        logger.info(
            "Applying schema v16: rebuild teacher_notes_fts if missing mentioned_stocks (fix v14 FTS drift)"
        )
        need_fix = False
        try:
            info = conn.execute("PRAGMA table_info(teacher_notes_fts)").fetchall()
            cols = {row[1] for row in info} if info else set()
            if "mentioned_stocks" not in cols:
                need_fix = True
        except sqlite3.Error:
            need_fix = True
        if need_fix:
            conn.execute("DROP TRIGGER IF EXISTS teacher_notes_fts_insert")
            conn.execute("DROP TRIGGER IF EXISTS teacher_notes_fts_delete")
            conn.execute("DROP TRIGGER IF EXISTS teacher_notes_fts_update")
            conn.execute("DROP TABLE IF EXISTS teacher_notes_fts")
            init_schema(conn)
            conn.execute("INSERT INTO teacher_notes_fts(teacher_notes_fts) VALUES('rebuild')")
        set_schema_version(conn, 16)
        conn.commit()

    if version < 17:
        logger.info("Applying schema v17: holdings.entry_reason")
        cols = {row[1] for row in conn.execute("PRAGMA table_info(holdings)").fetchall()}
        if "entry_reason" not in cols:
            conn.execute("ALTER TABLE holdings ADD COLUMN entry_reason TEXT")
        set_schema_version(conn, 17)
        conn.commit()

    if version < 18:
        logger.info("Applying schema v18: trade_calendar table")
        init_schema(conn)
        set_schema_version(conn, 18)
        conn.commit()

    if version < 19:
        logger.info("Applying schema v19: leader_tracking table")
        init_schema(conn)
        set_schema_version(conn, 19)
        conn.commit()

    if version < 20:
        logger.info("Applying schema v20: daily_market OHLC columns (sh/sz open/high/low)")
        cols = {row[1] for row in conn.execute("PRAGMA table_info(daily_market)").fetchall()}
        for col in ("sh_index_open", "sh_index_high", "sh_index_low",
                    "sz_index_open", "sz_index_high", "sz_index_low"):
            if col not in cols:
                conn.execute(f"ALTER TABLE daily_market ADD COLUMN {col} REAL")
        set_schema_version(conn, 20)
        conn.commit()

    if version < 21:
        logger.info("Applying schema v21: trading_cognitions + cognition_instances + periodic_reviews + triggers")
        init_schema(conn)
        set_schema_version(conn, 21)
        conn.commit()
        version = get_schema_version(conn)

    if version < 22:
        logger.info("Applying schema v22: industry_info/macro_info.input_by")
        industry_cols = {row[1] for row in conn.execute("PRAGMA table_info(industry_info)").fetchall()}
        if "input_by" not in industry_cols:
            conn.execute("ALTER TABLE industry_info ADD COLUMN input_by TEXT")
        macro_cols = {row[1] for row in conn.execute("PRAGMA table_info(macro_info)").fetchall()}
        if "input_by" not in macro_cols:
            conn.execute("ALTER TABLE macro_info ADD COLUMN input_by TEXT")
        set_schema_version(conn, 22)
        conn.commit()

    if version < 23:
        logger.info("Applying schema v23: broker_executions + dedupe index")
        init_schema(conn)
        _ensure_broker_executions_columns(conn)
        set_schema_version(conn, 23)
        conn.commit()

    if version < 24:
        logger.info("Applying schema v24: trade_thesis 中间层 + broker_executions/holdings.thesis_id ALTER 兜底")
        # ALTER 必须在 init_schema 之前：init_schema 包含 idx_be_thesis / idx_be_void
        # 这些引用新增列的索引；老库 broker_executions 缺列时索引创建会 OperationalError。
        _ensure_thesis_columns(conn)
        _ensure_broker_executions_columns(conn)
        init_schema(conn)
        set_schema_version(conn, 24)
        conn.commit()

    if version < 25:
        logger.info("Applying schema v25: watchlist.input_by")
        cols = {row[1] for row in conn.execute("PRAGMA table_info(watchlist)").fetchall()}
        if "input_by" not in cols:
            conn.execute("ALTER TABLE watchlist ADD COLUMN input_by TEXT")
        set_schema_version(conn, 25)
        conn.commit()

    if version < 26:
        logger.info("Applying schema v26: watchlist quote snapshot fields")
        cols = {row[1] for row in conn.execute("PRAGMA table_info(watchlist)").fetchall()}
        if "current_price" not in cols:
            conn.execute("ALTER TABLE watchlist ADD COLUMN current_price REAL")
        if "current_change_pct" not in cols:
            conn.execute("ALTER TABLE watchlist ADD COLUMN current_change_pct REAL")
        set_schema_version(conn, 26)
        conn.commit()

    if version < 27:
        logger.info("Applying schema v27: trade_thesis.trade_mode sentiment_relay")
        _rebuild_trade_thesis_trade_mode_check(conn)
        set_schema_version(conn, 27)
        conn.commit()

    if version < 28:
        logger.info("Applying schema v28: daily_volume_concentration (成交额板块集中度)")
        init_schema(conn)  # 新表:CREATE IF NOT EXISTS 在老库上建出;新表无需 ALTER 兜底
        set_schema_version(conn, 28)
        conn.commit()

    if version < 29:
        logger.info("Applying schema v29: sector_correlation_daily (板块相关性)")
        init_schema(conn)  # 新表:CREATE IF NOT EXISTS 在老库上建出;新表无需 ALTER 兜底
        set_schema_version(conn, 29)
        conn.commit()

    if version < 30:
        logger.info("Applying schema v30: daily_market.premium_capacity / premium_first_open")
        _ensure_daily_market_premium_columns(conn)  # ALTER 兜底:老表补容量票/一字首开溢价列
        set_schema_version(conn, 30)
        conn.commit()

    if version < 31:
        logger.info("Applying schema v31: trend_leader_pool 趋势主升观察池表 + active 唯一索引")
        init_schema(conn)  # CREATE IF NOT EXISTS 建新表 + _SQL_INDEXES（含 active partial unique）
        set_schema_version(conn, 31)
        conn.commit()

    if version < 32:
        logger.info("Applying schema v32: market_timing_signal (大盘择时观察)")
        init_schema(conn)  # 新表:CREATE IF NOT EXISTS 在老库上建出;新表无需 ALTER 兜底
        set_schema_version(conn, 32)
        conn.commit()

    if version < 33:
        logger.info("Applying schema v33: market_timing_signal.close / change_pct (当日点位)")
        _ensure_market_timing_quote_columns(conn)  # ALTER 兜底:老表补当日收盘/涨跌幅列
        set_schema_version(conn, 33)
        conn.commit()

    if version < 34:
        logger.info("Applying schema v34: daily_volume_concentration.gain_universe_json (区间涨幅排名原始集)")
        _ensure_volume_concentration_gain_column(conn)  # ALTER 兜底:老表补区间涨幅原始集列
        set_schema_version(conn, 34)
        conn.commit()

    if version < 35:
        logger.info("Applying schema v35: broker_executions void markers")
        _ensure_broker_executions_columns(conn)
        set_schema_version(conn, 35)
        conn.commit()

    if version < 36:
        logger.info("Applying schema v36: margin_index_correlation_daily (两融与指数联动性)")
        init_schema(conn)  # 新表:CREATE IF NOT EXISTS 在老库上建出;新表无需 ALTER 兜底
        set_schema_version(conn, 36)
        conn.commit()

    if version < 37:
        logger.info("Applying schema v37: cognition_instances structured viewpoint + feedback columns")
        init_schema(conn)
        _ensure_cognition_instance_feedback_columns(conn)
        set_schema_version(conn, 37)
        conn.commit()

    if version < 38:
        logger.info("Applying schema v38: adjusted new-high statistics")
        init_schema(conn)
        set_schema_version(conn, 38)
        conn.commit()

    if version < 39:
        logger.info(
            "Applying schema v39: daily review factor score runs + request audit + evaluations"
        )
        init_schema(conn)
        set_schema_version(conn, 39)
        conn.commit()

    current_version = get_schema_version(conn)
    if current_version < 40 and (is_fresh_database or activate_v40):
        logger.info("Applying schema v40: teacher_notes source provenance")
        _repair_teacher_note_provenance(conn, target_version=40)
        current_version = get_schema_version(conn)

    if current_version >= 40:
        if activate_v40:
            _repair_teacher_note_provenance(conn)
        else:
            columns = {
                row[1]
                for row in conn.execute("PRAGMA table_info(teacher_notes)").fetchall()
            }
            if not (
                TEACHER_NOTE_PROVENANCE_COLUMNS.issubset(columns)
                and teacher_note_provenance_indexes_healthy(conn)
            ):
                raise sqlite3.OperationalError(
                    "schema v40 drift detected; run explicit `db migrate` with a "
                    "verified backup to repair"
                )

    # 版本无关兜底:DB 已标记到最新版但 market_timing_signal 缺失/缺列(异常半迁移态/历史遗留)时,
    # 版本门会跳过迁移块导致表/列永不建,运行期报 no such table/column。仅在确缺时 DDL+commit;
    # 健康库纯探查直接返回,不给调用方加事务边界(见 feedback_real_db_vs_in_memory)。
    _ensure_market_timing_signal(conn)
    _ensure_market_timing_quote_columns(conn)
    _ensure_market_timing_ma_columns(conn)
    _ensure_volume_concentration_gain_column(conn)
    _ensure_broker_executions_columns(conn)
    _ensure_margin_index_correlation_daily(conn)
    _ensure_cognition_instance_feedback_columns(conn)
    _ensure_factor_score_request_audit(conn)
    _ensure_holdings_audit_columns(conn)
    _ensure_value_watch_daily(conn)
    _ensure_new_high_tables(conn)
    _ensure_sector_crowding_daily(conn)
    _ensure_monthly_pattern_tables(conn)

# ──────────────────────────────────────────────────────────────
# YAML 数据导入
# ──────────────────────────────────────────────────────────────

def _load_yaml(path: Path) -> Any:
    if not path.exists():
        return None
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def import_teacher_notes(conn: sqlite3.Connection,
                         yaml_path: Path | None = None) -> int:
    """从 tracking/teacher-notes.yaml 导入老师笔记。返回导入数量。"""
    path = yaml_path or PROJECT_ROOT / "tracking" / "teacher-notes.yaml"
    data = _load_yaml(path)
    if not data or "teachers" not in data:
        logger.warning("No teacher notes found at %s", path)
        return 0

    count = 0
    for teacher_data in data["teachers"]:
        name = teacher_data.get("name", "")
        if not name:
            continue
        row = conn.execute("SELECT id FROM teachers WHERE name = ?", (name,)).fetchone()
        if row:
            teacher_id = row[0]
        else:
            cur = conn.execute(
                "INSERT INTO teachers (name, platform, schedule) VALUES (?, ?, ?)",
                (name, teacher_data.get("platform"), teacher_data.get("schedule")),
            )
            teacher_id = cur.lastrowid

        for note in teacher_data.get("notes", []):
            title = note.get("title", "")
            note_date = str(note.get("date", ""))
            if not title or not note_date:
                continue

            existing = conn.execute(
                "SELECT id FROM teacher_notes WHERE teacher_id = ? AND date = ? AND title = ?",
                (teacher_id, note_date, title),
            ).fetchone()
            if existing:
                continue

            def _json_or_none(v: Any) -> str | None:
                if v is None:
                    return None
                if isinstance(v, (list, dict)):
                    return json.dumps(v, ensure_ascii=False)
                return str(v)

            conn.execute(
                """INSERT INTO teacher_notes
                   (teacher_id, date, title, source_type, input_by, core_view,
                    position_advice, tags, key_points, sectors, avoid, raw_content)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    teacher_id, note_date, title,
                    note.get("source_type", "text"),
                    note.get("input_by", "manual"),
                    note.get("core_view"),
                    note.get("position_advice"),
                    _json_or_none(note.get("tags")),
                    _json_or_none(note.get("key_points")),
                    _json_or_none(note.get("sectors")),
                    _json_or_none(note.get("avoid")),
                    note.get("raw_content"),
                ),
            )
            count += 1

    conn.commit()
    logger.info("Imported %d teacher notes", count)
    return count


def import_calendar(conn: sqlite3.Connection,
                    manual_path: Path | None = None,
                    auto_path: Path | None = None) -> int:
    """从 tracking/calendar.yaml + calendar_auto.yaml 导入日历事件。"""
    count = 0
    for path, default_source in [
        (manual_path or PROJECT_ROOT / "tracking" / "calendar.yaml", "manual"),
        (auto_path or PROJECT_ROOT / "tracking" / "calendar_auto.yaml", "auto_prefetch"),
    ]:
        data = _load_yaml(path)
        if not data:
            continue
        events = data if isinstance(data, list) else data.get("events", [])
        if not events:
            continue
        for evt in events:
            evt_date = str(evt.get("date", ""))
            event_text = evt.get("event", "")
            if not evt_date or not event_text:
                continue

            existing = conn.execute(
                "SELECT id FROM calendar_events WHERE date = ? AND event = ?",
                (evt_date, event_text),
            ).fetchone()
            if existing:
                continue

            conn.execute(
                """INSERT INTO calendar_events
                   (date, time, event, impact, category, source, country, prior, expected, actual, note)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    evt_date, evt.get("time"), event_text,
                    evt.get("impact"), evt.get("category"),
                    evt.get("source", default_source),
                    evt.get("country"),
                    evt.get("prior"), evt.get("expected"),
                    evt.get("actual"), evt.get("note"),
                ),
            )
            count += 1

    conn.commit()
    logger.info("Imported %d calendar events", count)
    return count


def import_daily_market(conn: sqlite3.Connection,
                        daily_dir: Path | None = None) -> int:
    """从 daily/*/post-market.yaml 导入行情数据。"""
    base = daily_dir or PROJECT_ROOT / "daily"
    if not base.exists():
        return 0

    count = 0
    for day_dir in sorted(base.iterdir()):
        if not day_dir.is_dir():
            continue
        pm_path = day_dir / "post-market.yaml"
        data = _load_yaml(pm_path)
        if not data:
            continue

        trade_date = day_dir.name
        row = _extract_market_row(trade_date, data)

        existing = conn.execute(
            "SELECT date FROM daily_market WHERE date = ?", (trade_date,)
        ).fetchone()
        if existing:
            continue

        from .queries import upsert_daily_market
        upsert_daily_market(conn, row)
        count += 1

    conn.commit()
    logger.info("Imported %d daily market records", count)
    return count


def import_all(conn: sqlite3.Connection) -> dict[str, int]:
    """一键导入全部 YAML 历史数据。"""
    results = {
        "teacher_notes": import_teacher_notes(conn),
        "calendar": import_calendar(conn),
        "daily_market": import_daily_market(conn),
    }
    logger.info("Import complete: %s", results)
    return results
