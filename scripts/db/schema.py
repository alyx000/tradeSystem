"""SQLite Schema 定义：全部表 + FTS 虚拟表 + 触发器 + 索引。"""
from __future__ import annotations

import re
import sqlite3


def holding_code_norm_sql(column: str = "stock_code") -> str:
    """返回股票代码归一化 SQL：忽略交易所后缀并转大写。"""
    upper_col = f"UPPER({column})"
    return (
        "CASE "
        f"WHEN {upper_col} LIKE '%.SZ' THEN SUBSTR({upper_col}, 1, LENGTH({upper_col}) - 3) "
        f"WHEN {upper_col} LIKE '%.SH' THEN SUBSTR({upper_col}, 1, LENGTH({upper_col}) - 3) "
        f"WHEN {upper_col} LIKE '%.BJ' THEN SUBSTR({upper_col}, 1, LENGTH({upper_col}) - 3) "
        f"ELSE {upper_col} END"
    )


# ──────────────────────────────────────────────────────────────
# 1. 老师复盘观点
# ──────────────────────────────────────────────────────────────
_SQL_TEACHERS = """
CREATE TABLE IF NOT EXISTS teachers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    platform TEXT,
    schedule TEXT
);
"""

_SQL_TEACHER_NOTES = """
CREATE TABLE IF NOT EXISTS teacher_notes (
    id INTEGER PRIMARY KEY,
    teacher_id INTEGER REFERENCES teachers(id),
    date TEXT NOT NULL,
    title TEXT NOT NULL,
    source_type TEXT DEFAULT 'text',
    input_by TEXT,
    core_view TEXT,
    position_advice TEXT,
    obsidian_path TEXT,
    tags TEXT,
    key_points TEXT,
    sectors TEXT,
    avoid TEXT,
    raw_content TEXT,
    mentioned_stocks TEXT,
    source_platform TEXT,
    source_url TEXT,
    source_article_id TEXT,
    published_at TEXT,
    fetched_at TEXT,
    content_sha256 TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
"""

_SQL_NOTE_ATTACHMENTS = """
CREATE TABLE IF NOT EXISTS note_attachments (
    id INTEGER PRIMARY KEY,
    note_id INTEGER REFERENCES teacher_notes(id) ON DELETE CASCADE,
    file_path TEXT NOT NULL,
    file_type TEXT,
    description TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
"""

