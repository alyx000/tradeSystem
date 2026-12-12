"""L2: YAML 迁移测试。"""
from __future__ import annotations

import json
import sqlite3

import pytest
import yaml

from db.connection import get_connection
from db.migrate import (
    CURRENT_SCHEMA_VERSION,
    get_schema_version,
    import_calendar,
    import_daily_market,
    import_teacher_notes,
    migrate,
)
from db import queries as Q
from db.schema import _SQL_TEACHER_NOTES_FTS_TRIGGERS, init_schema


@pytest.fixture
def conn(tmp_path):
    c = get_connection(tmp_path / "test.db")
    migrate(c)
    yield c
    c.close()


# ──────────────────────────────────────────────────────────────
# 老师笔记迁移
# ──────────────────────────────────────────────────────────────

def _make_teacher_yaml(path):
    data = {
        "teachers": [
            {
                "name": "小鲍",
                "platform": "微信",
                "schedule": "周一至周五",
                "notes": [
                    {
                        "date": "2026-03-30",
                        "title": "四维度训练营",
                        "core_view": "关注锂电板块，储能方向看好",
                        "tags": ["短线", "锂电"],
                        "sectors": [{"name": "锂电", "view": "看好"}],
                        "avoid": ["追高"],
                    },
                    {
                        "date": "2026-03-31",
                        "title": "盘后复盘",
                        "core_view": "AI算力趋势持续",
                        "tags": ["AI"],
                    },
                ],
            },
            {
                "name": "鞠磊",
                "platform": "直播",
                "notes": [
                    {
                        "date": "2026-03-30",
                        "title": "周末复盘",
                        "core_view": "大盘震荡，注意节奏",
                    },
                ],
            },
        ],
    }
    with open(path, "w", encoding="utf-8") as f:
        yaml.dump(data, f, allow_unicode=True)
    return path


class TestTeacherNotesMigration:
    def test_import_basic(self, conn, tmp_path):
        path = _make_teacher_yaml(tmp_path / "teacher-notes.yaml")
        count = import_teacher_notes(conn, yaml_path=path)
        assert count == 3

        teachers = Q.list_teachers(conn)
        assert len(teachers) == 2
        names = {t["name"] for t in teachers}
        assert names == {"小鲍", "鞠磊"}

        notes = conn.execute("SELECT * FROM teacher_notes ORDER BY date").fetchall()
        assert len(notes) == 3

        note = dict(notes[0])
        assert json.loads(note["tags"]) == ["短线", "锂电"]
        assert json.loads(note["sectors"]) == [{"name": "锂电", "view": "看好"}]

    def test_import_idempotent(self, conn, tmp_path):
        path = _make_teacher_yaml(tmp_path / "teacher-notes.yaml")
        count1 = import_teacher_notes(conn, yaml_path=path)
        count2 = import_teacher_notes(conn, yaml_path=path)
        assert count1 == 3
        assert count2 == 0

        notes = conn.execute("SELECT * FROM teacher_notes").fetchall()
        assert len(notes) == 3

    def test_import_partial_yaml(self, conn, tmp_path):
        data = {
            "teachers": [
                {
                    "name": "test_teacher",
                    "notes": [
                        {"date": "2026-04-01", "title": "没有core_view的笔记"},
                    ],
                },
            ],
        }
        path = tmp_path / "partial.yaml"
        with open(path, "w", encoding="utf-8") as f:
            yaml.dump(data, f, allow_unicode=True)

        count = import_teacher_notes(conn, yaml_path=path)
        assert count == 1
        note = conn.execute("SELECT * FROM teacher_notes").fetchone()
        assert note["core_view"] is None

    def test_search_after_import(self, conn, tmp_path):
        path = _make_teacher_yaml(tmp_path / "teacher-notes.yaml")
        import_teacher_notes(conn, yaml_path=path)
        results = Q.search_teacher_notes(conn, "锂电")
        assert len(results) >= 1

    def test_nonexistent_yaml(self, conn, tmp_path):
        count = import_teacher_notes(conn, yaml_path=tmp_path / "nonexistent.yaml")
        assert count == 0


# ──────────────────────────────────────────────────────────────
# 日历迁移
# ──────────────────────────────────────────────────────────────

