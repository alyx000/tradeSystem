"""只读凭据、输入指纹与一次运行内的缓存。缓存不跨进程复用。"""

from __future__ import annotations

import hashlib
import json
import pickle
import sqlite3
from functools import wraps
from pathlib import Path

from db.connection import get_readonly_connection
from services.board_break_intraday.data import digest

from .calendar import calendar

INVALID = (
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    IndexError,
    EOFError,
    OverflowError,
    pickle.UnpicklingError,
    OSError,
    sqlite3.Error,
)


def cached(fn):
    """缓存明确失败，避免多组参数反复打开同一档案。"""

    @wraps(fn)
    def wrapper(self, *keys):
        key = (fn.__name__, *keys)
        if key not in self._cache:
            try:
                self._cache[key] = fn(self, *keys)
            except INVALID as exc:
                self.missing(":".join(map(str, key)), exc)
                self._cache[key] = None
        return self._cache[key]

    return wrapper


class Sources:
    def __init__(self, root, start, end):
        self.root = Path(root).resolve()
        self.base = self.root / "data/reports"
        self.start, self.end = start, end
        self.inputs = {}
        self.gaps = {}
        self._cache = {}
        self._minutes = {}
        # 旧库升级须按原规则核验已经登记的名单。
        self.legacy_selection = frozenset()
        self.db = None

    def __enter__(self):
        path = self.root / "data/trade.db"
        if not path.is_file():
            raise ValueError("找不到本地 data/trade.db")
        self.db = get_readonly_connection(path)
        try:
            self.db.execute("BEGIN")
            self.axis, self.days = calendar(self.db, self.start, self.end, self.inputs)
            self._positions = {d: i for i, d in enumerate(self.axis)}
        except BaseException:
            self.db.close()
            raise
        return self

    def __exit__(self, *_):
        self.db.close()
        self._cache.clear()
        self._minutes.clear()

    def shift(self, day, offset):
        if day not in self._positions:
            return None
        i = self._positions[day] + offset
        return self.axis[i] if 0 <= i < len(self.axis) else None

    def missing(self, key, exc):
        reason = str(exc) if isinstance(exc, (str, ValueError)) else type(exc).__name__
        self.gaps[key] = reason.replace(str(self.root), ".")[:200]

    def track(self, key, sha, known=None, rows=None):
        record = {
            "sha256": sha,
            "available_at": known.isoformat() if known else None,
            "rows": rows,
        }
        if self.inputs.setdefault(key, record) != record:
            raise RuntimeError(f"运行中来源发生变化 {key}")

    def relative(self, path):
        return str(Path(path).resolve().relative_to(self.base.resolve()))

    def read(self, path):
        key = self.relative(path)
        raw = path.read_bytes()
        self.track(key, hashlib.sha256(raw).hexdigest())
        return json.loads(raw)

    def fingerprint(self):
        return digest({"inputs": self.inputs, "gaps": self.gaps})
