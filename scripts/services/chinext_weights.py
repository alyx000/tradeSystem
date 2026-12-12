"""创业板指月度权重与当日披露。归档源文件，按事实日和取得时点查询。"""
from __future__ import annotations

import calendar as month_calendar
import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import struct
import tempfile
import time
import warnings
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from itertools import groupby
from pathlib import Path
from xml.etree.ElementTree import ParseError
from urllib.parse import parse_qs, urlsplit
from zipfile import BadZipFile
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from xlrd.biffh import XLRDError
from xlrd.compdoc import CompDocError
from dotenv import load_dotenv

from db.connection import get_readonly_connection
from providers.tushare_transport import TushareMirrorClient
from utils.network_env import without_standard_http_proxy
from utils.post_archive import archive_lock, atomic_text

INDEX = "399006.SZ"
TZ = ZoneInfo("Asia/Shanghai")
ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = ROOT / "data" / "reports" / "chinext-weights"
CNI = "https://www.cnindex.com.cn/sample-detail"
SOURCES = {
    "cni_monthly": CNI + "/download-history?indexcode=399006",
    "cni_current": CNI + "/download?indexcode=399006",
    "tushare": "Tushare index_weight",
}
SOURCE_PRIORITY = {"cni_monthly": 3, "tushare": 2, "cni_current": 1}
LAUNCH = date(2010, 6, 1)
FIXED_COUNT_FROM = date(2010, 8, 20)
INITIAL_MONTH_END_COUNTS = {date(2010, 6, 30): 86, date(2010, 7, 30): 93}
TS_FIELDS = ("index_code", "con_code", "trade_date", "weight")
XLS_MAGIC = bytes.fromhex("D0CF11E0A1B11AE1")


def now():
    return datetime.now(TZ)


def period(value):
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", value):
        raise ValueError("月份须为 YYYY-MM")
    return date.fromisoformat(value + "-01")


def month_end(first):
    return first.replace(day=month_calendar.monthrange(first.year, first.month)[1])


def month_range(start, end):
    first, last = period(start), period(end)
    if first < LAUNCH or first > last:
        raise ValueError("月份区间超出指数历史或起止倒置")
    while first <= last:
        yield first.strftime("%Y-%m")
        first = month_end(first) + timedelta(days=1)


def weight(value):
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("权重不是有效的百分数") from None
    if not number.is_finite() or not 0 <= number <= 100:
        raise ValueError("权重超出百分数范围")
    return number


def snapshot(day, rows, source):
    # 发布初期逐步纳入样本；两个早期月末的对照资料见 docs/chinext-weights.md。
    sessions = verified_sessions(day.replace(day=1))
    if (sessions is not None and day.isoformat() not in sessions) or (sessions is None and day.weekday() >= 5):
        raise ValueError(f"{day} 不是交易日")
    expected = 100 if day >= FIXED_COUNT_FROM else INITIAL_MONTH_END_COUNTS.get(day)
    if day < LAUNCH or not 1 <= len(rows) <= 100 or (expected is not None and len(rows) != expected):
        raise ValueError(f"{day} 成分数量不符，取得 {len(rows)} 只")
    if len({r["code"] for r in rows}) != len(rows):
        raise ValueError(f"{day} 成分代码重复")
    values = [r["weight_pct"] for r in rows if r["weight_pct"] is not None]
    total = sum(values, Decimal(0))
    full = len(values) == len(rows)
    # 按公开表的两位小数，N 个权重四舍五入合计最大误差 N × 0.005 个百分点。
    tolerance = Decimal("0.005") * len(values)
    if total > 100 + tolerance or (full and abs(total - 100) > tolerance):
        raise ValueError(f"{day} 披露权重合计 {total}% 与覆盖不符")
    if not full and source != "cni_current":
        raise ValueError(f"{day} 月度全表有缺失权重")
    members = sorted(rows, key=lambda row: row["code"])
    for member in members:
        if member["weight_pct"] is not None:
            member["weight_pct"] = float(member["weight_pct"])
    return dict(index_code=INDEX, fact_date=day.isoformat(), member_count=len(rows),
                members_complete=expected is not None, weight_count=len(values), weights_complete=full and expected is not None,
                weight_sum_pct=float(total) if values else None, members=members)