def _make_calendar_yaml(manual_path, auto_path):
    manual = {
        "events": [
            {"date": "2026-04-01", "event": "CPI数据发布", "impact": "high", "category": "macro"},
            {"date": "2026-04-15", "event": "GDP数据", "impact": "high"},
        ],
    }
    auto = {
        "events": [
            {"date": "2026-04-01", "event": "美联储讲话", "impact": "medium", "source": "akshare"},
            {"date": "2026-04-01", "event": "CPI数据发布", "impact": "high"},
        ],
    }
    with open(manual_path, "w", encoding="utf-8") as f:
        yaml.dump(manual, f, allow_unicode=True)
    with open(auto_path, "w", encoding="utf-8") as f:
        yaml.dump(auto, f, allow_unicode=True)


class TestCalendarMigration:
    def test_import_manual(self, conn, tmp_path):
        manual = tmp_path / "calendar.yaml"
        _make_calendar_yaml(manual, tmp_path / "auto.yaml")
        count = import_calendar(conn, manual_path=manual, auto_path=tmp_path / "nonexistent.yaml")
        assert count == 2
        rows = Q.get_calendar_range(conn, "2026-04-01", "2026-04-30")
        assert len(rows) == 2

    def test_import_auto(self, conn, tmp_path):
        manual = tmp_path / "calendar.yaml"
        auto = tmp_path / "auto.yaml"
        _make_calendar_yaml(manual, auto)
        count = import_calendar(conn, manual_path=tmp_path / "nonexistent.yaml", auto_path=auto)
        assert count == 2

    def test_dedup(self, conn, tmp_path):
        manual = tmp_path / "calendar.yaml"
        auto = tmp_path / "auto.yaml"
        _make_calendar_yaml(manual, auto)
        count = import_calendar(conn, manual_path=manual, auto_path=auto)
        assert count == 3
        rows = conn.execute("SELECT * FROM calendar_events").fetchall()
        assert len(rows) == 3


# ──────────────────────────────────────────────────────────────
# 每日行情迁移
# ──────────────────────────────────────────────────────────────

def _make_daily_yaml(daily_dir, date_str):
    day_dir = daily_dir / date_str
    day_dir.mkdir(parents=True, exist_ok=True)
    data = {
        "indices": {
            "sh_close": 3285.89,
            "sh_change_pct": 0.52,
            "sz_close": 10123.45,
            "sz_change_pct": 0.78,
        },
        "total_amount": 12345.0,
        "emotion": {
            "limit_up_count": 85,
            "limit_down_count": 5,
            "seal_rate": 78.5,
            "broken_rate": 21.5,
            "highest_board": 7,
        },
        "market_breadth": {
            "advance_count": 3200,
            "decline_count": 1800,
        },
        "capital_flow": {
            "northbound_net": 50.3,
        },
    }
    with open(day_dir / "post-market.yaml", "w", encoding="utf-8") as f:
        yaml.dump(data, f, allow_unicode=True)
    return data