_SQL_TEACHER_NOTES_FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS teacher_notes_fts USING fts5(
    title, core_view, key_points, sectors, avoid, raw_content, mentioned_stocks,
    content=teacher_notes, content_rowid=id,
    tokenize='unicode61'
);
"""

_SQL_TEACHER_NOTES_FTS_TRIGGERS = [
    """
    CREATE TRIGGER IF NOT EXISTS teacher_notes_fts_insert
    AFTER INSERT ON teacher_notes BEGIN
        INSERT INTO teacher_notes_fts(rowid, title, core_view, key_points, sectors, avoid, raw_content, mentioned_stocks)
        VALUES (new.id, new.title, new.core_view, new.key_points, new.sectors, new.avoid, new.raw_content, new.mentioned_stocks);
    END;
    """,
    """
    CREATE TRIGGER IF NOT EXISTS teacher_notes_fts_delete
    AFTER DELETE ON teacher_notes BEGIN
        INSERT INTO teacher_notes_fts(teacher_notes_fts, rowid, title, core_view, key_points, sectors, avoid, raw_content, mentioned_stocks)
        VALUES ('delete', old.id, old.title, old.core_view, old.key_points, old.sectors, old.avoid, old.raw_content, old.mentioned_stocks);
    END;
    """,
    """
    CREATE TRIGGER IF NOT EXISTS teacher_notes_fts_update
    AFTER UPDATE ON teacher_notes BEGIN
        INSERT INTO teacher_notes_fts(teacher_notes_fts, rowid, title, core_view, key_points, sectors, avoid, raw_content, mentioned_stocks)
        VALUES ('delete', old.id, old.title, old.core_view, old.key_points, old.sectors, old.avoid, old.raw_content, old.mentioned_stocks);
        INSERT INTO teacher_notes_fts(rowid, title, core_view, key_points, sectors, avoid, raw_content, mentioned_stocks)
        VALUES (new.id, new.title, new.core_view, new.key_points, new.sectors, new.avoid, new.raw_content, new.mentioned_stocks);
    END;
    """,
]

# ──────────────────────────────────────────────────────────────
# 2. 投资日历
# ──────────────────────────────────────────────────────────────
_SQL_CALENDAR_EVENTS = """
CREATE TABLE IF NOT EXISTS calendar_events (
    id INTEGER PRIMARY KEY,
    date TEXT NOT NULL CHECK(date GLOB '????-??-??'),
    time TEXT,
    event TEXT NOT NULL,
    impact TEXT,
    category TEXT,
    source TEXT,
    country TEXT,
    prior TEXT,
    expected TEXT,
    actual TEXT,
    note TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
"""

# ──────────────────────────────────────────────────────────────
# 3. 持仓池 / 关注池 / 黑名单
# ──────────────────────────────────────────────────────────────
_SQL_HOLDINGS = """
CREATE TABLE IF NOT EXISTS holdings (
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
    entry_reason TEXT,
    note TEXT,
    updated_at TEXT,
    thesis_id INTEGER,
    input_by TEXT
);
"""

_SQL_HOLDING_TASKS = """
CREATE TABLE IF NOT EXISTS holding_tasks (
    id INTEGER PRIMARY KEY,
    trade_date TEXT NOT NULL CHECK(trade_date GLOB '????-??-??'),
    stock_code TEXT NOT NULL,
    stock_name TEXT,
    action_plan TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'review_step7',
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open', 'done', 'ignored')),
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);
"""

_SQL_HOLDING_QUOTE_SNAPSHOTS = """
CREATE TABLE IF NOT EXISTS holding_quote_snapshots (
    id INTEGER PRIMARY KEY,
    trade_date TEXT NOT NULL CHECK(trade_date GLOB '????-??-??'),
    stock_code TEXT NOT NULL,
    stock_name TEXT,
    close REAL,
    pnl_pct REAL,
    turnover_rate REAL,
    ma5 REAL,
    ma10 REAL,
    ma20 REAL,
    volume_vs_ma5 TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);
"""

_SQL_WATCHLIST = """
CREATE TABLE IF NOT EXISTS watchlist (
    id INTEGER PRIMARY KEY,
    stock_code TEXT NOT NULL,
    stock_name TEXT NOT NULL,
    tier TEXT NOT NULL,
    sector TEXT,
    add_date TEXT,
    add_reason TEXT,
    trigger_condition TEXT,
    entry_condition TEXT,
    entry_mode TEXT,
    position_plan TEXT,
    current_price REAL,
    current_change_pct REAL,
    volume_status TEXT,
    current_status TEXT,
    leader_type TEXT,
    successor TEXT,
    role TEXT,
    status TEXT DEFAULT 'watching',
    note TEXT,
    source_note_id INTEGER,
    input_by TEXT,
    updated_at TEXT
);
"""

_SQL_BLACKLIST = """
CREATE TABLE IF NOT EXISTS blacklist (
    id INTEGER PRIMARY KEY,
    stock_code TEXT NOT NULL,
    stock_name TEXT NOT NULL,
    reason TEXT,
    until TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
"""

_SQL_HOLDINGS_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS holdings_updated
AFTER UPDATE ON holdings BEGIN
    UPDATE holdings SET updated_at = datetime('now') WHERE id = new.id;
END;
"""

_SQL_HOLDING_TASKS_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS holding_tasks_updated
AFTER UPDATE ON holding_tasks BEGIN
    UPDATE holding_tasks SET updated_at = datetime('now') WHERE id = new.id;
END;
"""

_SQL_WATCHLIST_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS watchlist_updated
AFTER UPDATE ON watchlist BEGIN
    UPDATE watchlist SET updated_at = datetime('now') WHERE id = new.id;
END;
"""

# ──────────────────────────────────────────────────────────────
# 4. 行业 / 宏观信息 + FTS
# ──────────────────────────────────────────────────────────────
_SQL_INDUSTRY_INFO = """
CREATE TABLE IF NOT EXISTS industry_info (
    id INTEGER PRIMARY KEY,
    date TEXT NOT NULL,
    sector_name TEXT NOT NULL,
    info_type TEXT,
    content TEXT NOT NULL,
    source TEXT,
    input_by TEXT,
    confidence TEXT,
    timeliness TEXT,
    tags TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
"""

_SQL_MACRO_INFO = """
CREATE TABLE IF NOT EXISTS macro_info (
    id INTEGER PRIMARY KEY,
    date TEXT NOT NULL,
    category TEXT,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    source TEXT,
    input_by TEXT,
    impact_assessment TEXT,
    confidence TEXT,
    tags TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
"""

_SQL_INDUSTRY_INFO_FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS industry_info_fts USING fts5(
    sector_name, content, tags,
    content=industry_info, content_rowid=id,
    tokenize='unicode61'
);
"""

_SQL_INDUSTRY_INFO_FTS_TRIGGERS = [
    """
    CREATE TRIGGER IF NOT EXISTS industry_info_fts_insert
    AFTER INSERT ON industry_info BEGIN
        INSERT INTO industry_info_fts(rowid, sector_name, content, tags) VALUES (new.id, new.sector_name, new.content, new.tags);
    END;
    """,
    """
    CREATE TRIGGER IF NOT EXISTS industry_info_fts_delete
    AFTER DELETE ON industry_info BEGIN
        INSERT INTO industry_info_fts(industry_info_fts, rowid, sector_name, content, tags)
        VALUES ('delete', old.id, old.sector_name, old.content, old.tags);
    END;
    """,
    """
    CREATE TRIGGER IF NOT EXISTS industry_info_fts_update
    AFTER UPDATE ON industry_info BEGIN
        INSERT INTO industry_info_fts(industry_info_fts, rowid, sector_name, content, tags)
        VALUES ('delete', old.id, old.sector_name, old.content, old.tags);
        INSERT INTO industry_info_fts(rowid, sector_name, content, tags) VALUES (new.id, new.sector_name, new.content, new.tags);
    END;
    """,
]

_SQL_MACRO_INFO_FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS macro_info_fts USING fts5(
    title, content, tags,
    content=macro_info, content_rowid=id,
    tokenize='unicode61'
);
"""

_SQL_MACRO_INFO_FTS_TRIGGERS = [
    """
    CREATE TRIGGER IF NOT EXISTS macro_info_fts_insert
    AFTER INSERT ON macro_info BEGIN
        INSERT INTO macro_info_fts(rowid, title, content, tags) VALUES (new.id, new.title, new.content, new.tags);
    END;
    """,
    """
    CREATE TRIGGER IF NOT EXISTS macro_info_fts_delete
    AFTER DELETE ON macro_info BEGIN
        INSERT INTO macro_info_fts(macro_info_fts, rowid, title, content, tags)
        VALUES ('delete', old.id, old.title, old.content, old.tags);
    END;
    """,
    """
    CREATE TRIGGER IF NOT EXISTS macro_info_fts_update
    AFTER UPDATE ON macro_info BEGIN
        INSERT INTO macro_info_fts(macro_info_fts, rowid, title, content, tags)
        VALUES ('delete', old.id, old.title, old.content, old.tags);
        INSERT INTO macro_info_fts(rowid, title, content, tags) VALUES (new.id, new.title, new.content, new.tags);
    END;
    """,
]

# ──────────────────────────────────────────────────────────────
# 5. 每日行情
# ──────────────────────────────────────────────────────────────
_SQL_DAILY_MARKET = """
CREATE TABLE IF NOT EXISTS daily_market (
    date TEXT PRIMARY KEY CHECK(date GLOB '????-??-??'),
    sh_index_open REAL,
    sh_index_high REAL,
    sh_index_low REAL,
    sh_index_close REAL,
    sh_index_change_pct REAL,
    sz_index_open REAL,
    sz_index_high REAL,
    sz_index_low REAL,
    sz_index_close REAL,
    sz_index_change_pct REAL,
    total_amount REAL,
    advance_count INTEGER,
    decline_count INTEGER,
    sh_above_ma5w BOOLEAN,
    sz_above_ma5w BOOLEAN,
    chinext_above_ma5w BOOLEAN,
    star50_above_ma5w BOOLEAN,
    avg_price_above_ma5w BOOLEAN,
    limit_up_count INTEGER,
    limit_down_count INTEGER,
    seal_rate REAL,
    broken_rate REAL,
    highest_board INTEGER,
    continuous_board_counts TEXT,
    premium_10cm REAL,
    premium_20cm REAL,
    premium_30cm REAL,
    premium_second_board REAL,
    premium_capacity REAL,
    premium_first_open REAL,
    northbound_net REAL,
    margin_balance REAL,
    market_breadth TEXT,
    raw_data TEXT,
    node_signals TEXT,
    top_volume_stocks TEXT,
    etf_flow TEXT,
    hk_indices TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
"""

# ──────────────────────────────────────────────────────────────
# 5b. 成交额 Top20 板块集中度（一天一行快照；JSON 列存嵌套明细）
# ──────────────────────────────────────────────────────────────
_SQL_DAILY_VOLUME_CONCENTRATION = """
CREATE TABLE IF NOT EXISTS daily_volume_concentration (
    date TEXT PRIMARY KEY CHECK(date GLOB '????-??-??'),
    top_n INTEGER NOT NULL DEFAULT 20,
    total_amount_billion REAL NOT NULL,
    market_total_billion REAL,
    stocks_json TEXT NOT NULL,
    sector_summary_json TEXT NOT NULL,
    source_json TEXT,
    gain_universe_json TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT
);
"""

# ──────────────────────────────────────────────────────────────
# 5b-2. 前复权历史新高统计（水位 + 每日快照；派生事实层）
# ──────────────────────────────────────────────────────────────
_SQL_STOCK_ADJUSTED_HIGH_WATERMARK = """
CREATE TABLE IF NOT EXISTS stock_adjusted_high_watermark (
    code TEXT PRIMARY KEY,
    name TEXT,
    max_adj_high REAL NOT NULL,
    max_high_date TEXT NOT NULL CHECK(max_high_date GLOB '????-??-??'),
    max_raw_high REAL,
    last_seen_date TEXT NOT NULL CHECK(last_seen_date GLOB '????-??-??'),
    industry TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT
);
"""

_SQL_DAILY_NEW_HIGH_STATS = """
CREATE TABLE IF NOT EXISTS daily_new_high_stats (
    date TEXT PRIMARY KEY CHECK(date GLOB '????-??-??'),
    market_count INTEGER NOT NULL,
    new_high_count INTEGER NOT NULL,
    sector_summary_json TEXT NOT NULL DEFAULT '[]',
    stocks_json TEXT NOT NULL DEFAULT '[]',
    source_json TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT
);
"""

# 趋势主升观察池（派生信号层）：漏斗命中的个股 + 状态机。
# PK=(code, entered_date)：exited 再命中=新建一行保留历史审计；active 每 code 至多一行。
_SQL_TREND_LEADER_POOL = """
CREATE TABLE IF NOT EXISTS trend_leader_pool (
    code TEXT NOT NULL,
    name TEXT NOT NULL,
    sw_l2 TEXT NOT NULL,
    first_limit_date TEXT NOT NULL,
    entered_date TEXT NOT NULL,
    last_seen_date TEXT NOT NULL,
    days_in_pool INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'exited')),
    exit_date TEXT,
    exit_reason TEXT,
    last_signal_json TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT,
    PRIMARY KEY (code, entered_date)
);
"""

# 月线模式事实层：只保存原始月 OHLC 与复权因子，前复权价格由读取方按 as-of
# 口径派生，避免把会随最新复权基准变化的 qfq 值固化进事实表。
_SQL_MONTHLY_PATTERN_BARS = """
CREATE TABLE IF NOT EXISTS monthly_pattern_bars (
    month_end TEXT NOT NULL CHECK(month_end GLOB '????-??-??'),
    stock_code TEXT NOT NULL,
    stock_name TEXT,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    volume REAL NOT NULL,
    amount REAL NOT NULL,
    adj_factor REAL NOT NULL CHECK(adj_factor > 0),
    source TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (month_end, stock_code)
);
"""

# 每月事实页只有通过外部股票宇宙覆盖门后才写 certified manifest。缓存命中必须
# 同时依赖该收据，不能仅凭月线行数推定“全市场完整”。
_SQL_MONTHLY_PATTERN_BAR_MANIFESTS = """
CREATE TABLE IF NOT EXISTS monthly_pattern_bar_manifests (
    month_end TEXT PRIMARY KEY CHECK(month_end GLOB '????-??-??'),
    status TEXT NOT NULL CHECK(status = 'certified'),
    universe_source TEXT NOT NULL CHECK(TRIM(universe_source) <> ''),
    universe_count INTEGER NOT NULL CHECK(universe_count > 0),
    quote_count INTEGER NOT NULL CHECK(quote_count >= 0),
    factor_count INTEGER NOT NULL CHECK(factor_count >= 0),
    joined_count INTEGER NOT NULL CHECK(joined_count >= 0),
    quote_coverage REAL NOT NULL CHECK(quote_coverage >= 0 AND quote_coverage <= 1),
    factor_coverage REAL NOT NULL CHECK(factor_coverage >= 0 AND factor_coverage <= 1),
    source_meta_json TEXT NOT NULL DEFAULT '{}',
    fetched_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

# 由日线 + 日复权因子重建并认证的完成月事实。该表只覆盖原始月线中无法可靠
# 表达月内形态的单股单月，不修改 monthly_pattern_bars。事实身份固定为
# (month_end, stock_code)，同身份只允许一个内容哈希。
_SQL_MONTHLY_PATTERN_DERIVED_MONTH_FACTS = """
CREATE TABLE IF NOT EXISTS monthly_pattern_derived_month_facts (
    month_end TEXT NOT NULL CHECK(month_end GLOB '????-??-??'),
    stock_code TEXT NOT NULL CHECK(TRIM(stock_code) <> ''),
    stock_name TEXT,
    fact_status TEXT NOT NULL CHECK(
        fact_status IN ('certified_bar', 'certified_no_trade')
    ),
    open REAL,
    high REAL,
    low REAL,
    close REAL,
    volume REAL,
    amount REAL,
    anchor_adj_factor REAL,
    trading_days INTEGER,
    first_trade_date TEXT CHECK(
        first_trade_date IS NULL OR first_trade_date GLOB '????-??-??'
    ),
    last_trade_date TEXT CHECK(
        last_trade_date IS NULL OR last_trade_date GLOB '????-??-??'
    ),
    source_payload_hash TEXT NOT NULL CHECK(
        LENGTH(source_payload_hash) = 64
        AND source_payload_hash NOT GLOB '*[^0-9a-f]*'
    ),
    fact_hash TEXT NOT NULL CHECK(
        LENGTH(fact_hash) = 64 AND fact_hash NOT GLOB '*[^0-9a-f]*'
    ),
    formula_version TEXT NOT NULL CHECK(TRIM(formula_version) <> ''),
    replacement_reason TEXT NOT NULL CHECK(TRIM(replacement_reason) <> ''),
    raw_crosscheck_status TEXT NOT NULL CHECK(TRIM(raw_crosscheck_status) <> ''),
    source_meta_json TEXT NOT NULL DEFAULT '{}',
    first_run_id TEXT NOT NULL CHECK(TRIM(first_run_id) <> ''),
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (month_end, stock_code),
    CHECK(
        (
            fact_status = 'certified_bar'
            AND open IS NOT NULL AND open > 0
            AND high IS NOT NULL AND high > 0
            AND low IS NOT NULL AND low > 0
            AND close IS NOT NULL AND close > 0
            AND high >= open AND high >= close
            AND low <= open AND low <= close
            AND volume IS NOT NULL AND volume >= 0
            AND amount IS NOT NULL AND amount >= 0
            AND anchor_adj_factor IS NOT NULL AND anchor_adj_factor > 0
            AND trading_days IS NOT NULL AND trading_days > 0
            AND first_trade_date IS NOT NULL
            AND last_trade_date IS NOT NULL
            AND first_trade_date <= last_trade_date
        )
        OR
        (
            fact_status = 'certified_no_trade'
            AND open IS NULL AND high IS NULL AND low IS NULL AND close IS NULL
            AND volume IS NULL AND amount IS NULL AND anchor_adj_factor IS NULL
            AND trading_days = 0
            AND first_trade_date IS NULL AND last_trade_date IS NULL
        )
    ),
    FOREIGN KEY(first_run_id)
        REFERENCES monthly_pattern_derived_fact_runs(run_id)
);
"""

# 每次派生事实回填一条追加式收据；事实行用 first_run_id 指向首次成功写入
# 的运行身份。更新/删除由触发器拒绝，保留完整审计历史。
_SQL_MONTHLY_PATTERN_DERIVED_FACT_RUNS = """
CREATE TABLE IF NOT EXISTS monthly_pattern_derived_fact_runs (
    run_id TEXT PRIMARY KEY CHECK(TRIM(run_id) <> ''),
    input_by TEXT NOT NULL CHECK(TRIM(input_by) <> ''),
    status TEXT NOT NULL CHECK(status IN ('complete', 'partial', 'failed')),
    receipt_hash TEXT NOT NULL CHECK(
        LENGTH(receipt_hash) = 64 AND receipt_hash NOT GLOB '*[^0-9a-f]*'
    ),
    request_json TEXT NOT NULL DEFAULT '{}',
    counts_json TEXT NOT NULL DEFAULT '{}',
    receipt_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

_SQL_MONTHLY_PATTERN_DERIVED_RUNS_NO_UPDATE_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS trg_monthly_pattern_derived_runs_no_update
BEFORE UPDATE ON monthly_pattern_derived_fact_runs
BEGIN
    SELECT RAISE(ABORT, 'monthly_pattern_derived_fact_runs is append-only');
END;
"""

_SQL_MONTHLY_PATTERN_DERIVED_RUNS_NO_DELETE_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS trg_monthly_pattern_derived_runs_no_delete
BEFORE DELETE ON monthly_pattern_derived_fact_runs
BEGIN
    SELECT RAISE(ABORT, 'monthly_pattern_derived_fact_runs is append-only');
END;
"""

_SQL_MONTHLY_PATTERN_DERIVED_FACTS_NO_UPDATE_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS trg_monthly_pattern_derived_facts_no_update
BEFORE UPDATE ON monthly_pattern_derived_month_facts
BEGIN
    SELECT RAISE(ABORT, 'monthly_pattern_derived_month_facts is append-only');
END;
"""

_SQL_MONTHLY_PATTERN_DERIVED_FACTS_NO_DELETE_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS trg_monthly_pattern_derived_facts_no_delete
BEFORE DELETE ON monthly_pattern_derived_month_facts
BEGIN
    SELECT RAISE(ABORT, 'monthly_pattern_derived_month_facts is append-only');
END;
"""

# 财务快照按「报告期 + 公告日 + 内容哈希」追加保存。上游修订若沿用原公告日，
# version_visible_date 取首次观测日，防止未来修订穿越到历史 as-of。
_SQL_MONTHLY_PATTERN_FINANCIAL_SNAPSHOTS = """
CREATE TABLE IF NOT EXISTS monthly_pattern_financial_snapshots (
    stock_code TEXT NOT NULL,
    report_period TEXT NOT NULL CHECK(report_period GLOB '????-??-??'),
    financial_ann_date TEXT NOT NULL CHECK(financial_ann_date GLOB '????-??-??'),
    version_visible_date TEXT NOT NULL CHECK(version_visible_date GLOB '????-??-??'),
    version_observed_at TEXT NOT NULL CHECK(TRIM(version_observed_at) <> ''),
    snapshot_hash TEXT NOT NULL CHECK(
        LENGTH(snapshot_hash) = 64 AND snapshot_hash NOT GLOB '*[^0-9a-f]*'
    ),
    fina_indicator_json TEXT NOT NULL DEFAULT '{}',
    balancesheet_json TEXT NOT NULL DEFAULT '{}',
    income_json TEXT NOT NULL DEFAULT '{}',
    source_meta_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (
        stock_code, report_period, financial_ann_date, snapshot_hash
    )
);
"""

# 一次 scan_date 一行运行收据。complete + matched=0 才表示真空结果；
# partial/failed 保留来源状态和错误，禁止伪装成空池。
_SQL_MONTHLY_PATTERN_RUNS = """
CREATE TABLE IF NOT EXISTS monthly_pattern_runs (
    scan_date TEXT PRIMARY KEY CHECK(scan_date GLOB '????-??-??'),
    signal_month TEXT NOT NULL CHECK(signal_month GLOB '????-??'),
    status TEXT NOT NULL CHECK(status IN ('complete', 'partial', 'failed')),
    input_by TEXT NOT NULL DEFAULT 'legacy' CHECK(TRIM(input_by) <> ''),
    source_status_json TEXT NOT NULL DEFAULT '{}',
    counts_json TEXT NOT NULL DEFAULT '{}',
    error TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

# 月线模式池按 (stock_code, strategy_type, entered_date) 保存 episode。
# partial unique index 另行保证同股同策略只存在一个未退出 episode。
_SQL_MONTHLY_PATTERN_POOL = """
CREATE TABLE IF NOT EXISTS monthly_pattern_pool (
    stock_code TEXT NOT NULL,
    stock_name TEXT NOT NULL,
    strategy_type TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN (
        'technical_candidate', 'fundamental_verified', 'active', 'risk', 'exited'
    )),
    signal_month TEXT NOT NULL CHECK(signal_month GLOB '????-??'),
    entered_date TEXT NOT NULL CHECK(entered_date GLOB '????-??-??'),
    last_seen_date TEXT NOT NULL CHECK(last_seen_date GLOB '????-??-??'),
    exited_date TEXT CHECK(exited_date IS NULL OR exited_date GLOB '????-??-??'),
    exit_reason TEXT,
    report_period TEXT CHECK(report_period IS NULL OR report_period GLOB '????-??-??'),
    financial_ann_date TEXT CHECK(
        financial_ann_date IS NULL OR financial_ann_date GLOB '????-??-??'
    ),
    technical_evidence_json TEXT NOT NULL DEFAULT '{}',
    financial_evidence_json TEXT NOT NULL DEFAULT '{}',
    source_meta_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (stock_code, strategy_type, entered_date),
    CHECK(last_seen_date >= entered_date),
    CHECK(exited_date IS NULL OR exited_date >= entered_date),
    CHECK(
        (status = 'exited' AND exited_date IS NOT NULL AND exit_reason IS NOT NULL)
        OR
        (status <> 'exited' AND exited_date IS NULL AND exit_reason IS NULL)
    )
);
"""

# ──────────────────────────────────────────────────────────────
# 5c. 板块相关性（一天一行快照；JSON 列存按窗口键的矩阵；双窗 20/60）
# ──────────────────────────────────────────────────────────────
_SQL_SECTOR_CORRELATION_DAILY = """
CREATE TABLE IF NOT EXISTS sector_correlation_daily (
    date TEXT PRIMARY KEY CHECK(date GLOB '????-??-??'),
    windows_json TEXT NOT NULL,
    top_n INTEGER NOT NULL,
    activity_days INTEGER,
    sample_days_json TEXT,
    base_index TEXT NOT NULL,
    indices_json TEXT NOT NULL,
    sectors_json TEXT NOT NULL,
    sector_index_json TEXT NOT NULL,
    pair_raw_json TEXT NOT NULL,
    pair_excess_json TEXT NOT NULL,
    meta_json TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT
);
"""

# ──────────────────────────────────────────────────────────────
# 5d. 大盘择时观察（market-timing）：一指数一天一行快照（派生信号层，全 [判断]）
#     时间周期(斐波那契变盘点) + 日线底分型生命周期(none/forming/confirmed/invalid)
#     + 市场级客观上下文(成交额分位/跌停家数/涨跌家数/共振数，冗余写各行)。
#     日线底分型生命周期从 bars 无状态推导；同日重跑按 PK upsert(refreshed)。
# ──────────────────────────────────────────────────────────────
_SQL_MARKET_TIMING_SIGNAL = """
CREATE TABLE IF NOT EXISTS market_timing_signal (
    trade_date TEXT NOT NULL CHECK(trade_date GLOB '????-??-??'),
    index_code TEXT NOT NULL,
    index_name TEXT,
    close REAL,
    change_pct REAL,
    swing_pivot_date TEXT,
    swing_pivot_type TEXT,
    swing_pivot_price REAL,
    fib_day_count INTEGER,
    fib_hit INTEGER,
    fib_near INTEGER,
    fractal_status TEXT NOT NULL DEFAULT 'none',
    fractal_low_date TEXT,
    fractal_low_price REAL,
    fractal_confirm_date TEXT,
    fractal_json TEXT,
    resonance_count INTEGER,
    market_amount_yi REAL,
    amount_pctile_20d REAL,
    limit_down_count INTEGER,
    advance INTEGER,
    decline INTEGER,
    ma_state_json TEXT,
    ma_events_json TEXT,
    data_source TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT,
    PRIMARY KEY (trade_date, index_code)
);
"""

# ──────────────────────────────────────────────────────────────
# 5e. 板块拥挤度（sector-crowding）：一天一行快照；只存原始事实
#     (close/amount/share_pct)，历史分位与双高信号读取时滚动计算、
#     不持久化——避免回填修正历史后落库派生值过期（spec v2 中5）。
#     market_total_billion nullable：守卫失败落 NULL 优于落假值。
# ──────────────────────────────────────────────────────────────
_SQL_SECTOR_CROWDING_DAILY = """
CREATE TABLE IF NOT EXISTS sector_crowding_daily (
    date TEXT PRIMARY KEY CHECK(date GLOB '????-??-??'),
    market_total_billion REAL,
    sectors_json TEXT NOT NULL,
    proxy_json TEXT,
    meta_json TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);
"""

# 两融余额与指数联动性（margin-index-correlation daily）：一天一行，JSON 列存按窗口/指数
# 键的多维结构。date=请求日，data_trade_date=两融真实日（可 < date，stale 标记依据）。
_SQL_MARGIN_INDEX_CORRELATION_DAILY = """
CREATE TABLE IF NOT EXISTS margin_index_correlation_daily (
    date TEXT PRIMARY KEY CHECK(date GLOB '????-??-??'),
    data_trade_date TEXT,
    windows_json TEXT NOT NULL,
    indices_json TEXT NOT NULL,
    base_index TEXT NOT NULL,
    lag_json TEXT NOT NULL,
    sync_corr_json TEXT NOT NULL,
    divergence_json TEXT NOT NULL,
    balance_json TEXT NOT NULL,
    sample_days_json TEXT,
    meta_json TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT
);
"""

# ──────────────────────────────────────────────────────────────
# 6. 八步复盘
# ──────────────────────────────────────────────────────────────
_SQL_DAILY_REVIEWS = """
CREATE TABLE IF NOT EXISTS daily_reviews (
    date TEXT PRIMARY KEY CHECK(date GLOB '????-??-??'),
    market TEXT DEFAULT 'A股',
    step1_market TEXT,
    step2_sectors TEXT,
    step3_emotion TEXT,
    step4_style TEXT,
    step5_leaders TEXT,
    step6_nodes TEXT,
    step7_positions TEXT,
    step8_plan TEXT,
    summary TEXT,
    completion_status TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);
"""

_SQL_DAILY_REVIEWS_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS daily_reviews_updated
AFTER UPDATE ON daily_reviews BEGIN
    UPDATE daily_reviews SET updated_at = datetime('now') WHERE date = new.date;
END;
"""

_SQL_DAILY_REVIEW_FACTOR_SCORE_RUNS = """
CREATE TABLE IF NOT EXISTS daily_review_factor_score_runs (
    score_run_id TEXT PRIMARY KEY,
    trade_date TEXT NOT NULL CHECK(trade_date GLOB '????-??-??'),
    retry_of_run_id TEXT,
    cache_key TEXT NOT NULL,
    input_digest TEXT NOT NULL,
    is_cacheable INTEGER NOT NULL CHECK(is_cacheable IN (0, 1)),
    provider TEXT NOT NULL,
    requested_model TEXT NOT NULL,
    actual_model TEXT,
    cli_version TEXT,
    runtime_version TEXT NOT NULL,
    prompt_versions_json TEXT NOT NULL,
    prompt_sha256_json TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    ruleset_version TEXT NOT NULL,
    evidence_snapshot_json TEXT NOT NULL,
    rule_gate_json TEXT NOT NULL,
    factor_scores_json TEXT,
    sector_scores_json TEXT,
    system_recommendation_json TEXT,
    valid_raw_json TEXT,
    raw_output_sha256_json TEXT,
    diagnostics_json TEXT NOT NULL,
    status TEXT NOT NULL,
    attempt_count INTEGER NOT NULL CHECK(attempt_count >= 0),
    duration_ms INTEGER NOT NULL CHECK(duration_ms >= 0),
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(retry_of_run_id) REFERENCES daily_review_factor_score_runs(score_run_id)
);
"""

_SQL_DAILY_REVIEW_FACTOR_SCORE_REQUESTS = """
CREATE TABLE IF NOT EXISTS daily_review_factor_score_requests (
    request_id TEXT PRIMARY KEY,
    trade_date TEXT NOT NULL CHECK(trade_date GLOB '????-??-??'),
    input_by TEXT NOT NULL CHECK(length(trim(input_by)) > 0),
    cache_hit INTEGER NOT NULL CHECK(cache_hit IN (0, 1)),
    resolved_run_id TEXT NOT NULL,
    cache_key TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(resolved_run_id) REFERENCES daily_review_factor_score_runs(score_run_id)
);
"""

_SQL_DAILY_REVIEW_FACTOR_EVALUATIONS = """
CREATE TABLE IF NOT EXISTS daily_review_factor_evaluations (
    evaluation_id TEXT PRIMARY KEY,
    score_run_id TEXT NOT NULL,
    source_review_date TEXT NOT NULL CHECK(source_review_date GLOB '????-??-??'),
    evaluation_trade_date TEXT NOT NULL CHECK(evaluation_trade_date GLOB '????-??-??'),
    rule_top_code TEXT,
    llm_top_code TEXT,
    system_top_code TEXT,
    human_top_code TEXT,
    system_outcome TEXT,
    confirmed_outcome TEXT,
    actual_evidence_json TEXT NOT NULL,
    evaluation_note TEXT,
    input_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(score_run_id) REFERENCES daily_review_factor_score_runs(score_run_id),
    UNIQUE(source_review_date, evaluation_trade_date, score_run_id)
);
"""

_SQL_FACTOR_SCORE_RUNS_NO_UPDATE_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS trg_factor_score_runs_no_update
BEFORE UPDATE ON daily_review_factor_score_runs
BEGIN
    SELECT RAISE(ABORT, 'daily_review_factor_score_runs is append-only');
END;
"""

_SQL_FACTOR_SCORE_RUNS_NO_DELETE_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS trg_factor_score_runs_no_delete
BEFORE DELETE ON daily_review_factor_score_runs
BEGIN
    SELECT RAISE(ABORT, 'daily_review_factor_score_runs is append-only');
END;
"""

_SQL_FACTOR_SCORE_REQUESTS_NO_UPDATE_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS trg_factor_score_requests_no_update
BEFORE UPDATE ON daily_review_factor_score_requests
BEGIN
    SELECT RAISE(ABORT, 'daily_review_factor_score_requests is append-only');
END;
"""

_SQL_FACTOR_SCORE_REQUESTS_NO_DELETE_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS trg_factor_score_requests_no_delete
BEFORE DELETE ON daily_review_factor_score_requests
BEGIN
    SELECT RAISE(ABORT, 'daily_review_factor_score_requests is append-only');
END;
"""

_SQL_FACTOR_SCORE_REQUEST_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_factor_score_requests_trade_date "
    "ON daily_review_factor_score_requests(trade_date DESC, created_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_factor_score_requests_run "
    "ON daily_review_factor_score_requests(resolved_run_id, created_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_factor_score_requests_cache "
    "ON daily_review_factor_score_requests(cache_key, created_at DESC);",
)


def ensure_factor_score_request_audit_schema(conn: sqlite3.Connection) -> None:
    """Create only the v39 request-audit objects, without newer-schema DDL."""
    conn.executescript(_SQL_DAILY_REVIEW_FACTOR_SCORE_REQUESTS)
    conn.executescript(_SQL_FACTOR_SCORE_REQUESTS_NO_UPDATE_TRIGGER)
    conn.executescript(_SQL_FACTOR_SCORE_REQUESTS_NO_DELETE_TRIGGER)
    for sql in _SQL_FACTOR_SCORE_REQUEST_INDEXES:
        conn.execute(sql)

# ──────────────────────────────────────────────────────────────
# 7. 情绪周期 / 主线跟踪
# ──────────────────────────────────────────────────────────────
_SQL_EMOTION_CYCLE = """
CREATE TABLE IF NOT EXISTS emotion_cycle (
    id INTEGER PRIMARY KEY,
    date TEXT NOT NULL UNIQUE CHECK(date GLOB '????-??-??'),
    phase TEXT,
    sub_cycle INTEGER,
    started_date TEXT,
    days_in_phase INTEGER,
    strength_trend TEXT,
    confidence TEXT,
    sentiment_leaders TEXT,
    profit_loss_effect TEXT,
    indicators_snapshot TEXT,
    note TEXT
);
"""

_SQL_MAIN_THEMES = """
CREATE TABLE IF NOT EXISTS main_themes (
    id INTEGER PRIMARY KEY,
    date TEXT NOT NULL CHECK(date GLOB '????-??-??'),
    theme_name TEXT NOT NULL,
    status TEXT,
    phase TEXT,
    started_date TEXT,
    duration_days INTEGER,
    vs_index TEXT,
    incremental_or_stock TEXT,
    key_stocks TEXT,
    continuation_signals TEXT,
    risk_signals TEXT,
    note TEXT,
    UNIQUE(date, theme_name)
);
"""

# ──────────────────────────────────────────────────────────────
# 8. 交易记录
# ──────────────────────────────────────────────────────────────
_SQL_TRADES = """
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY,
    date TEXT NOT NULL CHECK(date GLOB '????-??-??'),
    stock_code TEXT NOT NULL,
    stock_name TEXT NOT NULL,
    market TEXT DEFAULT 'A股',
    direction TEXT NOT NULL,
    time TEXT,
    price REAL NOT NULL,
    shares INTEGER,
    amount REAL,
    market_context TEXT,
    sector TEXT,
    sector_node TEXT,
    stock_role TEXT,
    stock_attribute TEXT,
    leader_type TEXT,
    entry_mode TEXT,
    entry_reason TEXT,
    exit_reason TEXT,
    holding_days INTEGER,
    pnl_pct REAL,
    pnl_amount REAL,
    was_correct BOOLEAN,
    lesson TEXT,
    trinity_alignment TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
"""

_SQL_TRADE_THESIS = """
CREATE TABLE IF NOT EXISTS trade_thesis (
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
);
"""

_SQL_THESIS_REVIEW = """
CREATE TABLE IF NOT EXISTS thesis_review (
    thesis_id INTEGER PRIMARY KEY NOT NULL,
    executed_as_planned INTEGER NOT NULL CHECK(executed_as_planned IN (0, 1, 2)),
    exit_trigger TEXT CHECK(exit_trigger IS NULL OR exit_trigger IN (
        'target_hit', 'stop_hit', 'failure_triggered', 'discretionary', 'forced'
    )),
    lessons TEXT,
    discipline_score INTEGER CHECK(discipline_score IS NULL OR (discipline_score BETWEEN 1 AND 5)),
    realized_pnl_pct REAL,
    realized_pnl_amount REAL,
    holding_days INTEGER,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    input_by TEXT NOT NULL,
    FOREIGN KEY(thesis_id) REFERENCES trade_thesis(id)
);
"""

_SQL_BROKER_EXECUTIONS = """
CREATE TABLE IF NOT EXISTS broker_executions (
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
    thesis_id INTEGER,
    is_void INTEGER NOT NULL DEFAULT 0 CHECK(is_void IN (0, 1)),
    void_reason TEXT,
    voided_at TEXT
);
"""

# ──────────────────────────────────────────────────────────────
# 9. 原始事实层 / 采集审计
# ──────────────────────────────────────────────────────────────
_SQL_RAW_INTERFACE_PAYLOADS = """
CREATE TABLE IF NOT EXISTS raw_interface_payloads (
    id INTEGER PRIMARY KEY,
    interface_name TEXT NOT NULL,
    provider TEXT NOT NULL,
    stage TEXT NOT NULL,
    biz_date TEXT NOT NULL CHECK(biz_date GLOB '????-??-??'),
    target_date TEXT CHECK(target_date IS NULL OR target_date GLOB '????-??-??'),
    raw_table TEXT NOT NULL,
    dedupe_key TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    row_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK(status IN ('success', 'empty', 'partial')),
    params_json TEXT NOT NULL,
    source_meta_json TEXT,
    inserted_at TEXT DEFAULT (datetime('now'))
);
"""

_SQL_MARKET_FACT_SNAPSHOTS = """
CREATE TABLE IF NOT EXISTS market_fact_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    biz_date TEXT NOT NULL CHECK(biz_date GLOB '????-??-??'),
    fact_type TEXT NOT NULL,
    subject_type TEXT NOT NULL CHECK(subject_type IN ('market', 'sector', 'stock', 'index')),
    subject_code TEXT,
    subject_name TEXT,
    facts_json TEXT NOT NULL,
    source_interfaces_json TEXT NOT NULL,
    confidence TEXT NOT NULL DEFAULT 'high' CHECK(confidence IN ('high', 'medium', 'low')),
    inserted_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now')),
    UNIQUE(biz_date, fact_type, subject_type, subject_code)
);
"""

_SQL_FACT_ENTITIES = """
CREATE TABLE IF NOT EXISTS fact_entities (
    id INTEGER PRIMARY KEY,
    biz_date TEXT NOT NULL CHECK(biz_date GLOB '????-??-??'),
    interface_name TEXT NOT NULL,
    entity_type TEXT NOT NULL CHECK(entity_type IN ('stock', 'sector', 'index', 'theme')),
    entity_code TEXT,
    entity_name TEXT NOT NULL,
    role TEXT NOT NULL,
    attributes_json TEXT,
    inserted_at TEXT DEFAULT (datetime('now'))
);
"""

_SQL_INGEST_RUNS = """
CREATE TABLE IF NOT EXISTS ingest_runs (
    run_id TEXT PRIMARY KEY,
    interface_name TEXT NOT NULL,
    provider TEXT NOT NULL,
    stage TEXT NOT NULL,
    biz_date TEXT NOT NULL CHECK(biz_date GLOB '????-??-??'),
    target_date TEXT CHECK(target_date IS NULL OR target_date GLOB '????-??-??'),
    params_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('running', 'success', 'empty', 'partial', 'failed')),
    row_count INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    duration_ms INTEGER,
    triggered_by TEXT NOT NULL CHECK(triggered_by IN ('cli', 'api', 'system')),
    input_by TEXT,
    notes TEXT
);
"""

_SQL_INGEST_ERRORS = """
CREATE TABLE IF NOT EXISTS ingest_errors (
    id INTEGER PRIMARY KEY,
    run_id TEXT NOT NULL,
    interface_name TEXT NOT NULL,
    biz_date TEXT NOT NULL CHECK(biz_date GLOB '????-??-??'),
    stage TEXT NOT NULL,
    error_type TEXT NOT NULL CHECK(error_type IN ('network', 'provider', 'validation', 'storage')),
    error_message TEXT NOT NULL,
    retryable INTEGER NOT NULL DEFAULT 1,
    context_json TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    resolved_at TEXT,
    FOREIGN KEY(run_id) REFERENCES ingest_runs(run_id)
);
"""

_SQL_STOCK_REGULATORY_MONITOR = """
CREATE TABLE IF NOT EXISTS stock_regulatory_monitor (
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
);
"""

_SQL_STOCK_REGULATORY_MONITOR_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS stock_regulatory_monitor_updated
AFTER UPDATE ON stock_regulatory_monitor BEGIN
    UPDATE stock_regulatory_monitor SET updated_at = datetime('now') WHERE id = new.id;
END;
"""

_SQL_STOCK_REGULATORY_STK_ALERT = """
CREATE TABLE IF NOT EXISTS stock_regulatory_stk_alert (
    id INTEGER PRIMARY KEY,
    ts_code TEXT NOT NULL,
    name TEXT NOT NULL,
    monitor_start TEXT NOT NULL CHECK(monitor_start GLOB '????-??-??'),
    monitor_end TEXT NOT NULL CHECK(monitor_end GLOB '????-??-??'),
    alert_type TEXT NOT NULL DEFAULT '',
    snapshot_date TEXT NOT NULL CHECK(snapshot_date GLOB '????-??-??'),
    source TEXT NOT NULL,
    detail_json TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);
"""

_SQL_STOCK_REGULATORY_STK_ALERT_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS stock_regulatory_stk_alert_updated
AFTER UPDATE ON stock_regulatory_stk_alert BEGIN
    UPDATE stock_regulatory_stk_alert SET updated_at = datetime('now') WHERE id = new.id;
END;
"""

# ──────────────────────────────────────────────────────────────
# 10. 交易计划层
# ──────────────────────────────────────────────────────────────
_SQL_MARKET_OBSERVATIONS = """
CREATE TABLE IF NOT EXISTS market_observations (
    observation_id TEXT PRIMARY KEY,
    trade_date TEXT NOT NULL CHECK(trade_date GLOB '????-??-??'),
    source_type TEXT NOT NULL CHECK(source_type IN ('review', 'knowledge_asset', 'manual', 'system_prefill', 'agent_assisted', 'teacher_note')),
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
);
"""

_SQL_TRADE_DRAFTS = """
CREATE TABLE IF NOT EXISTS trade_drafts (
    draft_id TEXT PRIMARY KEY,
    trade_date TEXT NOT NULL CHECK(trade_date GLOB '????-??-??'),
    title TEXT,
    summary TEXT NOT NULL,
    market_view_json TEXT NOT NULL,
    sector_view_json TEXT NOT NULL,
    stock_focus_json TEXT NOT NULL,
    style_view_json TEXT NOT NULL,
    assumptions_json TEXT NOT NULL,
    ambiguities_json TEXT NOT NULL,
    missing_fields_json TEXT NOT NULL,
    watch_items_json TEXT NOT NULL,
    fact_check_candidates_json TEXT NOT NULL,
    judgement_check_candidates_json TEXT NOT NULL,
    source_observation_ids_json TEXT NOT NULL,
    source_asset_ids_json TEXT,
    created_from_review_date TEXT,
    status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft', 'ready_for_confirm', 'archived')),
    created_by TEXT,
    input_by TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);
"""

_SQL_TRADE_PLANS = """
CREATE TABLE IF NOT EXISTS trade_plans (
    plan_id TEXT PRIMARY KEY,
    trade_date TEXT NOT NULL CHECK(trade_date GLOB '????-??-??'),
    title TEXT NOT NULL,
    market_bias TEXT NOT NULL CHECK(market_bias IN ('主升', '震荡', '分歧', '退潮', '混沌')),
    main_themes_json TEXT NOT NULL,
    focus_style TEXT NOT NULL CHECK(focus_style IN ('趋势', '连板', '容量', '反包', '轮动')),
    watch_items_json TEXT NOT NULL,
    risk_notes_json TEXT NOT NULL,
    invalidations_json TEXT NOT NULL,
    execution_notes_json TEXT NOT NULL,
    source_draft_id TEXT,
    status TEXT NOT NULL CHECK(status IN ('draft', 'confirmed', 'reviewed')),
    confirmed_by TEXT,
    input_by TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);
"""

_SQL_PLAN_REVIEWS = """
CREATE TABLE IF NOT EXISTS plan_reviews (
    review_id TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL,
    trade_date TEXT NOT NULL CHECK(trade_date GLOB '????-??-??'),
    outcome_summary TEXT NOT NULL,
    market_result_json TEXT NOT NULL,
    theme_result_json TEXT NOT NULL,
    watch_item_reviews_json TEXT NOT NULL,
    missed_points_json TEXT NOT NULL,
    lessons_json TEXT NOT NULL,
    input_by TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now')),
    FOREIGN KEY(plan_id) REFERENCES trade_plans(plan_id)
);
"""

# ──────────────────────────────────────────────────────────────
# 11. 资料层
# ──────────────────────────────────────────────────────────────
_SQL_KNOWLEDGE_ASSETS = """
CREATE TABLE IF NOT EXISTS knowledge_assets (
    asset_id TEXT PRIMARY KEY,
    asset_type TEXT NOT NULL CHECK(asset_type IN ('teacher_note', 'news_note', 'course_note', 'manual_note')),
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    source TEXT,
    tags TEXT,
    summary TEXT,
    trade_clues TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
"""

# ──────────────────────────────────────────────────────────────
# 索引
# ──────────────────────────────────────────────────────────────
_SQL_MONTHLY_PATTERN_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_monthly_pattern_bars_stock_month "
    "ON monthly_pattern_bars(stock_code, month_end DESC);",
    "CREATE INDEX IF NOT EXISTS idx_monthly_pattern_derived_facts_stock_month "
    "ON monthly_pattern_derived_month_facts(stock_code, month_end DESC);",
    "CREATE INDEX IF NOT EXISTS idx_monthly_pattern_derived_runs_created "
    "ON monthly_pattern_derived_fact_runs(created_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_monthly_pattern_financial_stock_period "
    "ON monthly_pattern_financial_snapshots("
    "stock_code, report_period DESC, financial_ann_date DESC, "
    "version_visible_date DESC, version_observed_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_monthly_pattern_runs_signal_status "
    "ON monthly_pattern_runs(signal_month DESC, status);",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_monthly_pattern_pool_open "
    "ON monthly_pattern_pool(stock_code, strategy_type) WHERE status <> 'exited';",
    "CREATE INDEX IF NOT EXISTS idx_monthly_pattern_pool_status_seen "
    "ON monthly_pattern_pool(status, last_seen_date DESC);",
]

