"""同日清单校验、原始成交坐标、复权因子与逐日证券状态。"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from types import SimpleNamespace

from services.board_break_intraday.data import digest, normalize_suspensions, number
from services.dated_market_archive import read_source

from .calendar import local, sql_stamp, stamp
from .sources import Sources, cached

FILES = {
    "daily": ("cache/market.pkl", "get_market_daily_quotes"),
    "adj_factor": ("cache/factors.pkl", "get_adj_factor"),
    "stk_limit": ("limits-{}.pkl", "get_stock_limit_prices"),
    "suspend_d": ("suspensions-{}.pkl", "get_suspend_list"),
    "stock_basic:L+D+P:as_of": ("universe.pkl", "get_stock_universe_as_of"),
}
UNIVERSE = "stock_basic:L+D+P:as_of"


@dataclass(frozen=True, slots=True)
class Daily:
    day: str
    code: str
    open: float
    high: float
    low: float
    close: float
    volume: int
    amount: float
    pre_close: float | None
    factor: float | None
    available: datetime


@dataclass(frozen=True, slots=True)
class Status:
    up: float | None
    down: float | None
    suspended: bool | None
    st: bool | None
    listed: bool
    available: datetime
    partial_halt: bool = False


def positive(v):
    return number(v, positive=True)


def _row(day, code, r, factor, when):
    o, h, l, c, vol, amount = [
        positive(r[k]) for k in ("open", "high", "low", "close", "vol", "amount")
    ]
    if not l <= min(o, c) <= max(o, c) <= h:
        raise ValueError("日线 OHLC 非法")
    return Daily(
        day,
        code,
        o,
        h,
        l,
        c,
        round(vol * 100),
        amount * 1000,
        positive(r["pre_close"]) if r.get("pre_close") else None,
        positive(factor) if factor is not None else None,
        when,
    )


def _listed(day, row):
    start = date.fromisoformat(row["list_date"]).isoformat()
    end = (
        date.fromisoformat(row["delist_date"]).isoformat()
        if row.get("delist_date")
        else None
    )
    if row.get("list_status") not in ("L", "P", "D") or (
        row.get("list_status") == "D" and not end
    ):
        raise ValueError("上市状态不明")
    return start <= day and (not end or day < end) and row["list_status"] != "P"


class DailySources(Sources):
    @cached
    def _manifest(self, day):
        path = self.base / "volume-buildup/runs" / day / "report.json"
        m = self.read(path)
        if m["date"] != day:
            raise ValueError("清单日期错位")
        return m

    @cached
    def _packet(self, day, kind):
        manifest = self._manifest(day)
        if manifest is None:
            return None
        folder = self.base / "volume-buildup/runs" / day
        pattern, method = FILES[kind]
        path = folder / pattern.format(day)
        key = self.relative(path)
        rows, receipt = read_source(
            folder, manifest, day, pattern.format(day), method, "tushare:" + kind
        )
        at = stamp(receipt["captured_at"])
        if (
            at.date().isoformat() != day
            or not isinstance(rows, list)
            or (not rows and kind != "suspend_d")
        ):
            raise ValueError("日期错位或空响应")
        self.track(key, receipt["sha256"], at, len(rows))
        if kind == "suspend_d":
            normalize_suspensions(
                SimpleNamespace(data=rows, success=True, source="tushare:suspend_d"),
                day,
            )
        mapping = {}
        for r in rows:
            code = r["ts_code"]
            if (
                not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", code)
                or r.get("code", code) != code
                or code in mapping
                or (kind != UNIVERSE and r["trade_date"] != day.replace("-", ""))
            ):
                raise ValueError("同日来源内容日期、身份或唯一性异常")
            if kind == "adj_factor":
                mapping[code] = r["adj_factor"]
            elif kind == UNIVERSE:
                mapping[code] = _listed(day, r)
            elif kind == "stk_limit":
                mapping[code] = (r.get("up_limit"), r.get("down_limit"))
            else:
                mapping[code] = r
        return at, mapping

    @cached
    def _stock_st(self, day):
        (row,) = self.db.execute(
            """SELECT payload_json,payload_hash,inserted_at,row_count FROM raw_interface_payloads
           WHERE interface_name='stock_st' AND target_date=? AND provider='tushare:stock_st' AND status='success'""",
            (day,),
        )
        raw, sha, inserted, n = row
        item = json.loads(raw)
        when = sql_stamp(inserted)
        rows = item["rows"]
        if (
            hashlib.sha256(raw.encode()).hexdigest() != sha
            or not n
            or len(rows) != n
            or item["interface_name"] != "stock_st"
            or item["provider"] != "tushare:stock_st"
            or item["params"]["trade_date"] != day.replace("-", "")
            or any(
                x["trade_date"] != day.replace("-", "")
                or x.get("code", x["ts_code"]) != x["ts_code"]
                for x in rows
            )
        ):
            raise ValueError("ST 回执不完整")
        self.track(f"sqlite:stock_st:{day}", sha, when, n)
        return when, {x["ts_code"] for x in rows}

    @cached
    def _older(self, day):
        # 旧库回补。不得在 certified_at 或 updated_at 之前用于决策。
        info = self.db.execute(
            """SELECT usable_count,certified_at FROM weekly_dip_bar_manifests
             WHERE trade_date=? AND status='certified'""",
            (day,),
        ).fetchone()
        if info is None:
            return None
        rows = [
            dict(r)
            for r in self.db.execute(
                """SELECT ts_code,trade_date,open,high,low,close,vol,amount,
            adj_factor,updated_at FROM weekly_dip_daily_bars WHERE trade_date=? ORDER BY ts_code""",
                (day,),
            )
        ]
        mapping = {r["ts_code"]: r for r in rows}
        if not rows or len(rows) != len(mapping) or len(rows) != info[0]:
            raise ValueError("历史认证数量异常")
        when = max(
            sql_stamp(info[1]),
            max(map(sql_stamp, {r["updated_at"] for r in rows})),
            local(day, "15:00"),
        )
        self.track(f"sqlite:weekly_dip:{day}", digest(rows), when, len(rows))
        return when, mapping

    @cached
    def _daily(self, day, code):
        if not (self.base / "volume-buildup/runs" / day).exists():
            history = self._older(day)
            if history and code in history[1]:
                r = history[1][code]
                return _row(day, code, r, r["adj_factor"], history[0])
            self.missing("daily:" + day, "缺同日日线原始回执")
            return None
        packet = self._packet(day, "daily")
        if not packet or code not in packet[1]:
            return None
        factors = self._packet(day, "adj_factor")
        factor = factors[1].get(code) if factors else None
        return _row(
            day,
            code,
            packet[1][code],
            factor,
            max(packet[0], factors[0]) if factors else packet[0],
        )

    def daily(self, day, code):
        if day in self._positions:
            return self._daily(day, code)
        return None

    @cached
    def factor(self, day, code):
        if day not in self._positions:
            return None
        if not (self.base / "volume-buildup/runs" / day).exists():
            bar = self.daily(day, code)
            return bar.factor if bar else None
        packet = self._packet(day, "adj_factor")
        if packet and code in packet[1]:
            return positive(packet[1][code])
        return None

    @cached
    def _status(self, day, code):
        catalog = self._packet(day, UNIVERSE)
        if not catalog or code not in catalog[1]:
            return None
        limits = self._packet(day, "stk_limit")
        suspensions = self._packet(day, "suspend_d")
        st = self._stock_st(day)
        when = max(x[0] for x in (catalog, st, suspensions, limits) if x)
        up, down = (limits[1].get(code) or (None, None)) if limits else (None, None)
        if up is not None and down is not None:
            up, down = positive(up), positive(down)
            if down >= up:
                raise ValueError("涨跌停价格异常")
        else:
            up = down = None
        halted = code in suspensions[1] if suspensions else None
        partial = bool(halted and suspensions[1][code]["suspend_timing"])
        return Status(
            up,
            down,
            halted,
            code in st[1] if st else None,
            catalog[1][code],
            when,
            partial,
        )

    def status(self, day, code):
        return self._status(day, code) if day in self._positions else None
