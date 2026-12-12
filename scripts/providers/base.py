"""
数据提供者基类
所有数据源（tushare, akshare, eastmoney等）都继承此基类
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any


def source_failure_kind(error: object) -> str:
    """归类数据源缺口，日志不回显原始 URL 或请求参数。"""
    message = (type(error).__name__ + " " + str(error)).lower()
    if any(part in message for part in ("connection", "timeout", "disconnect", "连接", "超时", "网络")):
        return "连接失败"
    if any(part in message for part in ("无同花顺指数日线", "无匹配", "为空", "empty")):
        return "目标日无数据"
    if any(part in message for part in ("目录", "覆盖", "上限", "身份", "错位", "交易日", "无效涨跌幅")):
        return "日期或目录覆盖未通过"
    return "来源不可用"


class DataType(Enum):
    """数据类型标注"""
    FACT = "[事实]"
    JUDGMENT = "[判断]"
    RUMOR = "[传闻]"
    OPINION = "[观点]"


class Confidence(Enum):
    """置信度等级"""
    HIGH = "★★★"
    MEDIUM = "★★☆"
    LOW = "★☆☆"


class Timeliness(Enum):
    """时效性标注"""
    REALTIME = "[实时]"
    RECENT = "[近期]"
    DELAYED = "[滞后]"
    HISTORICAL = "[历史]"


@dataclass
class DataResult:
    """标准化数据结果，所有 provider 返回此格式"""
    data: Any
    source: str  # 数据来源名称
    source_url: str = ""  # 来源URL（如有）
    data_type: DataType = DataType.FACT
    confidence: Confidence = Confidence.HIGH
    timeliness: Timeliness = Timeliness.REALTIME
    fetched_at: str = field(default_factory=lambda: datetime.now().isoformat())
    note: str = ""
    error: str = ""  # 如果获取失败，记录错误信息

    @property
    def success(self) -> bool:
        return self.error == ""

    def to_dict(self) -> dict:
        result = {
            "data": self.data,
            "source": self.source,
            "data_type": self.data_type.value,
            "confidence": self.confidence.value,
            "timeliness": self.timeliness.value,
            "fetched_at": self.fetched_at,
        }
        if self.source_url:
            result["source_url"] = self.source_url
        if self.note:
            result["note"] = self.note
        if self.error:
            result["error"] = self.error
        return result


class DataProvider(ABC):
    """数据提供者基类"""

    name: str = "base"
    priority: int = 99

    def __init__(self, config: dict | None = None):
        self.config = config or {}
        self._initialized = False

    @abstractmethod
    def initialize(self) -> bool:
        """初始化连接，返回是否成功"""
        ...

    @abstractmethod
    def get_capabilities(self) -> list[str]:
        """返回此 provider 支持的数据类型列表"""
        ...

    def supports(self, data_key: str) -> bool:
        return data_key in self.get_capabilities()

    # ---- 行情数据 ----
    def get_index_daily(self, index_code: str, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_market_volume(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_stock_daily(self, stock_code: str, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_market_monthly_quotes(self, month_end: str) -> DataResult:
        """全市场指定月末月线行情（批量分页）。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_stock_ma(self, stock_code: str, date: str, periods: list[int] | None = None) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_realtime_quotes(self, codes: list[str]) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_stock_minutes(self, stock_code: str, trade_date: str) -> DataResult:
        """近期未复权1分钟原值；消费者必须核验目标时点与完整覆盖。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_stock_ticks(self, stock_code: str, trade_date: str | None = None) -> DataResult:
        """最近一个交易日的约3秒分笔成交明细（沪深个股与 ETF，不支持北交所/指数，无历史回补）。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_etf_option_chain(self, underlying: str, months: int = 2) -> DataResult:
        """ETF 期权合约链（含 T 型报价、希腊字母与隐含波动率 IV，以及标的现价）。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_institution_surveys(
        self,
        start_date: str,
        end_date: str,
        *,
        stock_code: str | None = None,
        detail: bool = False,
        limit: int = 2000,
    ) -> DataResult:
        """上市公司机构调研记录（按公告日区间查询，detail=True 返回逐机构明细）。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_daily_basic(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_adj_factor(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_stock_adj_factor_range(self, stock_code: str, start_date: str, end_date: str) -> DataResult:
        """个股区间复权因子（board-break 打分序列前复权用）。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    # ---- 股东数据 ----
    def get_holder_trade(self, stock_code: str, start_date: str, end_date: str) -> DataResult:
        """个股区间股东增减持（in_de: IN=增持 / DE=减持）。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_stock_holder_numbers(self, stock_code: str, start_date: str, end_date: str) -> DataResult:
        """股东户数公告窗口，保留截止日与公告日；非股东增减持。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    # ---- 涨跌停数据 ----
    def get_limit_up_list(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_limit_down_list(self, date: str) -> DataResult:
        """当日跌停清单。契约：data = dict{"count": int, "stocks": list[...]}。
        消费端按 dict 取 count（market_timing/scanner、collectors/market 等）；勿返裸 list。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_stock_limit_prices(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_limit_step(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_limit_cpt_list(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_theme_member_snapshot(self, date: str, theme_codes: list[str]) -> DataResult:
        """当日题材成员完整分页收据；不可用当前成分回填历史。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_concept_catalog_snapshot(self, date: str) -> DataResult:
        """同花顺当日 A 股 type=N 概念目录，包含末尾空页收据。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    # ---- 板块数据 ----
    def get_sector_rankings(self, date: str, sector_type: str = "industry") -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_sector_fund_flow(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_sector_moneyflow_ths(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_sector_moneyflow_dc(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_concept_moneyflow_ths(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_concept_moneyflow_dc(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_ths_index(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_ths_member(self, date: str, concept_names: list[str] | None = None) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_stock_concept_memberships(self, ts_codes: list[str]) -> DataResult:
        """按股票代码反查当前同花顺概念归属。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_index_classify(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    # ---- 市场宽度 ----
    def get_market_breadth(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_daily_info(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_market_moneyflow_dc(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    # ---- 资金流向 ----
    def get_northbound(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_northbound_top_stocks(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_margin_data(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_margin_detail(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    # ---- 龙虎榜 ----
    def get_dragon_tiger(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_block_trade(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    # ---- 公告 ----
    def get_stock_announcements(self, stock_code: str, start_date: str, end_date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_market_announcements(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_market_announcements_range(self, start_time: str, end_time: str) -> DataResult:
        """全市场公告（沪深京），按公告时间窗口过滤。

        :param start_time: 窗口起点 "YYYY-MM-DD HH:MM:SS"（上海时间，含）
        :param end_time: 窗口终点 "YYYY-MM-DD HH:MM:SS"（上海时间，含）
        :return: data = {"items": [{code, name, title, time, url}...] 新→旧,
                 "status": "complete"|"truncated", "raw_count": int}
        """
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_disclosure_dates(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_earnings_forecast(self, date: str) -> DataResult:
        """业绩预告（全市场，按公告日回看窗口）"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_earnings_express(self, date: str) -> DataResult:
        """业绩快报（全市场，按公告日回看窗口）"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_financial_snapshots(
        self,
        as_of_date: str,
        report_periods: list[str] | None = None,
    ) -> DataResult:
        """全市场财务快照（严格按公告日 as-of，按报告期批量拉取）。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_share_float(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_stock_st(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_suspend_list(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_suspend_change_reasons(
        self,
        trade_date: str,
        ts_codes: list[str] | None = None,
    ) -> DataResult:
        """Tushare suspend 表：按停牌日索引 change_reason（与 suspend_d 互补）。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_stk_shock(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_stk_shock_range(self, start_date: str, end_date: str) -> DataResult:
        """交易所个股异常波动区间快照。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_stk_alert(self, trade_date: str) -> DataResult:
        """交易所重点提示证券（stk_alert，与 App「重点监控」列表同源类数据）。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_stk_alert_range(self, start_date: str, end_date: str) -> DataResult:
        """交易所重点提示证券区间快照（按监控开始日期查询）。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_stk_high_shock_range(self, start_date: str, end_date: str) -> DataResult:
        """交易所严重异常波动区间快照。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_market_daily_changes(self, date: str) -> DataResult:
        """全市场个股当日涨跌幅（用于监管异动初筛降级路径）。
        契约：data = 逐股 list[{"ts_code","name","pct_chg"}]（非聚合 dict）；消费端自行聚合
        涨跌家数（market_timing/scanner._advance_decline）。date 键控、历史安全。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_stock_daily_range(self, stock_code: str, start_date: str, end_date: str) -> DataResult:
        """个股区间日线涨跌幅序列。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_index_daily_range(self, index_ts_code: str, start_date: str, end_date: str) -> DataResult:
        """指数区间日线涨跌幅序列。index_ts_code 如 000001.SH。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_index_weekly(self, index_code: str, start_date: str, end_date: str) -> DataResult:
        """获取指数周线数据"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_index_intraday_bars(self, index_code: str, start_date: str, end_date: str, *, period_minutes: int = 15) -> DataResult:
        """5/15分钟指数K线（默认15）：trade_time为上海收盘标签，amount为十进制字符串（元）。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    # ---- 外盘 ----
    def get_global_index(
        self,
        index_name: str,
        as_of_date: str | None = None,
    ) -> DataResult:
        """获取全球指数；as_of_date 可用于选择不晚于目标日的日期化快照。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_us_tickers_overnight(self, tickers: list[str]) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_commodity(
        self,
        name: str,
        as_of_date: str | None = None,
    ) -> DataResult:
        """获取商品行情；as_of_date 可用于选择不晚于目标日的日期化快照。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_post_asset_quotes(self, trade_date: str) -> DataResult:
        """获取目标日的布伦特、美元指数和 XAU/USD 报价快照。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_forex(self, pair: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_fx_swap(self, pair: str, tenor: str = "1Y") -> DataResult:
        """获取指定货币对和期限的外汇掉期点。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    # ---- 新闻 ----
    def get_market_news(self, date: str, limit: int = 10) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_stock_news(self, stock_code: str, date: str, limit: int = 10) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    # ---- 互动易 ----
    def get_investor_qa(self, stock_code: str, start_date: str, end_date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    # ---- 研报 ----
    def get_research_reports(self, stock_code: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_research_report_list(self, date: str) -> DataResult:
        """获取全市场当日研报列表"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_us_rating_changes(self, tickers: list[str], date_window: tuple[str, str]) -> DataResult:
        """美股分析师评级变动（yfinance upgrades_downgrades，窗口/方向过滤）。

        date_window: (start, end)，每端可为 'YYYY-MM-DD' 字符串或 datetime.date（闭区间，美东日历）。
        """
        return DataResult(data=None, source=self.name, error="not implemented")

    # ---- 宏观日历 ----
    def get_macro_calendar(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    # ---- 宏观经济指标 ----
    def get_macro_indicators(self, date: str = "", periods: int = 6) -> DataResult:
        """宏观经济指标（PMI/CPI/M2/LPR/社融），各取最近 periods 期及同比走势。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_macro_calendar_range(self, from_date: str, to_date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    # ---- 交易日历 ----
    def is_trade_day(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_trade_calendar(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_stock_basic_list(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_stock_universe_as_of(self, date: str, *, exact_day: bool = False) -> DataResult:
        """目标月份曾处于上市状态的 A 股代码宇宙（含后续退市股）。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_stock_basic_batch(self, ts_codes: list[str]) -> DataResult:
        """按 ts_code 列表批量查询 stock_basic（名称补全）。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_stock_business_profiles(self, ts_codes: list[str]) -> DataResult:
        """按 ts_code 批量查询主营资料。

        成功时 ``data`` 为规范代码到逐票字典的映射；逐票统一包含 ``ts_code``、
        ``profile_status``（ok/missing/source_failed）、简介、主营、经营范围、产品列表、
        来源与错误字段。部分逐票失败不改变顶层成功语义；全部逐票均失败或
        Provider 整体不可用等批次级故障必须返回顶层 ``error`` 以允许注册表降级。
        """
        return DataResult(data=None, source=self.name, error="not implemented")

    # ---- 成交额排名 ----
    def get_top_volume_stocks(self, date: str, top_n: int = 20) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    # ---- ETF 净申购 ----
    def get_etf_flow(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    # ---- 港股指数 ----
    def get_hk_indices(self, date: str) -> DataResult:
        return DataResult(data=None, source=self.name, error="not implemented")

    # ---- 同花顺开放平台（扶摇）扩展能力 ----
    def get_auction_snapshot(self, codes: list[str], stage: str = "final") -> DataResult:
        """批量查询 A 股集合竞价快照（支持沪深京）。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_auction_short_term_benchmark(self, date: str) -> DataResult:
        """短线风向标集合竞价基准。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_auction_opportunities(
        self,
        date: str,
        *,
        warn_types: list[str] | None = None,
        market: str = "a_share",
        exclude_st: bool = False,
        thscodes: list[str] | None = None,
        max_pages: int = 10,
    ) -> DataResult:
        """集合竞价个股机会筛选。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_limit_break_pool(self, date: str) -> DataResult:
        """当日炸板股票池。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_limit_up_statistics(self, date: str) -> DataResult:
        """当日涨停封板率与各板晋级率统计。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_hot_stock_list_history(self, date: str) -> DataResult:
        """指定日期同花顺热股榜 Top30。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_hot_stock_rank_trend(self, thscode: str, start_date: str, end_date: str) -> DataResult:
        """单股历史热榜排名日线走势。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_anomaly_analysis_range(
        self,
        begin_date: str,
        end_date: str,
        thscode: str | None = None,
    ) -> DataResult:
        """按日期区间查询个股异动归因（来源陈述）。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_dragon_tiger_hithink(self, date: str, board_type: str = "all") -> DataResult:
        """同花顺龙虎榜（all / org / hot_money）。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_abnormal_monitor_list(self, state: str = "current", max_pages: int = 20) -> DataResult:
        """同花顺异动/重点监控列表。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_intraday_anomaly_stocks(self, codes: list[str]) -> DataResult:
        """按股票代码批量查询当日实时异动归因（来源陈述）。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_skyrocket_list(self, period: str = "hour", limit: int = 50) -> DataResult:
        """同花顺人气飙升榜（hour=小时榜 / day=日榜）。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_ths_index_catalog_hithink(self, tag: str = "cn_concept") -> DataResult:
        """同花顺一手指数/板块目录（cn_concept / region / tszs / industry）。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_ths_index_constituents_hithink(self, thscode: str) -> DataResult:
        """同花顺一手指数/板块成分股列表。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_stock_notices_hithink(self, thscode: str, limit: int = 10) -> DataResult:
        """同花顺个股公告列表。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_notice_detail_hithink(self, seq: str) -> DataResult:
        """同花顺公告详情与官方结构化摘要（来源陈述）。"""
        return DataResult(data=None, source=self.name, error="not implemented")

    def get_dragon_tiger_stock_institution(self, thscode: str, date: str) -> DataResult:
        """同花顺个股龙虎榜机构买卖明细。"""
        return DataResult(data=None, source=self.name, error="not implemented")
