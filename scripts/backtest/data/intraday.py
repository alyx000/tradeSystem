"""有回执的盘中成交窗口和单来源分钟。采样行情不插成分钟。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache

from services.board_break_intraday import data, pk_sector
from services.course_core_minutes import _check_minutes
from services.intraday_events.archive import read_report
from services.intraday_monitor.guards import quote_datetime

from .calendar import local, stamp
from .daily import DailySources, positive
from .sources import INVALID, cached


@dataclass(frozen=True, slots=True)
class Tick:
    time: datetime
    price: float
    volume: int
    amount: float
    high: float
    low: float


@dataclass(frozen=True, slots=True)
class Snapshot:
    at: datetime
    source: str
    context_sha: str
    industry: dict
    ticks: dict


@dataclass(frozen=True, slots=True)
class Window:
    begin: datetime
    end: datetime
    price: float
    volume: int
    start_price: float
    last: float
    source: str


@lru_cache(maxsize=128)
def minutes(day):
    return tuple(stamp(t, naive=data.TZ) for t in data.expected_minutes(day, "15:00"))


def _tick(row, stock, at):
    when = quote_datetime(row)
    if (
        not when
        or when != stamp(stock["quote_at"])
        or when.date() != at.date()
        or not 0 <= (at - when).total_seconds() <= 90
        or when.time() < local(when.date().isoformat(), "09:30").time()
        or positive(row["price"]) != positive(stock["price"])
    ):
        raise ValueError("行情时刻或价格不符")
    vol = positive(row["volume"])
    if not vol.is_integer():
        raise ValueError("成交量单位异常")
    return Tick(
        when,
        positive(row["price"]),
        int(vol),
        positive(row["amount"]),
        positive(row["high"]),
        positive(row["low"]),
    )


class IntradaySources(DailySources):
    @cached
    def _slots(self, day):
        slots = {}
        for path in sorted(
            (self.base / "intraday-events" / day).glob("*/receipt.json")
        ):
            try:
                receipt = self.read(path)
                # 旧格式无调度字段。先由原始捕获时刻定位，再由 read_report 逐份验签。
                when = (
                    stamp(receipt["scheduled_at"])
                    if receipt.get("scheduled_at")
                    else pk_sector._captured(path.parent, receipt).replace(
                        second=0, microsecond=0
                    )
                )
                if when.date().isoformat() != day:
                    raise ValueError("指定采样日不一致")
                slots.setdefault(when.strftime("%H:%M"), []).append(
                    (when, path, receipt)
                )
            except INVALID as exc:
                self.missing(self.relative(path), exc)
        return slots

    @cached
    def _snapshot(self, day, slot):
        matches = (self._slots(day) or {}).get(slot, [])
        if len(matches) != 1:
            raise ValueError("采样时槽重复或缺失")
        when, path, receipt = matches[0]
        report = read_report(path.parent, receipt)
        snap, ctx = report["snapshot"], report["context"]
        at = stamp(snap["captured_at"])
        if (
            report["schema"] != "intraday-events-v1"
            or report["status"] not in ("complete", "partial")
            or (not receipt.get("scheduled_at") and at.strftime("%H:%M") != slot)
            or snap["source"] != "sina"
            or ctx["trade_date"] != day
            or ctx["previous_date"] != self.shift(day, -1)
            or stamp(ctx["frozen_at"]).date() != at.date()
            or stamp(ctx["frozen_at"]) > at
            or not 0 <= (at - when).total_seconds() <= 90
            or snap["context_sha256"] != data.digest(ctx)
            or snap["raw_sha256"] != data.digest(snap["raw_rows"])
            or snap["valid"] != len(snap["stocks"])
            or snap["expected"] != len(set(ctx["universe"]))
            or len(ctx["universe"]) != snap["expected"]
            or not set(snap["stocks"]) <= set(ctx["universe"])
        ):
            raise ValueError("盘中快照或冻结范围未通过时点核验")
        self.track(
            self.relative(path.with_name("report.json")),
            receipt["sha256"],
            at,
            snap["valid"],
        )
        mapping = {}
        try:
            secondary = pk_sector._industry_map(ctx, set(ctx["universe"]))
            raw = ctx["sources"]["industry"]["mapping"]
            mapping = {
                code: (
                    raw[code].get("sw_l1") if isinstance(raw.get(code), dict) else None,
                    label,
                )
                for code, label in secondary.items()
            }
        except INVALID as exc:
            self.missing("industry:" + day + ":" + slot, exc)
        ticks = {}
        seen = set()
        for row in snap["raw_rows"]:
            code = row["code"]
            if code not in snap["stocks"]:
                continue
            if code in seen:
                raise ValueError("同一快照行情身份重复")
            seen.add(code)
            try:
                ticks[code] = _tick(row, snap["stocks"][code], at)
            except INVALID:
                continue  # 单股无有效报价，成交窗口返回空
        return Snapshot(at, snap["source"], snap["context_sha256"], mapping, ticks)

    def snapshot(self, day, slot):
        if day in self._positions:
            return self._snapshot(day, slot)
        return None

    def opening(self, day, code):
        a, b = self.snapshot(day, "09:32"), self.snapshot(day, "09:42")
        if (
            not a
            or not b
            or a.context_sha != b.context_sha
            or a.source != b.source
            or code not in a.ticks
            or code not in b.ticks
        ):
            return None
        x, y = a.ticks[code], b.ticks[code]
        vol = y.volume - x.volume
        amount = y.amount - x.amount
        if (
            vol <= 0
            or amount <= 0
            or y.time <= x.time
            or not y.low - 0.005 <= amount / vol <= y.high + 0.005
        ):
            return None
        return Window(x.time, b.at, amount / vol, vol, x.price, y.price, a.source)

    def add_minutes(self, day, code, block, at, ref, cutoff):
        if day not in self.days:
            return
        rows = block["rows"]
        if (
            block["status"] != "complete"
            or block["volume_unit"] != "share"
            or block["amount_unit"] != "CNY"
            or not block["source"]
            or not re.fullmatch(r"[0-9a-f]{64}", block.get("raw_sha256", ""))
            or not local(day, cutoff) <= stamp(block["requested_at"]) <= at
            or block.get("ts_code", code) != code
            or any(
                row.get("ts_code", code) != code or row.get("code", code) != code
                for row in rows
            )
        ):
            raise ValueError("分钟来源时点或单位不明")
        checked = data.normalize_minutes(
            [dict(row, ts_code=code) for row in rows], code, day, cutoff
        )
        if rows != checked["rows"] or not rows:
            raise ValueError("分钟顺序或覆盖异常")
        self._minutes.setdefault((day, code), []).append(
            (at, ref, tuple(dict(r) for r in rows))
        )

    @cached
    def _full(self, day):
        for folder, field, ts in (
            ("course-core-minutes", "minutes", "captured_at"),
            ("theme-intraday-breadth/minutes", "bars", "acquired_at"),
        ):
            path = self.base / folder / (day + ".json")
            if not path.is_file():
                continue
            try:
                doc = self.read(path)
                if doc.pop("sha256") != data.digest(doc) or doc["trade_date"] != day:
                    raise ValueError("全天分钟摘要或日期不符")
                for code, item in doc["stocks"].items():
                    try:
                        block = item[field]
                        _check_minutes(block, code, day)
                        at = max(
                            stamp(doc[ts]),
                            stamp(block["requested_at"]),
                            stamp(block.get("acquired_at") or doc[ts]),
                        )
                        self.add_minutes(
                            day, code, block, at, self.relative(path), "15:00"
                        )
                    except INVALID as exc:
                        self.missing(f"{folder}:{day}:{code}", exc)
            except INVALID as exc:
                self.missing(self.relative(path), exc)
        return True

    def minute_series(self, day, code, asof=None):
        """选单一最长合格前缀，长度相同按归档时刻。不可跨源补行。"""
        if day not in self.days:
            return None
        self._full(day)
        choices = [
            v
            for v in self._minutes.get((day, code), ())
            if asof is None or v[0] <= asof
        ]
        return min(choices, key=lambda v: (-len(v[2]), v[0], v[1]), default=None)

    def after(self, day, code, available):
        if available.date().isoformat() != day:
            return None
        start = next(
            (
                i
                for i, end in enumerate(minutes(day))
                if end - timedelta(minutes=1) >= available
            ),
            None,
        )
        item = self.minute_series(day, code)
        if not item or start is None or len(item[2]) <= start:
            return None
        return item[1], item[2][start:]

    def first_minute(self, day, code, available):
        seq = self.after(day, code, available)
        if not seq:
            return None
        ref, rows = seq
        row = rows[0]
        vol, amount = row["vol"], row["amount"]
        if (
            vol <= 0
            or amount <= 0
            or int(vol) != vol
            or not row["low"] - 0.005 <= amount / vol <= row["high"] + 0.005
        ):
            return None
        end = stamp(row["time"], naive=data.TZ)
        return Window(
            end - timedelta(minutes=1),
            end,
            amount / vol,
            int(vol),
            row["open"],
            row["close"],
            ref,
        )
