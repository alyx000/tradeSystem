"""仅在单股区间复权因子冲突时，用同一事实日的独立查询口径核验。"""
from __future__ import annotations

from contextlib import closing, nullcontext
from datetime import date, datetime, timezone
import hashlib
import json
import math
import re
import sqlite3
from threading import Lock
from time import monotonic
from zoneinfo import ZoneInfo

from db.connection import get_readonly_connection
from providers.raw_payload_meta import verify_meta_matches_rows
from services.monthly_pattern import repository


def positive_factor(value):
    if isinstance(value, bool) or value is None:
        raise ValueError("复权因子缺失或非法")
    factor = float(value)
    if not math.isfinite(factor) or factor <= 0:
        raise ValueError("复权因子缺失或非法")
    return factor


def archived_factors(day, as_of, db_path=None):
    """仅用原生目标日因子，月线和收据都必须在请求末日收盘后当晚已可见。"""
    try:
        with closing(get_readonly_connection(db_path)) as conn:
            conn.execute("BEGIN")
            if day not in repository.existing_month_ends(conn, [day]):
                return {}
            # 两张表的 fetched_at 均为 SQLite UTC；按上海自然日检查可见性。
            rows = conn.execute("""
                SELECT b.stock_code, b.adj_factor
                FROM monthly_pattern_bars b
                JOIN monthly_pattern_bar_manifests m ON m.month_end = b.month_end
                WHERE b.month_end = ? AND b.source = 'tushare:monthly+adj_factor'
                  AND json_extract(m.source_meta_json, '$.factor_source') = 'tushare:adj_factor'
                  AND date(m.fetched_at, '+8 hours') BETWEEN b.month_end AND ?
                  AND b.fetched_at = m.fetched_at
                  AND NOT EXISTS (
                      SELECT 1 FROM json_each(m.source_meta_json, '$.code_alias_normalizations') a
                      WHERE b.stock_code IN (json_extract(a.value, '$.alias_code'),
                                             json_extract(a.value, '$.canonical_code'))
                  )
            """, (day, as_of))
            return {row["stock_code"]: positive_factor(row["adj_factor"]) for row in rows}
    except (sqlite3.Error, ValueError, TypeError, OverflowError):
        return {}


def interface_factors(day, as_of, db_path=None, *, allow_legacy=False, connection=None):
    """核验按交易日原样入库的独立回包。旧回执的取得时间为上海本地时间。"""
    try:
        # 月线回放使用本次内存快照，不能跨库借用其他日因子。
        with (closing(get_readonly_connection(db_path)) if connection is None else nullcontext(connection)) as conn:
            if allow_legacy:
                columns = {r[1] for r in conn.execute("PRAGMA table_info(raw_interface_payloads)")}
                # 兼容旧表结构，不允许现代回执因元数据损坏而走较宽松的旧校验。
                if columns and not ({"params_json", "source_meta_json"} & columns):
                    return _legacy_factors(conn, day, as_of)
            receipts = conn.execute("""
                SELECT id, payload_json, payload_hash, params_json, row_count, source_meta_json, inserted_at
                FROM raw_interface_payloads WHERE interface_name='adj_factor' AND provider='tushare:adj_factor'
                  AND stage='post_core' AND raw_table='raw_adj_factor' AND status='success'
                  AND target_date=? AND biz_date=?
            """, (day, day)).fetchall()
        if len(receipts) != 1:
            return {}, ""
        receipt, = receipts
        raw = receipt["payload_json"]
        digest = hashlib.sha256(raw.encode()).hexdigest()
        if digest != receipt["payload_hash"]:
            return {}, ""
        payload = json.loads(raw)
        meta = json.loads(receipt["source_meta_json"])
        compact = day.replace("-", "")
        params = {"trade_date": compact}
        zone = ZoneInfo("Asia/Shanghai")
        fetched = datetime.fromisoformat(meta["fetched_at"])
        fetched = fetched.replace(tzinfo=zone) if fetched.tzinfo is None else fetched.astimezone(zone)
        stored = datetime.fromisoformat(receipt["inserted_at"]).replace(tzinfo=timezone.utc).astimezone(zone)
        today = datetime.now(zone)
        # 区间接口没有提供历史运行钟点。历史评估日当天入库的回包不能证明当时已经可见。
        cutoff = today if as_of == today.date().isoformat() else datetime.fromisoformat(as_of).replace(tzinfo=zone)
        close = datetime.fromisoformat(day).replace(hour=15, tzinfo=zone)
        if min(fetched, stored) < close or max(fetched, stored) >= cutoff:
            return {}, ""
        rows = payload["rows"]
        if (not day <= fetched.date().isoformat() <= as_of or not day <= stored.date().isoformat() <= as_of
                or payload["biz_date"] != day or payload["interface_name"] != "adj_factor"
                or payload["provider"] != "tushare:adj_factor" or meta["source"] != payload["provider"]
                or json.loads(receipt["params_json"]) != params or payload["params"] != params
                or not isinstance(rows, list) or not rows or len(rows) != receipt["row_count"]
                or payload["summary"]["row_count"] != len(rows)
                or not verify_meta_matches_rows(meta, rows, receipt["payload_hash"])):
            return {}, ""
        if "query" in meta and (meta["query"]["snapshot_date"] != day or meta["query"]["request"] != params):
            return {}, ""
        values = {}
        for row in rows:
            code = row["ts_code"]
            if not re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", code) or row["trade_date"] != compact or code in values:
                return {}, ""
            values[code] = positive_factor(row["adj_factor"])
        origin = f"raw_interface_payloads#{receipt['id']}/sha256={digest}/fetched_at={fetched.isoformat()}"
        return values, origin
    except (sqlite3.Error, ValueError, TypeError, KeyError, OverflowError, AttributeError):
        return {}, ""