class TestDailyMarketMigration:
    def test_import_basic(self, conn, tmp_path):
        daily_dir = tmp_path / "daily"
        _make_daily_yaml(daily_dir, "2026-03-31")
        count = import_daily_market(conn, daily_dir=daily_dir)
        assert count == 1

        row = Q.get_daily_market(conn, "2026-03-31")
        assert row is not None
        assert row["sh_index_close"] == 3285.89
        assert row["total_amount"] == 12345.0
        assert row["limit_up_count"] == 85
        assert row["advance_count"] == 3200

    def test_import_preserves_raw_data(self, conn, tmp_path):
        daily_dir = tmp_path / "daily"
        _make_daily_yaml(daily_dir, "2026-03-31")
        import_daily_market(conn, daily_dir=daily_dir)
        row = Q.get_daily_market(conn, "2026-03-31")
        raw = json.loads(row["raw_data"])
        assert raw["indices"]["sh_close"] == 3285.89

    def test_import_nested_envelope(self, conn, tmp_path):
        """真实 post-market.yaml：列从内层 raw_data 抽取，raw_data 列存完整信封。"""
        daily_dir = tmp_path / "daily"
        day_dir = daily_dir / "2026-06-01"
        day_dir.mkdir(parents=True)
        envelope = {
            "date": "2026-06-01",
            "generated_at": "2026-06-01T20:00:00",
            "raw_data": {
                "indices": {"shanghai": {"close": 3200.0, "change_pct": 0.6}},
                "total_volume": {"total_billion": 7777.0},
                "breadth": {"advance": 2000, "decline": 1000},
                "limit_up": {"count": 60},
                "limit_down": {"count": 4},
                "northbound": {"net_buy_billion": 9.9},
            },
            "holdings_data": [],
        }
        with open(day_dir / "post-market.yaml", "w", encoding="utf-8") as f:
            yaml.dump(envelope, f, allow_unicode=True)

        count = import_daily_market(conn, daily_dir=daily_dir)
        assert count == 1
        row = Q.get_daily_market(conn, "2026-06-01")
        assert row["sh_index_close"] == 3200.0
        assert row["total_amount"] == 7777.0
        assert row["advance_count"] == 2000
        assert row["limit_up_count"] == 60
        # 北向净额已下线（口径存疑）：即便归档 envelope 带 net_buy_billion，导入也不落库，恒 None。
        assert row["northbound_net"] is None
        raw = json.loads(row["raw_data"])
        assert raw["raw_data"]["indices"]["shanghai"]["close"] == 3200.0

    def test_import_multiple_days(self, conn, tmp_path):
        daily_dir = tmp_path / "daily"
        _make_daily_yaml(daily_dir, "2026-03-29")
        _make_daily_yaml(daily_dir, "2026-03-30")
        _make_daily_yaml(daily_dir, "2026-03-31")
        count = import_daily_market(conn, daily_dir=daily_dir)
        assert count == 3

    def test_import_idempotent(self, conn, tmp_path):
        daily_dir = tmp_path / "daily"
        _make_daily_yaml(daily_dir, "2026-03-31")
        count1 = import_daily_market(conn, daily_dir=daily_dir)
        count2 = import_daily_market(conn, daily_dir=daily_dir)
        assert count1 == 1
        assert count2 == 0


class TestSchemaVersion:
    def test_migrate_to_v5(self, conn):
        assert get_schema_version(conn) == CURRENT_SCHEMA_VERSION

        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        for expected in {
            "raw_interface_payloads",
            "market_fact_snapshots",
            "fact_entities",
            "ingest_runs",
            "ingest_errors",
            "market_observations",
            "trade_drafts",
            "trade_plans",
            "plan_reviews",
            "knowledge_assets",
        }:
            assert expected in tables

    def test_broker_executions_void_columns_exist_on_fresh_schema(self, conn):
        cols = {r[1] for r in conn.execute("PRAGMA table_info(broker_executions)").fetchall()}
        assert {"is_void", "void_reason", "voided_at"}.issubset(cols)


class TestHoldingsMigration:
    def test_v4_dedupes_duplicate_active_holdings(self, tmp_path):
        db_path = tmp_path / "holdings_v3.db"
        conn = get_connection(db_path)
        conn.executescript(
            """
            CREATE TABLE holdings (
                id INTEGER PRIMARY KEY,
                stock_code TEXT NOT NULL,
                stock_name TEXT NOT NULL,
                market TEXT DEFAULT 'A股',
                sector TEXT,
                shares INTEGER,
                entry_date TEXT,
                entry_price REAL,
                current_price REAL,
                stop_loss REAL,
                target_price REAL,
                position_ratio REAL,
                status TEXT DEFAULT 'active',
                note TEXT,
                updated_at TEXT
            );
            CREATE TRIGGER IF NOT EXISTS holdings_updated
            AFTER UPDATE ON holdings BEGIN
                UPDATE holdings SET updated_at = datetime('now') WHERE id = new.id;
            END;
            """
        )
        conn.execute("PRAGMA user_version = 3")
        conn.execute(
            "INSERT INTO holdings (stock_code, stock_name, status) VALUES (?, ?, 'active')",
            ("300750", "宁德时代-旧"),
        )
        conn.execute(
            "INSERT INTO holdings (stock_code, stock_name, status) VALUES (?, ?, 'active')",
            ("300750.SZ", "宁德时代-新"),
        )
        conn.commit()

        migrate(conn, activate_v40=True)

        active = conn.execute(
            "SELECT stock_code FROM holdings WHERE status = 'active' ORDER BY id"
        ).fetchall()
        closed = conn.execute(
            "SELECT stock_code FROM holdings WHERE status = 'closed' ORDER BY id"
        ).fetchall()
        assert get_schema_version(conn) == CURRENT_SCHEMA_VERSION
        assert [row["stock_code"] for row in active] == ["300750.SZ"]
        assert [row["stock_code"] for row in closed] == ["300750"]

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO holdings (stock_code, stock_name, status) VALUES (?, ?, 'active')",
                ("300750.SH", "重复持仓"),
            )
        conn.close()