_SQL_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_teacher_notes_date ON teacher_notes(date);",
    # 趋势主升池：每 code 至多一 active 行（DB 级不变量护栏）
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_trend_leader_active ON trend_leader_pool(code) WHERE status='active';",
    *_SQL_MONTHLY_PATTERN_INDEXES,
    "CREATE INDEX IF NOT EXISTS idx_teacher_notes_teacher_date ON teacher_notes(teacher_id, date);",
    "CREATE INDEX IF NOT EXISTS idx_calendar_date ON calendar_events(date);",
    "CREATE INDEX IF NOT EXISTS idx_calendar_impact ON calendar_events(impact);",
    f"CREATE UNIQUE INDEX IF NOT EXISTS idx_holdings_active_norm_unique "
    f"ON holdings ({holding_code_norm_sql()}) WHERE status = 'active';",
    f"CREATE INDEX IF NOT EXISTS idx_holding_tasks_norm_date ON holding_tasks ({holding_code_norm_sql('stock_code')}, trade_date DESC);",
    "CREATE INDEX IF NOT EXISTS idx_holding_tasks_status_date ON holding_tasks(status, trade_date DESC);",
    f"CREATE UNIQUE INDEX IF NOT EXISTS idx_holding_quotes_date_norm_unique ON holding_quote_snapshots(trade_date, {holding_code_norm_sql('stock_code')});",
    f"CREATE INDEX IF NOT EXISTS idx_holding_quotes_norm_date ON holding_quote_snapshots({holding_code_norm_sql('stock_code')}, trade_date DESC);",
    "CREATE INDEX IF NOT EXISTS idx_emotion_cycle_date ON emotion_cycle(date);",
    "CREATE INDEX IF NOT EXISTS idx_main_themes_date ON main_themes(date);",
    "CREATE INDEX IF NOT EXISTS idx_main_themes_status ON main_themes(status);",
    "CREATE INDEX IF NOT EXISTS idx_trades_date ON trades(date);",
    "CREATE INDEX IF NOT EXISTS idx_trades_stock ON trades(stock_code);",
    "CREATE INDEX IF NOT EXISTS idx_industry_info_date ON industry_info(date);",
    "CREATE INDEX IF NOT EXISTS idx_macro_info_date ON macro_info(date);",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_raw_payloads_iface_dedupe ON raw_interface_payloads(interface_name, dedupe_key);",
    "CREATE INDEX IF NOT EXISTS idx_raw_payloads_biz_iface ON raw_interface_payloads(biz_date, interface_name);",
    "CREATE INDEX IF NOT EXISTS idx_raw_payloads_stage_biz ON raw_interface_payloads(stage, biz_date);",
    "CREATE INDEX IF NOT EXISTS idx_raw_payloads_table_biz ON raw_interface_payloads(raw_table, biz_date);",
    "CREATE INDEX IF NOT EXISTS idx_fact_entities_biz_type_code ON fact_entities(biz_date, entity_type, entity_code);",
    "CREATE INDEX IF NOT EXISTS idx_fact_entities_name_biz ON fact_entities(entity_name, biz_date);",
    "CREATE INDEX IF NOT EXISTS idx_fact_entities_iface_biz ON fact_entities(interface_name, biz_date);",
    "CREATE INDEX IF NOT EXISTS idx_ingest_runs_biz_stage ON ingest_runs(biz_date, stage);",
    "CREATE INDEX IF NOT EXISTS idx_ingest_runs_iface_biz ON ingest_runs(interface_name, biz_date);",
    "CREATE INDEX IF NOT EXISTS idx_ingest_runs_status_started ON ingest_runs(status, started_at);",
    "CREATE INDEX IF NOT EXISTS idx_ingest_errors_run_id ON ingest_errors(run_id);",
    "CREATE INDEX IF NOT EXISTS idx_regulatory_monitor_date ON stock_regulatory_monitor(publish_date);",
    "CREATE INDEX IF NOT EXISTS idx_regulatory_monitor_code ON stock_regulatory_monitor(ts_code);",
    "CREATE INDEX IF NOT EXISTS idx_stk_alert_snapshot ON stock_regulatory_stk_alert(snapshot_date);",
    "CREATE INDEX IF NOT EXISTS idx_stk_alert_code ON stock_regulatory_stk_alert(ts_code);",
    "CREATE INDEX IF NOT EXISTS idx_stk_alert_period ON stock_regulatory_stk_alert(monitor_start, monitor_end);",
    "CREATE INDEX IF NOT EXISTS idx_market_observations_trade_date ON market_observations(trade_date);",
    "CREATE INDEX IF NOT EXISTS idx_market_observations_source_type ON market_observations(source_type);",
    "CREATE INDEX IF NOT EXISTS idx_trade_drafts_trade_date ON trade_drafts(trade_date);",
    "CREATE INDEX IF NOT EXISTS idx_trade_drafts_status ON trade_drafts(status);",
    "CREATE INDEX IF NOT EXISTS idx_trade_plans_trade_date ON trade_plans(trade_date);",
    "CREATE INDEX IF NOT EXISTS idx_trade_plans_status ON trade_plans(status);",
    "CREATE INDEX IF NOT EXISTS idx_plan_reviews_plan_id ON plan_reviews(plan_id);",
    "CREATE INDEX IF NOT EXISTS idx_knowledge_assets_type_created ON knowledge_assets(asset_type, created_at DESC);",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_trade_calendar_date ON trade_calendar(date);",
    "CREATE INDEX IF NOT EXISTS idx_leader_tracking_active ON leader_tracking(is_active, last_seen_date DESC);",
    "CREATE INDEX IF NOT EXISTS idx_trading_cognitions_category ON trading_cognitions(category);",
    "CREATE INDEX IF NOT EXISTS idx_trading_cognitions_status ON trading_cognitions(status);",
    "CREATE INDEX IF NOT EXISTS idx_trading_cognitions_evidence_level ON trading_cognitions(evidence_level);",
    "CREATE INDEX IF NOT EXISTS idx_trading_cognitions_supersedes ON trading_cognitions(supersedes);",
    "CREATE INDEX IF NOT EXISTS idx_cognition_instances_cognition_id ON cognition_instances(cognition_id);",
    "CREATE INDEX IF NOT EXISTS idx_cognition_instances_observed_date ON cognition_instances(observed_date);",
    "CREATE INDEX IF NOT EXISTS idx_cognition_instances_outcome ON cognition_instances(outcome);",
    "CREATE INDEX IF NOT EXISTS idx_periodic_reviews_period ON periodic_reviews(period_type, period_start, period_end);",
    "CREATE INDEX IF NOT EXISTS idx_periodic_reviews_scope_label ON periodic_reviews(review_scope, regime_label);",
    "CREATE INDEX IF NOT EXISTS idx_new_high_watermark_last_seen ON stock_adjusted_high_watermark(last_seen_date);",
    "CREATE INDEX IF NOT EXISTS idx_new_high_watermark_industry ON stock_adjusted_high_watermark(industry);",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_broker_executions_dedupe ON broker_executions(account_id, biz_date, stock_code, direction, shares, price, COALESCE(broker_contract_no, ''), COALESCE(broker_trade_no, ''));",
    "CREATE INDEX IF NOT EXISTS idx_broker_executions_date ON broker_executions(biz_date);",
    "CREATE INDEX IF NOT EXISTS idx_broker_executions_run_id ON broker_executions(import_run_id);",
    "CREATE INDEX IF NOT EXISTS idx_be_thesis ON broker_executions(thesis_id);",
    "CREATE INDEX IF NOT EXISTS idx_be_void ON broker_executions(is_void);",
    "CREATE INDEX IF NOT EXISTS idx_thesis_opened_at ON trade_thesis(opened_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_factor_score_runs_cache "
    "ON daily_review_factor_score_runs(cache_key, created_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_factor_score_runs_trade_date "
    "ON daily_review_factor_score_runs(trade_date DESC, created_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_factor_score_runs_retry "
    "ON daily_review_factor_score_runs(retry_of_run_id);",
    *_SQL_FACTOR_SCORE_REQUEST_INDEXES,
    "CREATE INDEX IF NOT EXISTS idx_factor_evaluations_run "
    "ON daily_review_factor_evaluations(score_run_id, evaluation_trade_date DESC);",
    # partial unique index: 同账户同票同时只允许 1 个 open thesis(plan Q5 / G 账户隔离不变式)
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_thesis_account_stock_status "
    "ON trade_thesis(account_id, stock_code) WHERE status = 'open';",
]