def _legacy_factors(conn, day, as_of):
    """旧盘中快照只认收盘后入库、扫描日之前可见的唯一回包。"""
    matches = conn.execute("""
        SELECT payload_json, payload_hash, row_count FROM raw_interface_payloads
        WHERE interface_name = 'adj_factor' AND provider = 'tushare:adj_factor'
          AND biz_date = ? AND target_date = ? AND raw_table = 'raw_adj_factor'
          AND stage = 'post_core' AND status = 'success' AND row_count > 0
          AND datetime(inserted_at, '+8 hours') >= (? || ' 15:00:00')
          AND date(inserted_at, '+8 hours') < ?
        LIMIT 2
    """, (day, day, day, as_of)).fetchall()
    if len(matches) != 1:
        return {}, ""
    payload, digest, count = matches[0]
    if hashlib.sha256(payload.encode("utf-8")).hexdigest() != digest:
        return {}, ""
    envelope = json.loads(payload)
    digits = day.replace("-", "")
    if (envelope["interface_name"] != "adj_factor" or envelope["provider"] != "tushare:adj_factor"
            or envelope["biz_date"] != day or envelope["params"] != {"trade_date": digits}
            or envelope["summary"]["row_count"] != count):
        return {}, ""
    rows = envelope["rows"]
    if not isinstance(rows, list) or len(rows) != count:
        return {}, ""
    values = {}
    for row in rows:
        identity = row["ts_code"]
        if (not re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", identity)
                or identity in values or row["trade_date"] != digits):
            return {}, ""
        values[identity] = positive_factor(row["adj_factor"])
    return values, "raw_interface_payloads/adj_factor"


def certified_bar_factors(day, as_of, db_path=None):
    """旧日线库按上海本地时间认证。仅取同批、收盘后且扫描前已可见的整日因子。"""
    try:
        with closing(get_readonly_connection(db_path)) as conn:
            conn.execute("BEGIN")
            manifests = conn.execute("""
                SELECT status, quote_count, factor_count, usable_count, certified_at
                FROM weekly_dip_bar_manifests WHERE trade_date=?
            """, (day,)).fetchall()
            if len(manifests) != 1:
                return {}, ""
            status, quotes, factors, usable, stamp = manifests[0]
            if status != "certified" or not (0 < usable == quotes <= factors):
                return {}, ""
            certified = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
            now = datetime.now(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None)
            cutoff = now if as_of == now.date().isoformat() else datetime.fromisoformat(as_of)
            if not datetime.fromisoformat(day).replace(hour=15) <= certified < min(now, cutoff):
                return {}, ""
            rows = conn.execute("""
                SELECT ts_code, adj_factor, updated_at
                FROM weekly_dip_daily_bars WHERE trade_date=?
            """, (day,)).fetchall()
        if len(rows) != usable:
            return {}, ""
        values = {}
        for code, value, updated in rows:
            if updated != stamp or code in values or not re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", code):
                return {}, ""
            values[code] = positive_factor(value)
        return values, f"weekly_dip_daily_bars/certified_at={stamp}/rows={usable}"
    except (sqlite3.Error, ValueError, TypeError, OverflowError):
        return {}, ""


class FactorDayEvidence:
    """同一 provider 的并发扫描共享核验结果；坏源与健康快照均有时限。"""

    def __init__(self):
        self.lock = Lock()
        self.days = {}

    def for_stock(self, provider, day, as_of, code, *, allow_daily_archive=False, archive_db_path=None):
        as_of = date.fromisoformat(as_of).isoformat()
        if provider._normalize_stock_concept_code(code) != code:
            raise ValueError("冲突证券身份无法核验")
        with self.lock:
            now = monotonic()
            self.days = {k: v for k, v in self.days.items() if v["until"] > now}
            key = (day, as_of, allow_daily_archive, str(archive_db_path) if allow_daily_archive and archive_db_path is not None else None)
            if key not in self.days:
                if len(self.days) >= 8:
                    raise ValueError("冲突日期已达批量核验上限")
                archive_args = (day, as_of, archive_db_path) if allow_daily_archive else (day, as_of)
                # 盘中指定库独立核验，不能从默认库借用另一份回包。
                native, origin = (interface_factors(*archive_args, allow_legacy=True)
                                  if allow_daily_archive else interface_factors(*archive_args))
                local = archived_factors(*archive_args)
                # 只补整日缺档，不用旧日线覆盖已有证据或绕过候选值精确匹配。
                if not native and not local:
                    native, origin = certified_bar_factors(*archive_args)
                self.days[key] = dict(until=now + 1800, local=local, native=native, origin=origin)
            evidence = self.days[key]
            archived = evidence["local"].get(code[:6])
            native = evidence["native"].get(code)
            if native is not None:
                if archived is not None and native != archived:
                    raise ValueError("同日两份归档的因子不一致")
                return native, evidence["origin"]
            if archived is not None:
                return archived, "monthly_pattern_bars/certified"
            if as_of != datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat():
                raise ValueError("历史扫描日当时没有可见的同日因子证据")
            if "batch" not in evidence:
                result = provider.get_adj_factor(day)
                # get_adj_factor 已逐页核对日期、唯一性与正因子，直到空页。
                evidence["batch"] = {
                    row["ts_code"]: positive_factor(row["adj_factor"]) for row in result.data
                } if result.success and result.source == "tushare:adj_factor" else {}
            if code not in evidence["batch"]:
                raise ValueError("同事实日无可核验的唯一因子")
            return evidence["batch"][code], "tushare:adj_factor/trade_date"