def test_migrate_v8_marks_permission_ingest_errors_non_retryable(tmp_path):
    conn = get_connection(tmp_path / "migrate_v8.db")
    migrate(conn)
    conn.execute("PRAGMA user_version = 7")
    conn.execute(
        """
        INSERT INTO ingest_runs
        (run_id, interface_name, provider, stage, biz_date, params_json, status, row_count, started_at, triggered_by)
        VALUES ('run_perm', 'anns_d', 'registry', 'post_extended', '2026-04-03', '{}', 'failed', 0, datetime('now'), 'cli')
        """
    )
    conn.execute(
        """
        INSERT INTO ingest_errors
        (run_id, interface_name, biz_date, stage, error_type, error_message, retryable)
        VALUES ('run_perm', 'anns_d', '2026-04-03', 'post_extended', 'provider', '所有数据源均失败: tushare: 您的权限不足', 1)
        """
    )
    conn.commit()

    migrate(conn, activate_v40=True)

    row = conn.execute(
        "SELECT retryable FROM ingest_errors WHERE run_id = 'run_perm'"
    ).fetchone()
    assert get_schema_version(conn) == CURRENT_SCHEMA_VERSION
    assert row["retryable"] == 0
    conn.close()


def test_migrate_v16_repairs_teacher_notes_fts_missing_mentioned_stocks(tmp_path):
    """模拟 v14 仅更新触发器、FTS 表体仍为旧列导致的 OperationalError。"""
    conn = get_connection(tmp_path / "fts_drift.db")
    migrate(conn)
    conn.executescript(
        """
        DROP TRIGGER IF EXISTS teacher_notes_fts_insert;
        DROP TRIGGER IF EXISTS teacher_notes_fts_delete;
        DROP TRIGGER IF EXISTS teacher_notes_fts_update;
        DROP TABLE IF EXISTS teacher_notes_fts;
        CREATE VIRTUAL TABLE teacher_notes_fts USING fts5(
            title, core_view, key_points, sectors, avoid, raw_content,
            content=teacher_notes, content_rowid=id,
            tokenize='unicode61'
        );
        INSERT INTO teacher_notes_fts(teacher_notes_fts) VALUES('rebuild');
        """
    )
    for sql in _SQL_TEACHER_NOTES_FTS_TRIGGERS:
        conn.executescript(sql)
    conn.execute("PRAGMA user_version = 15")
    conn.commit()

    tid = Q.get_or_create_teacher(conn, "FTS修复测试")
    conn.commit()
    with pytest.raises(sqlite3.OperationalError, match="mentioned_stocks"):
        Q.insert_teacher_note(
            conn, teacher_id=tid, date="2026-04-01", title="bad", core_view="c"
        )

    migrate(conn, activate_v40=True)
    assert get_schema_version(conn) == CURRENT_SCHEMA_VERSION

    note_id = Q.insert_teacher_note(
        conn, teacher_id=tid, date="2026-04-01", title="ok", core_view="c2"
    )
    assert note_id > 0
    conn.close()


def test_v32_migration_creates_market_timing_signal(tmp_path):
    """既有 v30 库（无 market_timing_signal）经 migrate → 表存在且 user_version 到最新（v32 建表）。"""
    conn = get_connection(tmp_path / "v30.db")
    migrate(conn)
    # 模拟回退到 v30：删表 + 降版本号
    conn.execute("DROP TABLE IF EXISTS market_timing_signal")
    conn.execute("PRAGMA user_version = 30")
    conn.commit()
    assert get_schema_version(conn) == 30
    assert conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='market_timing_signal'"
    ).fetchone() is None

    migrate(conn, activate_v40=True)
    assert get_schema_version(conn) == CURRENT_SCHEMA_VERSION
    assert conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='market_timing_signal'"
    ).fetchone() is not None
    conn.close()