def _cni_table(body, source):
    if source not in ("cni_monthly", "cni_current"):
        raise ValueError("未知国证报表")
    if not body.startswith((XLS_MAGIC, b"PK")):
        raise ValueError("国证响应不是 Excel 原表")
    engine = "xlrd" if body.startswith(XLS_MAGIC) else "openpyxl"
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Workbook contains no default style.*", category=UserWarning)
        with pd.ExcelFile(io.BytesIO(body), engine=engine) as excel:
            title = r"399006_cons" if source == "cni_monthly" else r"399006_cons_\d{4}-\d{2}-\d{2}"
            if len(excel.sheet_names) != 1 or not re.fullmatch(title, excel.sheet_names[0], re.IGNORECASE):
                raise ValueError("国证工作表的指数或披露类型不符")
            return excel.parse(dtype=str, keep_default_na=False, header=None)


def parse_cni(body, source):
    try:
        frame = _cni_table(body, source)
    except (BadZipFile, XLRDError, CompDocError, struct.error, ParseError, EOFError, IndexError, AssertionError) as exc:
        raise ValueError("国证 Excel 文件损坏或截断") from exc
    if frame.empty:
        raise ValueError("国证原表无表头")
    header = [str(value).strip().replace("（", "(").replace("）", ")") for value in frame.iloc[0]]
    needed = ["日期", "样本代码", "样本简称", "所属行业", "权重(%)"]
    if any(header.count(key) != 1 for key in needed):
        raise ValueError("国证样本列或百分数单位不匹配")
    cols = [header.index(key) for key in needed]
    groups = defaultdict(list)
    for values in frame.iloc[1:, cols].itertuples(index=False, name=None):
        day, code, name, industry, value = [str(v).strip() for v in values]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or not re.fullmatch(r"30\d{4}", code) or not name:
            raise ValueError("国证日期、成分代码或简称无效")
        number = None if value in ("", "--", "—") else weight(value)
        groups[date.fromisoformat(day)].append(dict(code=code+".SZ", name=name, industry=industry or None,
                                                    weight_pct=number))
    if not groups:
        raise ValueError("国证未返回任何成分")
    return [snapshot(day, rows, source) for day, rows in sorted(groups.items())]


def parse_ts(records, month):
    groups = defaultdict(list)
    for item in records:
        code, key = str(item["con_code"]), str(item["trade_date"])
        if (item["index_code"] != INDEX or not re.fullmatch(r"30\d{4}\.SZ", code)
                or not re.fullmatch(r"\d{8}", key)):
            raise ValueError("Tushare 指数、成分代码或事实日无效")
        day = datetime.strptime(key, "%Y%m%d").date()
        if day.strftime("%Y-%m") != month:
            raise ValueError("Tushare 返回其他月份")
        groups[day].append(dict(code=code, name=None, industry=None, weight_pct=weight(item["weight"])))
    return [snapshot(day, rows, "tushare") for day, rows in sorted(groups.items())]


def record_time(instant):
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("取得时间必须含时区")
    return instant.isoformat()


