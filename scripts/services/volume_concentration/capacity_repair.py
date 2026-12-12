"""从已核验的日线与复权因子归档补算已有成交榜快照。"""
from __future__ import annotations

from collections import defaultdict
import csv
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import io
from pathlib import Path

from providers.base import DataResult

from . import capacity_trend as ct, repo


class _ArchivedBars:
    def __init__(self, archive_path, open_days, identities):
        content = Path(archive_path).read_bytes()
        self.digest = sha256(content).hexdigest()
        self.rows = defaultdict(list)
        reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
        if reader.fieldnames != ["ts_code", "trade_date", "close", "adj_factor"]:
            raise ValueError("行情归档须包含 ts_code,trade_date,close,adj_factor")
        seen = set()
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise ValueError("行情归档有列数不一致的记录")
            code = ct._stock_identity(row["ts_code"])
            day = row["trade_date"]
            if code != row["ts_code"] or code not in identities or day not in open_days or (code, day) in seen:
                raise ValueError(f"行情归档存在错票、错日或重复: {code} {day}")
            seen.add((code, day))
            self.rows[code].append(dict(ts_code=code, trade_date=day,
                                        close=ct._positive(row["close"]),
                                        adj_factor=ct._positive(row["adj_factor"])))
        for rows in self.rows.values():
            rows.sort(key=lambda row: row["trade_date"])

    def call(self, method, code, start, end):
        field = {"get_stock_daily_range": "close", "get_stock_adj_factor_range": "adj_factor"}[method]
        rows = [dict(ts_code=row["ts_code"], trade_date=row["trade_date"], **{field: row[field]})
                for row in self.rows[ct._stock_identity(code)] if start <= row["trade_date"] <= end]
        return DataResult(rows, source="archive:capacity-repair")


def repair(conn, target_date, archive_path, *, input_by, persist):
    if not isinstance(input_by, str) or not input_by.strip():
        raise ValueError("input_by 必须是非空请求者")
    end = date.fromisoformat(target_date)
    if end.isoformat() != target_date:
        raise ValueError("目标日须为 YYYY-MM-DD")
    started = datetime.now(timezone.utc)
    record = repo.get_concentration(conn, target_date)
    if record is None or len(record["stocks"]) != 20:
        raise ValueError("目标日缺少原成交榜 Top20 快照")
    codes = [ct._stock_identity(row["code"]) for row in record["stocks"]]
    if len(set(codes)) != 20:
        raise ValueError("原成交榜证券身份重复")
    previous = ct.from_record(record, target_date)
    if (previous["status"] in {"complete", "fallback_preserved"}
            and [row.get("code") for row in previous["rows"]] ==
            [row["code"] for row in record["stocks"]]):
        return previous

    start = end - timedelta(days=90)
    calendar = conn.execute(
        "SELECT date,is_open FROM trade_calendar WHERE exchange='SSE' AND date BETWEEN ? AND ? ORDER BY date",
        (start.isoformat(), target_date),
    ).fetchall()
    expected = [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]
    if [row[0] for row in calendar] != expected or any(row[1] not in (0, 1) for row in calendar):
        raise ValueError("归档窗口 SSE 日历不完整")
    open_days = {row[0] for row in calendar if row[1] == 1}
    if target_date not in open_days:
        raise ValueError("目标日不是 SSE 开放日")
    archive = _ArchivedBars(archive_path, open_days, set(codes))
    block = ct.collect(archive, record["stocks"], target_date)
    if block["status"] != "complete":
        missing = [f"{row['code']} {row.get('reason', '')}" for row in block["rows"]
                   if row["status"] != "complete"]
        raise ValueError("归档未能补齐 20 只: " + "；".join(missing))
    ct._validate_block(block, target_date)
    block["audit"] = dict(input_by=input_by.strip(), started_at=started.isoformat(),
                          collected_at=datetime.now(timezone.utc).isoformat(),
                          archive_path=str(Path(archive_path).resolve()), archive_sha256=archive.digest)
    if previous["status"] != "not_computed":
        block["previous_capacity"] = previous
    if persist:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if repo.get_concentration(conn, target_date) != record:
                raise ValueError("目标快照已被其他任务更新，请重新核验")
            source = {**(record.get("source") or {}), ct.KEY: block}
            repo.update_source(conn, target_date, source)
    return block
