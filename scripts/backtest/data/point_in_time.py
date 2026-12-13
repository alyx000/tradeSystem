"""策略侧只能读取时点视图。Market 的原价与事后窗口只供标签和撮合。"""

from __future__ import annotations

from datetime import datetime
from statistics import mean

from analyzers.theme_launch import MEMBER_SOURCES, _members
from services.board_break_intraday.data import (
    TZ,
    breadth_evidence,
    digest,
    valid_source,
)
from utils.qfq import OHLC_PRICE_KEYS, apply_qfq

from ..config import parse_json
from .calendar import local, sql_stamp, stamp
from .daily import UNIVERSE, positive
from .intraday import IntradaySources
from .sources import INVALID, cached


def completed_source(block):
    """拒绝同一层载明失败、残缺或错误的数字。"""
    return (
        valid_source(block)
        and block.get("_status", "complete") in ("ok", "complete", "success")
        and all(block.get(k, True) is True for k in ("success", "_success"))
        and not any(
            block.get(k)
            for k in ("_error", "_errors", "source_failed", "partial", "_partial")
        )
    )


class Market(IntradaySources):
    def asof(self, when: datetime):
        return PointInTime(self, stamp(when))

    @cached
    def _summary(self, day):
        raw, created = self.db.execute(
            "SELECT raw_data,created_at FROM daily_market WHERE date=?", (day,)
        ).fetchone()
        env = parse_json(raw)
        d = env["raw_data"]
        if not completed_source(env) or not completed_source(d):
            raise ValueError("市场事实信封未完成")
        if day != env["date"] or day != d["date"]:
            raise ValueError("双写日期错位")
        at = max(
            sql_stamp(created),
            stamp(env["generated_at"], naive=TZ),
            stamp(d["generated_at"], naive=TZ),
        )
        if at < local(day, "15:00"):
            raise ValueError("盘后时刻异常")
        values = {}
        public = {}
        for name, key, provider in (
            ("indices", "index", "tushare:index_daily"),
            ("total_volume", "amount_yi", "tushare:index_daily"),
            ("breadth", "advance_share", "tushare:daily"),
        ):
            try:
                block = d[name]
                if not completed_source(block):
                    raise ValueError("分项来源未完成")
                obj = block["shanghai"] if name == "indices" else block
                if (
                    not completed_source(obj)
                    or obj.get("_source") != provider
                    or any(
                        str(item[field]).replace("-", "") != day.replace("-", "")
                        for item in (obj, block)
                        for field in ("date", "trade_date")
                        if field in item
                    )
                ):
                    raise ValueError("来源或事实日未核实")
                if name == "indices":
                    if obj["trade_date"] != day or obj["code"] != "000001.SH":
                        raise ValueError("指数身份不符")
                    values[key] = positive(obj["close"])
                elif name == "total_volume":
                    a, b, total = (
                        positive(obj[x + "_billion"])
                        for x in ("shanghai", "shenzhen", "total")
                    )
                    if abs(a + b - total) > 0.011:
                        raise ValueError("沪深成交额合计不符")
                    values[key] = total
                else:
                    breadth = breadth_evidence(obj, day)
                    if breadth["status"] != "complete":
                        raise ValueError("市场广度不满足生产来源、日期及覆盖校验")
                    values[key] = breadth["advance"] / breadth["total"]
                public[key] = digest(
                    {
                        k: obj.get(k)
                        for k in (
                            "_source",
                            "trade_date",
                            "code",
                            "close",
                            "advance",
                            "decline",
                            "flat",
                            "total",
                            "total_billion",
                            "shanghai_billion",
                            "shenzhen_billion",
                        )
                    }
                )
            except INVALID as exc:
                self.missing(f"summary:{day}:{name}", exc)
        themes = {}
        try:
            evidence = (d.get("theme_launch") or {}).get("evidence") or {}
            membership = evidence.get("membership") or {}
            if membership and evidence.get("membership_source") not in MEMBER_SOURCES:
                raise ValueError("题材成员来源不符")
            for key in membership.get("themes", {}):
                try:
                    ids = _members(membership, key, day)
                    known = max(at, stamp(membership["fetched_at"]))
                    themes[key] = (known.isoformat(), sorted(ids))
                except INVALID as exc:
                    self.missing(f"membership:{day}:{key}", exc)
            if membership:
                public["membership"] = digest(
                    [evidence["membership_source"], membership]
                )
        except INVALID as exc:
            self.missing(f"membership:{day}", exc)
        self.track(
            f"sqlite:daily_market:public:{day}",
            digest([values, themes, public]),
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