def test_v36_migration_creates_margin_index_correlation_daily(tmp_path):
    """既有 v35 库（无 margin_index_correlation_daily）经 migrate → 表存在且 user_version 到最新。"""
    conn = get_connection(tmp_path / "v35.db")
    migrate(conn)
    conn.execute("DROP TABLE IF EXISTS margin_index_correlation_daily")
    conn.execute("PRAGMA user_version = 35")
    conn.commit()
    assert get_schema_version(conn) == 35
    assert conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='margin_index_correlation_daily'"
    ).fetchone() is None

    migrate(conn, activate_v40=True)
    # 迁移写的 user_version 必须 == 声明的 CURRENT_SCHEMA_VERSION（codex 门2 #1：常量漏 bump 的契约破坏）
    assert get_schema_version(conn) == CURRENT_SCHEMA_VERSION
    assert conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='margin_index_correlation_daily'"
    ).fetchone() is not None
    conn.close()


def test_v37_migration_adds_cognition_instance_feedback_columns(tmp_path):
    """既有 v36 库经 migrate → cognition_instances 补观点结构化与反馈闭环列。"""
    conn = get_connection(tmp_path / "v36.db")
    conn.execute(
        """
        CREATE TABLE cognition_instances (
            instance_id TEXT PRIMARY KEY,
            cognition_id TEXT NOT NULL,
            observed_date TEXT NOT NULL,
            source_type TEXT NOT NULL,
            source_note_id INTEGER,
            outcome TEXT NOT NULL DEFAULT 'pending'
        )
        """
    )
    conn.execute("PRAGMA user_version = 36")
    conn.commit()
    assert get_schema_version(conn) == 36
    before_cols = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(cognition_instances)").fetchall()
    }
    assert "feedback_action" not in before_cols

    migrate(conn, activate_v40=True)
    assert get_schema_version(conn) == CURRENT_SCHEMA_VERSION
    cols = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(cognition_instances)").fetchall()
    }
    assert {
        "viewpoint_claims_json",
        "factor_snapshot_json",
        "hypothesis_json",
        "feedback_action",
        "feedback_detail_json",
    } <= cols
    conn.close()


def test_v36_self_heal_when_latest_version_but_table_missing(tmp_path):
    """版本无关兜底：DB 已标 v36 但表缺失（半迁移/恢复/drift）→ migrate 自愈重建，
    防复盘 web 端点报 no such table → 500（codex 门2 web 后端审查）。"""
    conn = get_connection(tmp_path / "drift.db")
    migrate(conn)
    # 模拟 drift：删表但保留 user_version 在最新（版本门会跳过 v36 块）
    conn.execute("DROP TABLE margin_index_correlation_daily")
    conn.commit()
    assert get_schema_version(conn) == CURRENT_SCHEMA_VERSION
    assert conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='margin_index_correlation_daily'"
    ).fetchone() is None

    migrate(conn)  # 版本门跳过，但版本无关兜底应重建
    assert conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='margin_index_correlation_daily'"
    ).fetchone() is not None
    conn.close()


def test_v33_backfills_market_timing_quote_columns(tmp_path):
    """既有 v32 库（market_timing_signal 无 close/change_pct）经 migrate → v33 ALTER 补列且不丢数据。"""
    conn = get_connection(tmp_path / "v32_noquote.db")
    migrate(conn)
    # 模拟 v32 老表：去掉 close/change_pct 列（重建一张不含这两列的同名表 + 塞一行）
    conn.execute("DROP TABLE market_timing_signal")
    conn.execute(
        "CREATE TABLE market_timing_signal ("
        "trade_date TEXT NOT NULL, index_code TEXT NOT NULL, index_name TEXT, "
        "fractal_status TEXT NOT NULL DEFAULT 'none', resonance_count INTEGER, "
        "PRIMARY KEY (trade_date, index_code))"
    )
    conn.execute(
        "INSERT INTO market_timing_signal (trade_date, index_code, index_name, resonance_count) "
        "VALUES ('2026-06-12', '932000.CSI', '中证2000', 3)"
    )
    conn.execute("PRAGMA user_version = 32")  # 退回 v32（表已建未补列）→ 版本门触发 v33 ALTER
    conn.commit()
    cols_before = {r[1] for r in conn.execute("PRAGMA table_info(market_timing_signal)").fetchall()}
    assert "close" not in cols_before and "change_pct" not in cols_before

    migrate(conn, activate_v40=True)

    cols_after = {r[1] for r in conn.execute("PRAGMA table_info(market_timing_signal)").fetchall()}
    assert "close" in cols_after and "change_pct" in cols_after
    assert get_schema_version(conn) == CURRENT_SCHEMA_VERSION
    # 老行保留，新列为 NULL（不丢数据）
    row = conn.execute(
        "SELECT index_name, resonance_count, close, change_pct FROM market_timing_signal "
        "WHERE trade_date='2026-06-12' AND index_code='932000.CSI'"
    ).fetchone()
    assert row[0] == "中证2000" and row[1] == 3 and row[2] is None and row[3] is None
    conn.close()


