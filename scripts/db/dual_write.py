"""双写支持：YAML 写入后同步到 SQLite，失败记入 pending_writes。"""
from __future__ import annotations

import json
import logging
import math
from contextlib import closing, nullcontext
from datetime import date
from pathlib import Path

from .connection import get_db, get_readonly_connection

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
PENDING_WRITES_PATH = PROJECT_ROOT / "data" / "pending_writes.json"


def _load_pending() -> list[dict]:
    if not PENDING_WRITES_PATH.exists():
        return []
    with open(PENDING_WRITES_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def _save_pending(items: list[dict]) -> None:
    PENDING_WRITES_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(PENDING_WRITES_PATH, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)


def record_pending(table: str, data: dict, error: str) -> None:
    """DB 写失败时记录到 pending_writes.json。"""
    items = _load_pending()
    items.append({"table": table, "data": data, "error": error})
    _save_pending(items)
    logger.warning("Recorded pending write for %s: %s", table, error)


def _check_market_day(day: str) -> None:
    try:
        if date.fromisoformat(day).isoformat() == day:
            return
    except (TypeError, ValueError):
        pass
    raise ValueError("盘后行情目标日期无效")


def _check_market_envelope(day: str, envelope: dict) -> None:
    """兼容无日期的旧版扁平数据，仅核对盘后信封与采集层，不约束次日反馈日期。"""
    _check_market_day(day)
    if not isinstance(envelope, dict) or not envelope:
        raise ValueError("盘后行情归档为空或格式错误")
    source = envelope.get("raw_data", envelope)
    if not isinstance(source, dict) or not source:
        raise ValueError("盘后行情采集层为空或格式错误")
    for layer in (envelope, source):
        if "date" in layer and layer["date"] != day:
            raise ValueError("盘后行情归档日期与目标日期不符")


def retry_pending(db_path: str | Path | None = None, *, daily_dir: Path | None = None) -> tuple[int, int]:
    """重试 pending_writes 中的失败记录。返回 (成功数, 失败数)。"""
    from services.post_feedback import retry_feedback

    feedback_dir = daily_dir or ((Path(db_path).parent / "daily") if db_path else PROJECT_ROOT / "daily")
    succeeded, failed = retry_feedback(feedback_dir, db_path)
    items = _load_pending()
    if not items:
        return succeeded, failed

    from . import queries as Q

    remaining = []

    from utils.post_archive import archive_lock, read_archive

    for item in items:
        table = item["table"]
        data = item["data"]
        try:
            path = None
            if table == "daily_market":
                _check_market_day(data.get("date"))
                path = feedback_dir / data["date"] / "post-market.yaml"
            lock = archive_lock(path) if path and path.is_file() else nullcontext()
            with lock, get_db(db_path) as conn:
                if table == "daily_market":
                    if path.is_file():
                        archive = read_archive(path)
                        _check_market_envelope(data["date"], archive)
                        data = _extract_market_row(data["date"], archive)
                    elif "raw_data" in data:
                        # 没有归档文件时重用待写行，其 raw_data 存的是完整信封。
                        _check_market_envelope(data["date"], parse_post_market_envelope(data["raw_data"]))
                    _upsert_market_row(conn, data)
                elif table == "teacher_notes":
                    teacher_name = data.get("teacher_name", "unknown")
                    note_data = {k: v for k, v in data.items() if k != "teacher_name"}
                    provenance_fields = (
                        "source_platform", "source_url", "source_article_id",
                        "published_at", "fetched_at", "content_sha256",
                    )
                    if any(note_data.get(key) is not None for key in provenance_fields):
                        # Delayed import avoids queries -> dual_write -> service ->
                        # queries circular initialization.
                        from services.teacher_note_service import (
                            create_teacher_note_idempotent,
                        )

                        create_teacher_note_idempotent(
                            conn,
                            teacher_name=teacher_name,
                            payload=note_data,
                        )
                    else:
                        tid = Q.get_or_create_teacher(conn, teacher_name)
                        Q.insert_teacher_note(conn, teacher_id=tid, **note_data)
                elif table == "calendar_events":
                    Q.insert_calendar_event(conn, **data)
                elif table == "holdings":
                    Q.upsert_holding(conn, **data)
                elif table == "watchlist":
                    Q.insert_watchlist(conn, **data)
                else:
                    logger.warning("Unknown table in pending writes: %s", table)
                    remaining.append(item)
                    failed += 1
                    continue
            succeeded += 1
        except Exception as e:
            item["error"] = str(e)
            remaining.append(item)
            failed += 1

    _save_pending(remaining)
    logger.info("Pending writes retry: %d succeeded, %d failed", succeeded, failed)
    return succeeded, failed


def _upsert_market_row(conn, row):
    from . import queries as Q

    flags = Q.compute_ma5w_flags_from_history(
        conn, target_date=row["date"], sh_close=row.get("sh_index_close"), sz_close=row.get("sz_index_close"))
    for key, value in flags.items():
        if row.get(key) is None and value is not None:
            row[key] = value
    Q.upsert_daily_market(conn, row)


def sync_daily_market_to_db(date_str: str, yaml_data: dict,
                            db_path: str | Path | None = None) -> bool:
    """日期或结构错误直接拒绝。数据库写入失败才进入待重试队列。"""
    _check_market_envelope(date_str, yaml_data)
    row = _extract_market_row(date_str, yaml_data)
    try:
        with get_db(db_path) as conn:
            _upsert_market_row(conn, row)
        return True
    except Exception as e:
        logger.error("Failed to sync daily_market for %s: %s", date_str, e)
        record_pending("daily_market", row, str(e))
        return False


def _normalize_stock_code_for_match(code: str | None) -> str:
    """用于匹配持仓代码：忽略交易所后缀与大小写。"""
    if not code:
        return ""
    s = str(code).strip().upper()
    for suf in (".SZ", ".SH", ".BJ"):
        if s.endswith(suf):
            return s[: -len(suf)]
    return s


def parse_post_market_envelope(raw_data: str | dict | None) -> dict | None:
    """解析 daily_market.raw_data（dict 或 JSON 字符串）为盘后信封 dict。"""
    if raw_data is None:
        return None
    if isinstance(raw_data, dict):
        return raw_data
    if isinstance(raw_data, str):
        try:
            d = json.loads(raw_data)
            return d if isinstance(d, dict) else None
        except (json.JSONDecodeError, TypeError, ValueError):
            return None
    return None


def holdings_quote_details_from_envelope(envelope: dict | None) -> dict[str, dict[str, float | None]]:
    """从信封顶层 holdings_data 提取：归一化代码 -> {close, pnl_pct}。"""
    if not envelope or not isinstance(envelope, dict):
        return {}
    holdings_data = envelope.get("holdings_data")
    if not isinstance(holdings_data, list):
        return {}
    out: dict[str, dict[str, float | None]] = {}
    for item in holdings_data:
        if not isinstance(item, dict) or "error" in item:
            continue
        raw_code = item.get("code")
        close = item.get("close")
        if raw_code is None or close is None:
            continue
        try:
            key = _normalize_stock_code_for_match(str(raw_code))
            if not key:
                continue
            rec: dict[str, float | None] = {"close": float(close), "pnl_pct": None}
            if item.get("pnl_pct") is not None:
                try:
                    rec["pnl_pct"] = float(item["pnl_pct"])
                except (TypeError, ValueError):
                    pass
            out[key] = rec
        except (TypeError, ValueError):
            continue
    return out


def sync_holdings_quotes_from_post_market(
    date_str: str,
    envelope: dict,
    db_path: str | Path | None = None,
) -> int:
    """从 post-market.yaml 的 holdings_data 将收盘价写入 holdings.current_price。

    按归一化代码匹配（忽略 .SZ/.SH/.BJ）。返回成功更新的持仓条数。
    """
    details = holdings_quote_details_from_envelope(envelope)
    quotes = {k: v["close"] for k, v in details.items() if v.get("close") is not None}

    if not quotes:
        return 0
    _check_market_envelope(date_str, envelope)

    from . import queries as Q

    try:
        with get_db(db_path) as conn:
            updated = 0
            rows = Q.get_holdings(conn, status="active")
            for row in rows:
                nid = _normalize_stock_code_for_match(row.get("stock_code"))
                if nid in quotes:
                    Q.update_holding(conn, int(row["id"]), current_price=quotes[nid])
                    updated += 1
    except Exception as e:
        logger.error("sync_holdings_quotes_from_post_market(%s): %s", date_str, e)
        return 0

    if updated:
        logger.info(
            "持仓现价已同步: date=%s updated=%d (YAML 中有效行情 %d 只)",
            date_str, updated, len(quotes),
        )
    return updated


def _post_market_collector_source(envelope: dict) -> dict:
    """盘后 YAML 信封：采集结果在 raw_data 内；旧版扁平结构则整包即 source。"""
    inner = envelope.get("raw_data")
    if isinstance(inner, dict) and inner:
        return inner
    return envelope


def _safe_sub(d: dict | None, key: str) -> dict:
    x = (d or {}).get(key)
    return x if isinstance(x, dict) else {}


def _first_non_none(*values):
    """依次取第一个非 None 的值（保留 0 / False 等合法值）。"""
    for x in values:
        if x is not None:
            return x
    return None


def _extract_market_row(date_str: str, envelope: dict) -> dict:
    """从 post-market YAML（信封或扁平）提取 daily_market 行；raw_data 列存完整信封。"""
    source = _post_market_collector_source(envelope)
    indices = _safe_sub(source, "indices")
    vol = _safe_sub(source, "total_volume")
    breadth = _safe_sub(source, "breadth")
    mb = _safe_sub(source, "market_breadth")
    if not mb:
        mb = _safe_sub(envelope, "market_breadth")
    limit_up = _safe_sub(source, "limit_up")
    limit_down = _safe_sub(source, "limit_down")
    emotion = _safe_sub(source, "emotion")
    if not emotion:
        emotion = _safe_sub(envelope, "emotion")
    style = source.get("style_analysis") or source.get("style") or {}
    if not isinstance(style, dict):
        style = {}
    if not style:
        style = envelope.get("style_analysis") or envelope.get("style") or {}
        if not isinstance(style, dict):
            style = {}
    capital = _safe_sub(source, "capital_flow")
    if not capital:
        capital = _safe_sub(source, "capital")
    if not capital:
        capital = _safe_sub(envelope, "capital_flow") or _safe_sub(envelope, "capital")
    margin = _safe_sub(source, "margin_data")
    ma_sh = _safe_sub(_safe_sub(source, "moving_averages"), "shanghai")
    ma_all = source.get("moving_averages") if isinstance(source.get("moving_averages"), dict) else {}

    def _idx_ohlc_pct(nest: str, legacy_close: str, legacy_pct: str):
        block = indices.get(nest)
        if isinstance(block, dict) and "error" not in block:
            return (
                block.get("open"),
                block.get("high"),
                block.get("low"),
                block.get("close"),
                block.get("change_pct"),
            )
        return None, None, None, indices.get(legacy_close), indices.get(legacy_pct)

    sh_o, sh_h, sh_l, sh_c, sh_p = _idx_ohlc_pct("shanghai", "sh_close", "sh_change_pct")
    sz_o, sz_h, sz_l, sz_c, sz_p = _idx_ohlc_pct("shenzhen", "sz_close", "sz_change_pct")

    total_amount = source.get("total_amount")
    if total_amount is None and isinstance(source.get("total_volume"), (int, float)):
        total_amount = source.get("total_volume")
    if total_amount is None:
        total_amount = vol.get("total_billion")
    if total_amount is None:
        total_amount = envelope.get("total_amount")

    advance = _first_non_none(
        breadth.get("advance"),
        mb.get("advance_count"),
        mb.get("up_count"),
    )
    decline = _first_non_none(
        breadth.get("decline"),
        mb.get("decline_count"),
        mb.get("down_count"),
    )

    lu_bad = "error" in limit_up
    ld_bad = "error" in limit_down

    limit_up_count = None if lu_bad else _first_non_none(limit_up.get("count_ex_st"), limit_up.get("count"))
    if limit_up_count is None:
        limit_up_count = emotion.get("limit_up_count")

    limit_down_count = None if ld_bad else _first_non_none(limit_down.get("count_ex_st"), limit_down.get("count"))
    if limit_down_count is None and limit_down.get("_source") != "tushare:daily+stk_limit":
        limit_down_count = emotion.get("limit_down_count")

    if "broken_board_pool" in source:
        # 逐股池已声明新口径：非ST分母未核齐时保留空值，禁止借用情绪栏/含ST百分比。
        seal_rate = None if lu_bad else limit_up.get("seal_rate_pct_ex_st")
        broken_rate = None if lu_bad else limit_up.get("broken_rate_pct_ex_st")
    else:
        seal_rate = None if lu_bad else _first_non_none(limit_up.get("seal_rate_pct_ex_st"), limit_up.get("seal_rate_pct"))
        if seal_rate is None:
            seal_rate = emotion.get("seal_rate")
        broken_rate = None if lu_bad else _first_non_none(limit_up.get("broken_rate_pct_ex_st"), limit_up.get("broken_rate_pct"))
        if broken_rate is None:
            broken_rate = emotion.get("broken_rate")

    highest_board = None if lu_bad else _first_non_none(limit_up.get("highest_board_ex_st"), limit_up.get("highest_board"))
    if highest_board is None:
        highest_board = emotion.get("highest_board")

    ladder = None if lu_bad else _first_non_none(limit_up.get("board_ladder_ex_st"), limit_up.get("board_ladder"))
    if isinstance(ladder, dict) and ladder:
        continuous_board_counts = json.dumps(ladder, ensure_ascii=False)
    elif isinstance(ladder, dict):
        continuous_board_counts = "{}"
    else:
        continuous_board_counts = emotion.get("continuous_board_counts")

    sf = source.get("style_factors") if isinstance(source.get("style_factors"), dict) else {}
    snap = sf.get("premium_snapshot") if isinstance(sf.get("premium_snapshot"), dict) else {}

    def _snap_premium_med(*keys: str):
        for k in keys:
            g = snap.get(k)
            if isinstance(g, dict) and g.get("premium_median") is not None:
                return g.get("premium_median")
        return None

    # 各列只对应同口径快照键，避免 10/20/30cm 混用；缺省时再读 YAML style 显式字段
    premium_10cm = _snap_premium_med("first_board_10cm")
    premium_20cm = _snap_premium_med("first_board_20cm")
    premium_30cm = _snap_premium_med("first_board_30cm")
    premium_second_board = _snap_premium_med("second_board")
    if premium_10cm is None:
        premium_10cm = style.get("premium_10cm")
    if premium_20cm is None:
        premium_20cm = style.get("premium_20cm")
    if premium_30cm is None:
        premium_30cm = style.get("premium_30cm")
    if premium_second_board is None:
        premium_second_board = style.get("premium_second_board")

    # 容量票（全市场成交额前10）/ 一字首开溢价中位：仅快照来源，无 legacy YAML 标量列
    # 口径断点：yizi_first_open 自 2026-07-27（H 修复）起 = T-1 一字连板且 T 日真实打开
    # （high>low）；此前含 T 日继续一字的票（以涨停价计溢价）。premium_first_open 序列
    # 跨该日不可直接比较，历史值是否按新口径回填由用户决策，未回填前保持原值。
    premium_capacity = _snap_premium_med("capacity_top10")
    premium_first_open = _snap_premium_med("yizi_first_open")

    # 北向净额已下线（口径存疑）：无论采集结果/capital_flow 是否带值，都不落 daily_market。
    # 沪深交易所 2024-08-16 起停更北向每日净流入，tushare north_money 口径存疑，不当事实存储。
    northbound_net = None

    margin_balance = margin.get("total_rzrqye_yi")
    if margin_balance is None:
        margin_balance = margin.get("total_rzye_yi")
    if margin_balance is None:
        margin_balance = capital.get("margin_balance")

    market_breadth_out = breadth if breadth else (mb if mb else None)

    def _above_ma5w(key: str):
        sub = ma_all.get(key)
        return sub.get("above_ma5w") if isinstance(sub, dict) else None

    def _json_col(key: str):
        v = source.get(key)
        if v is None:
            return None
        if isinstance(v, (list, dict)):
            return json.dumps(v, ensure_ascii=False)
        return v

    return {
        "date": date_str,
        "sh_index_open": sh_o,
        "sh_index_high": sh_h,
        "sh_index_low": sh_l,
        "sh_index_close": sh_c,
        "sh_index_change_pct": sh_p,
        "sz_index_open": sz_o,
        "sz_index_high": sz_h,
        "sz_index_low": sz_l,
        "sz_index_close": sz_c,
        "sz_index_change_pct": sz_p,
        "total_amount": total_amount,
        "advance_count": advance,
        "decline_count": decline,
        "sh_above_ma5w": ma_sh.get("above_ma5w"),
        "sz_above_ma5w": _above_ma5w("shenzhen"),
        "chinext_above_ma5w": _above_ma5w("chinext"),
        "star50_above_ma5w": _above_ma5w("star50"),
        "avg_price_above_ma5w": _first_non_none(
            _above_ma5w("avg_price"),
            _above_ma5w("equally_weighted"),
        ),
        "limit_up_count": limit_up_count,
        "limit_down_count": limit_down_count,
        "seal_rate": seal_rate,
        "broken_rate": broken_rate,
        "highest_board": highest_board,
        "continuous_board_counts": continuous_board_counts,
        "premium_10cm": premium_10cm,
        "premium_20cm": premium_20cm,
        "premium_30cm": premium_30cm,
        "premium_second_board": premium_second_board,
        "premium_capacity": premium_capacity,
        "premium_first_open": premium_first_open,
        "northbound_net": northbound_net,
        "margin_balance": margin_balance,
        "market_breadth": market_breadth_out,
        "raw_data": envelope,
        "node_signals": _json_col("node_signals"),
        "top_volume_stocks": _json_col("top_volume_stocks"),
        "etf_flow": _json_col("etf_flow"),
        "hk_indices": _json_col("hk_indices"),
    }


_RECONCILE_FIELDS = ("sh_index_close", "total_amount", "limit_up_count")


def _valid_market_number(value) -> bool:
    return value is None or (type(value) in (int, float) and math.isfinite(value))


def _checked_market_values(day: str, envelope: dict) -> dict:
    _check_market_envelope(day, envelope)
    values = _extract_market_row(day, envelope)
    for key in _RECONCILE_FIELDS:
        if not _valid_market_number(values[key]):
            raise ValueError("盘后对账字段不是有限数值")
    return values


def reconcile_daily_market(db_path: str | Path | None = None,
                           daily_dir: Path | None = None) -> list[dict]:
    """只读核对两侧日期、归档、关键列和次日反馈，坏档不阻断其他日期。"""
    import yaml

    from services.post_feedback import FEEDBACK_KEYS, checked_blocks
    from utils.post_archive import read_archive
    from . import queries as Q

    base = daily_dir or PROJECT_ROOT / "daily"
    archives = {}
    if base.exists():
        for folder in base.iterdir():
            path = folder / "post-market.yaml"
            try:
                path.stat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                # 探测时无权访问等价于该日无法读取，不能当成没有归档。
                path = None
            archives[folder.name] = path

    diffs = []
    with closing(get_readonly_connection(db_path)) as conn:
        conn.execute("BEGIN")
        days = set(archives)
        for row in conn.execute("SELECT date FROM daily_market"):
            if isinstance(row["date"], str):
                days.add(row["date"])
            else:
                diffs.append({"issue": "invalid_date"})
        if not days and not diffs:
            return [{"issue": "no_records"}]

        for date_str in sorted(days):
            try:
                _check_market_day(date_str)
            except ValueError:
                diffs.append({"issue": "invalid_date"})
                continue
            if date_str not in archives:
                diffs.append({"date": date_str, "issue": "missing_in_yaml"})
                continue
            try:
                path = archives[date_str]
                if path is None or not path.is_file():
                    raise ValueError("盘后归档不是普通文件")
                try:
                    yaml_data = read_archive(path)
                except (LookupError, AttributeError) as exc:
                    # PyYAML 的显式标量构造器可能直接抛出内置异常。
                    raise ValueError("盘后归档标量错误") from exc
                yaml_row = _checked_market_values(date_str, yaml_data)
            except (OSError, yaml.YAMLError, TypeError, ValueError, OverflowError, RecursionError):
                diffs.append({"date": date_str, "issue": "invalid_yaml"})
                continue
            db_row = Q.get_daily_market(conn, date_str)
            if not db_row:
                diffs.append({"date": date_str, "issue": "missing_in_db"})
                continue
            try:
                db_envelope = parse_post_market_envelope(db_row.get("raw_data"))
                raw_row = _checked_market_values(date_str, db_envelope)
            except (TypeError, ValueError, OverflowError, RecursionError):
                diffs.append({"date": date_str, "issue": "invalid_db_envelope"})
                continue

            yaml_blocks, yaml_outcome = checked_blocks(conn, yaml_data, date_str)
            db_blocks, db_outcome = checked_blocks(conn, db_envelope, date_str)
            for key in FEEDBACK_KEYS:
                if key not in yaml_data and key not in db_envelope:
                    continue
                if key not in yaml_blocks or key not in db_blocks or yaml_blocks[key] != db_blocks[key]:
                    diffs.append({"date": date_str, "field": key, "issue": "feedback_mismatch",
                                  "yaml_outcome": yaml_outcome if key in yaml_blocks else None,
                                  "db_outcome": db_outcome if key in db_blocks else None})
            for key in _RECONCILE_FIELDS:
                yaml_val, raw_val, db_val = yaml_row[key], raw_row[key], db_row.get(key)
                # 两份信封均未提供该指标时，保留独立补充的数据库列。
                if yaml_val is None and raw_val is None:
                    continue
                if not _valid_market_number(db_val):
                    diffs.append({"date": date_str, "field": key, "issue": "invalid_db_value"})
                elif yaml_val != db_val or yaml_val != raw_val:
                    diffs.append({"date": date_str, "field": key, "yaml": yaml_val,
                                  "db": db_val, "db_raw": raw_val})

    return diffs