TEACHER_NOTE_PROVENANCE_COLUMNS = frozenset({
    "source_platform",
    "source_url",
    "source_article_id",
    "published_at",
    "fetched_at",
    "content_sha256",
})

TEACHER_NOTE_PROVENANCE_INDEX_NAMES = frozenset({
    "uq_teacher_notes_source_article",
    "uq_teacher_notes_source_url",
    "uq_teacher_notes_content_fallback",
})

_TEACHER_NOTE_PROVENANCE_INDEX_SPECS = {
    "uq_teacher_notes_source_article": {
        "columns": ("source_platform", "source_article_id"),
        "where": (
            "source_platform IS NOT NULL AND TRIM(source_platform) <> '' "
            "AND source_article_id IS NOT NULL AND TRIM(source_article_id) <> ''"
        ),
        "sql": """
            CREATE UNIQUE INDEX IF NOT EXISTS uq_teacher_notes_source_article
            ON teacher_notes(source_platform, source_article_id)
            WHERE source_platform IS NOT NULL AND TRIM(source_platform) <> ''
              AND source_article_id IS NOT NULL AND TRIM(source_article_id) <> '';
        """,
    },
    "uq_teacher_notes_source_url": {
        "columns": ("source_url",),
        "where": "source_url IS NOT NULL AND TRIM(source_url) <> ''",
        "sql": """
            CREATE UNIQUE INDEX IF NOT EXISTS uq_teacher_notes_source_url
            ON teacher_notes(source_url)
            WHERE source_url IS NOT NULL AND TRIM(source_url) <> '';
        """,
    },
    "uq_teacher_notes_content_fallback": {
        "columns": ("teacher_id", "date", "title", "content_sha256"),
        "where": (
            "teacher_id IS NOT NULL AND content_sha256 IS NOT NULL "
            "AND TRIM(content_sha256) <> ''"
        ),
        "sql": """
            CREATE UNIQUE INDEX IF NOT EXISTS uq_teacher_notes_content_fallback
            ON teacher_notes(teacher_id, date, title, content_sha256)
            WHERE teacher_id IS NOT NULL
              AND content_sha256 IS NOT NULL AND TRIM(content_sha256) <> '';
        """,
    },
}

