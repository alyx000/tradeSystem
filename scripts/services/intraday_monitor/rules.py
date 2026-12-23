"""盘中监控规则定义与纯函数判定。"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import Iterable, Literal

from utils.price_limit import compute_limit_prices


Direction = Literal["below", "above", "near"]
ThresholdMode = Literal["fixed", "daily_up_limit", "daily_up_limit_break", "previous_close_ma", "intraday_ma", "basket_open"]
ValueMode = Literal["price", "daily_pct_change", "session_high"]


@dataclass(frozen=True)
class MonitorRule:
    """单个监控规则；新增标的时只需追加规则，不改编排逻辑。"""

    rule_id: str
    instrument_name: str
    code: str
    threshold: float | None
    direction: Direction = "below"
    provider: str = "sina"
    inclusive: bool = False
    emit_on_initial_match: bool = True
    action_label: str | None = None
    valid_from: date | None = None
    valid_until: date | None = None
    value_label: str = "点位"
    value_unit: str = ""
    threshold_mode: ThresholdMode = "fixed"
    threshold_label: str = "监控线"
    threshold_window: int | None = None
    threshold_provider: str | None = None
    value_mode: ValueMode = "price"
    proximity_pct: float | None = None
    threshold_period: Literal["day", "week", "month"] = "day"
    threshold_history_mode: Literal["stock_qfq", "index"] = "stock_qfq"
    members: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if self.threshold_history_mode not in ("stock_qfq", "index") or (
            self.threshold_history_mode == "index" and self.threshold_mode != "intraday_ma"
        ):
            raise ValueError("指数历史口径仅支持动态intraday_ma")
        if self.threshold_period not in ("day", "week", "month") or (
            self.threshold_period != "day" and self.threshold_mode != "intraday_ma"
        ):
            raise ValueError("周/月均线仅支持动态intraday_ma，周期须为day/week/month")
        if self.direction == "near":
            if (
                self.value_mode != "price"
                or isinstance(self.proximity_pct, bool)
                or not isinstance(self.proximity_pct, (int, float))
                or not math.isfinite(self.proximity_pct)
                or not 0 < self.proximity_pct < 100
            ):
                raise ValueError("附近监控须使用价格且提供0到100之间的 proximity_pct")
        elif self.proximity_pct is not None:
            raise ValueError("只有附近监控可以提供 proximity_pct")
        if self.valid_from and self.valid_until and self.valid_from > self.valid_until:
            raise ValueError("监控规则 valid_from 不能晚于 valid_until")
        if self.threshold_mode == "basket_open":
            if (not self.members or len(dict(self.members)) != len(self.members) or self.threshold is not None
                    or self.valid_from is None or self.valid_until is None):
                raise ValueError("跨日开板组合须指定唯一成员、完整窗口且不设固定价格")
        elif self.members:
            raise ValueError("成员仅适用于组合规则")
        elif self.threshold_mode == "fixed":
            if self.threshold is None:
                raise ValueError("固定阈值规则必须提供 threshold")
        elif self.threshold_mode in ("daily_up_limit", "daily_up_limit_break"):
            if self.threshold is not None:
                raise ValueError("每日涨停价规则不得同时提供固定 threshold")
            if self.threshold_mode == "daily_up_limit_break" and (
                self.direction != "below" or self.inclusive
            ):
                raise ValueError("炸板规则必须严格低于涨停价")
        elif self.threshold_mode in ("previous_close_ma", "intraday_ma"):
            if self.threshold is not None:
                raise ValueError("前收盘均线规则不得同时提供固定 threshold")
            if (
                isinstance(self.threshold_window, bool)
                or not isinstance(self.threshold_window, int)
                or self.threshold_window <= 0
            ):
                raise ValueError("前收盘均线规则必须提供正整数 threshold_window")
            if not str(self.threshold_provider or "").strip():
                raise ValueError("前收盘均线规则必须提供 threshold_provider")
            if self.threshold_mode == "intraday_ma" and self.threshold_window < 2:
                raise ValueError("动态盘中均线窗口必须至少为2")
        else:
            raise ValueError(f"不支持的阈值模式: {self.threshold_mode}")
        if self.value_mode not in ("price", "daily_pct_change", "session_high"):
            raise ValueError(f"不支持的比较值模式: {self.value_mode}")
        if self.value_mode == "daily_pct_change" and self.threshold_mode != "fixed":
            raise ValueError("单日涨跌幅比较值仅支持固定百分比阈值")
        if self.value_mode == "session_high" and self.threshold_mode != "fixed":
            raise ValueError("日内最高价比较值仅支持固定阈值")
        if self.threshold is not None:
            value = float(self.threshold)
            if not math.isfinite(value):
                raise ValueError("固定阈值必须为有限数")
            if self.value_mode in ("price", "session_high") and value <= 0:
                raise ValueError("价格阈值必须为正数")

    def resolve_threshold(
        self,
        quote: dict,
        *,
        historical_closes: Iterable[float] | None = None,
    ) -> float:
        """从固定配置或当日实时行情解析本次比较阈值。"""
        if self.threshold_mode == "fixed":
            return float(self.threshold)
        if self.threshold_mode in ("previous_close_ma", "intraday_ma"):
            closes = list(historical_closes or [])
            expected = self.threshold_window - (self.threshold_mode == "intraday_ma")
            if len(closes) != expected:
                raise ValueError(
                    f"前收盘均线需要 {expected} 个完整收盘价，实际 {len(closes)} 个"
                )
            values: list[float] = []
            for raw in closes:
                try:
                    value = float(raw)
                except (TypeError, ValueError) as exc:
                    raise ValueError("前收盘均线包含非法收盘价") from exc
                if not math.isfinite(value) or value <= 0:
                    raise ValueError("前收盘均线包含非有限或非正收盘价")
                values.append(value)
            if self.threshold_mode == "intraday_ma":
                values.append(self.resolve_value(quote))
            return sum(values) / len(values)
        try:
            pre_close = float(quote.get("pre_close"))
        except (TypeError, ValueError):
            pre_close = None
        prices = compute_limit_prices(
            pre_close,
            self.code,
            name=str(quote.get("name") or self.instrument_name),
        )
        up_limit = prices.get("up_limit")
        if up_limit is None:
            raise ValueError("无法根据前收盘价计算当日涨停价")
        return float(up_limit)

    def is_active(self, price: float, *, threshold: float | None = None) -> bool:
        resolved = self.threshold if threshold is None else threshold
        if resolved is None:
            raise ValueError("动态阈值规则必须先解析本次阈值")
        if self.direction == "near":
            if not math.isfinite(price) or not math.isfinite(resolved) or resolved <= 0:
                raise ValueError("附近监控比较值或均线非法")
            distance = abs(round((price / resolved - 1.0) * 100.0, 8))
            return distance <= self.proximity_pct if self.inclusive else distance < self.proximity_pct
        if self.direction == "below":
            if self.threshold_mode == "intraday_ma":
                # 动态MA缓存的增量浮点误差不能把贴线误判为穿线；
                # 规范到8位小数，精度远小于股票最小报价单位。
                distance = round(price - resolved, 8)
                return distance <= 0 if self.inclusive else distance < 0
            return price <= resolved if self.inclusive else price < resolved
        if self.direction == "above":
            if self.threshold_mode == "intraday_ma":
                distance = round(price - resolved, 8)
                return distance >= 0 if self.inclusive else distance > 0
            return price >= resolved if self.inclusive else price > resolved
        raise ValueError(f"不支持的监控方向: {self.direction}")

    def resolve_value(self, quote: dict) -> float:
        """解析规则实际比较值；涨跌幅统一由最新点位与昨收计算。"""
        try:
            price = float(quote.get("price"))
        except (TypeError, ValueError) as exc:
            raise ValueError("最新价非法") from exc
        if not math.isfinite(price) or price <= 0:
            raise ValueError("最新价非有限或非正数")
        if self.value_mode == "price":
            return price
        if self.value_mode == "session_high":
            try:
                session_high = float(quote.get("high"))
            except (TypeError, ValueError) as exc:
                raise ValueError("日内最高价非法") from exc
            if not math.isfinite(session_high) or session_high <= 0:
                raise ValueError("日内最高价非有限或非正数")
            if session_high < price:
                raise ValueError("日内最高价低于最新价")
            return session_high
        try:
            pre_close = float(quote.get("pre_close"))
        except (TypeError, ValueError) as exc:
            raise ValueError("实时前收盘价非法") from exc
        if not math.isfinite(pre_close) or pre_close <= 0:
            raise ValueError("实时前收盘价非有限或非正数")
        # 规范到 8 位小数，避免 96/100 在二进制浮点中变成
        # -4.0000000000000036，导致“恰好 -4%”被严格小于误判为触发。
        return round((price / pre_close - 1.0) * 100.0, 8)

    def is_effective_on(self, trade_date: date) -> bool:
        """判断规则是否在给定上海自然日有效，日期边界均包含。"""
        if self.valid_from is not None and trade_date < self.valid_from:
            return False
        if self.valid_until is not None and trade_date > self.valid_until:
            return False
        return True

    @property
    def action_text(self) -> str:
        if self.action_label:
            return self.action_label
        return "跌破" if self.direction == "below" else "突破"


SSE_COMPOSITE_RECLAIM_3955 = MonitorRule(
    rule_id="sse-composite-reclaim-3955",
    instrument_name="上证指数",
    code="000001.SH",
    threshold=3955.0,
    direction="above",
    inclusive=True,
    emit_on_initial_match=False,
    action_label="站上",
)


# 上证为组合条件的必要项；两条或条件、同批证据及去重见 divergence.py。
SHANGHAI_BREADTH_DIVERGENCE = MonitorRule(
    rule_id="shanghai-breadth-divergence-20261130", instrument_name="上证指数",
    code="000001.SH", threshold=3544.431, direction="above", inclusive=True,
    action_label="守住", valid_from=date(2026, 11, 30), valid_until=date(2026, 11, 30),
    threshold_label="11月27日阳线实体中点", value_unit="点",
)

GRINM_MATERIALS_BELOW_MA5 = MonitorRule(
    rule_id="grinm-materials-below-ma5-20261130-1204", instrument_name="有研新材",
    code="600206.SH", threshold=None, direction="below",
    valid_from=date(2026, 11, 30), valid_until=date(2026, 12, 4),
    value_label="价格", value_unit="元", threshold_mode="intraday_ma",
    threshold_window=5, threshold_provider="tushare", threshold_label="动态前复权MA5",
)


BANK_BELOW_DAILY_MA20_20261130_1202 = MonitorRule(
    rule_id="bank-below-daily-ma20-20261130-1202", instrument_name="银行（通达信研究行业）",
    code="881385.TDX", threshold=None, direction="below", inclusive=False,
    emit_on_initial_match=True, provider="tdx", threshold_mode="intraday_ma",
    threshold_window=20, threshold_period="day", threshold_history_mode="index",
    threshold_provider="tdx", threshold_label="动态20日均线", value_unit="点",
    valid_from=date(2026, 11, 30), valid_until=date(2026, 12, 2),
)


NANJIGUANG_BELOW_MA5_20261130_1204 = MonitorRule(
    rule_id="nanjiguang-below-ma5-20261130-1204", instrument_name="南极光",
    code="300940.SZ", threshold=None, direction="below", inclusive=False,
    emit_on_initial_match=True, valid_from=date(2026, 11, 30), valid_until=date(2026, 12, 4),
    value_label="价格", value_unit="元", threshold_mode="intraday_ma",
    threshold_window=5, threshold_provider="tushare", threshold_label="动态前复权MA5",
)


LITONG_ELECTRONICS_BELOW_123_92_20260811 = MonitorRule(
    rule_id="litong-electronics-below-123-92-20260811",
    instrument_name="利通电子",
    code="603629.SH",
    threshold=123.92,
    direction="below",
    inclusive=False,
    emit_on_initial_match=True,
    valid_from=date(2026, 8, 11),
    valid_until=date(2026, 8, 11),
    value_label="价格",
    value_unit="元",
)


STAR50_BREAKOUT_1700_20260821_24 = MonitorRule(
    rule_id="star50-breakout-1700-20260821-24",
    instrument_name="科创50",
    code="000688.SH",
    threshold=1700.0,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 8, 21),
    valid_until=date(2026, 8, 24),
)


KAILAIYING_BREAKOUT_172_26_20260821_24 = MonitorRule(
    rule_id="kailaiying-breakout-172-26-20260821-24",
    instrument_name="凯莱英",
    code="002821.SZ",
    threshold=172.26,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 8, 21),
    valid_until=date(2026, 8, 24),
    value_label="价格",
    value_unit="元",
)


GUOCI_MATERIALS_BELOW_67_22_20260831 = MonitorRule(
    rule_id="guoci-materials-below-67-22-20260831",
    instrument_name="国瓷材料",
    code="300285.SZ",
    threshold=67.22,
    direction="below",
    inclusive=False,
    emit_on_initial_match=True,
    valid_from=date(2026, 8, 31),
    valid_until=date(2026, 8, 31),
    value_label="价格",
    value_unit="元",
)


ZHONGKE_FEICE_BELOW_PREVIOUS_MA5_20260831_0902 = MonitorRule(
    rule_id="zhongke-feice-below-previous-ma5-20260831-0902",
    instrument_name="中科飞测",
    code="688361.SH",
    threshold=None,
    direction="below",
    inclusive=False,
    emit_on_initial_match=True,
    valid_from=date(2026, 8, 31),
    valid_until=date(2026, 9, 2),
    value_label="价格",
    value_unit="元",
    threshold_mode="previous_close_ma",
    threshold_label="5日均线（前5个已收盘交易日）",
    threshold_window=5,
    threshold_provider="tushare",
)


THS_ALL_A_HUSHEN_DAILY_DROP_OVER_4PCT = MonitorRule(
    rule_id="ths-all-a-hushen-daily-drop-over-4pct",
    instrument_name="同花顺全A（沪深）",
    code="883421.THS",
    threshold=-4.0,
    direction="below",
    provider="tonghuashun",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="跌破",
    value_label="单日涨跌幅",
    value_unit="%",
    threshold_label="单日涨跌幅监控线",
    value_mode="daily_pct_change",
)


# 已到期的历史规则保留供审计，不再加入默认监控。
FANGSHENG_REACH_11_11_20260903_16 = MonitorRule(
    rule_id="fangsheng-reach-11-11-20260903-16",
    instrument_name="方盛制药",
    code="603998.SH",
    threshold=11.11,
    direction="above",
    inclusive=True,
    emit_on_initial_match=True,
    action_label="达到或高于",
    valid_from=date(2026, 9, 3),
    valid_until=date(2026, 9, 16),
    value_label="价格",
    value_unit="元",
)


FANGSHENG_REACH_11_11_20260921_1012 = MonitorRule(
    rule_id="fangsheng-reach-11-11-20260921-1012",
    instrument_name="方盛制药",
    code="603998.SH",
    threshold=11.11,
    direction="above",
    inclusive=True,
    emit_on_initial_match=True,
    action_label="达到或高于",
    valid_from=date(2026, 9, 21),
    valid_until=date(2026, 10, 12),
    value_label="价格",
    value_unit="元",
)


MEDICILON_BELOW_87_65_20260907_1006 = MonitorRule(
    rule_id="medicilon-below-87-65-20260907-1006",
    instrument_name="美迪西",
    code="688202.SH",
    threshold=87.65,
    direction="below",
    inclusive=False,
    emit_on_initial_match=True,
    valid_from=date(2026, 9, 7),
    valid_until=date(2026, 10, 6),
    value_label="价格",
    value_unit="元",
)


HAOXIANGNI_BREAKOUT_11_24_20260909_22 = MonitorRule(
    rule_id="haoxiangni-breakout-11-24-20260909-22",
    instrument_name="好想你",
    code="002582.SZ",
    threshold=11.24,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 9, 9),
    valid_until=date(2026, 9, 22),
    value_label="价格",
    value_unit="元",
)


PINWO_FOODS_BREAKOUT_25_89_20260909_22 = MonitorRule(
    rule_id="pinwo-foods-breakout-25-89-20260909-22",
    instrument_name="品渥食品",
    code="300892.SZ",
    threshold=25.89,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 9, 9),
    valid_until=date(2026, 9, 22),
    value_label="价格",
    value_unit="元",
)


LIANGPIN_STORE_BREAKOUT_10_17_20260909_22 = MonitorRule(
    rule_id="liangpin-store-breakout-10-17-20260909-22",
    instrument_name="良品铺子",
    code="603719.SH",
    threshold=10.17,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 9, 9),
    valid_until=date(2026, 9, 22),
    value_label="价格",
    value_unit="元",
)


# 2026-09-17 已由41.96元规则替换；仅保留历史定义，不加入默认监控。
DAJIN_HEAVY_BREAKOUT_35_95_20260912_18 = MonitorRule(
    rule_id="dajin-heavy-breakout-35-95-20260912-18",
    instrument_name="大金重工",
    code="002487.SZ",
    threshold=35.95,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 9, 12),
    valid_until=date(2026, 9, 18),
    value_label="价格",
    value_unit="元",
)


DAJIN_HEAVY_BREAKOUT_41_96_20260917_28 = MonitorRule(
    rule_id="dajin-heavy-breakout-41-96-20260917-28",
    instrument_name="大金重工",
    code="002487.SZ",
    threshold=41.96,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 9, 17),
    valid_until=date(2026, 9, 28),
    value_label="价格",
    value_unit="元",
)


CHANGCHUN_GAS_NEAR_MA20_20260914_22 = MonitorRule(
    rule_id="changchun-gas-near-ma20-20260914-22",
    instrument_name="长春燃气",
    code="600333.SH",
    threshold=None,
    direction="near",
    inclusive=True,
    proximity_pct=1.0,
    emit_on_initial_match=True,
    action_label="进入",
    valid_from=date(2026, 9, 14),
    valid_until=date(2026, 9, 22),
    value_label="价格",
    value_unit="元",
    threshold_mode="intraday_ma",
    threshold_window=20,
    threshold_provider="tushare",
    threshold_label="动态前复权MA20附近",
)


CHANGCHUN_GAS_RECLAIM_MA5_20260914_22 = MonitorRule(
    rule_id="changchun-gas-reclaim-ma5-20260914-22",
    instrument_name="长春燃气",
    code="600333.SH",
    threshold=None,
    direction="above",
    inclusive=False,
    # “重新站上”须有同日不高于均线的观测，初始已在线上不补报。
    emit_on_initial_match=False,
    action_label="重新站上",
    valid_from=date(2026, 9, 14),
    valid_until=date(2026, 9, 22),
    value_label="价格",
    value_unit="元",
    threshold_mode="intraday_ma",
    threshold_window=5,
    threshold_provider="tushare",
    threshold_label="动态前复权MA5",
)


FULONGMA_BREAKOUT_14_36_20260916_24 = MonitorRule(
    rule_id="fulongma-breakout-14-36-20260916-24",
    instrument_name="福龙马",
    code="603686.SH",
    threshold=14.36,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 9, 16),
    valid_until=date(2026, 9, 24),
    value_label="价格",
    value_unit="元",
)


# 2026-09-16 用户下线：仅保留历史定义，不加入默认监控。
YOUYAN_SILICON_BREAKOUT_46_14_20260916_30 = MonitorRule(
    rule_id="youyan-silicon-breakout-46-14-20260916-30",
    instrument_name="有研硅",
    code="688432.SH",
    threshold=46.14,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 9, 16),
    valid_until=date(2026, 9, 30),
    value_label="价格",
    value_unit="元",
)


SHUANGXING_MATERIALS_BREAKOUT_12_98_20260917_1016 = MonitorRule(
    rule_id="shuangxing-materials-breakout-12-98-20260917-1016",
    instrument_name="双星新材",
    code="002585.SZ",
    threshold=12.98,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 9, 17),
    valid_until=date(2026, 10, 16),
    value_label="价格",
    value_unit="元",
)


SUNWODA_BREAKOUT_19_94_20260917_28 = MonitorRule(
    rule_id="sunwoda-breakout-19-94-20260917-28",
    instrument_name="欣旺达",
    code="300207.SZ",
    threshold=19.94,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 9, 17),
    valid_until=date(2026, 9, 28),
    value_label="价格",
    value_unit="元",
)


FEILONG_BREAKOUT_57_16_20260917_1008 = MonitorRule(
    rule_id="feilong-breakout-57-16-20260917-1008",
    instrument_name="飞龙股份",
    code="002536.SZ",
    threshold=57.16,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 9, 17),
    valid_until=date(2026, 10, 8),
    value_label="价格",
    value_unit="元",
)


FEILONG_RECLAIM_MA5_20260921_23 = MonitorRule(
    rule_id="feilong-reclaim-ma5-20260921-23",
    instrument_name="飞龙股份",
    code="002536.SZ",
    threshold=None,
    direction="above",
    inclusive=False,
    # 沿用均线上穿口径：同日先观测到不高于均线，首次已在线上不补报。
    emit_on_initial_match=False,
    action_label="重新站上",
    valid_from=date(2026, 9, 21),
    valid_until=date(2026, 9, 23),
    value_label="价格",
    value_unit="元",
    threshold_mode="intraday_ma",
    threshold_window=5,
    threshold_provider="tushare",
    threshold_label="动态前复权MA5",
)


# 2026-09-23 用户下线：仅保留历史定义，不加入默认监控。
KEXIANG_BELOW_108_30_20260922_1008 = MonitorRule(
    rule_id="kexiang-below-108-30-20260922-1008",
    instrument_name="科翔股份",
    code="300903.SZ",
    threshold=108.30,
    direction="below",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="跌破",
    valid_from=date(2026, 9, 22),
    valid_until=date(2026, 10, 8),
    value_label="价格",
    value_unit="元",
)


YOUYAN_SILICON_BREAKOUT_57_96_20260922_1008 = MonitorRule(
    rule_id="youyan-silicon-breakout-57-96-20260922-1008",
    instrument_name="有研硅",
    code="688432.SH",
    threshold=57.96,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 9, 22),
    valid_until=date(2026, 10, 8),
    value_label="价格",
    value_unit="元",
)


NANHUA_BIO_BOARD_BREAK_20260923 = MonitorRule(
    rule_id="nanhua-bio-board-break-20260923",
    instrument_name="南华生物",
    code="000504.SZ",
    threshold=None,
    direction="below",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="低于",
    valid_from=date(2026, 9, 23),
    valid_until=date(2026, 9, 23),
    value_label="价格",
    value_unit="元",
    threshold_mode="daily_up_limit",
    threshold_label="当日涨停价",
)


# 2026-09-24 开盘前新增；9月24、28、29日共3个开放日，中秋休市不计入。
ZHONGCAI_TECH_BELOW_59_00_20260924_29 = MonitorRule(
    rule_id="zhongcai-tech-below-59-00-20260924-29",
    instrument_name="中材科技",
    code="002080.SZ",
    threshold=59.00,
    direction="below",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="跌破",
    valid_from=date(2026, 9, 24),
    valid_until=date(2026, 9, 29),
    value_label="价格",
    value_unit="元",
)


# 2026-09-29 开盘前新增；七个开放日截至10月14日，国庆与周末不计入。
CHIPOWER_REACH_37_11_20260929_1014 = MonitorRule(
    rule_id="chipower-reach-37-11-20260929-1014",
    instrument_name="气派科技",
    code="688216.SH",
    threshold=37.11,
    direction="below",
    inclusive=True,
    emit_on_initial_match=True,
    action_label="跌至",
    valid_from=date(2026, 9, 29),
    valid_until=date(2026, 10, 14),
    value_label="价格",
    value_unit="元",
)


# 2026-09-29 开盘前新增；9月29、30日和10月8日共3个开放日。
ROCKCHIP_BELOW_203_90_20260929_1008 = MonitorRule(
    rule_id="rockchip-below-203-90-20260929-1008",
    instrument_name="瑞芯微",
    code="603893.SH",
    threshold=203.90,
    direction="below",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="跌破",
    valid_from=date(2026, 9, 29),
    valid_until=date(2026, 10, 8),
    value_label="价格",
    value_unit="元",
)


ROCKCHIP_ABOVE_219_02_20260929_1008 = MonitorRule(
    rule_id="rockchip-above-219-02-20260929-1008",
    instrument_name="瑞芯微",
    code="603893.SH",
    threshold=219.02,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 9, 29),
    valid_until=date(2026, 10, 8),
    value_label="价格",
    value_unit="元",
)


# 2026-09-29 盘中新增，启用后开始观察；含当日共3个开放日。
XIANDAO_BREAKOUT_49_72_20260929_1008 = MonitorRule(
    rule_id="xiandao-breakout-49-72-20260929-1008",
    instrument_name="先导基电",
    code="600641.SH",
    threshold=49.72,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 9, 29),
    valid_until=date(2026, 10, 8),
    value_label="价格",
    value_unit="元",
)


# 2026-10-08 收盘后新增；从下一开放日起计满10个交易日。
SGMICRO_BREAKOUT_103_41_20261009_22 = MonitorRule(
    rule_id="sgmicro-breakout-103-41-20261009-22",
    instrument_name="圣邦股份",
    code="300661.SZ",
    threshold=103.41,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 10, 9),
    valid_until=date(2026, 10, 22),
    value_label="价格",
    value_unit="元",
)


# 2026-10-12 盘前按截图新增；7个开放日为12～16日、19日和20日。
SSE_COMPOSITE_BREAKOUT_3870_20261012_20 = MonitorRule(
    rule_id="sse-composite-breakout-3870-20261012-20",
    instrument_name="上证指数",
    code="000001.SH",
    threshold=3870.0,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 10, 12),
    valid_until=date(2026, 10, 20),
    value_unit="点",
    threshold_label="压力位",
)


SSE_COMPOSITE_BREAKOUT_3930_20261012_20 = MonitorRule(
    rule_id="sse-composite-breakout-3930-20261012-20",
    instrument_name="上证指数",
    code="000001.SH",
    threshold=3930.0,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 10, 12),
    valid_until=date(2026, 10, 20),
    value_unit="点",
    threshold_label="压力位",
)


CHINEXT_BREAKOUT_3140_20261012_20 = MonitorRule(
    rule_id="chinext-breakout-3140-20261012-20",
    instrument_name="创业板指",
    code="399006.SZ",
    threshold=3140.0,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 10, 12),
    valid_until=date(2026, 10, 20),
    value_unit="点",
    threshold_label="压力位",
)


STAR200_BREAKOUT_1400_20261012_20 = MonitorRule(
    rule_id="star200-breakout-1400-20261012-20",
    instrument_name="科创200",
    code="000699.SH",
    threshold=1400.0,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 10, 12),
    valid_until=date(2026, 10, 20),
    value_unit="点",
    threshold_label="压力位",
)


CSI1000_BREAKOUT_7340_20261012_20 = MonitorRule(
    rule_id="csi1000-breakout-7340-20261012-20",
    instrument_name="中证1000",
    code="000852.SH",
    threshold=7340.0,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 10, 12),
    valid_until=date(2026, 10, 20),
    value_unit="点",
    threshold_label="压力位",
)


# 接续原规则10月12日到期后的7个开放日；不改旧定义或历史账本。
FANGSHENG_REACH_11_11_20261013_21 = MonitorRule(
    rule_id="fangsheng-reach-11-11-20261013-21",
    instrument_name="方盛制药",
    code="603998.SH",
    threshold=11.11,
    direction="above",
    inclusive=True,
    emit_on_initial_match=True,
    action_label="达到或高于",
    valid_from=date(2026, 10, 13),
    valid_until=date(2026, 10, 21),
    value_label="价格",
    value_unit="元",
)


YILI_BELOW_27_31_20261013_26 = MonitorRule(
    rule_id="yili-below-27-31-20261013-26",
    instrument_name="伊利股份",
    code="600887.SH",
    threshold=27.31,
    direction="below",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="跌破",
    valid_from=date(2026, 10, 13),
    valid_until=date(2026, 10, 26),
    value_label="价格",
    value_unit="元",
)


XUANJI_BREAKOUT_3_76_20261014_16 = MonitorRule(
    rule_id="xuanji-breakout-3-76-20261014-16",
    instrument_name="旋极信息",
    code="300324.SZ",
    threshold=3.76,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 10, 14),
    valid_until=date(2026, 10, 16),
    value_label="价格",
    value_unit="元",
)


GRINM_MATERIALS_BELOW_42_40_20261014_16 = MonitorRule(
    rule_id="grinm-materials-below-42-40-20261014-16",
    instrument_name="有研新材",
    code="600206.SH",
    threshold=42.40,
    direction="below",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="跌破",
    valid_from=date(2026, 10, 14),
    valid_until=date(2026, 10, 16),
    value_label="价格",
    value_unit="元",
)


GRINM_MATERIALS_NEAR_MA20_20261125_1201 = MonitorRule(
    rule_id="grinm-materials-near-ma20-20261125-1201",
    instrument_name="有研新材",
    code="600206.SH",
    threshold=None,
    direction="near",
    inclusive=True,
    proximity_pct=1.0,
    emit_on_initial_match=True,
    action_label="进入",
    valid_from=date(2026, 11, 25),
    valid_until=date(2026, 12, 1),
    value_label="价格",
    value_unit="元",
    threshold_mode="intraday_ma",
    threshold_window=20,
    threshold_provider="tushare",
    threshold_label="动态前复权MA20附近",
)


# 12月8日盘前新增，复用既有动态前复权均线附近提醒。
GRINM_MATERIALS_NEAR_MA30_20261208_10 = MonitorRule(
    rule_id="grinm-materials-near-ma30-20261208-10",
    instrument_name="有研新材",
    code="600206.SH",
    threshold=None,
    direction="near",
    inclusive=True,
    proximity_pct=1.0,
    emit_on_initial_match=True,
    action_label="进入",
    valid_from=date(2026, 12, 8),
    valid_until=date(2026, 12, 10),
    value_label="价格",
    value_unit="元",
    threshold_mode="intraday_ma",
    threshold_window=30,
    threshold_provider="tushare",
    threshold_label="动态前复权MA30附近",
)


XIANGYANG_BEARING_BREAKOUT_11_97_20261014_22 = MonitorRule(
    rule_id="xiangyang-bearing-breakout-11-97-20261014-22",
    instrument_name="襄阳轴承",
    code="000678.SZ",
    threshold=11.97,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 10, 14),
    valid_until=date(2026, 10, 22),
    value_label="价格",
    value_unit="元",
)


# 未到期伊利追加在旧窗口之后；已到期方盛从下一个开放日恢复，不追补空档。
YILI_BELOW_27_31_20261027_1109 = MonitorRule(
    rule_id="yili-below-27-31-20261027-1109",
    instrument_name="伊利股份",
    code="600887.SH",
    threshold=27.31,
    direction="below",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="跌破",
    valid_from=date(2026, 10, 27),
    valid_until=date(2026, 11, 9),
    value_label="价格",
    value_unit="元",
)


FANGSHENG_REACH_11_11_20261026_1106 = MonitorRule(
    rule_id="fangsheng-reach-11-11-20261026-1106",
    instrument_name="方盛制药",
    code="603998.SH",
    threshold=11.11,
    direction="above",
    inclusive=True,
    emit_on_initial_match=True,
    action_label="达到或高于",
    valid_from=date(2026, 10, 26),
    valid_until=date(2026, 11, 6),
    value_label="价格",
    value_unit="元",
)


YUNHAN_BELOW_105_49_20261026_30 = MonitorRule(
    rule_id="yunhan-below-105-49-20261026-30",
    instrument_name="云汉芯城",
    code="301563.SZ",
    threshold=105.49,
    direction="below",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="跌破",
    valid_from=date(2026, 10, 26),
    valid_until=date(2026, 10, 30),
    value_label="价格",
    value_unit="元",
)


STAR50_BELOW_1257_20261027_1109 = MonitorRule(
    rule_id="star50-below-1257-20261027-1109",
    instrument_name="科创50",
    code="000688.SH",
    threshold=1257.0,
    direction="below",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="跌破",
    valid_from=date(2026, 10, 27),
    valid_until=date(2026, 11, 9),
)


CSI2000_BELOW_2585_35_20261030_1109 = MonitorRule(
    rule_id="csi2000-below-2585-35-20261030-1109",
    instrument_name="中证2000",
    code="932000.CSI",
    threshold=2585.35,
    direction="below",
    provider="eastmoney",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="跌破",
    valid_from=date(2026, 10, 30),
    valid_until=date(2026, 11, 9),
)


AVG_PRICE_NEAR_26_20261102_27 = MonitorRule(
    rule_id="avg-price-near-26-20261102-27",
    instrument_name="平均股价",
    code="880003.TDX",
    threshold=26.0,
    direction="near",
    provider="tdx",
    inclusive=True,
    proximity_pct=1.0,
    emit_on_initial_match=True,
    action_label="临近",
    threshold_label="监控价",
    value_label="分钟价",
    value_unit="元",
    valid_from=date(2026, 11, 2),
    valid_until=date(2026, 11, 27),
)


AVG_PRICE_BELOW_20_40_20261125_26 = MonitorRule(
    rule_id="avg-price-below-20-40-20261125-26",
    instrument_name="平均股价",
    code="880003.TDX",
    threshold=20.40,
    direction="below",
    provider="tdx",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="跌破",
    threshold_label="监控价",
    value_label="分钟价",
    value_unit="元",
    valid_from=date(2026, 11, 25),
    valid_until=date(2026, 11, 26),
)


ANTU_BIO_NEAR_WEEKLY_MA5_20261103_30 = MonitorRule(
    rule_id="antu-bio-near-weekly-ma5-20261103-30",
    instrument_name="安图生物",
    code="603658.SH",
    threshold=None,
    direction="near",
    inclusive=True,
    proximity_pct=1.0,
    threshold_mode="intraday_ma",
    threshold_window=5,
    threshold_period="week",
    threshold_provider="tushare",
    threshold_label="动态五周均线",
    action_label="临近",
    value_label="价格",
    value_unit="元",
    valid_from=date(2026, 11, 3),
    valid_until=date(2026, 11, 30),
)


ICBC_BELOW_8_88_20261125_1201 = MonitorRule(
    rule_id="icbc-below-8-88-20261125-1201",
    instrument_name="工商银行",
    code="601398.SH",
    threshold=8.88,
    direction="below",
    provider="sina",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="跌破",
    value_label="价格",
    value_unit="元",
    valid_from=date(2026, 11, 25),
    valid_until=date(2026, 12, 1),
)


ANTU_BIO_NEAR_MONTHLY_MA5_20261123_1218 = MonitorRule(
    rule_id="antu-bio-near-monthly-ma5-20261123-1218",
    instrument_name="安图生物",
    code="603658.SH",
    threshold=None,
    direction="near",
    inclusive=True,
    proximity_pct=1.0,
    threshold_mode="intraday_ma",
    threshold_window=5,
    threshold_period="month",
    threshold_provider="tushare",
    threshold_label="动态五个月均线",
    action_label="临近",
    value_label="价格",
    value_unit="元",
    valid_from=date(2026, 11, 23),
    valid_until=date(2026, 12, 18),
)


BANK_BELOW_WEEKLY_MA5_20261103_16 = MonitorRule(
    rule_id="bank-below-weekly-ma5-20261103-16",
    instrument_name="银行（通达信研究行业）",
    code="881385.TDX",
    threshold=None,
    direction="below",
    provider="tdx",
    threshold_mode="intraday_ma",
    threshold_window=5,
    threshold_period="week",
    threshold_history_mode="index",
    threshold_provider="tdx",
    threshold_label="动态五周均线",
    action_label="跌破",
    valid_from=date(2026, 11, 3),
    valid_until=date(2026, 11, 16),
)


FANYA_MICRO_NEAR_46_56_20261104_10 = MonitorRule(
    rule_id="fanya-micro-near-46-56-20261104-10",
    instrument_name="泛亚微透",
    code="688386.SH",
    threshold=46.56,
    direction="near",
    inclusive=True,
    proximity_pct=1.0,
    emit_on_initial_match=True,
    action_label="临近",
    threshold_label="监控价",
    value_label="价格",
    value_unit="元",
    valid_from=date(2026, 11, 4),
    valid_until=date(2026, 11, 10),
)


GOODIX_BREAKOUT_60_90_20261104_17 = MonitorRule(
    rule_id="goodix-breakout-60-90-20261104-17",
    instrument_name="汇顶科技",
    code="603160.SH",
    threshold=60.90,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 11, 4),
    valid_until=date(2026, 11, 17),
    value_label="价格",
    value_unit="元",
)


JUNDA_BREAKOUT_42_15_20261105_18 = MonitorRule(
    rule_id="junda-breakout-42-15-20261105-18",
    instrument_name="钧达股份",
    code="002865.SZ",
    threshold=42.15,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 11, 5),
    valid_until=date(2026, 11, 18),
    value_label="价格",
    value_unit="元",
)


ANTU_BIO_BREAKOUT_39_44_20261105_1202 = MonitorRule(
    rule_id="antu-bio-breakout-39-44-20261105-1202",
    instrument_name="安图生物",
    code="603658.SH",
    threshold=39.44,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 11, 5),
    valid_until=date(2026, 12, 2),
    value_label="价格",
    value_unit="元",
)


CHUNLI_MEDICAL_BREAKOUT_14_04_20261105_18 = MonitorRule(
    rule_id="chunli-medical-breakout-14-04-20261105-18",
    instrument_name="春立医疗",
    code="688236.SH",
    threshold=14.04,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 11, 5),
    valid_until=date(2026, 11, 18),
    value_label="价格",
    value_unit="元",
)


# 2026-11-08（休市）新增，下一开放日起5个交易日：11月9～13日。
ROCKCHIP_BELOW_209_47_20261109_13 = MonitorRule(
    rule_id="rockchip-below-209-47-20261109-13",
    instrument_name="瑞芯微",
    code="603893.SH",
    threshold=209.47,
    direction="below",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="跌破",
    valid_from=date(2026, 11, 9),
    valid_until=date(2026, 11, 13),
    value_label="价格",
    value_unit="元",
)


SHUNHAO_BREAKOUT_10_41_20261109_13 = MonitorRule(
    rule_id="shunhao-breakout-10-41-20261109-13",
    instrument_name="顺灏股份",
    code="002565.SZ",
    threshold=10.41,
    direction="above",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="突破",
    valid_from=date(2026, 11, 9),
    valid_until=date(2026, 11, 13),
    value_label="价格",
    value_unit="元",
)


# 2026-11-10起20个开放日；指数原始点位不做股票前复权。
STAR50_BELOW_MA5_20261110_1207 = MonitorRule(
    rule_id="star50-below-ma5-20261110-1207",
    instrument_name="科创50",
    code="000688.SH",
    threshold=None,
    direction="below",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="跌破",
    valid_from=date(2026, 11, 10),
    valid_until=date(2026, 12, 7),
    threshold_mode="intraday_ma",
    threshold_window=5,
    threshold_history_mode="index",
    threshold_provider="tushare",
    threshold_label="动态5日均线",
)


# 2026-11-12开盘前追加独立MA20，不替换既有MA5。
STAR50_BELOW_MA20_20261112_1209 = MonitorRule(
    rule_id="star50-below-ma20-20261112-1209",
    instrument_name="科创50",
    code="000688.SH",
    threshold=None,
    direction="below",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="跌破",
    valid_from=date(2026, 11, 12),
    valid_until=date(2026, 12, 9),
    threshold_mode="intraday_ma",
    threshold_window=20,
    threshold_history_mode="index",
    threshold_provider="tushare",
    threshold_label="动态20日均线",
)


CSI1000_BELOW_MA20_20261223_29 = MonitorRule(
    rule_id="csi1000-below-ma20-20261223-29", instrument_name="中证1000", code="000852.SH",
    threshold=None, direction="below", inclusive=False, emit_on_initial_match=True,
    action_label="跌破", valid_from=date(2026, 12, 23), valid_until=date(2026, 12, 29),
    value_unit="点", threshold_mode="intraday_ma", threshold_window=20,
    threshold_history_mode="index", threshold_provider="tushare", threshold_label="动态20日均线",
)


SIX_OPEN_DECEMBER = MonitorRule(
    rule_id="six-board-open-20261202-04", instrument_name="六股一字板全部打开", code="BASKET:20261202",
    threshold=None, threshold_mode="basket_open", threshold_label="全部成员曾打开",
    action_label="全部开板", value_label="已开板家数", value_unit="只",
    valid_from=date(2026, 12, 2), valid_until=date(2026, 12, 4),
    members=(("000158.SZ", "常山北明"), ("002197.SZ", "证通电子"), ("603373.SH", "安邦护卫"),
             ("000766.SZ", "通化金马"), ("603739.SH", "蔚蓝生物"), ("603608.SH", "天创股份")),
)


# 30分钟实收盘和斜率由 descending_close 核验；这里的固定值仅是12月8日末根的画线估算值。
STAR50_DESCENDING_CLOSE_20261209_11 = MonitorRule(
    rule_id="star50-descending-close-20261209-11", instrument_name="科创50", code="000688.SH",
    threshold=1379.91, direction="above", inclusive=False, emit_on_initial_match=True,
    action_label="站上", value_label="30分钟收盘点位", value_unit="点",
    valid_from=date(2026, 12, 9), valid_until=date(2026, 12, 11),
    threshold_label="截图下降线（估算）",
)


STAR50_BELOW_MA60_20261130 = MonitorRule(
    rule_id="star50-below-ma60-20261130", instrument_name="科创50", code="000688.SH",
    threshold=None, direction="below", inclusive=False, emit_on_initial_match=True,
    valid_from=date(2026, 11, 30), valid_until=date(2026, 11, 30),
    threshold_mode="intraday_ma", threshold_window=60, threshold_history_mode="index",
    threshold_provider="tushare", threshold_label="动态60日均线", value_unit="点",
)


# 2026-11-10盘中新增，含当日共5个开放日。
CHINEXT_BELOW_MA5_20261110_16 = MonitorRule(
    rule_id="chinext-below-ma5-20261110-16",
    instrument_name="创业板指",
    code="399006.SZ",
    threshold=None,
    direction="below",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="跌破",
    valid_from=date(2026, 11, 10),
    valid_until=date(2026, 11, 16),
    threshold_mode="intraday_ma",
    threshold_window=5,
    threshold_history_mode="index",
    threshold_provider="tushare",
    threshold_label="动态5日均线",
)


# 12月7日收盘后登记，从下一开放日起监控5个交易日。
BABI_TOUCH_MA250_20261208_14 = MonitorRule(
    rule_id="babi-touch-ma250-20261208-14", instrument_name="巴比食品", code="605338.SH",
    threshold=None, direction="below", inclusive=True, emit_on_initial_match=True,
    action_label="触及或跌破", valid_from=date(2026, 12, 8), valid_until=date(2026, 12, 14),
    value_label="价格", value_unit="元", threshold_mode="intraday_ma", threshold_window=250,
    threshold_provider="tushare", threshold_label="动态前复权250日均线（年线）",
)


# 收盘后新增，从下一开放日起监控10个交易日，触及均线也提醒。
DENGKANG_TOUCH_MA20_20261111_24 = MonitorRule(
    rule_id="dengkang-touch-ma20-20261111-24",
    instrument_name="登康口腔",
    code="001328.SZ",
    threshold=None,
    direction="below",
    inclusive=True,
    emit_on_initial_match=True,
    action_label="触及或跌破",
    valid_from=date(2026, 11, 11),
    valid_until=date(2026, 11, 24),
    value_label="价格",
    value_unit="元",
    threshold_mode="intraday_ma",
    threshold_window=20,
    threshold_provider="tushare",
    threshold_label="动态前复权MA20",
)


# 2026-11-12收盘后新增，从下一开放日起监控两个交易日，触及均线也提醒。
BESTECHNIC_TOUCH_MA20_20261113_16 = MonitorRule(
    rule_id="bestechnic-touch-ma20-20261113-16",
    instrument_name="恒玄科技",
    code="688608.SH",
    threshold=None,
    direction="below",
    inclusive=True,
    emit_on_initial_match=True,
    action_label="触及或跌破",
    valid_from=date(2026, 11, 13),
    valid_until=date(2026, 11, 16),
    value_label="价格",
    value_unit="元",
    threshold_mode="intraday_ma",
    threshold_window=20,
    threshold_provider="tushare",
    threshold_label="动态前复权MA20",
)


# 2026-11-10收盘后新增，从下一开放日起监控5个交易日。
JOINN_BELOW_MA5_20261111_17 = MonitorRule(
    rule_id="joinn-below-ma5-20261111-17",
    instrument_name="昭衍新药",
    code="603127.SH",
    threshold=None,
    direction="below",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="跌破",
    valid_from=date(2026, 11, 11),
    valid_until=date(2026, 11, 17),
    value_label="价格",
    value_unit="元",
    threshold_mode="intraday_ma",
    threshold_window=5,
    threshold_provider="tushare",
    threshold_label="动态前复权MA5",
)


# 2026-11-11盘中新增，覆盖当日及下一开放日。
RICHU_BOARD_BREAK_20261111_12 = MonitorRule(
    rule_id="richu-board-break-20261111-12",
    instrument_name="日出东方",
    code="603366.SH",
    threshold=None,
    direction="below",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="跌离",
    valid_from=date(2026, 11, 11),
    valid_until=date(2026, 11, 12),
    value_label="价格",
    value_unit="元",
    threshold_mode="daily_up_limit_break",
    threshold_label="当日涨停价",
)


# 2026-11-17盘中新增，仅当日有效。
SHUNNA_BOARD_BREAK_20261117 = MonitorRule(
    rule_id="shunna-board-break-20261117",
    instrument_name="顺钠股份",
    code="000533.SZ",
    threshold=None,
    direction="below",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="跌离",
    valid_from=date(2026, 11, 17),
    valid_until=date(2026, 11, 17),
    value_label="价格",
    value_unit="元",
    threshold_mode="daily_up_limit_break",
    threshold_label="当日涨停价",
)


# 11月25日日线下跳缺口：11月25日最高1230.40，11月24日最低1246.39；
# 仅11月27日以新浪实时行情的当日累计最高点位判断是否完全回补。
STAR50_GAP_FILL_1246_39_20261127 = MonitorRule(
    rule_id="star50-gap-fill-1246-39-20261127",
    instrument_name="科创50",
    code="000688.SH",
    threshold=1246.39,
    direction="above",
    inclusive=True,
    emit_on_initial_match=True,
    action_label="完全回补",
    valid_from=date(2026, 11, 27),
    valid_until=date(2026, 11, 27),
    value_label="日内最高点位",
    value_mode="session_high",
    threshold_label="11月25日日线下跳缺口上沿",
)


ANJING_TOUCH_WEEKLY_MA5_20261214_20270313 = MonitorRule(
    rule_id="anjing-touch-weekly-ma5-20261214-20270313",
    instrument_name="安井食品", code="603345.SH",
    threshold=None, direction="below", inclusive=True, emit_on_initial_match=True,
    action_label="触及或跌破", valid_from=date(2026, 12, 14), valid_until=date(2027, 3, 13),
    value_label="价格", value_unit="元", threshold_mode="intraday_ma", threshold_window=5,
    threshold_period="week", threshold_provider="tushare", threshold_label="动态前复权5周均线",
)


ANJING_TOUCH_MONTHLY_MA5_20261214_20270313 = MonitorRule(
    rule_id="anjing-touch-monthly-ma5-20261214-20270313",
    instrument_name="安井食品", code="603345.SH",
    threshold=None, direction="below", inclusive=True, emit_on_initial_match=True,
    action_label="触及或跌破", valid_from=date(2026, 12, 14), valid_until=date(2027, 3, 13),
    value_label="价格", value_unit="元", threshold_mode="intraday_ma", threshold_window=5,
    threshold_period="month", threshold_provider="tushare", threshold_label="动态前复权5月均线",
)


LIGAO_TOUCH_MA120_20261215_17 = MonitorRule(
    rule_id="ligao-touch-ma120-20261215-17", instrument_name="立高食品", code="300973.SZ",
    threshold=None, direction="below", inclusive=True, emit_on_initial_match=True,
    action_label="触及或跌破", valid_from=date(2026, 12, 15), valid_until=date(2026, 12, 17),
    value_label="价格", value_unit="元", threshold_mode="intraday_ma", threshold_window=120,
    threshold_provider="tushare", threshold_label="动态前复权120日均线（半年线）",
)


NORTHERN_RARE_BELOW_MA10_20261223 = MonitorRule(
    rule_id="northern-rare-below-ma10-20261223", instrument_name="北方稀土", code="600111.SH",
    threshold=None, direction="below", inclusive=False, emit_on_initial_match=True,
    action_label="跌破", valid_from=date(2026, 12, 23), valid_until=date(2026, 12, 23),
    value_label="价格", value_unit="元", threshold_mode="intraday_ma", threshold_window=10,
    threshold_provider="tushare", threshold_label="动态前复权10日均线",
)


LIGAO_TOUCH_MA10_20261217_23 = MonitorRule(
    rule_id="ligao-touch-ma10-20261217-23", instrument_name="立高食品", code="300973.SZ",
    threshold=None, direction="below", inclusive=True, emit_on_initial_match=True,
    action_label="触及或跌破", valid_from=date(2026, 12, 17), valid_until=date(2026, 12, 23),
    value_label="价格", value_unit="元", threshold_mode="intraday_ma", threshold_window=10,
    threshold_provider="tushare", threshold_label="动态前复权10日均线",
)


YANDONG_TOUCH_MA10_20261217_23 = MonitorRule(
    rule_id="yandong-touch-ma10-20261217-23", instrument_name="燕东微", code="688172.SH",
    threshold=None, direction="below", inclusive=True, emit_on_initial_match=True,
    action_label="触及或跌破", valid_from=date(2026, 12, 17), valid_until=date(2026, 12, 23),
    value_label="价格", value_unit="元", threshold_mode="intraday_ma", threshold_window=10,
    threshold_provider="tushare", threshold_label="动态前复权10日均线",
)


JUNTING_TOUCH_MA5_20261215_21 = MonitorRule(
    rule_id="junting-touch-ma5-20261215-21", instrument_name="君亭酒店", code="301073.SZ",
    threshold=None, direction="below", inclusive=True, emit_on_initial_match=True,
    action_label="触及或跌破", valid_from=date(2026, 12, 15), valid_until=date(2026, 12, 21),
    value_label="价格", value_unit="元", threshold_mode="intraday_ma", threshold_window=5,
    threshold_provider="tushare", threshold_label="动态前复权5日均线",
)


# 长期规则保留上证指数站上 3955；历史个股规则不再启用。
# 动态涨停价与前收盘均线能力由 MonitorRule.threshold_mode 统一扩展。
# 科创50 1700 与凯莱英 172.26 临时规则覆盖 8 月 21 日与 24 日两个
# 开放交易日；周末自然日仍由只读交易日历门禁拦截，不请求行情。
DEFAULT_RULES: tuple[MonitorRule, ...] = (
    SSE_COMPOSITE_RECLAIM_3955,
    LITONG_ELECTRONICS_BELOW_123_92_20260811,
    STAR50_BREAKOUT_1700_20260821_24,
    KAILAIYING_BREAKOUT_172_26_20260821_24,
    GUOCI_MATERIALS_BELOW_67_22_20260831,
    ZHONGKE_FEICE_BELOW_PREVIOUS_MA5_20260831_0902,
    THS_ALL_A_HUSHEN_DAILY_DROP_OVER_4PCT,
    FANGSHENG_REACH_11_11_20260921_1012,
    MEDICILON_BELOW_87_65_20260907_1006,
    HAOXIANGNI_BREAKOUT_11_24_20260909_22,
    PINWO_FOODS_BREAKOUT_25_89_20260909_22,
    LIANGPIN_STORE_BREAKOUT_10_17_20260909_22,
    DAJIN_HEAVY_BREAKOUT_41_96_20260917_28,
    CHANGCHUN_GAS_NEAR_MA20_20260914_22,
    CHANGCHUN_GAS_RECLAIM_MA5_20260914_22,
    FULONGMA_BREAKOUT_14_36_20260916_24,
    SHUANGXING_MATERIALS_BREAKOUT_12_98_20260917_1016,
    SUNWODA_BREAKOUT_19_94_20260917_28,
    FEILONG_BREAKOUT_57_16_20260917_1008,
    FEILONG_RECLAIM_MA5_20260921_23,
    YOUYAN_SILICON_BREAKOUT_57_96_20260922_1008,
    NANHUA_BIO_BOARD_BREAK_20260923,
    ZHONGCAI_TECH_BELOW_59_00_20260924_29,
    ROCKCHIP_BELOW_203_90_20260929_1008,
    ROCKCHIP_ABOVE_219_02_20260929_1008,
    XIANDAO_BREAKOUT_49_72_20260929_1008,
    SGMICRO_BREAKOUT_103_41_20261009_22,
    SSE_COMPOSITE_BREAKOUT_3870_20261012_20,
    SSE_COMPOSITE_BREAKOUT_3930_20261012_20,
    CHINEXT_BREAKOUT_3140_20261012_20,
    STAR200_BREAKOUT_1400_20261012_20,
    CSI1000_BREAKOUT_7340_20261012_20,
    FANGSHENG_REACH_11_11_20261013_21,
    YILI_BELOW_27_31_20261013_26,
    XUANJI_BREAKOUT_3_76_20261014_16,
    GRINM_MATERIALS_BELOW_42_40_20261014_16,
    XIANGYANG_BEARING_BREAKOUT_11_97_20261014_22,
    YILI_BELOW_27_31_20261027_1109,
    FANGSHENG_REACH_11_11_20261026_1106,
    YUNHAN_BELOW_105_49_20261026_30,
    STAR50_BELOW_1257_20261027_1109,
    CSI2000_BELOW_2585_35_20261030_1109,
    AVG_PRICE_NEAR_26_20261102_27,
    ANTU_BIO_NEAR_WEEKLY_MA5_20261103_30,
    BANK_BELOW_WEEKLY_MA5_20261103_16,
    ANTU_BIO_BREAKOUT_39_44_20261105_1202,
    CHUNLI_MEDICAL_BREAKOUT_14_04_20261105_18,
    SHUNHAO_BREAKOUT_10_41_20261109_13,
    STAR50_BELOW_MA5_20261110_1207,
    CHINEXT_BELOW_MA5_20261110_16,
    DENGKANG_TOUCH_MA20_20261111_24,
    RICHU_BOARD_BREAK_20261111_12,
    STAR50_BELOW_MA20_20261112_1209,
    CSI1000_BELOW_MA20_20261223_29,
    BESTECHNIC_TOUCH_MA20_20261113_16,
    SHUNNA_BOARD_BREAK_20261117,
    ANTU_BIO_NEAR_MONTHLY_MA5_20261123_1218,
    GRINM_MATERIALS_NEAR_MA20_20261125_1201,
    AVG_PRICE_BELOW_20_40_20261125_26,
    ICBC_BELOW_8_88_20261125_1201,
    STAR50_GAP_FILL_1246_39_20261127,
    SHANGHAI_BREADTH_DIVERGENCE,
    GRINM_MATERIALS_BELOW_MA5,
    BANK_BELOW_DAILY_MA20_20261130_1202,
    NANJIGUANG_BELOW_MA5_20261130_1204,
    STAR50_BELOW_MA60_20261130,
    SIX_OPEN_DECEMBER,
    BABI_TOUCH_MA250_20261208_14,
    GRINM_MATERIALS_NEAR_MA30_20261208_10,
    STAR50_DESCENDING_CLOSE_20261209_11,
    ANJING_TOUCH_WEEKLY_MA5_20261214_20270313,
    ANJING_TOUCH_MONTHLY_MA5_20261214_20270313,
    LIGAO_TOUCH_MA120_20261215_17,
    LIGAO_TOUCH_MA10_20261217_23,
    NORTHERN_RARE_BELOW_MA10_20261223,
    YANDONG_TOUCH_MA10_20261217_23,
    JUNTING_TOUCH_MA5_20261215_21,
)


def should_emit(
    *,
    previous_active: bool | None,
    current_active: bool,
    emit_on_initial_match: bool = True,
) -> bool:
    """按规则的首次命中策略告警；持续命中不重复。"""
    if not current_active:
        return False
    if previous_active is None:
        return emit_on_initial_match
    return previous_active is False
