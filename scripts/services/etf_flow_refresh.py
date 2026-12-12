"""下一开放日盘前补齐上一开放日已披露的 ETF 份额。"""
from __future__ import annotations

import json
import logging
from contextlib import closing
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from db.connection import get_db, get_readonly_connection
from db.dual_write import parse_post_market_envelope
from providers.tushare_provider import TushareProvider
from services.low_price_effect_history import DEFAULT_DAILY_DIR, _atomic_text, load_post_market_envelope
from utils.etf_flow import label_etf_flow
from utils.post_archive import archive_lock
from utils.trade_date import verified_previous_session

logger = logging.getLogger(__name__)
_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _on_date(rows, date: str) -> dict:
    return {row["code"]: {key: value for key, value in row.items() if key != "date_label"}
            for row in label_etf_flow(rows, date)
            if row.get("code") in TushareProvider._ETF_WATCHLIST
            and row["is_lagged"] is False
            and all(row.get(key) is not None
                    for key in ("shares_change_billion", "total_shares_billion"))}


def _merge(rows, new: dict) -> list:
    rows = rows if isinstance(rows, list) else []
    existing_codes = {row.get("code") for row in rows if isinstance(row, dict)}
    return [new.get(row.get("code"), row) if isinstance(row, dict) else row for row in rows] + [
        row for code, row in new.items() if code not in existing_codes
    ]


def _db_snapshot(conn, date: str):
    row = conn.execute("SELECT raw_data, etf_flow FROM daily_market WHERE date = ?", (date,)).fetchone()
    if row is None:
        return None, None
    envelope = parse_post_market_envelope(row["raw_data"])
    try:
        column = json.loads(row["etf_flow"]) if row["etf_flow"] else None
    except ValueError:
        column = None
    if not isinstance(envelope, dict) or str(envelope.get("date")) != date:
        return None, None
    raw_data = envelope.get("raw_data")
    return (envelope, column) if isinstance(raw_data, dict) else (None, None)


def _is_pre_open(target_date: str, now: datetime) -> bool:
    local = now.astimezone(_SHANGHAI) if now.tzinfo else now
    return local.date().isoformat() == target_date and local.time() < time(9, 30)


def refresh_previous_etf_flow(
    registry, target_date: str, *, input_by: str, daily_dir: Path = DEFAULT_DAILY_DIR,
    db_path=None, now: datetime | None = None,
) -> int:
    """补齐现有信封和 SQLite 的 ETF 字段，返回本次同步的已核验标的数。"""
    if not input_by.strip():
        raise ValueError("input_by 不能为空")
    if not _is_pre_open(target_date, now or datetime.now(_SHANGHAI)):
        return 0

    with closing(get_readonly_connection(db_path)) as conn:
        previous = verified_previous_session(conn, target_date)
        if previous is None:
            return 0
        envelope, column = _db_snapshot(conn, previous)
    if envelope is None:
        return 0
    try:
        _, archived = load_post_market_envelope(previous, daily_dir=daily_dir)
    except FileNotFoundError:
        return 0
    if str(archived.get("date")) != previous:
        return 0

    file_rows = _on_date(archived["raw_data"].get("etf_flow"), previous)
    db_rows = _on_date(envelope["raw_data"].get("etf_flow"), previous)
    column_rows = _on_date(column, previous)
    if file_rows == db_rows == column_rows and file_rows.keys() == TushareProvider._ETF_WATCHLIST.keys():
        return 0

    fetched = {}
    if (file_rows.keys() | db_rows.keys() | column_rows.keys()) != TushareProvider._ETF_WATCHLIST.keys():
        result = registry.call_specific("tushare", "get_etf_flow", previous)
        if result.success and result.source == "tushare:fund_share":
            fetched = _on_date(result.data, previous)
    if not _is_pre_open(target_date, now or datetime.now(_SHANGHAI)):
        return 0

    path = Path(daily_dir) / previous / "post-market.yaml"
    with archive_lock(path), get_db(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if verified_previous_session(conn, target_date) != previous:
            return 0
        original = path.read_bytes()
        archived = yaml.safe_load(original)
        envelope, column = _db_snapshot(conn, previous)
        if (envelope is None or not isinstance(archived, dict) or str(archived.get("date")) != previous
                or not isinstance(archived.get("raw_data"), dict)):
            return 0
        file_rows = archived["raw_data"].get("etf_flow")
        db_rows = envelope["raw_data"].get("etf_flow")
        # 保留先落档的目标日记录。前次若只写完 YAML，本次可据此补齐 DB。
        confirmed = fetched | _on_date(column, previous) | _on_date(db_rows, previous) | _on_date(file_rows, previous)
        if not confirmed or not _is_pre_open(target_date, now or datetime.now(_SHANGHAI)):
            return 0
        new_file = _merge(file_rows, confirmed)
        new_db = _merge(db_rows, confirmed)
        new_column = _merge(column if isinstance(column, list) else db_rows, confirmed)
        if new_file == file_rows and new_db == db_rows and new_column == column:
            return 0
        if new_db != db_rows or new_column != column:
            envelope["raw_data"]["etf_flow"] = new_db
            conn.execute("UPDATE daily_market SET raw_data = ?, etf_flow = ? WHERE date = ?",
                         (json.dumps(envelope, ensure_ascii=False), json.dumps(new_column, ensure_ascii=False), previous))
        # 其他归档入口也可能写文件。若读写之间发现文件变动，让事务回滚供下一次重试。
        if path.read_bytes() != original:
            raise RuntimeError(f"{previous} 盘后归档在 ETF 补采期间变化")
        if new_file != file_rows:
            archived["raw_data"]["etf_flow"] = new_file
            _atomic_text(path, yaml.safe_dump(archived, allow_unicode=True, sort_keys=False))
    logger.info("ETF 份额补采已同步 date=%s input_by=%s", previous, input_by)
    return len(confirmed)