_SQL_TEACHER_NOTE_PROVENANCE_INDEXES = [
    str(spec["sql"])
    for spec in _TEACHER_NOTE_PROVENANCE_INDEX_SPECS.values()
]


def _normalize_index_predicate(predicate: str) -> str:
    return "".join(predicate.rstrip().rstrip(";").split()).casefold()


def _teacher_note_provenance_index_statuses(
    conn: sqlite3.Connection,
) -> dict[str, tuple[bool, bool]]:
    """Return ``name -> (exists, structurally_healthy)`` for v40 indexes."""
    index_rows = {
        str(row[1]): row
        for row in conn.execute("PRAGMA index_list(teacher_notes)").fetchall()
    }
    index_sql_by_name = {
        str(row[0]): str(row[1] or "")
        for row in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='index'"
        ).fetchall()
    }
    statuses: dict[str, tuple[bool, bool]] = {}
    for name, spec in _TEACHER_NOTE_PROVENANCE_INDEX_SPECS.items():
        row = index_rows.get(name)
        if row is None:
            # Index names are database-global.  A same-name index attached to
            # another table is invalid but must still be dropped by an explicit
            # repair before CREATE INDEX can succeed.
            statuses[name] = (name in index_sql_by_name, False)
            continue
        unique = len(row) > 2 and int(row[2]) == 1
        partial = len(row) > 4 and int(row[4]) == 1
        escaped_name = name.replace('"', '""')
        columns = tuple(
            str(info[2])
            for info in conn.execute(
                f'PRAGMA index_info("{escaped_name}")'
            ).fetchall()
        )
        index_sql = index_sql_by_name.get(name, "")
        match = re.search(
            r"\bWHERE\b(?P<predicate>.+?)\s*;?\s*$",
            index_sql,
            re.I | re.S,
        )
        actual_predicate = match.group("predicate") if match else ""
        expected_columns = tuple(spec["columns"])
        expected_predicate = str(spec["where"])
        healthy = (
            unique
            and partial
            and columns == expected_columns
            and _normalize_index_predicate(actual_predicate)
            == _normalize_index_predicate(expected_predicate)
        )
        statuses[name] = (True, healthy)
    return statuses