def json_text(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n"


def checksum(record):
    return hashlib.sha256(json_text(record).encode()).hexdigest()


def archive_at(path):
    archive = json.loads(path.read_text())
    versions = archive["versions"]
    if not isinstance(versions, list) or not versions:
        raise ValueError("成分归档版本缺失")
    for row in versions:
        content = {k: v for k, v in row.items() if k != "revision_sha256"}
        if (row.get("fact_date") != path.stem or row.get("index_code") != INDEX
                or row.get("revision_sha256") != checksum(content)):
            raise ValueError(f"{path.stem} 成分归档校验失败")
    ids = {r["revision_sha256"] for r in versions}
    for item in archive.get("observations", []):
        if (item["version"] not in ids or item.get("observation_sha256")
                != checksum({k: v for k, v in item.items() if k != "observation_sha256"})):
            raise ValueError(f"{path.stem} 取得回执校验失败")
    return archive


def timeline(archive, known_by=None):
    versions = {r["revision_sha256"]: r for r in archive["versions"]}
    events = list(versions.values())
    for item in archive.get("observations", []):
        extra = {k: v for k, v in item.items() if k not in ("version", "observation_sha256")}
        events.append({**versions[item["version"]], **extra})
    current = {}
    changes = []
    for row in sorted(events, key=lambda r: datetime.fromisoformat(r["obtained_at"])):
        if known_by is not None and datetime.fromisoformat(row["obtained_at"]) > known_by:
            break
        source, version = row["source"], row["revision_sha256"]
        if source not in current or current[source]["revision_sha256"] != version:
            current[source] = dict(row)
            changes.append(current[source])
        observed = {k: row[k] for k in (
            "obtained_at", "raw_path", "raw_sha256", "input_by", "acquisition", "request_url") if k in row}
        current[source]["last_observation"] = observed
        current[source].setdefault("_observations", []).append(observed)
    return changes


class RawFileError(ValueError):
    """合法快照仍在，但关联的原件需要重新获取。"""


def verify_raw(root, row):
    path = root / row["raw_path"]
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != row["raw_sha256"]:
        raise RawFileError(f"{row['fact_date']} 成分原件缺失或哈希不符")


def usable_evidence(root, row):
    result = {key: value for key, value in row.items() if key != "_observations"}
    for evidence in row["_observations"]:
        try:
            verify_raw(root, dict(fact_date=row["fact_date"], **evidence))
        except RawFileError:
            continue
        return {**result, **evidence, "first_observed_at": row["obtained_at"]}
    raise RawFileError(f"{row['fact_date']} 可用版本的原件缺失或哈希不符")


def save_raw(root, body, extension):
    digest = hashlib.sha256(body).hexdigest()
    path = root / "raw" / (digest + "." + extension)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
            tmp = Path(out.name)
            try:
                out.write(body)
                out.flush()
                os.fsync(out.fileno())
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("原始文件哈希不符")
    return digest, str(path.relative_to(root))


def persist(root, groups, body, extension, source, actor, obtained, cutoff, acquisition, request_url=None):
    stamp = record_time(obtained)
    if not actor.strip() or not groups:
        raise ValueError("请求者或快照缺失")
    if any(date.fromisoformat(g["fact_date"]) > min(cutoff, obtained.astimezone(TZ).date()) for g in groups):
        raise ValueError("来源事实日晚于观察截止日")
    digest, raw = save_raw(root, body, extension)
    results = []
    for group in groups:
        path = root / "snapshots" / (group["fact_date"] + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        with archive_lock(path):
            archive = archive_at(path) if path.exists() else {"versions": []}
            revisions = archive["versions"]
            evidence = dict(obtained_at=stamp, input_by=actor.strip(), raw_sha256=digest, raw_path=raw,
                            source_url=SOURCES[source], acquisition=acquisition, request_url=request_url)
            previous = next((r for r in revisions if r["source"] == source and r["members"] == group["members"]), None)
            if previous:
                # 同值仅追加轻量取得回执。慢请求晚落盘后仍能按真实取得顺序重建 A→B→A。
                repeat = dict(version=previous["revision_sha256"], **evidence)
                repeat["observation_sha256"] = checksum(repeat)
                if (any(previous.get(k) != v for k, v in evidence.items())
                        and repeat not in archive.setdefault("observations", [])):
                    archive["observations"].append(repeat)
                    atomic_text(path, json_text(archive))
                results.append({**previous, **evidence})
                continue
            revision = dict(**group, source=source, published_at=None, **evidence)
            revision["revision_sha256"] = checksum(revision)
            revisions.append(revision)
            atomic_text(path, json_text(archive))
            results.append(revision)
    return results


def ingest_file(root, body, source, actor, obtained, cutoff=None, *, acquisition="file_import", request_url=None):
    if request_url:
        url = urlsplit(request_url)
        params = parse_qs(url.query, keep_blank_values=True)
        origin = ("https", "www.cnindex.com.cn", urlsplit(SOURCES[source]).path)
        if ((url.scheme, url.netloc, url.path) != origin or url.fragment
                or params.get("indexcode") != ["399006"] or set(params) - {"indexcode", "dateStr"}):
            raise ValueError("来源地址须为该国证指数原表端点")
        if "dateStr" in params:
            if len(params["dateStr"]) != 1:
                raise ValueError("国证报表来源月份无效")
            period(params["dateStr"][0])
    return persist(root, parse_cni(body, source), body, "xls" if body.startswith(XLS_MAGIC) else "xlsx",
                   source, actor, obtained, cutoff or obtained.astimezone(TZ).date(), acquisition, request_url)


def eligible(root, as_of, known_by=None, lower=None):
    if known_by is not None:
        record_time(known_by)
    pattern = "????-??-??.json"
    if lower and as_of.strftime("%Y-%m") == lower.strftime("%Y-%m"):
        pattern = as_of.strftime("%Y-%m") + "-??.json"
    for path in sorted((root / "snapshots").glob(pattern), reverse=True):
        day = date.fromisoformat(path.stem)
        if day > as_of:
            continue
        if lower and day < lower:
            break
        latest = {r["source"]: r for r in timeline(archive_at(path), known_by)}
        yield from latest.values()


def lookup(root, as_of, view="weights", known_by=None, lower=None):
    flag = {"weights": "weights_complete", "members": "members_complete",
            "monthly": "weights_complete", "disclosed": None}[view]
    priority = SOURCE_PRIORITY if view in ("weights", "monthly") else {"cni_monthly": 3, "cni_current": 2, "tushare": 1}
    for day, rows in groupby(eligible(root, as_of, known_by, lower), key=lambda row: row["fact_date"]):
        candidates = [r for r in rows if (not flag or r[flag]) and (view != "monthly" or r["source"] != "cni_current")]
        if not candidates:
            continue
        sessions = verified_sessions(date.fromisoformat(day).replace(day=1))
        if sessions is not None and day not in sessions:
            continue
        for row in sorted(candidates, key=lambda r: priority[r["source"]], reverse=True):
            try:
                best = usable_evidence(root, row)
            except RawFileError:
                continue
            return dict(best, fact_calendar_status="verified_open" if sessions is not None else "source_date_only")
        raise RawFileError(f"{day} 所有符合条件的原件缺失或哈希不符")
    return None


def verified_sessions(first, connect=None):
    end = month_end(first)
    try:
        with closing((connect or get_readonly_connection)()) as conn:
            rows = conn.execute("SELECT date,is_open FROM trade_calendar "
                                "WHERE exchange='SSE' AND date BETWEEN ? AND ? ORDER BY date",
                                (first.isoformat(), end.isoformat())).fetchall()
    except sqlite3.Error:
        return None
    expected = [(first + timedelta(days=i)).isoformat() for i in range(end.day)]
    if [r[0] for r in rows] != expected or any(r[1] not in (0, 1) for r in rows):
        return None
    return {r[0] for r in rows if r[1]}


def month_snapshot(root, month, cutoff):
    first = period(month)
    try:
        row = lookup(root, min(month_end(first), cutoff), "monthly", lower=first)
    except RawFileError:
        return None
    if row is None:
        return None
    sessions = verified_sessions(first)
    if sessions is not None:
        return row if row["fact_date"] == max(sessions, default=None) else None
    if row["fact_date"] == month_end(first).isoformat():
        return row
    receipt = root / "completed-requests" / (month + ".json")
    if receipt.exists():
        completed = json.loads(receipt.read_text())
        if (row["source"] == "tushare" and row["raw_sha256"] == completed["raw_sha256"]
                and row["fact_date"] == completed["fact_date"]):
            return row
    return None


def fetch_cni(source):
    with without_standard_http_proxy():
        response = requests.get(SOURCES[source], timeout=(4, 15))
        response.raise_for_status()
        return response.content


def fetch_ts(month):
    load_dotenv(ROOT / "scripts" / ".env", override=False)
    token = os.getenv("TUSHARE_TOKEN")
    if not token:
        raise ConnectionError("缺少 Tushare 凭据")
    time.sleep(0.35)
    first = period(month)
    with without_standard_http_proxy():
        df = TushareMirrorClient(token.strip(), timeout=12).query(
            "index_weight", fields=",".join(TS_FIELDS), index_code=INDEX,
            start_date=first.strftime("%Y%m%d"), end_date=month_end(first).strftime("%Y%m%d"))
    return df.to_dict("records")


def summary(row):
    return {key: row[key] for key in ("fact_date", "member_count", "weight_count", "weight_sum_pct",
                                     "weights_complete", "source", "obtained_at", "raw_path")}


def failure(exc):
    # 上游异常可能带 URL、请求体或凭据，未知外部错误仅记录类型。
    if isinstance(exc, (requests.RequestException, ConnectionError, OSError, RuntimeError)):
        return type(exc).__name__
    return str(exc)[:180] if isinstance(exc, ValueError) else type(exc).__name__


SOURCE_ERRORS = (ValueError, OSError, RuntimeError, KeyError, BadZipFile, requests.RequestException)


def collect_months(root, months, actor, fetch, clock, cutoff, refresh=False):
    if not actor.strip():
        raise ValueError("缺少请求者")
    details = {}
    unavailable = False
    for month in months:
        cached = month_snapshot(root, month, cutoff)
        if cached and not refresh:
            details[month] = dict(status="cached", fact_date=cached["fact_date"])
            continue
        if unavailable:
            details[month] = dict(status="not_attempted", reason="上游连接不可用")
            continue
        try:
            rows = fetch(month)
            obtained = clock()
            groups = parse_ts(rows, month)
            if groups:
                raw = io.StringIO()
                writer = csv.DictWriter(raw, fieldnames=TS_FIELDS, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(rows)
                stored = persist(root, groups, raw.getvalue().encode(), "csv", "tushare", actor, obtained, cutoff,
                                 "provider_query")
                details[month] = dict(status="collected", snapshots=[summary(r) for r in stored])
                end = month_end(period(month))
                latest = max(stored, key=lambda r: r["fact_date"])
                if latest["weights_complete"] and obtained.astimezone(TZ).date() > end and cutoff >= end:
                    proof = dict(month=month, fact_date=latest["fact_date"], obtained_at=obtained.isoformat(),
                                 source="tushare", raw_sha256=latest["raw_sha256"], input_by=actor)
                    atomic_text(root / "completed-requests" / (month + ".json"), json_text(proof))
            else:
                details[month] = dict(status="no_disclosure")
        except SOURCE_ERRORS as exc:
            unavailable = isinstance(exc, (requests.ConnectionError, requests.Timeout, ConnectionError, RuntimeError))
            details[month] = dict(status="source_failed", reason=failure(exc))
        attempt = dict(index_code=INDEX, month=month, input_by=actor, attempted_at=clock().isoformat(), **details[month])
        atomic_text(root / "attempts" / (month + ".json"), json_text(attempt))
    missing = sorted(m for m in months if not month_snapshot(root, m, cutoff))
    degraded = any(d["status"] in ("source_failed", "not_attempted") for d in details.values())
    return dict(status="partial" if missing or degraded else "complete", months=details, missing_months=missing)


def backfill(root, start, end, actor, *, fetch=fetch_ts, clock=now, cutoff=None, refresh=False):
    cutoff = cutoff or clock().astimezone(TZ).date()
    months = list(month_range(start, end))
    if period(end) > cutoff:
        raise ValueError("不能补采未来月份")
    return collect_months(root, list(reversed(months)), actor, fetch, clock, cutoff, refresh)


def history_batch(root, before, cutoff):
    # 首先覆盖未试过的月份；已试月份按取得时间轮转，避免单个空月阻塞更早历史。
    previous = period(before) - timedelta(days=1)
    if previous < LAUNCH:
        return []
    pending = []
    for month in reversed(list(month_range("2010-06", previous.strftime("%Y-%m")))):
        if not month_snapshot(root, month, cutoff):
            attempt = root / "attempts" / (month + ".json")
            last = json.loads(attempt.read_text())["attempted_at"] if attempt.exists() else ""
            pending.append((last, month))
    pending.sort(key=lambda pair: pair[0])
    return [month for _, month in pending[:6]]


def disclosure(root, day, actor, *, clock=now, fetch=fetch_cni, connect=get_readonly_connection):
    """单查国证当期表。迟到的披露按实际取得时间保留，不启动月度或历史批次。"""
    from services.board_break_intraday.data import calendar
    instant = clock().astimezone(TZ)
    if not actor.strip() or day > instant.date():
        raise ValueError('请求者或日期无效')
    with closing(connect()) as conn:
        market = calendar(conn, day.isoformat())
    if not market['is_open'] or (day == instant.date() and instant.hour < 16):
        return dict(status='skipped', date=day.isoformat(), reason='休市或尚未收盘归档')
    source = 'cni_current'
    body = fetch(source)
    obtained = clock()
    rows = parse_cni(body, source)
    if len(rows) != 1:
        raise ValueError('当期表包含多个日期')
    fact = rows[0]['fact_date']
    if fact != day.isoformat():
        return dict(status='pending_disclosure' if fact < day.isoformat() else 'date_mismatch',
                    date=day.isoformat(), fact_date=fact, obtained_at=record_time(obtained))
    stored, = ingest_file(root, body, source, actor, obtained, cutoff=day,
                          acquisition='http_download', request_url=SOURCES[source])
    return dict(status='archived', date=day.isoformat(), snapshot=summary(stored),
                undisclosed_count=stored['member_count'] - stored['weight_count'])


def daily(root, day, actor, *, clock=now, fetch=fetch_cni, fetch_month=fetch_ts, connect=get_readonly_connection):
    from services.board_break_intraday.data import calendar
    instant = clock().astimezone(TZ)
    if not actor.strip() or day > instant.date():
        raise ValueError("请求者或日期无效")
    with closing(connect()) as conn:
        market = calendar(conn, day.isoformat())
    if not market["is_open"] or (day == instant.date() and instant.hour < 16):
        return dict(status="skipped", date=day.isoformat(), reason="休市或尚未收盘归档")
    first = day.replace(day=1)
    last_open = max(d for d, is_open in market["dates"].items() if is_open and d.startswith(day.strftime("%Y-%m")))
    target_month = (day if day.isoformat() == last_open else first - timedelta(days=1)).strftime("%Y-%m")
    streams = {}
    for source in ("cni_current", "cni_monthly"):
        try:
            body = fetch(source)
            stored = ingest_file(root, body, source, actor, clock(), cutoff=day,
                                 acquisition="http_download", request_url=SOURCES[source])
            streams[source] = [summary(row) for row in stored]
        except SOURCE_ERRORS as exc:
            streams[source] = {"error": failure(exc)}
    monthly = backfill(root, target_month, target_month, actor, fetch=fetch_month, clock=clock, cutoff=day)
    if monthly["months"][target_month]["status"] == "source_failed":
        history = dict(status="deferred", reason="月度来源失败，本轮暂缓历史补采")
    else:
        history = collect_months(root, history_batch(root, target_month, day), actor, fetch_month, clock, day)
    current = next((r for r in eligible(root, day, lower=day)
                    if r["source"] == "cni_current" and r["members_complete"]), None)
    try:
        timely = current is not None and bool(usable_evidence(root, current))
    except RawFileError:
        timely = False
    success = (timely and monthly["status"] == "complete" and history["status"] == "complete"
               and all(isinstance(item, list) for item in streams.values()))
    current_rows = streams["cni_current"]
    dates = [r["fact_date"] for r in current_rows] if isinstance(current_rows, list) else []
    disclosure_state = ("available" if timely else "pending_disclosure" if dates and max(dates) < day.isoformat()
                        else "unverified")
    return dict(status="complete" if success else "partial", disclosure_status=disclosure_state,
                date=day.isoformat(), members_for_date=timely, monthly_target=target_month,
                sources=streams, monthly=monthly, history=history)
