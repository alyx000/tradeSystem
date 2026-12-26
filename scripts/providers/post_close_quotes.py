"""只复用指定定时进程在同一上海开放日取得且通过整表核验的 Tushare 日线。"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import stat
from contextlib import closing, suppress
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

from db.connection import get_readonly_connection
from providers.base import DataResult
from utils.market_coverage import check_exchanges

LOG = logging.getLogger(__name__)
JOBS = {"today-post", "trend-leader", "market-timing", "earnings-digest", "volume-watch"}
FILE = Path(__file__).resolve().parents[2] / "data/cache/post-close-daily.json"
TZ = ZoneInfo("Asia/Shanghai")
AGE = timedelta(minutes=60)
VERSION = "daily-v1:market-members-and-halts"
LIMIT = 8_000_000
INVALID = (OSError, KeyError, ValueError, TypeError, OverflowError, RuntimeError, AttributeError)
POSITIVE = {"open", "high", "low", "close", "pre_close", "vol", "amount"}


def _now():
    return datetime.now(TZ)


def _enabled(day, now):
    if not (now.strftime("%Y%m%d") == day and now.weekday() < 5 and now.hour >= 20):
        return False
    try:
        with closing(get_readonly_connection()) as db:
            row = db.execute("SELECT is_open, exchange FROM trade_calendar WHERE date=?",
                             (now.date().isoformat(),)).fetchone()
            return bool(row and tuple(row) == (1, "SSE"))
    except (OSError, sqlite3.Error):
        return False


def _pack(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False).encode()


def _signature(data):
    return hashlib.sha256(_pack(data)).hexdigest()


def _verified(rows, day, fields):
    if not isinstance(rows, list) or len(rows) < 5000:
        return False
    allowed = set(fields.split(",")) | {"code", "change"}
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or not row.keys() <= allowed:
            return False
        code = row.get("ts_code")
        if (not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", code)
                or code in seen or row.get("code") != code
                or row.get("trade_date") not in (day, f"{day[:4]}-{day[4:6]}-{day[6:]}")):
            return False
        seen.add(code)
        for key in POSITIVE | {"pct_chg"}:
            v = row.get(key)
            if type(v) not in (int, float) or not math.isfinite(v) or (key in POSITIVE and v <= 0):
                return False
        if not (row["low"] <= min(row["open"], row["close"]) <= max(row["open"], row["close"]) <= row["high"]):
            return False
    check_exchanges(day, seen)
    return bool(seen)


def _current(fetched, now):
    stamp = datetime.fromisoformat(fetched)
    local = stamp.replace(tzinfo=TZ) if stamp.tzinfo is None else stamp.astimezone(TZ)
    return local.date() == now.date() and local.hour >= 20 and timedelta(0) <= now - local < AGE


def _read(path, key, now):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT:
            return None
        envelope = json.loads(stream.read(LIMIT + 1))
    data = envelope["data"]
    stamp = datetime.fromisoformat(data["stored_at"])
    rows = data["rows"]
    if (data["key"] != key or envelope["sha256"] != _signature(data)
            or data["job"] not in JOBS or data["status"] != "complete"
            or stamp.tzinfo is None or stamp.astimezone(TZ).date() != now.date()
            or stamp.astimezone(TZ).hour < 20 or not timedelta(0) <= now - stamp < AGE
            or not _current(data["fetched_at"], now) or not _current(data["fetched_at"], stamp)
            or type(data["count"]) is not int or data["count"] != len(rows) or not _verified(rows, key["day"], key["fields"])):
        return None
    return DataResult(rows, source=key["source"], fetched_at=data["fetched_at"], note=data["note"])


def _store(path, key, job, result, now):
    if (not result.success or result.source != key["source"] or result.source_url
            or not _current(result.fetched_at, now) or not _verified(result.data, key["day"], key["fields"])):
        return False
    data = dict(key=key, job=job, status="complete", stored_at=now.isoformat(),
                fetched_at=result.fetched_at, note=result.note, count=len(result.data), rows=result.data)
    content = _pack({"sha256": _signature(data), "data": data})
    if len(content) > LIMIT or path.resolve() != path or (path.exists() and not path.is_file()):
        return False
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temp = Path(out.name)
        try:
            out.write(content)
            out.flush()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    return True


def load_or_fetch(day, fields, fetch):
    """每个调用最多执行一次原取数。缓存不可用或正在更新时只走原路径。"""
    job = os.environ.get("TRADE_POST_QUOTES_JOB")
    if job not in JOBS or not _enabled(day, _now()):
        return fetch()
    key = dict(source="tushare:daily", endpoint="tushare.xyz", day=day, fields=fields, version=VERSION)
    event = "[post-close-quotes] day=%s job=%s action=%s"
    try:
        import fcntl
        if FILE.resolve() != FILE:
            raise ValueError("invalid directory")
        FILE.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        fd = os.open(FILE.with_suffix(".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    except (ImportError, OSError, ValueError, RuntimeError):
        LOG.info(event, day, job, "bypass")
        return fetch()
    try:
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("invalid lock")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            LOG.info(event, day, job, "busy")
            return fetch()
        try:
            cached = _read(FILE, key, _now())
        except INVALID:
            cached = None
        if cached is not None:
            LOG.info(event, day, job, "hit")
            return cached
        LOG.info(event, day, job, "miss")
        result = fetch()
        try:
            now = _now()
            stored = now.strftime("%Y%m%d") == day and _store(FILE, key, job, result, now)
        except INVALID:
            stored = False
        LOG.info(event, day, job, "stored" if stored else "rejected")
        return result
    finally:
        with suppress(OSError):
            os.close(fd)