def teacher_note_provenance_indexes_healthy(conn: sqlite3.Connection) -> bool:
    """Validate unique/partial flags, ordered columns, and WHERE predicates."""
    statuses = _teacher_note_provenance_index_statuses(conn)
    return bool(statuses) and all(healthy for _, healthy in statuses.values())


def ensure_teacher_note_provenance_indexes(
    conn: sqlite3.Connection,
    *,
    repair_invalid: bool = False,
) -> bool:
    """Create v40 indexes only when every referenced column is available.

    ``init_schema`` is called by older migrations against legacy ``teacher_notes``
    tables.  Keeping these indexes outside ``_SQL_INDEXES`` prevents those calls
    from failing before v40 has added the provenance columns.
    """
    columns = {
        row[1] for row in conn.execute("PRAGMA table_info(teacher_notes)").fetchall()
    }
    if not TEACHER_NOTE_PROVENANCE_COLUMNS.issubset(columns):
        return False
    statuses = _teacher_note_provenance_index_statuses(conn)
    invalid_existing = [
        name for name, (exists, healthy) in statuses.items() if exists and not healthy
    ]
    if invalid_existing and not repair_invalid:
        return False
    for name in invalid_existing:
        escaped_name = name.replace('"', '""')
        conn.execute(f'DROP INDEX "{escaped_name}"')
    for sql in _SQL_TEACHER_NOTE_PROVENANCE_INDEXES:
        conn.execute(sql)
    return teacher_note_provenance_indexes_healthy(conn)

