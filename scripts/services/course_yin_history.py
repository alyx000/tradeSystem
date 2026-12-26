"""大阴线闭市历史。只复用同日四项都可核验的行情，不存实时价或信号。"""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import re
import tempfile
import zlib
from datetime import date, datetime, time
from pathlib import Path
from time import sleep

from providers.base import DataResult, source_failure_kind
from services.course_model_scanner import _fmt_iso_date, _matches_close, _quotes_by_code, _streak, _valid_list
from utils.realtime_quote import SHANGHAI_TZ, shanghai_now

METHODS = {
    "get_market_daily_quotes": "daily",
    "get_daily_basic": "daily_basic",
    "get_adj_factor": "adj_factor",
    "get_limit_up_list": "limit_list_d",
}
MIN_CODES = 5000
MAX_BYTES = 16_000_000
VERSION = "yin-day-v1"


def _positive(x):
    return type(x) in (float, int) and math.isfinite(x) and x > 0


def _halt(day, code, row):
    return (row.get("ts_code") == code == row.get("code", code)
            and _fmt_iso_date(row.get("trade_date")) == day and row.get("suspend_type") == "S"
            and row.get("suspend_timing", "?") in ("", None))


def _complete(day, data):
    """原接口已核验上市区间及停牌，落盘与回读时再核对跨表覆盖、身份、收盘与量。"""
    bars = _quotes_by_code(data["daily"], day)
    if len(bars) < MIN_CODES or len(bars) != len(data["daily"]):
        return False
    for code, bar in bars.items():
        if not re.fullmatch(r"[0-9]{6}\.(SZ|SH|BJ)", code) or not all(
            _positive(bar.get(k)) for k in ("open", "high", "low", "close", "pre_close", "vol")
        ):
            return False
        if not bar["low"] <= min(bar["open"], bar["close"]) <= max(bar["open"], bar["close"]) <= bar["high"]:
            return False
    for name in ("daily_basic", "adj_factor"):
        seen = set()
        for row in data[name]:
            code = row["ts_code"]
            if (not code or code in seen or row.get("code", code) != code
                    or _fmt_iso_date(row["trade_date"]) != day):
                return False
            seen.add(code)
            if name == "adj_factor":
                if not _positive(row["adj_factor"]):
                    return False
            elif (not _matches_close(row, bars.get(code)) or not _positive(row["total_mv"])
                  or not any(_positive(row.get(k)) for k in ("turnover_rate_f", "turnover_rate"))):
                return False
        if not bars.keys() <= seen:
            return False
    board = data["limit_list_d"]
    for proof in data.get("halt_proofs", []):
        code = proof["code"]
        if (code in bars or code in {r["code"] for r in board["stocks"]}
                or proof["pct_chg"] != -100 or not _halt(day, code, proof["halt"])):
            return False
    return (_fmt_iso_date(board.get("trade_date")) == day
            and _valid_list(DataResult(board, "tushare:limit_list_d"), day)
            and all(_streak(r) and _matches_close(r, bars.get(r["code"])) for r in board["stocks"]))


def _transient(error):
    return source_failure_kind(error) == "连接失败" or re.search(
        r"\b(?:429|500|502|503|504) (?:Server|Client) Error\b|timed out|临时不可用", str(error), re.I
    )