def test_v34_backfills_volume_concentration_gain_column(tmp_path):
    """既有库（daily_volume_concentration 无 gain_universe_json）经 migrate → v34 ALTER 补列且不丢数据。"""
    conn = get_connection(tmp_path / "v33_nogain.db")
    migrate(conn)
    # 模拟老表：去掉 gain_universe_json 列（重建一张不含该列的同名表 + 塞一行）
    conn.execute("DROP TABLE daily_volume_concentration")
    conn.execute(
        "CREATE TABLE daily_volume_concentration ("
        "date TEXT PRIMARY KEY, top_n INTEGER NOT NULL DEFAULT 20, "
        "total_amount_billion REAL NOT NULL, market_total_billion REAL, "
        "stocks_json TEXT NOT NULL, sector_summary_json TEXT NOT NULL, source_json TEXT, "
        "created_at TEXT, updated_at TEXT)"
    )
    conn.execute(
        "INSERT INTO daily_volume_concentration (date, top_n, total_amount_billion, "
        "stocks_json, sector_summary_json) VALUES ('2026-05-29', 20, 350.5, '[]', '[]')"
    )
    conn.execute("PRAGMA user_version = 33")  # 退回 v33（表已建未补列）→ 版本门触发 v34 ALTER
    conn.commit()
    cols_before = {r[1] for r in conn.execute("PRAGMA table_info(daily_volume_concentration)").fetchall()}
    assert "gain_universe_json" not in cols_before

    migrate(conn, activate_v40=True)

    cols_after = {r[1] for r in conn.execute("PRAGMA table_info(daily_volume_concentration)").fetchall()}
    assert "gain_universe_json" in cols_after
    assert get_schema_version(conn) == CURRENT_SCHEMA_VERSION
    row = conn.execute(
        "SELECT total_amount_billion, gain_universe_json FROM daily_volume_concentration "
        "WHERE date='2026-05-29'"
    ).fetchone()
    assert row[0] == 350.5 and row[1] is None  # 老行保留，新列 NULL
    conn.close()


def test_migrate_self_heals_db_missing_market_timing_table(tmp_path):
    """异常半迁移态：DB 已是最新版但缺 market_timing_signal → migrate 版本无关兜底重建。"""
    conn = get_connection(tmp_path / "healed_broken.db")
    migrate(conn)
    conn.execute("DROP TABLE market_timing_signal")          # 模拟"已最新版但表缺失"
    conn.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION}")  # 版本最新 → 版本门跳过所有迁移块
    conn.commit()
    assert conn.execute(
        "SELECT name FROM sqlite_master WHERE name='market_timing_signal'"
    ).fetchone() is None

    migrate(conn)  # 仅版本无关兜底能重建表
    assert conn.execute(
        "SELECT name FROM sqlite_master WHERE name='market_timing_signal'"
    ).fetchone() is not None
    conn.close()


def test_migrate_self_heals_db_missing_new_high_tables(tmp_path):
    conn = get_connection(tmp_path / "missing_new_high.db")
    migrate(conn)
    conn.execute("DROP TABLE stock_adjusted_high_watermark")
    conn.execute("DROP TABLE daily_new_high_stats")
    conn.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION}")
    conn.commit()

    migrate(conn)

    for name in ("stock_adjusted_high_watermark", "daily_new_high_stats"):
        assert conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone() is not None
    assert get_schema_version(conn) == CURRENT_SCHEMA_VERSION
    conn.close()