# ──────────────────────────────────────────────────────────────
# 12. 最票跟踪
# ──────────────────────────────────────────────────────────────
_SQL_LEADER_TRACKING = """
CREATE TABLE IF NOT EXISTS leader_tracking (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    stock_code TEXT NOT NULL,
    stock_name TEXT NOT NULL,
    sector TEXT NOT NULL,
    attribute_type TEXT NOT NULL,
    first_seen_date TEXT NOT NULL CHECK(first_seen_date GLOB '????-??-??'),
    last_seen_date TEXT NOT NULL CHECK(last_seen_date GLOB '????-??-??'),
    consecutive_days INTEGER DEFAULT 1,
    current_phase TEXT,
    is_active BOOLEAN DEFAULT 1,
    notes TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(stock_code, sector, attribute_type)
);
"""

_SQL_LEADER_TRACKING_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS leader_tracking_updated
AFTER UPDATE ON leader_tracking BEGIN
    UPDATE leader_tracking SET updated_at = datetime('now') WHERE id = new.id;
END;
"""

# ──────────────────────────────────────────────────────────────
# 交易日历
# ──────────────────────────────────────────────────────────────
_SQL_TRADE_CALENDAR = """
CREATE TABLE IF NOT EXISTS trade_calendar (
    date TEXT PRIMARY KEY CHECK(date GLOB '????-??-??'),
    is_open INTEGER NOT NULL DEFAULT 0,
    exchange TEXT NOT NULL DEFAULT 'SSE',
    updated_at TEXT DEFAULT (datetime('now'))
);
"""

# ──────────────────────────────────────────────────────────────
# 12b. value-watch：价值投资框架条件监控快照（一天一行 + sent_events 通知账本）
# ──────────────────────────────────────────────────────────────
_SQL_VALUE_WATCH_DAILY = """
CREATE TABLE IF NOT EXISTS value_watch_daily (
    date TEXT PRIMARY KEY CHECK(date GLOB '????-??-??'),
    payload_json TEXT NOT NULL,
    sent_events_json TEXT NOT NULL DEFAULT '[]',
    logic_version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
"""

# ──────────────────────────────────────────────────────────────
# 13. 交易认知层：trading_cognitions / cognition_instances / periodic_reviews
#     （方案 §4.1 / §4.2 / §4.3，schema v21 引入）
# ──────────────────────────────────────────────────────────────
_SQL_TRADING_COGNITIONS = """
CREATE TABLE IF NOT EXISTS trading_cognitions (
    cognition_id TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    sub_category TEXT,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    pattern TEXT,
    time_horizon TEXT,
    action_template TEXT,
    position_template TEXT,
    conditions_json TEXT,
    exceptions_json TEXT,
    invalidation_conditions_json TEXT,
    evidence_level TEXT NOT NULL DEFAULT 'observation'
        CHECK(evidence_level IN ('observation', 'hypothesis', 'principle')),
    conflict_group TEXT,
    first_source_note_id INTEGER REFERENCES teacher_notes(id),
    first_observed_date TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    supersedes TEXT,
    instance_count INTEGER NOT NULL DEFAULT 0,
    validated_count INTEGER NOT NULL DEFAULT 0,
    invalidated_count INTEGER NOT NULL DEFAULT 0,
    confidence REAL NOT NULL DEFAULT 0.5,
    status TEXT NOT NULL DEFAULT 'candidate'
        CHECK(status IN ('candidate', 'active', 'deprecated', 'merged')),
    tags TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

_SQL_COGNITION_INSTANCES = """
CREATE TABLE IF NOT EXISTS cognition_instances (
    instance_id TEXT PRIMARY KEY,
    cognition_id TEXT NOT NULL REFERENCES trading_cognitions(cognition_id),
    observed_date TEXT NOT NULL CHECK(observed_date GLOB '????-??-??'),
    source_type TEXT NOT NULL,
    source_note_id INTEGER REFERENCES teacher_notes(id),
    teacher_id INTEGER REFERENCES teachers(id),
    teacher_name_snapshot TEXT,
    source_plan_review_id TEXT,
    source_daily_review_date TEXT,
    trade_id INTEGER,
    context_summary TEXT,
    regime_tags_json TEXT,
    time_horizon TEXT,
    action_bias TEXT,
    position_cap REAL,
    avoid_action TEXT,
    market_regime TEXT,
    cross_market_anchor TEXT,
    consensus_key TEXT,
    parameters_json TEXT,
    viewpoint_claims_json TEXT,
    factor_snapshot_json TEXT,
    hypothesis_json TEXT,
    teacher_original_text TEXT,
    outcome TEXT NOT NULL DEFAULT 'pending'
        CHECK(outcome IN ('pending', 'validated', 'invalidated', 'partial', 'not_applicable')),
    outcome_detail TEXT,
    outcome_fact_source TEXT,
    outcome_fact_refs_json TEXT,
    outcome_date TEXT,
    lesson TEXT,
    feedback_action TEXT NOT NULL DEFAULT 'none'
        CHECK(feedback_action IN ('none', 'keep', 'watch', 'refine', 'promote', 'deprecate', 'merge')),
    feedback_detail_json TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(cognition_id, observed_date, source_type, source_note_id)
);
"""

_SQL_PERIODIC_REVIEWS = """
CREATE TABLE IF NOT EXISTS periodic_reviews (
    review_id TEXT PRIMARY KEY,
    period_type TEXT NOT NULL
        CHECK(period_type IN ('weekly', 'monthly', 'quarterly', 'yearly')),
    review_scope TEXT NOT NULL DEFAULT 'calendar_period'
        CHECK(review_scope IN ('calendar_period', 'event_window', 'regime_window')),
    regime_label TEXT,
    period_start TEXT NOT NULL CHECK(period_start GLOB '????-??-??'),
    period_end TEXT NOT NULL CHECK(period_end GLOB '????-??-??'),
    trading_day_count INTEGER,
    active_cognitions_json TEXT,
    validation_stats_json TEXT,
    teacher_participation_json TEXT,
    consensus_summary_json TEXT,
    disagreement_summary_json TEXT,
    new_cognitions_json TEXT,
    refined_cognitions_json TEXT,
    deprecated_cognitions_json TEXT,
    key_lessons_json TEXT,
    evolving_views_json TEXT,
    performance_notes TEXT,
    user_reflection TEXT,
    action_items_json TEXT,
    status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft', 'confirmed')),
    generated_at TEXT NOT NULL DEFAULT (datetime('now')),
    confirmed_at TEXT,
    UNIQUE(period_type, period_start, period_end)
);
"""

# 触发器：INSERT 实例后重算父表 instance_count / validated_count / invalidated_count / confidence
# 有效样本数 < 3 时 confidence 固定为 0.5，否则 = validated / max(validated + invalidated, 1)
_SQL_COG_INST_AFTER_INSERT_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS trg_cog_inst_after_insert
AFTER INSERT ON cognition_instances
BEGIN
    UPDATE trading_cognitions
    SET instance_count = instance_count + 1,
        validated_count = (SELECT COUNT(*) FROM cognition_instances
                           WHERE cognition_id = NEW.cognition_id AND outcome='validated'),
        invalidated_count = (SELECT COUNT(*) FROM cognition_instances
                             WHERE cognition_id = NEW.cognition_id AND outcome='invalidated'),
        confidence = CASE
                       WHEN ((SELECT COUNT(*) FROM cognition_instances
                              WHERE cognition_id = NEW.cognition_id
                                AND outcome IN ('validated','invalidated'))) < 3 THEN 0.5
                       ELSE (SELECT COUNT(*) FROM cognition_instances
                             WHERE cognition_id = NEW.cognition_id AND outcome='validated') * 1.0
                            / MAX((SELECT COUNT(*) FROM cognition_instances
                                   WHERE cognition_id = NEW.cognition_id
                                     AND outcome IN ('validated','invalidated')), 1)
                     END,
        updated_at = datetime('now')
    WHERE cognition_id = NEW.cognition_id;
END;
"""

# 触发器：UPDATE outcome 后重算 validated_count / invalidated_count / confidence（不动 instance_count）
_SQL_COG_INST_AFTER_UPDATE_OUTCOME_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS trg_cog_inst_after_update_outcome
AFTER UPDATE OF outcome ON cognition_instances
BEGIN
    UPDATE trading_cognitions
    SET validated_count = (SELECT COUNT(*) FROM cognition_instances
                           WHERE cognition_id = NEW.cognition_id AND outcome='validated'),
        invalidated_count = (SELECT COUNT(*) FROM cognition_instances
                             WHERE cognition_id = NEW.cognition_id AND outcome='invalidated'),
        confidence = CASE
                       WHEN ((SELECT COUNT(*) FROM cognition_instances
                              WHERE cognition_id = NEW.cognition_id
                                AND outcome IN ('validated','invalidated'))) < 3 THEN 0.5
                       ELSE (SELECT COUNT(*) FROM cognition_instances
                             WHERE cognition_id = NEW.cognition_id AND outcome='validated') * 1.0
                            / MAX((SELECT COUNT(*) FROM cognition_instances
                                   WHERE cognition_id = NEW.cognition_id
                                     AND outcome IN ('validated','invalidated')), 1)
                     END,
        updated_at = datetime('now')
    WHERE cognition_id = NEW.cognition_id;
END;
"""

# ──────────────────────────────────────────────────────────────
# 全部 DDL 的执行顺序
# ──────────────────────────────────────────────────────────────
_ALL_TABLE_SQL = [
    _SQL_TEACHERS,
    _SQL_TEACHER_NOTES,
    _SQL_NOTE_ATTACHMENTS,
    _SQL_CALENDAR_EVENTS,
    _SQL_HOLDINGS,
    _SQL_HOLDING_TASKS,
    _SQL_HOLDING_QUOTE_SNAPSHOTS,
    _SQL_WATCHLIST,
    _SQL_BLACKLIST,
    _SQL_INDUSTRY_INFO,
    _SQL_MACRO_INFO,
    _SQL_DAILY_MARKET,
    _SQL_DAILY_VOLUME_CONCENTRATION,
    _SQL_STOCK_ADJUSTED_HIGH_WATERMARK,
    _SQL_DAILY_NEW_HIGH_STATS,
    _SQL_TREND_LEADER_POOL,
    _SQL_MONTHLY_PATTERN_BARS,
    _SQL_MONTHLY_PATTERN_BAR_MANIFESTS,
    _SQL_MONTHLY_PATTERN_DERIVED_FACT_RUNS,
    _SQL_MONTHLY_PATTERN_DERIVED_MONTH_FACTS,
    _SQL_MONTHLY_PATTERN_FINANCIAL_SNAPSHOTS,
    _SQL_MONTHLY_PATTERN_RUNS,
    _SQL_MONTHLY_PATTERN_POOL,
    _SQL_SECTOR_CORRELATION_DAILY,
    _SQL_SECTOR_CROWDING_DAILY,
    _SQL_MARKET_TIMING_SIGNAL,
    _SQL_MARGIN_INDEX_CORRELATION_DAILY,
    _SQL_DAILY_REVIEWS,
    _SQL_DAILY_REVIEW_FACTOR_SCORE_RUNS,
    _SQL_DAILY_REVIEW_FACTOR_SCORE_REQUESTS,
    _SQL_DAILY_REVIEW_FACTOR_EVALUATIONS,
    _SQL_EMOTION_CYCLE,
    _SQL_MAIN_THEMES,
    _SQL_TRADES,
    _SQL_TRADE_THESIS,
    _SQL_THESIS_REVIEW,
    _SQL_BROKER_EXECUTIONS,
    _SQL_RAW_INTERFACE_PAYLOADS,
    _SQL_MARKET_FACT_SNAPSHOTS,
    _SQL_FACT_ENTITIES,
    _SQL_INGEST_RUNS,
    _SQL_INGEST_ERRORS,
    _SQL_STOCK_REGULATORY_MONITOR,
    _SQL_STOCK_REGULATORY_STK_ALERT,
    _SQL_MARKET_OBSERVATIONS,
    _SQL_TRADE_DRAFTS,
    _SQL_TRADE_PLANS,
    _SQL_PLAN_REVIEWS,
    _SQL_KNOWLEDGE_ASSETS,
    _SQL_LEADER_TRACKING,
    _SQL_TRADE_CALENDAR,
    _SQL_VALUE_WATCH_DAILY,
    _SQL_TRADING_COGNITIONS,
    _SQL_COGNITION_INSTANCES,
    _SQL_PERIODIC_REVIEWS,
]

_ALL_FTS_SQL = [
    _SQL_TEACHER_NOTES_FTS,
    _SQL_INDUSTRY_INFO_FTS,
    _SQL_MACRO_INFO_FTS,
]

_ALL_TRIGGER_SQL = (
    _SQL_TEACHER_NOTES_FTS_TRIGGERS
    + [_SQL_HOLDINGS_TRIGGER, _SQL_HOLDING_TASKS_TRIGGER, _SQL_WATCHLIST_TRIGGER, _SQL_DAILY_REVIEWS_TRIGGER]
    + [_SQL_STOCK_REGULATORY_MONITOR_TRIGGER, _SQL_STOCK_REGULATORY_STK_ALERT_TRIGGER, _SQL_LEADER_TRACKING_TRIGGER]
    + _SQL_INDUSTRY_INFO_FTS_TRIGGERS
    + _SQL_MACRO_INFO_FTS_TRIGGERS
    + [_SQL_COG_INST_AFTER_INSERT_TRIGGER, _SQL_COG_INST_AFTER_UPDATE_OUTCOME_TRIGGER]
    + [
        _SQL_FACTOR_SCORE_RUNS_NO_UPDATE_TRIGGER,
        _SQL_FACTOR_SCORE_RUNS_NO_DELETE_TRIGGER,
        _SQL_FACTOR_SCORE_REQUESTS_NO_UPDATE_TRIGGER,
        _SQL_FACTOR_SCORE_REQUESTS_NO_DELETE_TRIGGER,
        _SQL_MONTHLY_PATTERN_DERIVED_RUNS_NO_UPDATE_TRIGGER,
        _SQL_MONTHLY_PATTERN_DERIVED_RUNS_NO_DELETE_TRIGGER,
        _SQL_MONTHLY_PATTERN_DERIVED_FACTS_NO_UPDATE_TRIGGER,
        _SQL_MONTHLY_PATTERN_DERIVED_FACTS_NO_DELETE_TRIGGER,
    ]
)

EXPECTED_TABLES = [
    "teachers", "teacher_notes", "note_attachments",
    "calendar_events",
    "holdings", "holding_tasks", "holding_quote_snapshots", "watchlist", "blacklist",
    "industry_info", "macro_info",
    "daily_market", "daily_volume_concentration", "trend_leader_pool", "sector_correlation_daily",
    "monthly_pattern_bars", "monthly_pattern_bar_manifests",
    "monthly_pattern_derived_month_facts", "monthly_pattern_derived_fact_runs",
    "monthly_pattern_financial_snapshots",
    "monthly_pattern_runs", "monthly_pattern_pool",
    "sector_crowding_daily",
    "market_timing_signal", "margin_index_correlation_daily", "value_watch_daily",
    "daily_reviews",
    "daily_review_factor_score_runs", "daily_review_factor_score_requests",
    "daily_review_factor_evaluations",
    "emotion_cycle", "main_themes",
    "trades",
    "trade_thesis",
    "thesis_review",
    "broker_executions",
    "raw_interface_payloads", "market_fact_snapshots", "fact_entities",
    "ingest_runs", "ingest_errors",
    "stock_regulatory_monitor",
    "stock_regulatory_stk_alert",
    "market_observations", "trade_drafts", "trade_plans", "plan_reviews",
    "knowledge_assets",
    "leader_tracking",
    "trading_cognitions", "cognition_instances", "periodic_reviews",
    "teacher_notes_fts", "industry_info_fts", "macro_info_fts",
]


def init_schema(conn: sqlite3.Connection) -> None:
    """创建全部表、FTS 虚拟表、触发器和索引。幂等操作。"""
    for sql in _ALL_TABLE_SQL:
        conn.executescript(sql)

    for sql in _ALL_FTS_SQL:
        conn.executescript(sql)

    for sql in _ALL_TRIGGER_SQL:
        conn.executescript(sql)

    for sql in _SQL_INDEXES:
        conn.execute(sql)

    ensure_teacher_note_provenance_indexes(conn)

    conn.commit()