class YinHistory:
    """每次扫描独立。只读目标日以前的快照，盘中任务绝不落实时行情。"""

    def __init__(self, provider, target, live, folder=None, actor=None):
        self.provider = provider
        self.target = target
        self.live = live
        # 手工跨日回看不能读取或占用正式时点的历史缓存。
        enabled = folder and actor in ("USER", "codex_automation", "launchd") and target == shanghai_now().date().isoformat()
        self.folder = Path(folder) if enabled else None
        self.actor = actor
        self.loaded = {}
        self.audit = {"reused": [], "saved": [], "snapshots": {}, "failures": [], "retries": [], "cache_errors": [],
                      "suspended_board": [], "close_conflicts": [], "factor_rechecks": []}
        self.retry_budget = 12

    def path(self, day):
        # 96 个自然日槽循环使用，错槽或过期按未命中处理。
        return self.folder / VERSION / f"{date.fromisoformat(day).toordinal() % 96:02}.json.gz"

    def _read(self, day):
        try:
            with gzip.open(self.path(day), "rb") as f:
                raw = f.read(MAX_BYTES + 1)
            checksum, body = raw.split(b"\n", 1)
            if len(raw) > MAX_BYTES or hashlib.sha256(body).hexdigest().encode() != checksum:
                raise ValueError
            obj = json.loads(body)
            if (obj["day"] != day or obj["version"] != VERSION or obj.get("board_type") != "U"
                    or obj.get("input_by") not in ("USER", "codex_automation", "launchd")):
                return None
            stamp = datetime.fromisoformat(obj["captured_at"])
            now = shanghai_now()
            close = datetime.combine(date.fromisoformat(day), time(15), SHANGHAI_TZ)
            if (not close <= stamp <= now or stamp.astimezone(SHANGHAI_TZ).date().isoformat() > self.target
                    or (now - stamp).days >= 35 or not _complete(day, obj["data"])):
                return None
            self.audit["reused"].append(day)
            self.audit["snapshots"][day] = {"captured_at": obj["captured_at"], "sha256": checksum.decode()}
            return obj["data"]
        except FileNotFoundError:
            return None
        except (OSError, EOFError, zlib.error, ValueError, TypeError, AttributeError, KeyError, OverflowError):
            self.audit["cache_errors"].append([day, "read"])
            return None

    def _save(self, day, data):
        now = shanghai_now()
        if now < datetime.combine(date.fromisoformat(day), time(15), SHANGHAI_TZ):
            return
        try:
            if not _complete(day, data):
                self.audit["cache_errors"].append([day, "incomplete"])
                return
            packet = dict(version=VERSION, day=day, captured_at=now.isoformat(), input_by=self.actor,
                          board_type="U", data=data)
            body = json.dumps(packet, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
            checksum = hashlib.sha256(body).hexdigest()
            raw = checksum.encode() + b"\n" + body
            if len(raw) > MAX_BYTES:
                raise ValueError
            path = self.path(day)
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
                temp = Path(f.name)
                try:
                    f.write(gzip.compress(raw, compresslevel=1))
                    f.flush()
                    os.replace(temp, path)
                finally:
                    temp.unlink(missing_ok=True)
            self.audit["saved"].append(day)
            self.audit["snapshots"][day] = {"captured_at": packet["captured_at"], "sha256": checksum}
        except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError):
            self.audit["cache_errors"].append([day, "write"])

    def _fetch(self, method, day):
        key = METHODS[method]
        call = getattr(self.provider, method)
        result = call(day)
        if not result.success and self.retry_budget and _transient(result.error):
            self.retry_budget -= 1
            sleep(0.5)
            result = call(day)
            self.audit["retries"].append([day, key, result.success])
        if not result.success or not result.data or result.source != "tushare:" + key:
            self.audit["failures"].append([day, key, source_failure_kind(result.error)])
            return DataResult(None, "tushare:" + key, error="同日行情缺失或来源不符")
        if key == "adj_factor" and str(result.note).startswith("复权因子首批重复"):
            self.audit["factor_rechecks"].append(day)
        return result

    def _verify_board(self, day, data, bars):
        """镜像可能把全天停牌的股票按昨收、-100% 填入涨停榜。仅隔离有同日停牌证据的占位行。"""
        board = data["limit_list_d"]
        if (not bars or not board or not data["daily_basic"]
                or not _valid_list(DataResult(board, "tushare:limit_list_d"), day)):
            return
        basic_codes = {row.get("ts_code") for row in data["daily_basic"]}
        suspects = {row["code"] for row in board["stocks"]
                    if row["code"] not in bars and row["code"] not in basic_codes and row.get("pct_chg") == -100}
        if not suspects:
            return
        result = self.provider.get_suspend_list(day)
        if not result.success or result.source != "tushare:suspend_d" or not isinstance(result.data, list):
            return
        verified = {}
        for code in sorted(suspects):
            matches = [r for r in result.data if isinstance(r, dict) and code in (r.get("ts_code"), r.get("code"))]
            if len(matches) == 1 and _halt(day, code, matches[0]):
                verified[code] = matches[0]
        keep = [r for r in board["stocks"] if r["code"] not in verified]
        if keep and verified:
            data["limit_list_d"] = dict(board, stocks=keep, count=len(keep))
            data["halt_proofs"] = [dict(code=c, pct_chg=-100, halt=r) for c, r in verified.items()]

    def _fresh(self, day):
        data = {key: self._fetch(method, day).data for method, key in METHODS.items()}
        bars = _quotes_by_code(data["daily"] or [], day)
        if data["daily"] and len(bars) == len(data["daily"]):
            self._verify_board(day, data, bars)
        # 另一只股票的坏日线不能妨碍对其余证券逐只核价。
        if bars and data["daily_basic"]:
            conflicts = {row["ts_code"] for row in data["daily_basic"]
                         if row.get("ts_code") in bars and not _matches_close(row, bars[row["ts_code"]])}
            if conflicts:
                self.audit["close_conflicts"].extend([day, code] for code in sorted(conflicts))
                data["daily_basic"] = [row for row in data["daily_basic"] if row.get("ts_code") not in conflicts]
        if self.folder and not self.live and all(data.values()):
            self._save(day, data)
        return data

    def _get(self, method, day):
        key = METHODS[method]
        if day > self.target or (day == self.target and self.live):
            if day == self.target and key == "adj_factor":
                return self._fetch(method, day)
            raise ValueError("禁止提前读取未收盘数据")
        if day not in self.loaded:
            cached = self._read(day) if self.folder and day < self.target else None
            data = cached or self._fresh(day)
            for proof in data.get("halt_proofs", []):
                self.audit["suspended_board"].append([day, proof["code"]])
            # 上层按日保存解析结果，此处只保留状态机交替读取的两个相邻原始截面。
            if len(self.loaded) >= 2:
                self.loaded.pop(next(iter(self.loaded)))
            self.loaded[day] = data
        rows = self.loaded[day][key]
        return DataResult(rows, "tushare:" + key, error="" if rows else "同日来源缺失或未核验")

    def get_market_daily_quotes(self, day):
        return self._get("get_market_daily_quotes", day)

    def get_daily_basic(self, day):
        return self._get("get_daily_basic", day)

    def get_adj_factor(self, day):
        return self._get("get_adj_factor", day)

    def get_limit_up_list(self, day):
        return self._get("get_limit_up_list", day)

    def get_suspend_list(self, day):
        return self.provider.get_suspend_list(day)