def test_migrate_self_heals_missing_broker_execution_void_columns(tmp_path):
    conn = get_connection(tmp_path / "missing_void_cols.db")
    migrate(conn)
    conn.executescript(
        """
        ALTER TABLE broker_executions RENAME TO broker_executions_old;
        CREATE TABLE broker_executions (
            id INTEGER PRIMARY KEY,
            account_id TEXT NOT NULL DEFAULT 'default',
            broker_code TEXT,
            biz_date TEXT NOT NULL CHECK(biz_date GLOB '????-??-??'),
            exec_time TEXT,
            stock_code_raw TEXT NOT NULL,
            stock_code TEXT NOT NULL,
            stock_name TEXT NOT NULL,
            market TEXT NOT NULL DEFAULT 'A股',
            market_raw TEXT,
            direction TEXT NOT NULL CHECK(direction IN ('buy','sell')),
            direction_raw TEXT NOT NULL,
            shares INTEGER NOT NULL,
            price REAL NOT NULL,
            amount REAL NOT NULL,
            net_amount REAL,
            balance_after INTEGER,
            commission REAL NOT NULL DEFAULT 0,
            stamp_duty REAL NOT NULL DEFAULT 0,
            transfer_fee REAL NOT NULL DEFAULT 0,
            exchange_fee REAL NOT NULL DEFAULT 0,
            regulatory_fee REAL NOT NULL DEFAULT 0,
            other_fees REAL NOT NULL DEFAULT 0,
            total_fees REAL NOT NULL DEFAULT 0,
            broker_contract_no TEXT,
            broker_trade_no TEXT,
            currency TEXT DEFAULT 'CNY',
            raw_payload_json TEXT NOT NULL,
            source_file TEXT NOT NULL,
            source_format TEXT NOT NULL,
            source_archive_path TEXT,
            input_by TEXT NOT NULL,
            import_run_id TEXT,
            imported_at TEXT DEFAULT (datetime('now')),
            notes TEXT,
            thesis_id INTEGER
        );
        INSERT INTO broker_executions
        SELECT id, account_id, broker_code, biz_date, exec_time, stock_code_raw,
               stock_code, stock_name, market, market_raw, direction, direction_raw,
               shares, price, amount, net_amount, balance_after, commission,
               stamp_duty, transfer_fee, exchange_fee, regulatory_fee, other_fees,
               total_fees, broker_contract_no, broker_trade_no, currency,
               raw_payload_json, source_file, source_format, source_archive_path,
               input_by, import_run_id, imported_at, notes, thesis_id
          FROM broker_executions_old;
        DROP TABLE broker_executions_old;
        """
    )
    conn.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION}")
    conn.commit()

    migrate(conn)

    cols = {r[1] for r in conn.execute("PRAGMA table_info(broker_executions)").fetchall()}
    assert {"is_void", "void_reason", "voided_at"}.issubset(cols)
    assert get_schema_version(conn) == CURRENT_SCHEMA_VERSION
    conn.close()


def test_migrate_healthy_db_preserves_caller_transaction(tmp_path):
    """健康最新版库上 migrate() 不得提交调用方未提交的写入（兜底探查须无事务副作用）。"""
    conn = get_connection(tmp_path / "healthy.db")
    migrate(conn)  # 到最新版，表已在
    teacher_id = Q.get_or_create_teacher(conn, "事务测试")
    conn.commit()
    # 未提交的业务写入
    Q.insert_teacher_note(conn, teacher_id=teacher_id, date="2026-06-01", title="未提交", core_view="x")
    migrate(conn)        # 健康库：不应把上面这条未提交写入顺带提交
    conn.rollback()
    cnt = conn.execute(
        "SELECT COUNT(*) FROM teacher_notes WHERE title='未提交'"
    ).fetchone()[0]
    assert cnt == 0      # 回滚后应消失，证明 migrate() 未提交它
    conn.close()


