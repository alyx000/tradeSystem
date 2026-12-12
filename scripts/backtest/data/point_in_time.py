"""策略侧只能读取时点视图。Market 的原价与事后窗口只供标签和撮合。"""

from __future__ import annotations

import json
from datetime import datetime
from statistics import mean

from services.board_break_intraday.data import TZ, digest
from utils.qfq import OHLC_PRICE_KEYS, apply_qfq

from .calendar import local, sql_stamp, stamp
from .daily import UNIVERSE, positive
from .intraday import IntradaySources
from .sources import cached


class Market(IntradaySources):
    def asof(self, when: datetime):
        return PointInTime(self, stamp(when))

    @cached
    def _summary(self, day):
        raw, created = self.db.execute(
            "SELECT raw_data,created_at FROM daily_market WHERE date=?", (day,)
        ).fetchone()
        env = json.loads(raw)
        d = env["raw_data"]
        if day != env["date"] or day != d["date"]:
            raise ValueError("双写日期错位")
        at = max(
            sql_stamp(created),
            stamp(env["generated_at"], naive=TZ),
            stamp(d["generated_at"], naive=TZ),
        )
        if at < local(day, "15:00"):
            raise ValueError("盘后时刻异常")
        index = (d.get("indices") or {}).get("shanghai") or {}
        b = d.get("breadth") or {}
        amount = d.get("total_volume") or {}
        values = {}
        if (
            index.get("trade_date") == day
            and index.get("code") == "000001.SH"
            and not index.get("error")
            and index.get("close")
        ):
            values["index"] = positive(index["close"])
        if (
            amount.get("total_billion")
            and not amount.get("error")
            and amount.get("trade_date", day) == day
        ):
            values["amount_yi"] = positive(amount["total_billion"])
        if (
            not b.get("error")
            and b.get("trade_date", day) == day
            and b.get("total")
            and all(
                isinstance(b.get(k), int) and b[k] >= 0
                for k in ("advance", "decline", "flat")
            )
            and b["advance"] + b["decline"] + b["flat"] == b["total"]
        ):
            values["advance_share"] = b["advance"] / b["total"]
        themes = {}
        membership = ((d.get("theme_launch") or {}).get("evidence") or {}).get(
            "membership"
        ) or {}
        if membership.get("date") == day and membership.get("fetched_at"):
            known = max(at, stamp(membership["fetched_at"]))
            for key, block in membership.get("themes", {}).items():
                rows = block.get("rows") or []
                if block.get("status") != "complete" or not rows:
                    continue
                ids = {r.get("con_code") for r in rows if r.get("ts_code") == key}
                if len(ids) == len(rows) and None not in ids:
                    themes[key] = (known.isoformat(), sorted(ids))
        self.track(
            f"sqlite:daily_market:public:{day}",
            digest([values, themes]),
            at,
            len(themes),
        )
        return at, values, themes

    def summary(self, day):
        return self._summary(day) if day in self._positions else None

    def benchmark(self, day):
        frame = self.summary(day)
        return frame[1].get("index") if frame else None


class PointInTime:
    """可见性由观察时刻与有效日共同决定，缺项返回 None。"""

    __slots__ = ("_market", "when")

    def __init__(self, market, when):
        self._market = market
        self.when = when

    def _can_read(self, day):
        return day in self._market._positions and day <= self.when.date().isoformat()

    def daily(self, day, code):
        row = self._market.daily(day, code) if self._can_read(day) else None
        return row if row and row.available <= self.when else None

    def status(self, day, code):
        row = self._market.status(day, code) if self._can_read(day) else None
        return row if row and row.available <= self.when else None

    def universe(self, day):
        frame = self._market._packet(day, UNIVERSE) if self._can_read(day) else None
        if frame and frame[0] <= self.when:
            return {k for k, v in frame[1].items() if v}
        return None

    def industry(self, day, code, slot="09:32"):
        frame = self._market.snapshot(day, slot) if self._can_read(day) else None
        return frame.industry.get(code) if frame and frame.at <= self.when else None

    def market(self, day):
        frame = self._market.summary(day) if self._can_read(day) else None
        return dict(frame[1]) if frame and frame[0] <= self.when else None

    def theme(self, day, theme_id):
        frame = self._market.summary(day) if self._can_read(day) else None
        theme = frame[2].get(theme_id) if frame else None
        if theme and stamp(theme[0]) <= self.when:
            return set(theme[1])
        return None

    def minutes(self, day, code):
        item = (
            self._market.minute_series(day, code, self.when)
            if self._can_read(day)
            else None
        )
        return [dict(x) for x in item[2]] if item else None

    def adjusted(self, code, last, count):
        if count < 1:
            raise ValueError("窗口长度无效")
        bars = []
        factors = []
        for i in range(1 - count, 1):
            day = self._market.shift(last, i)
            bar = self.daily(day, code)
            if not bar or not bar.factor:
                return None
            bars.append(
                {"trade_date": day, **{k: getattr(bar, k) for k in OHLC_PRICE_KEYS}}
            )
            factors.append({"trade_date": day, "adj_factor": bar.factor})
        return apply_qfq(bars, factors, keys=OHLC_PRICE_KEYS)

    def features(self, day, code):
        """上一开放日确定的分组变量。上证与个股均线只取完整窗口。"""
        previous = self._market.shift(day, -1)
        values = self.market(previous) or {}
        bars = self.adjusted(code, previous, 5)
        if bars:
            close = bars[-1]["close"]
            values["prior_pct"] = (close / bars[-2]["close"] - 1) * 100
            values["above_ma5"] = close >= mean(r["close"] for r in bars)
        for n in (5, 20):
            closes = [
                (self.market(self._market.shift(day, i)) or {}).get("index")
                for i in range(-n, 0)
            ]
            if all(closes):
                values[f"index_above_ma{n}"] = closes[-1] >= mean(closes)
        return values