def test_v39_migration_creates_factor_score_run_request_and_evaluation_tables(tmp_path):
    conn = get_connection(tmp_path / "v38_factor_scores.db")
    conn.execute("PRAGMA user_version = 38")
    conn.commit()

    migrate(conn, activate_v40=True)

    assert CURRENT_SCHEMA_VERSION == 40
    assert get_schema_version(conn) == CURRENT_SCHEMA_VERSION
    tables = {
        row["name"]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    assert {
        "daily_review_factor_score_runs",
        "daily_review_factor_score_requests",
        "daily_review_factor_evaluations",
    } <= tables
    conn.close()


def test_migrate_repairs_unreleased_v39_missing_factor_score_request_audit(tmp_path):
    conn = get_connection(tmp_path / "early_v39_factor_scores.db")
    init_schema(conn)
    conn.execute("DROP TABLE daily_review_factor_score_requests")
    conn.execute("PRAGMA user_version = 39")
    conn.commit()

    migrate(conn, activate_v40=True)

    assert get_schema_version(conn) == CURRENT_SCHEMA_VERSION
    assert conn.execute(
        "SELECT 1 FROM sqlite_master "
        "WHERE type = 'table' AND name = 'daily_review_factor_score_requests'"
    ).fetchone()
    conn.close()


def test_fresh_v39_factor_score_schema_has_columns_indexes_and_append_only_triggers(conn):
    run_columns = {
        row["name"]
        for row in conn.execute(
            "PRAGMA table_info(daily_review_factor_score_runs)"
        ).fetchall()
    }
    assert run_columns == {
        "score_run_id", "trade_date", "retry_of_run_id", "cache_key",
        "input_digest", "is_cacheable", "provider", "requested_model",
        "actual_model", "cli_version", "runtime_version",
        "prompt_versions_json", "prompt_sha256_json", "schema_version",
        "ruleset_version", "evidence_snapshot_json", "rule_gate_json",
        "factor_scores_json", "sector_scores_json",
        "system_recommendation_json", "valid_raw_json",
        "raw_output_sha256_json", "diagnostics_json", "status",
        "attempt_count", "duration_ms", "created_at",
    }
    evaluation_columns = {
        row["name"]
        for row in conn.execute(
            "PRAGMA table_info(daily_review_factor_evaluations)"
        ).fetchall()
    }
    assert evaluation_columns == {
        "evaluation_id", "score_run_id", "source_review_date",
        "evaluation_trade_date", "rule_top_code", "llm_top_code",
        "system_top_code", "human_top_code", "system_outcome",
        "confirmed_outcome", "actual_evidence_json", "evaluation_note",
        "input_by", "created_at", "updated_at",
    }
    request_columns = {
        row["name"]
        for row in conn.execute(
            "PRAGMA table_info(daily_review_factor_score_requests)"
        ).fetchall()
    }
    assert request_columns == {
        "request_id", "trade_date", "input_by", "cache_hit",
        "resolved_run_id", "cache_key", "created_at",
    }

    indexes = {
        row["name"]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index'"
        ).fetchall()
    }
    assert {
        "idx_factor_score_runs_cache",
        "idx_factor_score_runs_trade_date",
        "idx_factor_score_runs_retry",
        "idx_factor_score_requests_trade_date",
        "idx_factor_score_requests_run",
        "idx_factor_score_requests_cache",
    } <= indexes
    triggers = {
        row["name"]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger'"
        ).fetchall()
    }
    assert {
        "trg_factor_score_runs_no_update",
        "trg_factor_score_runs_no_delete",
        "trg_factor_score_requests_no_update",
        "trg_factor_score_requests_no_delete",
    } <= triggers


def test_ma_columns_backfilled_on_old_market_timing_table(tmp_path):
    """老 market_timing_signal（无 ma_state_json/ma_events_json）经 migrate → 版本无关兜底补列。"""
    conn = get_connection(tmp_path / "old_mt.db")
    migrate(conn)
    # 模拟老表：重建为缺两列的最小结构（版本号保持最新 → 走版本无关兜底而非版本门）
    conn.execute("DROP TABLE market_timing_signal")
    conn.execute(
        "CREATE TABLE market_timing_signal ("
        "trade_date TEXT NOT NULL, index_code TEXT NOT NULL, fractal_status TEXT, "
        "PRIMARY KEY (trade_date, index_code))"
    )
    conn.commit()

    migrate(conn)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(market_timing_signal)").fetchall()}
    assert {"ma_state_json", "ma_events_json"} <= cols
    conn.close()
