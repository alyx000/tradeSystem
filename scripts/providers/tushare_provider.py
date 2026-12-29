"""
Tushare 数据提供者
文档: https://tushare.pro/document/2
"""
from __future__ import annotations

from collections import Counter
import json

from utils.limit_identity import positive_streak
from utils.etf_flow import latest_etf_share_pair

import os
import logging
import math
import re
from datetime import date, datetime, timedelta
from time import monotonic
from requests import HTTPError
from .base import DataProvider, DataResult, Timeliness
from .adj_factor_evidence import FactorDayEvidence, positive_factor
from .factor_reference import confirmed_cash_ex_date, verified_reference
from .base import source_failure_kind

logger = logging.getLogger(__name__)

# 仅用于识别近年全市场快照明显截断，逐股覆盖仍由消费方按当日名单核验。
MARKET_DAY_MIN_CODES = 5000
_CONCEPT_RETIRED_MAX_MISSING = 20
_CONCEPT_RETIRED_LOOKBACK_DAYS = 6
_CONCEPT_RETIRED_REF_CALENDAR_DAYS = 45
_CONCEPT_RETIRED_REF_PROBES = 3
_CONCEPT_RETIRED_BUDGET_SECONDS = 30.0


def _is_dataframe(obj) -> bool:
    """区分真实 DataFrame 与 None/Mock，避免未配置 Mock 伪装成空表。"""
    return obj is not None and isinstance(getattr(obj, "empty", None), bool) and hasattr(obj, "to_dict")


def _parse_yyyymmdd(raw) -> str | None:
    """校验严格 8 位有效日历日期，拒绝 20261131 等非法日期。"""
    td = str(raw or "").replace("-", "")
    if not re.fullmatch(r"\d{8}", td):
        return None
    try:
        datetime.strptime(td, "%Y%m%d")
    except ValueError:
        return None
    return td


class _ConceptCoverageGap(ValueError):
    """只含已验证的目录代码和覆盖数，不携带上游请求或原始响应。"""


def _normalize_trade_date(raw) -> str | None:
    """index_global 的 trade_date 规范化为 YYYY-MM-DD；脏值返回 None。

    覆盖 NaN/NaT/None/Timestamp/带时分秒字符串/「20260522」「2026-05-22」等形态，
    避免「截至 nan」「截至 NaT」「截至 2026-05-22 00:00:00」泄漏到盘前简报。
    """
    if raw is None:
        return None
    if isinstance(raw, float) and math.isnan(raw):
        return None
    if hasattr(raw, "strftime"):  # pandas Timestamp / datetime.date
        try:
            raw = raw.strftime("%Y-%m-%d")
        except Exception:
            return None
    digits = str(raw).strip().replace("-", "")
    if len(digits) >= 8 and digits[:8].isdigit():
        d = digits[:8]
        return f"{d[:4]}-{d[4:6]}-{d[6:8]}"
    return None


def _verify_shanghai_index_rows(frame, start, end):
    """上证综指回包必须自己带出对应代码和唯一事实日，才可交给均线等消费者。"""
    from datetime import date as calendar_date

    seen = set()
    for _, row in frame.iterrows():
        raw = row["trade_date"]
        if isinstance(raw, calendar_date):
            day = raw.strftime("%Y%m%d")
        else:
            day = str(raw)
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                day = day.replace("-", "")
        if (row["ts_code"] != "000001.SH" or not re.fullmatch(r"\d{8}", day)
                or not start <= day <= end or day in seen):
            raise ValueError("上证综指行情的代码、事实日或唯一性未通过核验")
        datetime.strptime(day, "%Y%m%d")
        close = float(row["close"])
        if not math.isfinite(close) or close <= 0:
            raise ValueError("上证综指收盘无效")
        seen.add(day)


# 业绩预告/快报分页参数（STEP0 2026-06-12 实测：镜像 *_vip 接口 period 拉满 4404 行
# 单次返回未截断，cap≥4404；显式传 limit 防默认值漂移，页数上限纯防御兜底）
EARNINGS_PAGE_LIMIT = 5000
EARNINGS_MAX_PAGES = 50
_EARNINGS_DEFAULT_LOOKBACK_DAYS = 3

# 全市场三表财务快照分页参数。VIP 接口按 period 拉取，空页是唯一可信终止信号；
# limit 仅是客户端请求值，镜像可能施加更小的真实单页 cap。
FINANCIAL_PAGE_LIMIT = 5000
FINANCIAL_MAX_PAGES = 50
_FINANCIAL_COMPONENT_SPECS = {
    "fina_indicator": (
        "fina_indicator_vip",
        (
            "ts_code,ann_date,end_date,update_flag,"
            "roe,roe_waa,roe_yearly,netprofit_yoy,dt_netprofit_yoy,"
            "grossprofit_margin,netprofit_margin,or_yoy,op_yoy,"
            "debt_to_assets,assets_turn,rd_exp,profit_dedt"
        ),
    ),
    "balancesheet": (
        "balancesheet_vip",
        (
            "ts_code,ann_date,f_ann_date,end_date,report_type,comp_type,end_type,update_flag,"
            "money_cap,accounts_receiv,inventories,contract_liab,goodwill,"
            "fix_assets,cip,total_assets,total_liab,total_hldr_eqy_exc_min_int"
        ),
    ),
    "income": (
        "income_vip",
        (
            "ts_code,ann_date,f_ann_date,end_date,report_type,comp_type,end_type,update_flag,"
            "total_revenue,revenue,operate_profit,total_profit,n_income,n_income_attr_p,"
            "rd_exp,sell_exp,admin_exp,fin_exp,assets_impair_loss,credit_impa_loss"
        ),
    ),
}
_STANDARD_REPORT_PERIOD_SUFFIXES = ("0331", "0630", "0930", "1231")

# Tushare monthly 官方单页上限为 4500，而当前全市场股票数已超过该上限。
# 必须显式 offset 翻页，且以空页作为唯一结束信号。
MARKET_MONTHLY_PAGE_LIMIT = 4500
MARKET_MONTHLY_MAX_PAGES = 20
_MARKET_MONTHLY_FIELDS = (
    "ts_code,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount"
)


def _to_clean_str(val) -> str:
    """NaN / None → 空串，其余 str() 去空白；兜底过滤脏值文本。

    与 akshare provider 同名 helper 行为对齐：不能用 `str(val or "")`（NaN truthy 会漏成
    字面 'nan'）。tushare 未引入 pandas，故用 math.isnan 判 NaN。
    """
    if val is None:
        return ""
    if isinstance(val, float) and math.isnan(val):
        return ""
    s = str(val).strip()
    return "" if s.lower() in ("nan", "<na>", "none") else s


def _normalize_positive_count(value) -> int:
    """概念成员数只保留有限正整数，脏值归零交由消费端 fail-closed。"""
    if isinstance(value, bool):
        return 0
    try:
        count = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    if not math.isfinite(count) or count <= 0 or not count.is_integer():
        return 0
    return int(count)


class TushareProvider(DataProvider):
    name = "tushare"
    priority = 1

    def __init__(self, config: dict | None = None):
        super().__init__(config)
        self.pro = None
        self._sw_l1_codes: set | None = None
        self._sw_l1_parent_map: dict | None = None
        self._sw_l2_codes: set | None = None
        self._ths_concept_map: dict | None = None
        self._ths_member_cache: dict[str, list[dict]] = {}
        self._sw_member_map: dict | None = None
        self._factor_day_evidence = FactorDayEvidence()

    def initialize(self) -> bool:
        self._initialized = False
        self.pro = None
        self._initialization_error = ""
        try:
            from .tushare_transport import TushareMirrorClient
            token = self.config.get("token") or os.getenv("TUSHARE_TOKEN", "")
            if not token:
                self._initialization_error = "TUSHARE_TOKEN 未配置"
                logger.error("TUSHARE_TOKEN 未配置")
                return False
            # 直接传入本次进程的 token。``ts.set_token`` 会把凭据持久化到
            # ``~/tk.csv``，既不是 provider 初始化所需，也会让只读任务产生
            # 工作区外写入副作用。
            self.pro = TushareMirrorClient(token)
            # 测试连接
            df = self.pro.trade_cal(exchange="SSE", start_date="20260101", end_date="20260101")
            if (df is None or df.empty or not {"exchange", "cal_date", "is_open"}.issubset(df.columns)
                    or not ((df["exchange"] == "SSE") & (df["cal_date"] == "20260101")
                            & df["is_open"].isin([0, 1])).any()):
                raise ValueError("初始化日历响应为空或缺少有效目标日期")
            self._initialized = True
            return True
        except Exception as e:
            self.pro = None
            self._initialized = False
            self._initialization_error = re.sub(r"https?://\S+", "[链接已隐藏]", str(e))
            logger.error("Tushare 初始化失败: %s", self._initialization_error)
            return False

    def get_capabilities(self) -> list[str]:
        return [
            "get_index_daily",
            "get_market_volume",
            "get_stock_daily",
            "get_stock_ma",
            "get_daily_basic",
            "get_adj_factor",
            "get_stock_adj_factor_range",
            "get_holder_trade",
            "get_stock_holder_numbers",
            "get_limit_up_list",
            "get_limit_down_list",
            "get_stock_limit_prices",
            "get_limit_step",
            "get_limit_cpt_list",
            "get_theme_member_snapshot",
            "get_concept_catalog_snapshot",
            "get_sector_rankings",
            "get_sector_moneyflow_ths",
            "get_concept_moneyflow_ths",
            "get_sector_moneyflow_dc",
            "get_concept_moneyflow_dc",
            "get_ths_index",
            "get_ths_member",
            "get_stock_concept_memberships",
            "get_index_classify",
            "get_stock_sw_industry_map",
            "get_market_breadth",
            "get_daily_info",
            "get_market_moneyflow_dc",
            "get_northbound",
            "get_northbound_top_stocks",
            "get_margin_data",
            "get_margin_series",
            "get_margin_detail",
            "get_dragon_tiger",
            "get_block_trade",
            "get_etf_flow",
            "get_stock_announcements",
            "get_market_announcements",
            "get_disclosure_dates",
            "get_earnings_forecast",
            "get_earnings_express",
            "get_financial_snapshots",
            "get_market_daily_quotes",
            "get_market_monthly_quotes",
            "get_analyst_forecasts",
            "get_income_history",
            "get_share_float",
            "get_stock_st",
            "get_global_index",
            "is_trade_day",
            "get_trade_calendar",
            "get_stock_basic_list",
            "get_stock_universe_as_of",
            "get_stock_basic_batch",
            "get_stock_business_profiles",
            "get_top_volume_stocks",
            "get_suspend_list",
            "get_suspend_change_reasons",
            "get_stk_shock",
            "get_stk_shock_range",
            "get_stk_alert",
            "get_stk_alert_range",
            "get_stk_high_shock_range",
            "get_market_daily_changes",
            "get_stock_daily_range",
            "get_index_daily_range",
            "get_index_weekly",
        ]

    def _date_fmt(self, date: str) -> str:
        """统一日期格式为 YYYYMMDD"""
        return date.replace("-", "")

    def _normalize_stock_code(self, stock_code: str) -> str:
        """兼容不带交易所后缀的 6 位代码。"""
        code = str(stock_code or "").strip().upper()
        if not code:
            return code
        if "." in code:
            return code
        if code.startswith(("43", "82", "83", "87", "88", "89", "92")):
            return f"{code}.BJ"
        if code.startswith(("60", "68", "90", "51", "52", "53", "56", "58")):
            return f"{code}.SH"
        return f"{code}.SZ"

    def _normalize_stock_concept_code(self, raw) -> str | None:
        """概念归属查询专用的严格股票代码规范化。"""
        try:
            text = _to_clean_str(raw).upper()
        except Exception:
            return None
        parts = text.split(".")
        if len(parts) not in (1, 2):
            return None
        bare_code = parts[0]
        if (
            len(bare_code) != 6
            or not bare_code.isascii()
            or not bare_code.isdigit()
        ):
            return None
        canonical = self._normalize_stock_code(bare_code)
        if len(parts) == 2 and parts[1] != canonical.rsplit(".", 1)[1]:
            return None
        return canonical

    def _parse_stock_concept_member_rows(
        self,
        member_df,
        expected_code: str,
    ) -> list[dict] | None:
        """把单票回包一次性收敛为只含安全字符串的中间行。"""
        try:
            member_rows = self._df_to_records(member_df)
            parsed_rows: list[dict] = []
            for item in member_rows:
                if not isinstance(item, dict):
                    return None
                member_code = self._normalize_stock_concept_code(
                    item.get("con_code")
                )
                if member_code != expected_code:
                    return None
                parsed_rows.append(
                    {
                        "concept_code": _to_clean_str(
                            item.get("ts_code")
                        ).upper(),
                        "is_new": _to_clean_str(item.get("is_new")).upper(),
                    }
                )
            return parsed_rows
        except Exception:
            return None

    def _quarter_end_for_date(self, date: str) -> str:
        dt = datetime.strptime(date, "%Y-%m-%d")
        if dt.month <= 3:
            return f"{dt.year - 1}1231"
        if dt.month <= 6:
            return f"{dt.year}0331"
        if dt.month <= 9:
            return f"{dt.year}0630"
        return f"{dt.year}0930"

    def _clean_scalar(self, value):
        if hasattr(value, "item"):
            try:
                value = value.item()
            except Exception:
                pass
        if isinstance(value, float) and math.isnan(value):
            return None
        return value

    def _df_to_records(self, df) -> list[dict]:
        if df is None or df.empty:
            return []
        return [
            {key: self._clean_scalar(val) for key, val in row.items()}
            for row in df.to_dict(orient="records")
        ]

    def _ensure_pro(self, method_name: str) -> DataResult | None:
        if self.pro is not None and self._initialized:
            return None
        return DataResult(
            data=None,
            source=self.name,
            error=f"provider_not_initialized: {method_name}" + (
                f"; {self._initialization_error}" if getattr(self, "_initialization_error", "") else ""
            ),
        )

    def _query_records(self, api_name: str, **params) -> list[dict]:
        return self._df_to_records(self.pro.query(api_name, **params))

    def _stock_range_records(self, api_name, ts_code, start_date, end_date, *, factor_checks=None,
                             allow_daily_archive=False, archive_db_path=None):
        """归并区间接口的相同回包，拒绝冲突、错票及超出区间的记录。"""
        params = dict(ts_code=ts_code, start_date=self._date_fmt(start_date),
                      end_date=self._date_fmt(end_date))
        try:
            records = self._query_records(api_name, **params)
        except HTTPError as exc:
            if exc.response is None or exc.response.status_code not in {502, 503, 504}:
                raise
            records = self._query_records(api_name, **params)
        by_date = {}
        conflicts = {}
        identical = 0
        for item in records:
            raw_day = item.get("trade_date")
            if isinstance(raw_day, str) and not re.fullmatch(r"(?:[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2})", raw_day):
                raise ValueError(f"{api_name} 无有效交易日")
            day = _normalize_trade_date(raw_day)
            if day is None or date.fromisoformat(day).isoformat() != day:
                raise ValueError(f"{api_name} 无有效交易日")
            if not params["start_date"] <= self._date_fmt(day) <= params["end_date"]:
                raise ValueError(f"{api_name} 返回日期超出请求范围: {day}")
            if item.get("ts_code") != ts_code:
                raise ValueError(f"{api_name} 返回证券身份不匹配: {ts_code} {day}")
            normalized = {**item, "trade_date": day}
            if api_name == "adj_factor":
                normalized = {"ts_code": ts_code, "trade_date": day,
                              "adj_factor": positive_factor(item.get("adj_factor"))}
            previous = by_date.get(day)
            if previous is None:
                by_date[day] = normalized
            elif previous == normalized:
                identical += 1
            elif api_name == "adj_factor" and factor_checks is not None:
                values = conflicts.setdefault(day, set())
                values.update(positive_factor(row.get("adj_factor")) for row in (previous, normalized))
            else:
                raise ValueError(f"{api_name} 同日记录冲突: {ts_code} {day}")
        verified = {}
        unresolved = {}
        for day, alternatives in conflicts.items():
            try:
                value, source = self._factor_day_evidence.for_stock(
                    self, day, _normalize_trade_date(end_date), ts_code,
                    allow_daily_archive=allow_daily_archive, archive_db_path=archive_db_path)
                verified[day] = value
                if value not in alternatives:
                    raise ValueError("同日证据与所有区间值均不一致")
            except ValueError as exc:
                if str(exc) not in {"同日证据与所有区间值均不一致", "历史扫描日当时没有可见的同日因子证据",
                                    "同事实日无可核验的唯一因子"} or allow_daily_archive or len(by_date) < 3:
                    raise ValueError(f"{api_name} 同日记录冲突: {ts_code} {day}，{exc}") from exc
                unresolved[day] = str(exc)
                continue
            by_date[day] = {"trade_date": day, "ts_code": ts_code, "adj_factor": value}
            check = f"{ts_code} {day} 区间因子{sorted(alternatives)}，{source}核验为{value}"
            logger.info("%s", check)
            factor_checks.append(check)
        if unresolved:
            first = next(iter(unresolved))
            try:
                bars = self._stock_range_records("daily", ts_code, start_date, end_date)
                ref = verified_reference(self, ts_code, _normalize_trade_date(start_date),
                                         _normalize_trade_date(end_date), bars)
                if not ref.keys() <= by_date.keys():
                    raise ValueError("原因子窗口有缺日")
                absent = unresolved.keys() - ref.keys()
                if any(d >= max(ref) for d in absent):
                    raise ValueError("末端缺少交易证据")
                cash_checks = {}
                for d in unresolved.keys() & ref.keys():
                    if ref[d] != verified.get(d):
                        proof = confirmed_cash_ex_date(self, ts_code, d, _normalize_trade_date(end_date),
                                                       bars, ref, verified.get(d), conflicts[d])
                        if not proof:
                            raise ValueError("冲突日没有独立一致证据")
                        cash_checks[d] = proof
                # 两份交易序列都无记录的日子不参与价格复权。存在实质冲突时
                # 使用整段核验序列，不将第三个值孤立插入原始序列。
                if unresolved.keys() - absent:
                    if any(ref[d] != verified[d] for d in (verified.keys() & ref.keys()) - cash_checks.keys()):
                        raise ValueError("其他冲突日与归档不一致")
                    if ref[max(ref)] != by_date[max(ref)]["adj_factor"]:
                        raise ValueError("末根因子不一致")
                    # 非交易日的无争议月末因子仍用于独立验签，不替代最后成交日。
                    by_date.update({d: dict(ts_code=ts_code, trade_date=d, adj_factor=v)
                                    for d, v in ref.items()})
                for d in absent:
                    del by_date[d]
            except Exception as exc:
                raise ValueError(f"{api_name} 同日记录冲突: {ts_code} {first}，{unresolved[first]}") from exc
            for d in unresolved:
                reason = ("双源无日线，未采用该日因子" if d in absent else
                          f"{cash_checks.get(d, '与归档一致')}，整窗核验为{ref[d]}")
                check = f"{ts_code} {d} 区间因子{sorted(conflicts[d])}，stk_factor_pro {reason}"
                logger.info("%s", check)
                factor_checks.append(check)
        if identical:
            logger.info("%s %s 合并 %d 条完全一致的重复记录",
                        api_name, ts_code, identical)
        return [by_date[day] for day in sorted(by_date)]

    # ---- 国际指数（index_global，需约 6000 积分）----

    def get_global_index(
        self,
        index_name: str,
        as_of_date: str | None = None,
    ) -> DataResult:
        """
        国际主要指数日线最新一行。ts_code 见 Tushare index_global 文档。
        """
        code_map = {
            "dow_jones": ("DJI", "道琼斯"),
            "nasdaq": ("IXIC", "纳斯达克"),
            "sp500": ("SPX", "标普500"),
            # a50 故意不在此：盘前「隔夜」语境要 SGX A50 夜盘期货（含美股时段情绪），
            # 由 akshare futures_global_spot_em 提供；XIN9 指数只有中国时段前日收盘，
            # 当作「A50期货」会语义错位。tushare 返回 unsupported 触发 registry 降级。
            # 盘后跨资产在日期化期货源不可用时会显式请求 a50_proxy；它必须保留代理标记，
            # 不能通过 a50 键静默顶替期货。
            "a50_proxy": ("XIN9", "富时中国A50指数代理（XIN9）"),
            # 镜像 index_global 实测支持 N225/KS11，作日经/韩国的可靠主源；
            # 否则只能退到不稳的 yfinance + 已退化的东财 index_global_spot_em。
            "nikkei": ("N225", "日经225"),
            "kospi": ("KS11", "韩国综指"),
        }
        pair = code_map.get(index_name)
        if not pair:
            return DataResult(
                data=None,
                source=self.name,
                error=f"tushare 未支持的国际指数键: {index_name}",
            )
        ts_code, display_name = pair
        try:
            end_dt = (
                datetime.strptime(as_of_date, "%Y-%m-%d")
                if as_of_date
                else datetime.now()
            )
            end = end_dt.strftime("%Y%m%d")
            start = (end_dt - timedelta(days=45)).strftime("%Y%m%d")
            df = self.pro.index_global(ts_code=ts_code, start_date=start, end_date=end)
            if df is None or df.empty:
                return DataResult(
                    data=None,
                    source=self.name,
                    error=f"无 index_global 数据: {ts_code}",
                )
            df = df.sort_values("trade_date")
            row = df.iloc[-1]
            close_val = float(row["close"])
            change_val = float(row["pct_chg"])
            # 镜像偶发返回 NaN 行：float(NaN) 不抛异常会让 success=True，
            # registry 不再降级、报告输出 nan%。显式返回 error 以触发 AkShare 兜底。
            if math.isnan(close_val) or math.isnan(change_val):
                return DataResult(
                    data=None,
                    source=self.name,
                    error=f"index_global 返回 NaN 行: {ts_code}",
                )
            # 数据交易日：美股跨周末/美国节假日时取到的是上一个美股交易日（如周一休市→上周五），
            # 带 as_of 让简报标注「截至 日期」，避免被误读为「日期不对」。脏值规范化为 None
            # （见 _normalize_trade_date），不让 nan/NaT/带时分秒透传成「截至 nan」。
            data = {
                "name": display_name,
                "close": close_val,
                "change_pct": change_val,
                "as_of": _normalize_trade_date(row.get("trade_date")),
            }
            if index_name == "a50_proxy":
                data.update(
                    {
                        "instrument_kind": "index_proxy",
                        "proxy_for": "A50期指当月连续",
                    }
                )
            return DataResult(data=data, source="tushare:index_global")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    # ---- 行情数据 ----

    def get_index_daily(self, index_code: str, date: str) -> DataResult:
        """获取指数日线数据"""
        try:
            d = self._date_fmt(date)
            # 指数代码映射
            code_map = {
                "shanghai": "000001.SH",
                "shenzhen": "399001.SZ",
                "chinext": "399006.SZ",
                "star50": "000688.SH",
            }
            ts_code = code_map.get(index_code, index_code)
            df = self.pro.index_daily(ts_code=ts_code, start_date=d, end_date=d)
            if df.empty:
                return DataResult(data=None, source=self.name, error=f"无数据: {ts_code} {date}")
            if ts_code == "000001.SH":
                _verify_shanghai_index_rows(df, d, d)
            row = df.iloc[0]
            data = {
                "code": ts_code,
                "trade_date": _normalize_trade_date(row.get("trade_date")),
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "change_pct": float(row["pct_chg"]),
                "volume": float(row.get("vol", 0)),
                "amount_billion": round(float(row.get("amount", 0)) / 1e5, 2),  # 千元 → 亿
            }
            return DataResult(data=data, source="tushare:index_daily")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_market_volume(self, date: str) -> DataResult:
        """获取两市总成交额（综指口径：上证综指 + 深证综指）。

        深市腿必须用 399106 深证综指（全深市），不能用 399001 深证成指（仅约 500
        成分股）——2026-07-07~09 深市腿曾退化为成分股口径把两市总额从 3 万亿+压到
        2 万亿静默落库三日，故此处口径固定为综指并在消费端(collector)加守卫。
        """
        try:
            d = self._date_fmt(date)
            # 分别获取沪深成交额
            sh = self.pro.index_daily(ts_code="000001.SH", start_date=d, end_date=d)
            sz = self.pro.index_daily(ts_code="399106.SZ", start_date=d, end_date=d)
            if sh.empty or sz.empty:
                return DataResult(data=None, source=self.name, error=f"无成交额数据: {date}")
            sh_amount = float(sh.iloc[0].get("amount", 0)) / 1e5  # 千元 → 亿
            sz_amount = float(sz.iloc[0].get("amount", 0)) / 1e5
            data = {
                "shanghai_billion": round(sh_amount, 2),
                "shenzhen_billion": round(sz_amount, 2),
                "total_billion": round(sh_amount + sz_amount, 2),
            }
            return DataResult(data=data, source="tushare:index_daily")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_stock_daily(self, stock_code: str, date: str) -> DataResult:
        """获取个股日线数据"""
        try:
            d = self._date_fmt(date)
            ts_code = self._normalize_stock_code(stock_code)
            df = self.pro.daily(ts_code=ts_code, start_date=d, end_date=d)
            if df.empty:
                return DataResult(data=None, source=self.name, error=f"无数据: {ts_code} {date}")
            daily_basic = self.pro.query("daily_basic", ts_code=ts_code, trade_date=d)
            row = df.iloc[0]
            turnover_rate = None
            if daily_basic is not None and not daily_basic.empty:
                basic_row = daily_basic.iloc[0]
                turnover_rate = basic_row.get("turnover_rate")
                if turnover_rate is None or (isinstance(turnover_rate, float) and math.isnan(turnover_rate)):
                    turnover_rate = basic_row.get("turnover_rate_f")
            data = {
                "code": ts_code,
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "change_pct": float(row["pct_chg"]),
                "volume": float(row["vol"]),  # 手
                "amount_billion": float(row["amount"]) / 100000,  # 千元 -> 亿
                "turnover_rate": float(turnover_rate) if turnover_rate is not None else None,
                "amplitude_pct": round(
                    (float(row["high"]) - float(row["low"])) / float(row["pre_close"]) * 100, 2
                ),
            }
            return DataResult(data=data, source="tushare:daily")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_stock_ma(self, stock_code: str, date: str, periods: list[int] | None = None) -> DataResult:
        """计算个股均线（基于 tushare daily 历史数据）"""
        periods = periods or [5, 10, 20]
        max_p = max(periods)
        try:
            ed = self._date_fmt(date)
            sd = (datetime.strptime(date, "%Y-%m-%d") - timedelta(days=max_p * 2 + 10)).strftime("%Y%m%d")
            ts_code = self._normalize_stock_code(stock_code)
            df = self.pro.daily(ts_code=ts_code, start_date=sd, end_date=ed)
            if df is None or df.empty:
                return DataResult(data=None, source=self.name, error=f"无历史数据: {ts_code}")
            df = df.sort_values("trade_date")
            data: dict = {}
            for p in periods:
                if len(df) >= p:
                    data[f"ma{p}"] = round(float(df["close"].tail(p).mean()), 2)
            if len(df) >= 5:
                data["volume_ma5"] = round(float(df["vol"].tail(5).mean()), 2)
            return DataResult(data=data, source="tushare:daily")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def _market_page_timeout(self) -> float:
        timeout = getattr(self.pro, "_timeout", None)
        return min(timeout, 30) if type(timeout) in (int, float) else 30

    def market_window_reader(self):
        """只在本次扫描内复用已校验的 L/D/P 原始名单。各日单独按上市区间和停牌核验。"""
        from copy import copy
        reader = copy(self)
        reader._window_listing_pages = {}
        return reader

    def _check_market_members(self, day, codes, deadline):
        """上市名单按事实日过滤。仅有明确的全天停牌记录才允许少行情。"""
        from utils.market_coverage import check_exchanges
        check_exchanges(day, codes)
        universe = self.get_stock_universe_as_of(day, exact_day=True, deadline=deadline)
        if not universe.success or not universe.data:
            raise ValueError("日线覆盖缺上市证券清单 " + source_failure_kind(universe.error))
        active = set()
        for row in universe.data:
            end = str(row.get("delist_date") or "").replace("-", "")
            if not end or end > day:
                active.add(row["ts_code"])
        halted = set()
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("证券范围核对超时")
        rows = self._query_records("suspend_d", trade_date=day, suspend_type="S", _request_timeout=remaining)
        for row in rows:
            if str(row.get("trade_date")).replace("-", "") != day:
                raise ValueError("停牌日期错位")
            if row.get("suspend_type") == "S" and row.get("suspend_timing", "?") in ("", None):
                halted.add(row["ts_code"])
        missing = active - halted - codes
        extra = codes - (active - halted)
        if missing or extra:
            if hasattr(self, "_window_listing_pages"):
                self._window_listing_pages.clear()
            detail = " ".join(f"{ex}缺{sum(c.endswith(ex) for c in missing)}" for ex in ("SH", "SZ", "BJ"))
            raise ValueError(f"{day} 证券范围不符 {detail} 多出{len(extra)}")

    def _market_day_records(self, api: str, day: str, *, fields: str = "") -> DataResult:
        """取同日整表，按实际原始页长翻页。仅合并所有字段都相同的重复行。"""
        source = f"tushare:{api}"
        deadline = monotonic() + self._market_page_timeout()
        previous = None
        for limit in (6000, 5000):
            offset = 0
            unique = {}
            for _ in range(20):
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"{api} {day} 整表分页超时")
                params = {"trade_date": day, "limit": limit, "offset": offset, "_request_timeout": remaining}
                if api == "daily":
                    page = self._df_to_records(self.pro.daily(fields=fields, **params))
                else:
                    page = self._query_records(api, **params)
                if monotonic() >= deadline:
                    raise TimeoutError(f"{api} {day} 整表分页超时")
                if not page:
                    # 镜像曾将前 3000 个代码各返回两次后提前结束。只允许整批重新分
                    # 页一次，不跨批补行。正常短页也必须读至空页。
                    if previous is not None and any(unique.get(k) != v for k, v in previous.items()):
                        raise ValueError(f"{api} {day} 再次分页缺少原证券或同日记录不一致")
                    if day >= "20250101" and offset and len(unique) < MARKET_DAY_MIN_CODES:
                        previous = unique
                        break
                    if offset and offset % limit == 0 and (previous is not None or len(unique) < offset):
                        if previous is not None:
                            raise ValueError(f"{api} {day} 再次分页恰好满页，覆盖无法确认")
                        previous = unique
                        break
                    if offset and day >= "20250101":
                        try:
                            self._check_market_members(day, set(unique), deadline)
                        except ValueError:
                            if previous is not None:
                                raise
                            previous = unique
                            break
                        if monotonic() >= deadline:
                            raise TimeoutError(f"{api} {day} 证券范围核对超时")
                    note = f"{day} 原始 {offset} 行，唯一证券 {len(unique)} 只"
                    if previous is not None:
                        note += f"，首批 {len(previous)} 只，已重新分页核验"
                    return DataResult(
                        data=list(unique.values()), source=source,
                        note=note,
                    )
                before = len(unique)
                for item in page:
                    code = item.get("ts_code")
                    if (not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", code)
                            or item.get("code", code) != code
                            or item.get("trade_date") not in (day, f"{day[:4]}-{day[4:6]}-{day[6:]}")):
                        raise ValueError(f"{api} {day} 分页日期或证券代码异常")
                    if unique.setdefault(code, item) != item:
                        raise ValueError(f"{api} {day} {code} 同日记录冲突")
                if len(unique) == before:
                    raise ValueError(f"{api} {day} 翻页无新增证券，拒绝重复页")
                offset += len(page)
            else:
                raise ValueError(f"{api} {day} 分页上限内未见空页")
        raise ValueError(f"{api} {day} 全市场回包疑似截断，唯一证券仅 {len(unique)} 只")

    def get_daily_basic(self, date: str) -> DataResult:
        """获取全市场每日指标快照。"""
        try:
            return self._market_day_records("daily_basic", self._date_fmt(date))
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def _factor_pages(self, day, limit, deadline, *, retry=False):
        """保留同一轮全部证据，绝不拿另一轮覆盖冲突。"""
        unique, offset = {}, 0
        for _ in range(20):
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError(f"adj_factor {day} 分页超时")
            page = self._query_records(
                "adj_factor", trade_date=day, limit=limit, offset=offset,
                _request_timeout=min(remaining, self._market_page_timeout()),
            )
            if monotonic() >= deadline:
                raise TimeoutError(f"adj_factor {day} 分页超时")
            if not page:
                return unique, offset
            if len(page) > limit:
                raise ValueError("adj_factor page overflow")
            before = len(unique)
            for row in page:
                code = row.get("ts_code")
                if not isinstance(code, str) or not code.strip() or row.get("code", code) != code:
                    raise ValueError("adj_factor missing ts_code")
                if str(row.get("trade_date", "")).replace("-", "") != day:
                    raise ValueError("adj_factor trade_date mismatch")
                positive_factor(row.get("adj_factor"))
                if code in unique and (retry or unique[code] != row):
                    raise ValueError("adj_factor duplicate or conflicting record")
                unique[code] = row
            if len(unique) == before:
                if retry or not unique:
                    raise ValueError("adj_factor 重复页无进展")
                # 首轮遇镜像回卷（整页均为完全一致的无冲突重复行）时结束首轮，
                # 交由独立复查按不同页长重新分页并核验当日证券名单。
                return unique, offset + len(page)
            offset += len(page)
        raise ValueError("adj_factor pagination exceeded 20 pages without empty page")

    def _delisted_codes_as_of(self, day: str, deadline: float) -> set[str]:
        """分页核验截至事实日已退市的 A 股代码，用于区分复权因子中的合法已退市残余。"""
        fields = "ts_code,list_date,delist_date,list_status"
        page_size = 2000
        offset = 0
        seen = set()
        delisted = set()
        for _ in range(16):
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError("退市名单分页超时")
            df = self.pro.stock_basic(
                exchange="", list_status="D", fields=fields,
                limit=page_size, offset=offset,
                _request_timeout=min(remaining, self._market_page_timeout()),
            )
            if monotonic() >= deadline:
                raise TimeoutError("退市名单分页超时")
            if df is None:
                raise RuntimeError("stock_basic list_status=D 返回 None")
            rows = self._df_to_records(df)
            if not rows:
                return delisted
            if len(rows) > page_size:
                raise ValueError("stock_basic D 分页超限")
            for row in rows:
                if row.get("list_status") != "D":
                    raise ValueError("stock_basic D 分页上市状态错位")
                code = _to_clean_str(row.get("ts_code"))
                if not code or code in seen:
                    raise ValueError("stock_basic D 分页身份重复或缺失")
                seen.add(code)
                list_date = self._normalize_financial_date(row.get("list_date"), "list_date")
                delist_date = self._normalize_financial_date(row.get("delist_date"), "delist_date")
                if delist_date < list_date:
                    raise ValueError("退市日早于上市日")
                if list_date <= day and delist_date <= day:
                    delisted.add(code)
            offset += len(rows)
        raise ValueError("stock_basic D 未在16页内到达末页")

    def get_adj_factor(self, date: str, *, deadline: float | None = None) -> DataResult:
        """重复行或满页截断风险只触发独立复查。复查结果须全覆盖当日上市名单（含停牌），多出项仅允许≤1%且已证实退市的证券。"""
        try:
            d = self._date_fmt(date)
            err = self._ensure_pro("get_adj_factor")
            if err:
                return err
            if deadline is None:
                deadline = monotonic() + self._market_page_timeout()
            rows, count = self._factor_pages(d, 5000, deadline)
            note = ""
            needs_recheck = count != len(rows) or (count > 0 and count % 5000 == 0)
            if needs_recheck:
                from utils.market_coverage import check_exchanges

                fresh, _ = self._factor_pages(d, 4000, deadline, retry=True)
                if not fresh or any(fresh.get(k) != v for k, v in rows.items()):
                    raise ValueError("adj_factor 两批数据不一致")
                if any(not re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", c) for c in fresh):
                    raise ValueError("adj_factor 复查证券范围不符")
                check_exchanges(d, set(fresh))
                delisted_snapshot = []
                roster = self.get_stock_universe_as_of(
                    d, exact_day=True, deadline=deadline, _delisted_snapshot=delisted_snapshot,
                )
                if not roster.success or not roster.data or monotonic() >= deadline:
                    raise ValueError("adj_factor 缺同日上市名单或复查超时")
                active = {r["ts_code"] for r in roster.data
                          if not r.get("delist_date") or str(r["delist_date"]).replace("-", "") > d}
                missing = active - fresh.keys()
                extra = fresh.keys() - active
                if missing:
                    raise ValueError("adj_factor 复查证券范围不符")
                if extra:
                    totals = Counter(c[-2:] for c in fresh)
                    extra_counts = Counter(c[-2:] for c in extra)
                    if any(n > totals[ex] * 0.01 for ex, n in extra_counts.items()):
                        raise ValueError("adj_factor 复查证券范围不符")
                    check_exchanges(d, active)
                    if delisted_snapshot:
                        delisted = delisted_snapshot[0]
                    else:
                        delisted = self._delisted_codes_as_of(d, deadline)
                    if not extra <= delisted:
                        raise ValueError("adj_factor 复查证券范围不符")
                if count != len(rows):
                    note = f"复权因子首批重复 {count - len(rows)} 行，重新分页并核验上市名单 {len(fresh)} 只"
                else:
                    note = f"复权因子首批满页 {count} 行，重新分页并核验上市名单 {len(fresh)} 只"
                if extra:
                    note += f"（含已退市证券 {len(extra)} 只）"
                rows = fresh
            return DataResult(data=list(rows.values()), source="tushare:adj_factor", note=note)
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_stock_adj_factor_range(self, stock_code: str, start_date: str, end_date: str, *,
                                   allow_daily_archive=False, archive_db_path=None) -> DataResult:
        """个股区间复权因子。空=success 空列表；异常=error。

        契约对齐 get_stock_daily_range：trade_date 归一为 YYYY-MM-DD 且按日期升序，
        输出仅保留 trade_date + adj_factor 两个 key（与 get_holder_trade 字段收窄风格一致）。
        默认复核有完整来源和可见时间的独立回包。显式指定库时，
        月度和逐日证据均限于该库，仅旧表允许使用无来源元数据的兼容校验。
        """
        try:
            err = self._ensure_pro("get_stock_adj_factor_range")
            if err:
                return err
            # 门2 codex 发现：原先「先判 if not stock_code 再 normalize」挡不住空白串
            # （"   " 非空但 strip 后为空，会绕过守卫把空 ts_code 传给接口）；
            # 现改为先 normalize 再判空，覆盖 "" / "   " / None 三种情形。
            ts_code = self._normalize_stock_code(stock_code)
            if not ts_code:
                return DataResult(data=None, source=self.name,
                                  error="stock_code 为空（空 ts_code 会被接口当成全市场查询）")
            checks = []
            records = self._stock_range_records("adj_factor", ts_code, start_date, end_date,
                                                factor_checks=checks, allow_daily_archive=allow_daily_archive,
                                                archive_db_path=archive_db_path)
            out = [{"trade_date": item["trade_date"], "adj_factor": item.get("adj_factor")}
                   for item in records]
            return DataResult(data=out, source="tushare:adj_factor", note="；".join(checks))
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_holder_trade(self, stock_code: str, start_date: str, end_date: str) -> DataResult:
        """个股区间股东增减持（stk_holdertrade）。空=success 空列表；异常=error。"""
        try:
            err = self._ensure_pro("get_holder_trade")
            if err:
                return err
            # 门2 codex 发现：同 get_stock_adj_factor_range，先 normalize 再判空防空白串绕过。
            ts_code = self._normalize_stock_code(stock_code)
            if not ts_code:
                return DataResult(data=None, source=self.name,
                                  error="stock_code 为空（空 ts_code 会被接口当成全市场查询）")
            records = self._query_records(
                "stk_holdertrade", ts_code=ts_code,
                start_date=self._date_fmt(start_date), end_date=self._date_fmt(end_date))
            out = [{"ann_date": r.get("ann_date"), "holder_name": r.get("holder_name"),
                    "holder_type": r.get("holder_type"), "in_de": r.get("in_de"),
                    "change_vol": r.get("change_vol")} for r in records]
            return DataResult(data=out, source="tushare:stk_holdertrade")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_stock_holder_numbers(self, stock_code: str, start_date: str, end_date: str) -> DataResult:
        """stk_holdernumber：按公告窗口取数；保留实际数据截止日，单股封顶防截断。"""
        try:
            err = self._ensure_pro("get_stock_holder_numbers")
            if err:
                return err
            code = self._normalize_stock_code(stock_code)
            if not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", code):
                raise ValueError("股票代码非法或为空")
            start = self._normalize_financial_date(start_date, "start_date")
            end = self._normalize_financial_date(end_date, "end_date")
            if start > end:
                raise ValueError("日期窗口倒置")
            rows = self._query_records("stk_holdernumber", ts_code=code, start_date=start, end_date=end,
                                       fields="ts_code,ann_date,end_date,holder_num")
            if len(rows) >= 3000:
                raise ValueError("股东户数返回触及3000行上限，疑似截断")
            return DataResult(data=rows, source="tushare:stk_holdernumber")
        except Exception as exc:
            return DataResult(data=None, source=self.name, error=str(exc))

    # ---- 涨跌停数据 ----

    def get_limit_up_list(self, date: str) -> DataResult:
        """获取涨停股列表"""
        try:
            d = self._date_fmt(date)
            df = self.pro.limit_list_d(trade_date=d, limit_type="U")
            if df.empty:
                return DataResult(data=None, source=self.name, error=f"无涨停数据: {date}")
            window = hasattr(self, "_window_listing_pages")
            if window and ("trade_date" not in df or any(str(v).replace("-", "") != d for v in df["trade_date"])):
                raise ValueError("涨停榜日期缺失或错位")
            if window and ("limit" not in df or any(v != "U" for v in df["limit"])):
                raise ValueError("涨停榜类型缺失或错位")
            stocks = []
            for _, row in df.iterrows():
                stocks.append({
                    "code": row["ts_code"],
                    "name": row["name"],
                    "close": float(row.get("close", 0)),
                    "pct_chg": float(row.get("pct_chg", 0)),
                    "amount_billion": float(row.get("amount", 0)) / 100000,
                    "turnover_rate": float(row.get("turnover_rate_f", 0)),
                    "fd_amount": float(row.get("fd_amount", 0)),  # 封单金额
                    "first_time": row.get("first_time", ""),
                    "last_time": row.get("last_time", ""),
                    "limit_times": int(row.get("limit_times", 1)),  # 连板天数
                    "limit_times_verified": positive_streak(row.get("limit_times")) is not None,
                    "industry": _to_clean_str(row.get("industry", "")),  # 与 akshare 降级口径对齐；字段缺失留空
                    "limit_stat": _to_clean_str(row.get("up_stat", "")),  # N天M板
                })
            summary = {
                "count": len(stocks),
                "stocks": stocks,
            }
            if window:
                summary["trade_date"] = d
            return DataResult(data=summary, source="tushare:limit_list_d")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_limit_down_list(self, date: str) -> DataResult:
        """获取跌停股列表"""
        try:
            d = self._date_fmt(date)
            df = self.pro.limit_list_d(trade_date=d, limit_type="D")
            if df.empty:
                return DataResult(data=None, source="tushare:limit_list_d", error=f"跌停榜为空，覆盖待核: {date}")
            stocks = []
            for _, row in df.iterrows():
                stocks.append({
                    "code": row["ts_code"],
                    "name": row["name"],
                    "close": float(row.get("close", 0)),
                    "pct_chg": float(row.get("pct_chg", 0)),
                })
            return DataResult(
                data={"count": len(stocks), "stocks": stocks},
                source="tushare:limit_list_d",
            )
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_stock_limit_prices(self, date: str) -> DataResult:
        """获取全市场涨跌停价格。"""
        try:
            d = self._date_fmt(date)
            return DataResult(
                data=self._query_records("stk_limit", trade_date=d),
                source="tushare:stk_limit",
            )
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_limit_step(self, date: str) -> DataResult:
        """获取连板天梯。"""
        try:
            d = self._date_fmt(date)
            return DataResult(
                data=self._query_records("limit_step", trade_date=d),
                source="tushare:limit_step",
            )
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_limit_cpt_list(self, date: str) -> DataResult:
        """获取最强板块统计。"""
        try:
            d = self._date_fmt(date)
            return DataResult(
                data=self._query_records("limit_cpt_list", trade_date=d),
                source="tushare:limit_cpt_list",
            )
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_concept_catalog_snapshot(self, date: str) -> DataResult:
        from zoneinfo import ZoneInfo
        source = "tushare:ths_index:concept_snapshot"
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        if date != now.date().isoformat() or self.pro is None:
            return DataResult(data=None, source=source, error="仅采集当日概念目录")
        rows, pages, seen = [], [], set()
        try:
            for _ in range(6):
                frame = self.pro.query("ths_index", exchange="A", type="N", fields="ts_code,name,exchange,type",
                                       limit=1000, offset=len(rows), _request_timeout=12)
                if frame is None:
                    raise ValueError("目录无响应")
                page = self._df_to_records(frame)
                pages.append(len(page))
                if not page:
                    break
                if len(page) > 1000:
                    raise ValueError("目录页超限")
                for row in page:
                    code = row.get("ts_code")
                    if (not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}\.TI", code)
                            or code in seen or row.get("exchange") != "A" or row.get("type") != "N"
                            or not isinstance(row.get("name"), str) or not row["name"].strip()):
                        raise ValueError("目录身份冲突")
                    seen.add(code)
                rows.extend(page)
            else:
                raise ValueError("目录分页未闭合")
            if not rows or datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat() != date:
                raise ValueError("目录为空或采集跨日")
            return DataResult(data=dict(date=date, fetched_at=now.isoformat(), rows=rows, pages=pages), source=source)
        except Exception as exc:
            return DataResult(data=None, source=source, error=f"概念目录核验失败:{type(exc).__name__}")

    def get_theme_member_snapshot(self, date: str, theme_codes: list[str]) -> DataResult:
        """独立于旧概念缓存，逐题材分页至空页；失败不伪装成空成员。"""
        from zoneinfo import ZoneInfo
        from time import monotonic
        from utils.theme_membership import MemberEvidenceError, member_basis
        source = "tushare:ths_member:snapshot"
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        if (date != now.date().isoformat() or not isinstance(theme_codes, list)
                or not 1 <= len(theme_codes) <= 10 or len(set(theme_codes)) != len(theme_codes)
                or any(not isinstance(c, str) or not re.fullmatch(r"[0-9]{6}\.TI", c) for c in theme_codes)):
            return DataResult(data=None, source=source, error="仅支持当日1至10个唯一题材代码，不以当前成分回填历史")
        if self.pro is None:
            return DataResult(data=None, source=source, error="成员数据源未初始化")
        # 时间预算属于采集工程约束，不是课程参数。每次请求只缩短超时，不改变共享客户端配置。
        deadline = monotonic() + 120
        result = dict(date=date, fetched_at=now.isoformat(), themes={}, budget_seconds=120)
        for code in theme_codes:
            rows, pages, seen = [], [], set()
            try:
                for _ in range(10):
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise TimeoutError("theme batch deadline exceeded")
                    frame = self.pro.query("ths_member", ts_code=code, trade_date=date.replace("-", ""),
                                           limit=2000, offset=len(rows), fields="ts_code,con_code,con_name,is_new,trade_date",
                                           _request_timeout=min(15, remaining))
                    if monotonic() > deadline:
                        raise TimeoutError("theme batch deadline exceeded")
                    if frame is None:
                        raise MemberEvidenceError("空响应")
                    page = self._df_to_records(frame)
                    pages.append(len(page))
                    if not page:
                        break
                    if len(page) > 2000:
                        raise MemberEvidenceError("单页行数超限")
                    for row in page:
                        member = row.get("con_code")
                        if (row.get("ts_code") != code or not isinstance(member, str)
                                or not re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", member) or member in seen
                                or not isinstance(row.get("con_name"), str) or not row["con_name"].strip()):
                            raise MemberEvidenceError("成分身份冲突、重复或名称缺失")
                        if row.get("is_new") not in ("Y", "N") and row.get("trade_date") is None:
                            raise MemberEvidenceError("is_new 未核验且缺 trade_date")
                        seen.add(member)
                    rows.extend(page)
                else:
                    raise MemberEvidenceError("分页未闭合")
                basis = member_basis(rows, date)
                if datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat() != date:
                    raise MemberEvidenceError("采集跨日")
                result["themes"][code] = dict(status="complete", rows=rows, pages=pages, basis=basis)
            except Exception as exc:
                reason = str(exc) if isinstance(exc, MemberEvidenceError) else type(exc).__name__
                result["themes"][code] = dict(status="source_failed", rows=[], pages=pages,
                                               error=f"成员分页或身份核验失败:{reason}")
        # 全部失败时返回失败状态，允许注册中心继续尝试已配置的同日来源。
        if not any(block["status"] == "complete" for block in result["themes"].values()):
            reasons = sorted({block["error"] for block in result["themes"].values()})
            return DataResult(data=result, source=source, error="全部题材成员未核实：" + "、".join(reasons))
        return DataResult(data=result, source=source)

    # ---- 市场宽度 ----

    def get_market_breadth(self, date: str) -> DataResult:
        """全市场涨跌家数统计"""
        try:
            result = self.get_market_daily_quotes(date)
            if not result.success or not result.data:
                return DataResult(None, self.name, error=result.error or "缺全市场日线")
            pcts = [float(r["pct_chg"]) for r in result.data]
            if not all(map(math.isfinite, pcts)):
                raise ValueError("全市场涨跌幅非法")
            advance = sum(v > 0 for v in pcts)
            decline = sum(v < 0 for v in pcts)
            flat = sum(v == 0 for v in pcts)
            total = advance + decline + flat
            ratio = round(advance / decline, 2) if decline > 0 else float("inf")
            data = {
                "advance": advance,
                "decline": decline,
                "flat": flat,
                "total": total,
                "advance_ratio": ratio,
            }
            return DataResult(data=data, source="tushare:daily", fetched_at=result.fetched_at)
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_daily_info(self, date: str) -> DataResult:
        """获取交易所市场交易统计。"""
        try:
            d = self._date_fmt(date)
            return DataResult(
                data=self._query_records("daily_info", trade_date=d),
                source="tushare:daily_info",
            )
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_market_moneyflow_dc(self, date: str) -> DataResult:
        """获取东财大盘资金流向。"""
        try:
            d = self._date_fmt(date)
            return DataResult(
                data=self._query_records("moneyflow_mkt_dc", trade_date=d),
                source="tushare:moneyflow_mkt_dc",
            )
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_top_volume_stocks(self, date: str, top_n: int = 20) -> DataResult:
        """全市场按成交额降序取 Top N 个股（用于成交量集中度分析与次日人气股追踪）"""
        try:
            result = self.get_market_daily_quotes(date)
            if not result.success or not result.data:
                return DataResult(data=None, source=result.source, error=result.error or "缺全市场日线")
            rows = sorted(result.data, key=lambda r: (-float(r["amount"]), r["ts_code"]))
            if (len({r["ts_code"] for r in rows}) != len(rows)
                    or any(not math.isfinite(float(r["amount"])) or float(r["amount"]) < 0 for r in rows)):
                raise ValueError("成交额榜代码重复或金额异常")
            stocks = []
            for rank, row in enumerate(rows[:top_n], start=1):
                stocks.append({
                    "rank": rank, "code": row["ts_code"], "name": row.get("name") or "",
                    "close": round(float(row["close"]), 2),
                    "amount_billion": round(float(row["amount"]) / 1e5, 2),
                    "change_pct": round(float(row["pct_chg"]), 2),
                })
            return DataResult(data=stocks, source=result.source, note=result.note, fetched_at=result.fetched_at)
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_sector_moneyflow_ths(self, date: str) -> DataResult:
        """获取同花顺行业资金流向，含领涨股和涨跌幅。"""
        try:
            d = self._date_fmt(date)
            fields = "trade_date,ts_code,industry,lead_stock,close,pct_change,company_num,pct_change_stock,close_price,net_buy_amount,net_sell_amount,net_amount"
            records = self._df_to_records(
                self.pro.query("moneyflow_ind_ths", trade_date=d, fields=fields)
            )
            for row in records:
                row["name"] = row.get("industry") or row.get("name") or ""
                row["net_amount_yi"] = round(float(row.get("net_amount") or 0), 2)
            return DataResult(data=records, source="tushare:moneyflow_ind_ths")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_concept_moneyflow_ths(self, date: str) -> DataResult:
        """获取同花顺概念板块资金流向。"""
        try:
            d = self._date_fmt(date)
            fields = "trade_date,ts_code,name,lead_stock,close_price,pct_change,industry_index,company_num,pct_change_stock,net_buy_amount,net_sell_amount,net_amount"
            records = self._df_to_records(
                self.pro.query("moneyflow_cnt_ths", trade_date=d, fields=fields)
            )
            for row in records:
                row["name"] = row.get("name") or ""
                row["net_amount_yi"] = round(float(row.get("net_amount") or 0), 2)
            return DataResult(data=records, source="tushare:moneyflow_cnt_ths")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_sector_moneyflow_dc(self, date: str) -> DataResult:
        """获取东财行业板块资金流向（仅行业类型，排除概念和地域）。"""
        try:
            d = self._date_fmt(date)
            records = self._df_to_records(
                self.pro.query("moneyflow_ind_dc", trade_date=d, content_type="行业")
            )
            for row in records:
                row["name"] = row.get("name") or ""
                raw = float(row.get("net_amount") or 0)
                row["net_amount_yi"] = round(raw / 1e8, 2)
            return DataResult(data=records, source="tushare:moneyflow_ind_dc")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_concept_moneyflow_dc(self, date: str) -> DataResult:
        """获取东财概念板块资金流向。"""
        try:
            d = self._date_fmt(date)
            records = self._df_to_records(
                self.pro.query("moneyflow_ind_dc", trade_date=d, content_type="概念")
            )
            for row in records:
                row["name"] = row.get("name") or ""
                raw = float(row.get("net_amount") or 0)
                row["net_amount_yi"] = round(raw / 1e8, 2)
            return DataResult(data=records, source="tushare:moneyflow_ind_dc:concept")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_ths_index(self, _date: str) -> DataResult:
        """获取同花顺板块指数主数据。"""
        try:
            df = self.pro.ths_index(exchange="A")
            return DataResult(data=self._df_to_records(df), source="tushare:ths_index")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_ths_member(self, _date: str, concept_names: list[str] | None = None) -> DataResult:
        """获取同花顺概念板块成分。

        concept_names 为空时保持历史全量行为；传入概念名时只拉这些概念的成分，供 trend-leader
        历史回放避免全量 ths_member 串行请求。
        """
        try:
            name_filter = None
            if concept_names is not None:
                name_filter = {str(n).strip() for n in concept_names if str(n).strip()}
                if not name_filter:
                    return DataResult(data=[], source="tushare:ths_member")
            index_df = self.pro.ths_index(type="N")
            if index_df is None or index_df.empty:
                return DataResult(data=[], source="tushare:ths_member")
            cache = getattr(self, "_ths_member_cache", None)
            if cache is None:
                cache = {}
                self._ths_member_cache = cache
            records: list[dict] = []
            for _, index_row in index_df.iterrows():
                index_name = str(index_row.get("name", "") or "")
                if name_filter is not None and index_name not in name_filter:
                    continue
                ts_code = str(index_row.get("ts_code", "") or "")
                if not ts_code:
                    continue
                if ts_code in cache:
                    records.extend(dict(item) for item in cache[ts_code])
                    continue
                try:
                    member_df = self.pro.ths_member(ts_code=ts_code)
                except Exception as exc:
                    logger.debug("ths_member %s 获取失败: %s", ts_code, exc)
                    continue
                member_records: list[dict] = []
                for item in self._df_to_records(member_df):
                    item.setdefault("ts_code", ts_code)
                    item["index_name"] = index_name
                    item["index_type"] = str(index_row.get("type", "") or "")
                    member_records.append(item)
                cache[ts_code] = [dict(item) for item in member_records]
                records.extend(member_records)
            return DataResult(data=records, source="tushare:ths_member")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_stock_concept_memberships(self, ts_codes: list[str]) -> DataResult:
        """按候选股票反查当前同花顺 type=N 概念归属。"""
        source = "tushare:ths_member:by_stock"
        normalized: list[str] = []
        seen_codes: set[str] = set()
        for raw in ts_codes or []:
            code = self._normalize_stock_concept_code(raw)
            if not code or code in seen_codes:
                continue
            seen_codes.add(code)
            normalized.append(code)

        if not normalized:
            return DataResult(data={"stocks": {}}, source=source)

        missing = self._ensure_pro("get_stock_concept_memberships")
        if missing is not None:
            return missing

        try:
            catalog_df = self.pro.ths_index(type="N")
            if catalog_df is None or catalog_df.empty:
                return DataResult(
                    data=None,
                    source=self.name,
                    error="同花顺概念目录为空",
                )

            catalog: dict[str, dict] = {}
            for row in self._df_to_records(catalog_df):
                index_type = _to_clean_str(row.get("type")).upper()
                if index_type != "N":
                    continue
                concept_code = _to_clean_str(row.get("ts_code")).upper()
                name = _to_clean_str(row.get("name"))
                if not concept_code or not name or concept_code in catalog:
                    continue
                catalog[concept_code] = {
                    "name": name,
                    "member_count": _normalize_positive_count(row.get("count")),
                }
            if not catalog:
                return DataResult(
                    data=None,
                    source=self.name,
                    error="同花顺概念目录清洗后为空",
                )
        except Exception as exc:
            error = _to_clean_str(exc) or type(exc).__name__
            return DataResult(data=None, source=self.name, error=error)

        stocks: dict[str, dict] = {}
        for code in normalized:
            try:
                member_df = self.pro.ths_member(
                    con_code=code,
                    fields="ts_code,con_code,is_new",
                )
                if member_df is None:
                    raise RuntimeError("member response is None")
            except Exception as exc:
                error = _to_clean_str(exc) or type(exc).__name__
                stocks[code] = {
                    "status": "source_failed",
                    "concepts": [],
                    "error": error,
                }
                continue

            member_rows = self._parse_stock_concept_member_rows(
                member_df,
                code,
            )
            if member_rows is None:
                stocks[code] = {
                    "status": "source_failed",
                    "concepts": [],
                    "error": "member row contract violation",
                }
                continue

            concepts: list[dict] = []
            seen_concepts: set[str] = set()
            for item in member_rows:
                if item["is_new"] != "Y":
                    continue
                concept_code = item["concept_code"]
                meta = catalog.get(concept_code)
                if meta is None or concept_code in seen_concepts:
                    continue
                seen_concepts.add(concept_code)
                concepts.append(
                    {
                        "concept_code": concept_code,
                        "name": meta["name"],
                        "member_count": meta["member_count"],
                    }
                )
            stocks[code] = {
                "status": "ok" if concepts else "missing",
                "concepts": concepts,
            }

        return DataResult(data={"stocks": stocks}, source=source)

    def get_index_classify(self, _date: str) -> DataResult:
        """获取申万行业分类主数据。"""
        try:
            df = self.pro.index_classify(src="SW2021")
            return DataResult(data=self._df_to_records(df), source="tushare:index_classify")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    # ---- 板块排名 ----

    def _ensure_sw_l2_codes(self) -> set:
        """惰性加载申万二级行业代码表（~134个细分行业，粒度适合短线板块跟踪）。

        同一次 index_classify(L2) 拉取顺带缓存 L2→L1 parent 映射（同一份分类表，
        避免 _ensure_sw_l1_parent_map 重复网络调用）。"""
        if self._sw_l2_codes is None:
            try:
                ic = self.pro.index_classify(level="L2", src="SW2021")
                if ic is not None and not ic.empty:
                    self._sw_l2_codes = set(ic["index_code"].tolist())
                    if "parent_code" in ic.columns and not ic["parent_code"].isna().any():
                        self._sw_l1_parent_map = dict(zip(ic["index_code"], ic["parent_code"]))
                    else:
                        self._sw_l1_parent_map = {}
                else:
                    self._sw_l2_codes = set()
            except Exception as e:
                logger.warning(f"获取申万行业分类失败: {e}")
                self._sw_l2_codes = set()
        return self._sw_l2_codes

    def _ensure_sw_l1_codes(self) -> set:
        """惰性加载申万一级行业代码表（~31个，拥挤度分蛋糕口径主体）"""
        if self._sw_l1_codes is None:
            try:
                ic = self.pro.index_classify(level="L1", src="SW2021")
                if ic is not None and not ic.empty:
                    self._sw_l1_codes = set(ic["index_code"].tolist())
                else:
                    self._sw_l1_codes = set()
            except Exception as e:
                logger.warning(f"获取申万一级分类失败: {e}")
                self._sw_l1_codes = set()
        return self._sw_l1_codes

    def _ensure_sw_l1_parent_map(self) -> dict:
        """L2 code → 所属 L1 code 映射（index_classify parent_code，随 L2 码表同次拉取缓存）。

        parent_code 列缺失或含空值 → {}（调用方按"映射不可靠禁止合成 L1"处理，
        sector-crowding spec v2 严重1：合成路径条件启用）。2026-07-18 真机实测
        parent_code 列全非空，此映射仅作 sw_daily 缺 L1 行时的降级双保险。"""
        if self._sw_l1_parent_map is None:
            self._ensure_sw_l2_codes()  # 同一份 L2 分类表,一次拉取双缓存
            if self._sw_l1_parent_map is None:  # 拉取失败/空表 → 映射不可靠
                self._sw_l1_parent_map = {}
        return self._sw_l1_parent_map

    def _ensure_ths_concept_map(self) -> dict:
        """惰性加载同花顺概念指数 ts_code → name 映射"""
        if self._ths_concept_map is None:
            try:
                idx = self.pro.ths_index(type="N")
                if idx is not None and not idx.empty:
                    self._ths_concept_map = dict(zip(idx["ts_code"], idx["name"]))
                else:
                    self._ths_concept_map = {}
            except Exception as e:
                logger.warning(f"获取同花顺概念列表失败: {e}")
                self._ths_concept_map = {}
        return self._ths_concept_map

    def _ensure_sw_member_map(self) -> dict:
        """惰性加载个股 → 申万一/二级映射 {ts_code: {name, sw_l1, sw_l2}}。

        index_member_all 默认单页 2000 行,**必须 offset/limit 分页拉满**,否则映射缺一半
        (实测全 A ~5847 只,3 页;参见 memory reference_tushare_index_member_all_pagination)。
        """
        if self._sw_member_map is None:
            result_map: dict = {}
            offset, limit = 0, 2000
            while True:
                df = self.pro.index_member_all(
                    is_new="Y",
                    fields="ts_code,name,l1_name,l2_name,l2_code,is_new",
                    offset=offset,
                    limit=limit,
                )
                records = self._df_to_records(df)  # df is None / empty → []
                if not records:
                    break
                for r in records:
                    code = _to_clean_str(r.get("ts_code"))
                    if not code:
                        continue
                    result_map[code] = {
                        "name": _to_clean_str(r.get("name")),
                        "sw_l1": _to_clean_str(r.get("l1_name")),  # additive：申万一级（研报覆盖行业聚合用）
                        "sw_l2": _to_clean_str(r.get("l2_name")),
                    }
                if len(records) < limit:
                    break
                offset += limit
            self._sw_member_map = result_map  # 仅成功构建后缓存
        return self._sw_member_map

    def get_stock_sw_industry_map(self) -> DataResult:
        """个股 → 申万二级行业映射(成交额集中度联动 get_sector_rankings 申万口径)。

        分页拉全 A 股 index_member_all → {ts_code: {name, sw_l2}}。缺成分(多为次新,
        如 688635.SH C长进 上市2天未归类)由上层 collector 三级降级:① 命中→申万二级+name
        ② 不在成分→name 退 get_stock_basic_batch、行业「未分类」③ 仍失败→name=""、「未分类」。

        失败语义:接口异常 → 返回 error DataResult(success=False),让上层能区分「申万源全挂」
        与「全部未分类」(申万成分无 akshare 降级源);失败不缓存,下次调用可重试。
        """
        missing = self._ensure_pro("get_stock_sw_industry_map")
        if missing is not None:
            return missing
        try:
            return DataResult(
                data=self._ensure_sw_member_map(),
                source="tushare:index_member_all",
            )
        except Exception as e:
            logger.warning(f"获取申万成分映射失败: {e}")
            return DataResult(
                data=None,
                source=self.name,
                error=f"index_member_all_failed: {e}",
            )

    def get_sector_rankings(self, date: str, sector_type: str = "industry", *, require_dated=False) -> DataResult:
        """板块涨跌幅排名（涨幅前30 + 跌幅前5）"""
        try:
            d = self._date_fmt(date)
            if sector_type == "industry":
                return self._sector_rankings_sw(d, require_dated)
            else:
                return self._sector_rankings_ths(d, require_dated)
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    @staticmethod
    def _dated_ranking_universe(df, day, universe, *, concept=False, allowed_missing=None):
        required = {"ts_code", "trade_date", "pct_change"}
        if not universe or not required.issubset(df.columns):
            raise ValueError("排名缺少板块范围、交易日或涨跌幅")
        frame = df.loc[df["ts_code"].isin(universe)].copy()
        missing = set(universe) - set(frame["ts_code"])
        excluded = set(allowed_missing or ()) & missing if concept else set()
        missing -= excluded
        active_total = len(universe) - len(excluded)
        if frame["ts_code"].duplicated().any() or (not concept and (missing or len(frame) < 35)):
            raise ValueError("板块日线未完整覆盖目录或不足以生成涨前30及跌前5")
        if not frame["trade_date"].map(lambda value: str(value).replace("-", "") == day).all():
            raise ValueError("排名交易日错位")
        frame["pct_change"] = frame["pct_change"].map(float)
        if not frame["pct_change"].map(math.isfinite).all():
            raise ValueError("排名包含无效涨跌幅")
        if concept and missing and all(isinstance(c, str) and re.fullmatch(r"[0-9]{6}\.TI", c) for c in missing):
            sample = "、".join(sorted(missing)[:5])
            raise _ConceptCoverageGap(f"概念日线未完整覆盖目录 {len(frame)}/{active_total}，缺 {sample}")
        if missing or len(frame) < 35:
            raise ValueError("板块日线未完整覆盖目录或不足以生成涨前30及跌前5")
        return frame

    def _verify_retired_concepts(self, day: str, frame, missing: set[str]) -> tuple[set[str], list[str]]:
        """仅排除经同一 ths_daily 源双重证实已停更的概念：近 6 个交易日无日线且此前有有效历史日线。"""
        if not missing or len(missing) > _CONCEPT_RETIRED_MAX_MISSING or len(frame) < 35:
            return set(), []
        try:
            day_dt = datetime.strptime(day, "%Y%m%d").date()
        except ValueError:
            return set(), []
        deadline = monotonic() + _CONCEPT_RETIRED_BUDGET_SECONDS
        window_start = (day_dt - timedelta(days=_CONCEPT_RETIRED_REF_CALENDAR_DAYS)).strftime("%Y%m%d")
        cutoff = None
        for ref in sorted(set(frame["ts_code"]))[:_CONCEPT_RETIRED_REF_PROBES]:
            remaining = deadline - monotonic()
            if remaining <= 0:
                return set(), []
            try:
                ref_df = self.pro.ths_daily(
                    ts_code=ref, start_date=window_start, end_date=day,
                    fields="ts_code,trade_date", _request_timeout=min(12.0, remaining),
                )
            except Exception:
                continue
            if monotonic() >= deadline:
                return set(), []
            if not _is_dataframe(ref_df) or ref_df.empty:
                continue
            rows = self._df_to_records(ref_df)
            dates = set()
            valid = bool(rows)
            for row in rows:
                td = _parse_yyyymmdd(row.get("trade_date"))
                if (row.get("ts_code") != ref or td is None or not window_start <= td <= day
                        or td in dates or datetime.strptime(td, "%Y%m%d").weekday() >= 5):
                    valid = False
                    break
                dates.add(td)
            if valid and day in dates and len(dates) >= _CONCEPT_RETIRED_LOOKBACK_DAYS:
                cutoff = sorted(dates, reverse=True)[_CONCEPT_RETIRED_LOOKBACK_DAYS - 1]
                break
        if cutoff is None:
            return set(), []
        prev_before_cutoff = (datetime.strptime(cutoff, "%Y%m%d").date() - timedelta(days=1)).strftime("%Y%m%d")
        retired = set()
        for code in sorted(missing):
            remaining = deadline - monotonic()
            if remaining <= 0:
                return set(), []
            try:
                recent = self.pro.ths_daily(
                    ts_code=code, start_date=cutoff, end_date=day,
                    fields="ts_code,trade_date", _request_timeout=min(12.0, remaining),
                )
                if monotonic() >= deadline:
                    return set(), []
                if (not _is_dataframe(recent) or len(recent.index) != 0
                        or (len(recent.columns) and not {"ts_code", "trade_date"}.issubset(recent.columns))):
                    continue
                remaining = deadline - monotonic()
                if remaining <= 0:
                    return set(), []
                hist = self.pro.ths_daily(
                    ts_code=code, end_date=prev_before_cutoff, limit=1,
                    fields="ts_code,trade_date,close", _request_timeout=min(12.0, remaining),
                )
                if monotonic() >= deadline:
                    return set(), []
                if not _is_dataframe(hist) or hist.empty:
                    continue
                hist_rows = self._df_to_records(hist)
                if not hist_rows:
                    continue
                ok = True
                for row in hist_rows:
                    td = _parse_yyyymmdd(row.get("trade_date"))
                    close = row.get("close")
                    if (row.get("ts_code") != code or td is None or td >= cutoff
                            or isinstance(close, bool) or close is None):
                        ok = False
                        break
                    val = float(close)
                    if not math.isfinite(val) or val <= 0:
                        ok = False
                        break
                if ok:
                    retired.add(code)
            except Exception:
                continue
        return retired, sorted(dates, reverse=True)[:_CONCEPT_RETIRED_LOOKBACK_DAYS]

    def _dated_concept_frame(self, df, day, catalog):
        try:
            return self._dated_ranking_universe(df, day, catalog, concept=True)
        except _ConceptCoverageGap:
            frame = df.loc[df["ts_code"].isin(catalog)].copy()
            missing = set(catalog) - set(frame["ts_code"])
            retired, reference_days = self._verify_retired_concepts(day, frame, missing)
            if not retired:
                raise
            verified = self._dated_ranking_universe(df, day, catalog, concept=True, allowed_missing=retired)
            verified.attrs["retirement_days"] = reference_days
            return verified

    def _sector_rankings_sw(self, d: str, require_dated=False) -> DataResult:
        """申万二级行业排名（~134个细分行业）"""
        if require_dated:
            from zoneinfo import ZoneInfo
            from utils.sw_catalog import (
                SW2021_L2_CATALOG_COUNT_FLOOR, SW2021_L2_PUBLISHED_COUNT_FLOOR, l2_publication_flags,
            )
            if datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d") != d:
                raise ValueError("补采申万行业榜只能使用上海当日发布状态")
            rows = self.pro.index_classify(level="L2", src="SW2021")
            flags = l2_publication_flags(self._df_to_records(rows))
            l2_codes = {code for code, published in flags.items() if published}
            if len(flags) < SW2021_L2_CATALOG_COUNT_FLOOR or len(l2_codes) < SW2021_L2_PUBLISHED_COUNT_FLOOR:
                raise ValueError("申万二级分类目录或已发布行业数不足")
        else:
            l2_codes = self._ensure_sw_l2_codes()
        df = self.pro.sw_daily(trade_date=d)
        if df is None or df.empty:
            return DataResult(data=None, source=self.name, error="无申万行业日线数据")

        if require_dated:
            df = self._dated_ranking_universe(df, d, l2_codes)
        if l2_codes:
            df = df[df["ts_code"].isin(l2_codes)]
        if df.empty:
            return DataResult(data=None, source=self.name, error="无匹配的L2行业数据")

        df = df.sort_values("pct_change", ascending=False)

        def _row(r):
            amt = float(r.get("amount", 0) or 0)
            return {
                **({"trade_date": str(r["trade_date"]), "ts_code": r["ts_code"]} if require_dated else {}),
                "name": r.get("name", ""),
                "change_pct": round(float(r.get("pct_change", 0) or 0), 2),
                "volume_billion": round(amt / 10000, 2),  # 万元 → 亿
                "top_stock": "",
            }

        top = [_row(row) for _, row in df.head(30).iterrows()]
        bottom_df = df.tail(5).sort_values("pct_change")
        bottom = [_row(row) for _, row in bottom_df.iterrows()]

        rankings = {"top": top, "bottom": bottom}
        if require_dated:
            rankings["universe_count"] = len(l2_codes)
        return DataResult(data=rankings, source="tushare:sw_daily")

    def _dated_concept_prices(self, day, catalog):
        try:
            primary = self.pro.ths_daily(trade_date=day)
        except Exception as exc:
            primary_gap = source_failure_kind(exc)
            if primary_gap != "连接失败":
                raise ValueError(primary_gap) from exc
        else:
            if primary is not None and not primary.empty:
                # 非空但错日、重复或缺码的榜保留原缺口，不用另一份回包掩盖冲突。
                return self._dated_concept_frame(primary, day, catalog), "trade_date"
            primary_gap = "目标日无数据"
        try:
            frame = self.pro.query("ths_daily", start_date=day, end_date=day, limit=3000,
                                   _request_timeout=12)
            if frame is None or frame.empty:
                raise ValueError("无同花顺指数日线数据")
            if len(frame) >= 3000:
                raise ValueError("概念日线回包触及上限")
            return self._dated_concept_frame(frame, day, catalog), "start_date=end_date"
        except _ConceptCoverageGap as exc:
            raise ValueError(f"trade_date={primary_gap} | start_date=end_date={exc}") from exc
        except Exception as exc:
            raise ValueError(f"trade_date={primary_gap} | start_date=end_date={source_failure_kind(exc)}") from exc

    def _sector_rankings_ths(self, d: str, require_dated=False) -> DataResult:
        """同花顺概念指数排名"""
        if require_dated:
            catalog = self.get_concept_catalog_snapshot(f"{d[:4]}-{d[4:6]}-{d[6:]}")
            if not catalog.success:
                return catalog
            concept_map = {r["ts_code"]: r["name"] for r in catalog.data["rows"]}
        else:
            concept_map = self._ensure_ths_concept_map()
        query_mode = "trade_date"
        if require_dated:
            try:
                df, query_mode = self._dated_concept_prices(d, concept_map)
            except ValueError as exc:
                return DataResult(data=None, source="tushare:ths_daily", error=str(exc))
        else:
            df = self.pro.ths_daily(trade_date=d)
        if df is None or df.empty:
            return DataResult(data=None, source=self.name, error="无同花顺指数日线数据")

        if concept_map:
            df = df[df["ts_code"].isin(concept_map)]
        if df.empty:
            return DataResult(data=None, source=self.name, error="无匹配的概念指数数据")

        df = df.sort_values("pct_change", ascending=False)

        def _row(r):
            code = r.get("ts_code", "")
            return {
                **({"trade_date": str(r["trade_date"]), "ts_code": r["ts_code"]} if require_dated else {}),
                "name": concept_map.get(code, code),
                "change_pct": round(float(r.get("pct_change", 0) or 0), 2),
                "volume_billion": 0,
                "top_stock": "",
            }

        top = [_row(row) for _, row in df.head(30).iterrows()]
        bottom_df = df.tail(5).sort_values("pct_change")
        bottom = [_row(row) for _, row in bottom_df.iterrows()]

        rankings = {"top": top, "bottom": bottom}
        if require_dated:
            retired_codes = sorted(set(concept_map) - set(df["ts_code"]))
            rankings["universe_count"] = len(df)
            rankings["query_mode"] = query_mode
            if retired_codes:
                rankings["retired_codes"] = retired_codes
                rankings["retirement_days"] = df.attrs["retirement_days"]
        return DataResult(data=rankings, source="tushare:ths_daily")

    # ---- 北向资金 ----

    def get_northbound(self, date: str) -> DataResult:
        """获取北向资金数据"""
        try:
            d = self._date_fmt(date)
            df = self.pro.moneyflow_hsgt(trade_date=d)
            if df.empty:
                return DataResult(data=None, source=self.name, error=f"无北向资金数据: {date}")
            row = df.iloc[0]
            data = {
                "north_money": float(row.get("north_money", 0)),  # 万元
                "south_money": float(row.get("south_money", 0)),
                "net_buy_billion": round(float(row.get("north_money", 0)) / 10000, 2),  # 万元 → 亿
            }
            return DataResult(data=data, source="tushare:moneyflow_hsgt")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    # ---- 融资融券汇总 ----

    @staticmethod
    def _margin_expected_exchanges(df) -> set[str]:
        """两融「应到交易所集合」：以沪深为下限不塌缩 ∪ 窗口内出现过的交易所。

        必须以沪深为下限——否则镜像整窗只返沪市时 expected 会塌缩成 {SSE}，把半额
        自我认证为「完整」（系统性降级测不出）。get_margin_data 与 get_margin_series
        共用此判定，确保交易所规则（如北交所纳入）变化时单点维护。
        """
        return {"SSE", "SZSE"} | {str(x) for x in df["exchange_id"].dropna().unique()}

    def get_margin_data(self, date: str, lookback_days: int = 15) -> DataResult:
        """
        沪深北三市融资融券每日汇总（pro.margin），余额单位为元，输出附带亿元字段。

        完整性保证：各交易所发布有时间差（最新日常只有沪市 SSE，深市 SZSE / 北交所 BSE
        滞后一天），单查 trade_date 会把"沪市单边"误当全市场汇总，导致总额腰斩。
        因此改为窗口区间查询：以窗口内出现过的交易所集合为"应到集合"（对北交所历史鲁棒），
        返回 ≤ 请求日 的最近一个完整交易日。窗口内无完整日则返回 error——半额总额绝不冒充
        全市场汇总（避免下游把残缺数据当权威总额渲染/落库）。
        trade_date 为返回数据的真实日期（非请求日期，可 < requested_date 表示回退到了更早的完整日）；
        requested_date 记录调用方所请求的日期，供消费方判定数据是否陈旧。
        """
        try:
            d_end = self._date_fmt(date)
            d_start = (
                datetime.strptime(d_end, "%Y%m%d") - timedelta(days=lookback_days)
            ).strftime("%Y%m%d")
            df = self.pro.margin(start_date=d_start, end_date=d_end)
            if df is None or df.empty:
                return DataResult(data=None, source=self.name, error=f"无融资融券汇总数据: {date}")

            df = df.copy()
            df["trade_date"] = df["trade_date"].astype(str)
            # 应到集合 = 法定必有的沪深 ∪ 窗口内实际出现过的交易所（北交所等按其上市后是否出现自动纳入）。
            # 必须以沪深为下限，不能纯靠窗口推导——否则镜像整窗只返沪市时 expected 会塌缩成 {SSE}，
            # 把半额自我认证为"完整"（系统性降级测不出）。
            expected = self._margin_expected_exchanges(df)
            dates_desc = sorted({td for td in df["trade_date"] if td <= d_end}, reverse=True)

            chosen = next(
                (
                    td
                    for td in dates_desc
                    if {str(x) for x in df.loc[df["trade_date"] == td, "exchange_id"]} == expected
                ),
                None,
            )
            if chosen is None:
                return DataResult(
                    data=None,
                    source=self.name,
                    error=f"无完整融资融券数据（窗口内各交易所覆盖不齐）: {date}",
                )

            sub = df[df["trade_date"] == chosen]
            exchanges: list[dict] = []
            total_rzye = total_rqye = total_rzrqye = 0.0
            for _, row in sub.iterrows():
                rzye = float(row.get("rzye", 0) or 0)
                rqye = float(row.get("rqye", 0) or 0)
                rzrqye = float(row.get("rzrqye", 0) or 0)
                total_rzye += rzye
                total_rqye += rqye
                total_rzrqye += rzrqye
                exchanges.append({
                    "exchange_id": str(row.get("exchange_id", "") or ""),
                    "rzye_yi": round(rzye / 1e8, 2),
                    "rqye_yi": round(rqye / 1e8, 2),
                    "rzrqye_yi": round(rzrqye / 1e8, 2),
                })

            data = {
                "trade_date": f"{chosen[:4]}-{chosen[4:6]}-{chosen[6:8]}",
                "requested_date": date,
                # 全市场口径（与 akshare 降级源的 "SSE+SZSE" 区分）；含 BSE 即为沪深北全量。
                "market_scope": "+".join(sorted(expected)),
                "exchanges": exchanges,
                "total_rzye_yi": round(total_rzye / 1e8, 2),
                "total_rqye_yi": round(total_rqye / 1e8, 2),
                "total_rzrqye_yi": round(total_rzrqye / 1e8, 2),
            }
            return DataResult(data=data, source="tushare:margin")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_margin_series(self, start_date: str, end_date: str) -> DataResult:
        """两融余额区间时间序列（供与指数的联动性相关分析）。

        与 get_margin_data 的单日快照不同，返回区间内**所有完整交易日**的升序序列。
        复用同一完整性逻辑：以「应到交易所集合」(沪深为下限 ∪ 窗口内出现过的交易所)
        判定每日是否完整，只保留应到集合齐全的日，剔除「仅沪市」等半额日防止污染序列。
        每日给三市合计 + 沪/深/北各自 rzrqye 合计（亿元），支持沪深各自对照。
        """
        try:
            d_start = self._date_fmt(start_date)
            d_end = self._date_fmt(end_date)
            df = self.pro.margin(start_date=d_start, end_date=d_end)
            if df is None or df.empty:
                return DataResult(
                    data=None, source=self.name,
                    error=f"无融资融券汇总数据: {start_date}~{end_date}",
                )

            df = df.copy()
            df["trade_date"] = df["trade_date"].astype(str)
            # 应到集合以沪深为下限不塌缩（同 get_margin_data：防整窗只返沪市时半额自证完整）。
            expected = self._margin_expected_exchanges(df)
            market_scope = "+".join(sorted(expected))

            series: list[dict] = []
            for td in sorted({t for t in df["trade_date"] if t <= d_end}):
                sub = df[df["trade_date"] == td]
                if {str(x) for x in sub["exchange_id"]} != expected:
                    continue  # 不完整日剔除，不进序列
                by_ex: dict[str, float] = {}
                total_rzye = total_rqye = total_rzrqye = 0.0
                for _, row in sub.iterrows():
                    ex = str(row.get("exchange_id", "") or "")
                    total_rzye += float(row.get("rzye", 0) or 0)
                    total_rqye += float(row.get("rqye", 0) or 0)
                    rzrqye = float(row.get("rzrqye", 0) or 0)
                    total_rzrqye += rzrqye
                    by_ex[ex] = rzrqye
                series.append({
                    "trade_date": f"{td[:4]}-{td[4:6]}-{td[6:8]}",
                    "total_rzye_yi": round(total_rzye / 1e8, 2),
                    "total_rqye_yi": round(total_rqye / 1e8, 2),
                    "total_rzrqye_yi": round(total_rzrqye / 1e8, 2),
                    "sse_rzrqye_yi": round(by_ex.get("SSE", 0.0) / 1e8, 2),
                    "szse_rzrqye_yi": round(by_ex.get("SZSE", 0.0) / 1e8, 2),
                    "bse_rzrqye_yi": round(by_ex.get("BSE", 0.0) / 1e8, 2),
                    "market_scope": market_scope,
                })

            if not series:
                return DataResult(
                    data=None, source=self.name,
                    error=f"无完整融资融券数据（窗口内各交易所覆盖不齐）: {start_date}~{end_date}",
                )
            return DataResult(data=series, source="tushare:margin")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_margin_detail(self, date: str) -> DataResult:
        """获取逐股融资融券明细。"""
        from providers.margin_detail import fetch

        def query_page(api_name, **params):
            frame = self.pro.query(api_name, **params)
            if frame is None:
                raise ValueError("逐证券两融明细未取得有效响应")
            return self._df_to_records(frame)

        return fetch(query_page, date)

    def get_northbound_top_stocks(self, date: str) -> DataResult:
        """北向资金十大活跃股（按成交额排序）"""
        try:
            d = self._date_fmt(date)
            df = self.pro.hsgt_top10(trade_date=d, market_type="1")  # 沪股通
            df2 = self.pro.hsgt_top10(trade_date=d, market_type="3")  # 深股通
            combined = []
            for src_df in [df, df2]:
                if src_df is not None and not src_df.empty:
                    for _, row in src_df.iterrows():
                        amount_raw = float(row.get("amount", 0) or 0)
                        net_raw = float(row.get("net_amount", 0) or 0)
                        combined.append({
                            "code": row.get("ts_code", ""),
                            "name": row.get("name", ""),
                            "amount_yi": round(amount_raw / 1e8, 2),  # 元 → 亿
                            "net_amount_yi": round(net_raw / 1e8, 2),
                        })
            combined.sort(key=lambda x: x["amount_yi"], reverse=True)
            data = {"top_active": combined[:10]}
            return DataResult(data=data, source="tushare:hsgt_top10")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    # ---- 龙虎榜 ----

    def get_dragon_tiger(self, date: str) -> DataResult:
        """获取龙虎榜数据"""
        try:
            d = self._date_fmt(date)
            df = self.pro.top_list(trade_date=d)
            if df.empty:
                return DataResult(data=[], source="tushare:top_list")
            records = []
            for _, row in df.iterrows():
                records.append({
                    "code": row["ts_code"],
                    "name": row["name"],
                    "reason": row.get("reason", ""),
                    "trade_date": str(row.get("trade_date")) if row.get("trade_date") is not None else None,
                    "buy_amount": float(row.get("l_buy", 0) or 0),
                    "sell_amount": float(row.get("l_sell", 0) or 0),
                    "net_amount": float(row.get("net_amount", 0) or 0),
                })
            return DataResult(data=records, source="tushare:top_list")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_block_trade(self, date: str) -> DataResult:
        """获取当日大宗交易。"""
        try:
            d = self._date_fmt(date)
            records = self._query_records("block_trade", trade_date=d)
            for item in records:
                item.setdefault("code", item.get("ts_code"))
            return DataResult(data=records, source="tushare:block_trade")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    # ---- ETF 净申购（份额变动） ----

    # 重点 ETF（bare code → 名称）；后缀按交易所：5xxxxx→.SH，其余→.SZ
    _ETF_WATCHLIST: dict[str, str] = {
        "510300": "沪深300ETF(华泰)",
        "159919": "沪深300ETF(嘉实)",
        "588000": "科创50ETF",
        "512880": "证券ETF",
    }

    @staticmethod
    def _etf_ts_code(code: str) -> str:
        return f"{code}.SH" if code.startswith("5") else f"{code}.SZ"

    def get_etf_flow(self, date: str) -> DataResult:
        """重点 ETF 最近两个实际披露日的份额差，单位从万份换算为亿份。"""
        d = self._date_fmt(date)
        requested_day = datetime.strptime(d, "%Y%m%d").date()
        requested_date = requested_day.isoformat()
        start = (requested_day - timedelta(days=15)).strftime("%Y%m%d")

        results: list[dict] = []
        errors: list[str] = []
        for code, name in self._ETF_WATCHLIST.items():
            ts_code = self._etf_ts_code(code)
            try:
                df = self.pro.fund_share(ts_code=ts_code, start_date=start, end_date=d)
                if df is None or df.empty or len(df) < 2:
                    errors.append(f"{code} 份额历史不足两行")
                    continue
                (prev_date, prev_share, _), (as_of_date, last_share, _) = latest_etf_share_pair(
                    ((day, shares, None) for day, shares in zip(df["trade_date"], df["fd_share"])),
                    requested_date,
                )
                results.append({
                    "code": code,
                    "name": name,
                    "as_of_date": as_of_date,
                    "prev_date": prev_date,
                    "is_lagged": as_of_date != requested_date,
                    "total_shares_billion": round(last_share / 1e4, 4),
                    "shares_change_billion": round((last_share - prev_share) / 1e4, 4),
                })
            except Exception as e:
                errors.append(f"{code} 异常: {e}")
                logger.debug(f"ETF {code} fund_share 获取失败: {e}")

        if not results:
            return DataResult(
                data=None, source=self.name,
                error="; ".join(errors) or "无 ETF 份额数据",
            )
        return DataResult(
            data=results,
            source="tushare:fund_share",
            note="; ".join(errors) if errors else "",
        )

    # ---- 公告 ----

    def get_stock_announcements(self, stock_code: str, start_date: str, end_date: str) -> DataResult:
        """获取个股公告（anns_d 接口，tushare.xyz 镜像可能不支持）"""
        try:
            sd = self._date_fmt(start_date)
            ed = self._date_fmt(end_date)
            ts_code = self._normalize_stock_code(stock_code)
            if not ts_code:
                # 与 get_stock_adj_factor_range/get_holder_trade 同款守卫：空 ts_code 会被接口当成全市场查询
                return DataResult(data=None, source=self.name,
                                  error="stock_code 为空（空 ts_code 会被接口当成全市场查询）")
            df = self.pro.query("anns_d", ts_code=ts_code, start_date=sd, end_date=ed)
            if df is None or df.empty:
                return DataResult(data=[], source="tushare:anns_d")
            records = []
            for _, row in df.iterrows():
                records.append({
                    "title": row.get("title", ""),
                    "ann_date": row.get("ann_date", ""),
                    "url": row.get("url", ""),
                })
            return DataResult(data=records, source="tushare:anns_d")
        except Exception as e:
            err = str(e)
            if "权限" in err:
                logger.warning("tushare anns_d 权限不足（镜像 tushare.xyz 不支持该接口），将降级到 akshare")
            return DataResult(data=None, source=self.name, error=err)

    def get_market_announcements(self, date: str) -> DataResult:
        """按公告日获取全市场公告。"""
        try:
            d = self._date_fmt(date)
            records = self._query_records("anns_d", ann_date=d)
            for item in records:
                item.setdefault("code", item.get("ts_code"))
            return DataResult(data=records, source="tushare:anns_d")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_disclosure_dates(self, date: str) -> DataResult:
        """获取当前财报季披露计划。"""
        try:
            end_date = self._quarter_end_for_date(date)
            records = self._query_records("disclosure_date", end_date=end_date)
            for item in records:
                item.setdefault("code", item.get("ts_code"))
                item["report_end"] = end_date
            return DataResult(data=records, source="tushare:disclosure_date")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    # ---- 业绩预告 / 业绩快报 ----

    def get_earnings_forecast(self, date: str) -> DataResult:
        """业绩预告（forecast_vip 全市场，公告日回看窗口 [T-LOOKBACK+1, T]，净利单位=万元）。

        镜像实测（2026-06-12 STEP0）：`forecast` 必填 ts_code 不能全市场拉，必须走
        `forecast_vip`（支持 start_date/end_date 区间，区间 1920 行实测未截断）。
        同一公告可能返回 update_flag 0/1 双行（修正前后快照），raw 层全保留由消费端去重。
        """
        return self._query_earnings_window("forecast_vip", "get_earnings_forecast", date)

    def get_earnings_express(self, date: str) -> DataResult:
        """业绩快报（express_vip 全市场，窗口同 forecast；营收/净利单位=元）。"""
        return self._query_earnings_window("express_vip", "get_earnings_express", date)

    def _earnings_lookback_days(self) -> int:
        # config 优先、env 兜底（对齐 __init__ 的 token 取值模式）。
        # 0/负值/非整数视为非法回退默认：lookback 最小有意义取值是 1（仅当日），
        # 0 天窗口无业务语义，故 falsy-0 走 or 短路进 env/默认是预期行为而非陷阱。
        raw = self.config.get("earnings_lookback_days") or os.getenv("EARNINGS_LOOKBACK_DAYS", "")
        try:
            value = int(raw)
            if value > 0:
                return value
        except (TypeError, ValueError):  # TypeError 兜未来 config 显式 null 等非串值
            pass
        if raw not in ("", None):
            logger.warning("earnings_lookback_days 配置非法（%r），回退默认 %d 天",
                           raw, _EARNINGS_DEFAULT_LOOKBACK_DAYS)
        return _EARNINGS_DEFAULT_LOOKBACK_DAYS

    def _query_earnings_window(self, api_name: str, method_name: str, date: str) -> DataResult:
        guard = self._ensure_pro(method_name)
        if guard:
            return guard
        try:
            lookback = self._earnings_lookback_days()
            end_dt = datetime.strptime(self._date_fmt(date), "%Y%m%d")
            start_day = (end_dt - timedelta(days=lookback - 1)).strftime("%Y%m%d")
            end_day = end_dt.strftime("%Y%m%d")
            # 分页契约（codex review 修订）：不可假设服务器精确遵守 limit——若镜像
            # 真实单页 cap < limit，"短页即取完"会静默截断。故：① 空页是唯一可信的
            # 终止信号；② offset 按实际收到行数推进（兼容 cap<limit）；③ 连续两页
            # 首行相同 = offset 未生效，显式报错而非静默重复（区间 >4404 行的多页
            # 场景 2026-06-12 未实测，实测峰值 3 日窗 1920 行单页内）。
            records: list[dict] = []
            offset = 0
            prev_first_row: dict | None = None
            for _page in range(EARNINGS_MAX_PAGES):
                df = self.pro.query(
                    api_name,
                    start_date=start_day,
                    end_date=end_day,
                    offset=offset,
                    limit=EARNINGS_PAGE_LIMIT,
                )
                page = self._df_to_records(df)
                if not page:
                    break
                if prev_first_row is not None and page[0] == prev_first_row:
                    return DataResult(
                        data=None,
                        source=self.name,
                        error=f"{api_name} window=[{start_day},{end_day}] offset 未生效（连续两页首行相同），疑似镜像不支持分页",
                    )
                prev_first_row = page[0]
                records.extend(page)
                offset += len(page)
            else:
                return DataResult(
                    data=None,
                    source=self.name,
                    error=f"{api_name} window=[{start_day},{end_day}] 分页超过 {EARNINGS_MAX_PAGES} 页上限，疑似异常",
                )
            for item in records:
                item.setdefault("code", item.get("ts_code"))
            return DataResult(
                data=records,
                source=f"tushare:{api_name}",
                note=f"ann_date_window=[{start_day},{end_day}]",
            )
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    # ---- 全市场财务快照（股票池 as-of 筛选） ----

    def get_financial_snapshots(
        self,
        as_of_date: str,
        report_periods: list[str] | None = None,
    ) -> DataResult:
        """批量获取公告日 as-of 的全市场财务快照。

        `fina_indicator_vip` / `balancesheet_vip` / `income_vip` 均按报告期拉取，
        输出按 `(ts_code, end_date)` 合并。组件缺失会显式标记；任一源失败则整批
        返回 error，避免调用方把数据源故障误判成财务字段缺失。
        """
        guard = self._ensure_pro("get_financial_snapshots")
        if guard:
            return guard
        try:
            as_of = self._normalize_financial_date(as_of_date, "as_of_date")
            periods = self._financial_report_periods(as_of, report_periods)
            selected: dict[str, dict[tuple[str, str], tuple[tuple, dict, str]]] = {
                component: {} for component in _FINANCIAL_COMPONENT_SPECS
            }

            for period in periods:
                for component, (api_name, fields) in _FINANCIAL_COMPONENT_SPECS.items():
                    records = self._query_financial_period(api_name, period, fields)
                    for ordinal, item in enumerate(records):
                        try:
                            ts_code = _to_clean_str(item.get("ts_code"))
                            if not ts_code:
                                raise ValueError("ts_code 为空")
                            end_date = self._normalize_financial_date(
                                item.get("end_date"), "end_date",
                            )
                            if end_date != period:
                                raise ValueError(
                                    f"返回错位 end_date={end_date}（请求 period={period}）"
                                )
                            if (
                                component in ("balancesheet", "income")
                                and not self._financial_is_consolidated_statement(
                                    item.get("report_type"),
                                )
                            ):
                                # 财务硬门只接受合并报表；母公司/调整前口径不得 fallback。
                                continue
                            visible_ann_date = self._financial_visible_ann_date(item)
                            if not visible_ann_date:
                                # 无公告日期无法证明在 as_of 时点可见，按不可见处理。
                                continue
                            if visible_ann_date > as_of:
                                continue
                            update_rank = self._financial_update_flag_rank(
                                item.get("update_flag"),
                            )
                            report_rank = (
                                self._financial_report_type_rank(
                                    item.get("report_type"),
                                )
                                if component in ("balancesheet", "income")
                                else 0
                            )
                            version_key = (
                                update_rank,
                                report_rank,
                                visible_ann_date,
                                ordinal,
                            )
                            identity = (ts_code, end_date)
                            previous = selected[component].get(identity)
                            if previous is None or version_key > previous[0]:
                                selected[component][identity] = (
                                    version_key,
                                    item,
                                    visible_ann_date,
                                )
                        except Exception as exc:
                            raise RuntimeError(
                                f"{api_name} period={period} 数据契约异常: {exc}"
                            ) from exc

            identities: set[tuple[str, str]] = set()
            for rows_by_identity in selected.values():
                identities.update(rows_by_identity)

            snapshots: list[dict] = []
            for ts_code, end_date in sorted(
                identities,
                key=lambda identity: (identity[1], identity[0]),
                reverse=True,
            ):
                components: dict[str, dict] = {}
                visible_dates: list[str] = []
                revision_sensitive = False
                for component in _FINANCIAL_COMPONENT_SPECS:
                    chosen = selected[component].get((ts_code, end_date))
                    if chosen is None:
                        components[component] = {"status": "missing"}
                        continue
                    _, source_row, visible_ann_date = chosen
                    payload = dict(source_row)
                    payload.setdefault("ann_date", "")
                    payload.setdefault("f_ann_date", "")
                    payload.setdefault("update_flag", "")
                    payload["status"] = "ok"
                    components[component] = payload
                    visible_dates.append(visible_ann_date)
                    revision_sensitive = revision_sensitive or (
                        self._financial_update_flag_rank(
                            payload.get("update_flag")
                        ) == 1
                        or (
                            component in ("balancesheet", "income")
                            and self._financial_report_type_rank(
                                payload.get("report_type")
                            ) == 1
                        )
                    )

                snapshots.append({
                    "ts_code": ts_code,
                    "code": ts_code,
                    "end_date": end_date,
                    "report_period": self._financial_iso_date(end_date),
                    "financial_ann_date": self._financial_iso_date(max(visible_dates)),
                    "revision_sensitive": revision_sensitive,
                    **components,
                })

            return DataResult(
                data=snapshots,
                source="tushare:financial_vip",
                timeliness=Timeliness.HISTORICAL,
                note=(
                    f"as_of_date={self._financial_iso_date(as_of)};"
                    f"report_periods={','.join(periods)}"
                ),
            )
        except Exception as exc:
            return DataResult(data=None, source=self.name, error=str(exc))

    def _query_financial_period(
        self,
        api_name: str,
        period: str,
        fields: str,
    ) -> list[dict]:
        """分页拉取单个 VIP API / 报告期；空页是唯一完成信号。"""
        records: list[dict] = []
        offset = 0
        previous_first_row: dict | None = None
        for _page in range(FINANCIAL_MAX_PAGES):
            try:
                df = self.pro.query(
                    api_name,
                    period=period,
                    fields=fields,
                    offset=offset,
                    limit=FINANCIAL_PAGE_LIMIT,
                )
                if df is None:
                    raise RuntimeError("API 返回 None")
                page = self._df_to_records(df)
            except Exception as exc:
                raise RuntimeError(
                    f"{api_name} period={period} 查询失败: {exc}"
                ) from exc
            if not page:
                return records
            if previous_first_row is not None and page[0] == previous_first_row:
                raise RuntimeError(
                    f"{api_name} period={period} offset 未生效"
                    "（连续两页首行相同），疑似镜像不支持分页"
                )
            previous_first_row = page[0]
            records.extend(page)
            offset += len(page)
        raise RuntimeError(
            f"{api_name} period={period} 分页超过 {FINANCIAL_MAX_PAGES} 页上限，疑似异常"
        )

    def _financial_report_periods(
        self,
        as_of: str,
        report_periods: list[str] | None,
    ) -> list[str]:
        """规范报告期；默认只取 as-of 之前最近五个标准季度末。"""
        if report_periods is None:
            as_of_year = int(as_of[:4])
            candidates = [
                f"{year}{suffix}"
                for year in range(as_of_year, as_of_year - 3, -1)
                for suffix in _STANDARD_REPORT_PERIOD_SUFFIXES
                if f"{year}{suffix}" <= as_of
            ]
            return sorted(candidates, reverse=True)[:5]

        normalized: set[str] = set()
        for raw_period in report_periods:
            period = self._normalize_financial_date(raw_period, "report_period")
            if period[4:] not in _STANDARD_REPORT_PERIOD_SUFFIXES:
                raise ValueError(f"report_period 非标准季度末: {raw_period}")
            if period > as_of:
                raise ValueError(
                    f"report_period {period} 晚于 as_of_date {as_of}"
                )
            normalized.add(period)
        return sorted(normalized, reverse=True)

    def _financial_visible_ann_date(self, item: dict) -> str:
        """返回该版本真正可见的最晚公告日期，任一未来日期都会阻断 as-of 纳入。"""
        dates = []
        for field_name in ("ann_date", "f_ann_date"):
            raw = _to_clean_str(item.get(field_name))
            if raw:
                dates.append(self._normalize_financial_date(raw, field_name))
        return max(dates) if dates else ""

    @staticmethod
    def _financial_update_flag_rank(raw_flag) -> int:
        """相同公告日优先修订版；未知值不高于明确 update_flag=1。"""
        return 1 if _to_clean_str(raw_flag) == "1" else 0

    @staticmethod
    def _financial_is_consolidated_statement(raw_report_type) -> bool:
        """接受普通合并(1)与调整合并(4)，排除调整前(5)和母公司(6)。"""
        text = _to_clean_str(raw_report_type)
        try:
            return float(text) in {1.0, 4.0}
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _financial_report_type_rank(raw_report_type) -> int:
        """同报告期优先采用调整后的合并口径 4。"""
        text = _to_clean_str(raw_report_type)
        try:
            return 1 if float(text) == 4.0 else 0
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _normalize_financial_date(raw_date, field_name: str) -> str:
        text = _to_clean_str(raw_date).replace("-", "")
        if len(text) != 8 or not text.isdigit():
            raise ValueError(f"{field_name} 日期格式非法: {raw_date!r}")
        try:
            return datetime.strptime(text, "%Y%m%d").strftime("%Y%m%d")
        except ValueError as exc:
            raise ValueError(f"{field_name} 日期非法: {raw_date!r}") from exc

    @staticmethod
    def _financial_iso_date(yyyymmdd: str) -> str:
        return f"{yyyymmdd[:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:8]}"

    def get_analyst_forecasts(self, ts_code: str, start_date: str, end_date: str) -> DataResult:
        """个股券商盈利预测明细（report_rc，按报告日窗口）。

        镜像实测（2026-06-12 STEP0）：np 为**全年**归母净利预测（单位万元），
        quarter 形如 2026Q4；无中报预测——中报一致预期由消费端用 H1 占比折算。
        """
        guard = self._ensure_pro("get_analyst_forecasts")
        if guard:
            return guard
        try:
            records = self._query_records(
                "report_rc", ts_code=self._normalize_stock_code(ts_code),
                start_date=self._date_fmt(start_date), end_date=self._date_fmt(end_date),
            )
            return DataResult(data=records, source="tushare:report_rc")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_income_history(self, ts_code: str, start_date: str, end_date: str) -> DataResult:
        """个股历史利润表（income，按报告期窗口；归母净利 n_income_attr_p 单位元）。

        同一报告期可能返回多行（原始 vs 调整），消费端按 end_date + update_flag 去重。
        """
        guard = self._ensure_pro("get_income_history")
        if guard:
            return guard
        try:
            records = self._query_records(
                "income", ts_code=self._normalize_stock_code(ts_code),
                start_date=self._date_fmt(start_date), end_date=self._date_fmt(end_date),
                fields="ts_code,ann_date,f_ann_date,end_date,report_type,update_flag,n_income_attr_p,revenue",
            )
            return DataResult(data=records, source="tushare:income")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_share_float(self, date: str) -> DataResult:
        """按解禁日期获取限售股解禁数据。"""
        try:
            d = self._date_fmt(date)
            records = self._query_records("share_float", float_date=d)
            for item in records:
                item.setdefault("code", item.get("ts_code"))
            return DataResult(data=records, source="tushare:share_float")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_suspend_list(self, date: str) -> DataResult:
        """按交易日获取停牌记录（suspend_d，suspend_type=S）。"""
        try:
            d = self._date_fmt(date)
            records = self._query_records("suspend_d", trade_date=d, suspend_type="S")
            for item in records:
                item.setdefault("code", item.get("ts_code"))
            return DataResult(data=records, source="tushare:suspend_d")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def _yyyymmdd_cell(self, val) -> str | None:
        if val is None:
            return None
        s = str(val).strip().replace("-", "").replace("/", "")[:8]
        return s if len(s) == 8 and s.isdigit() else None

    def _suspend_row_matches_day(self, row: dict, yyyymmdd: str) -> bool:
        for k in ("suspend_date", "trade_date"):
            if self._yyyymmdd_cell(row.get(k)) == yyyymmdd:
                return True
        return False

    def get_suspend_change_reasons(
        self,
        trade_date: str,
        ts_codes: list[str] | None = None,
    ) -> DataResult:
        """按停牌日拉取 suspend 的 change_reason。

        服务端通常要求 start_date < end_date，且单传 suspend_date 无 ts_code 时易报参数校验失败。
        策略：先按「交易日±窗口」批量拉取并过滤；对仍未命中的代码再按 ts_code+suspend_date 单查。
        """
        d = self._date_fmt(trade_date)
        try:
            dt = datetime.strptime(d, "%Y%m%d")
        except ValueError:
            return DataResult(data=None, source=self.name, error=f"invalid trade_date: {trade_date}")

        # 严格 start < end，覆盖目标日及前后若干自然日（停牌日记 suspend_date）
        lo = (dt - timedelta(days=10)).strftime("%Y%m%d")
        hi = (dt + timedelta(days=3)).strftime("%Y%m%d")
        merged: list[dict] = []

        def _row_has_text_reason(row: dict) -> bool:
            for k in ("change_reason", "suspend_reason", "reason"):
                v = row.get(k)
                if v is not None and str(v).strip():
                    return True
            return False

        def _add_filtered(rows: list[dict]) -> None:
            for item in rows:
                if not isinstance(item, dict):
                    continue
                if not self._suspend_row_matches_day(item, d):
                    continue
                merged.append(item)

        try:
            bulk = self._query_records("suspend", start_date=lo, end_date=hi)
            _add_filtered(bulk)
        except Exception as e:
            logger.debug("suspend 批量(start/end)失败: %s", e)

        codes_done = {
            str(r.get("ts_code") or r.get("code") or "").strip().upper()
            for r in merged
            if _row_has_text_reason(r)
        }

        codes = [str(c or "").strip().upper() for c in (ts_codes or []) if str(c or "").strip()]
        missing_codes = [code for code in codes if code not in codes_done]
        try:
            fallback_limit = int(self.config.get("suspend_reason_single_fallback_limit", 20))
        except (TypeError, ValueError):
            fallback_limit = 20
        if fallback_limit <= 0 or len(missing_codes) > fallback_limit:
            logger.warning(
                "suspend 单票原因补查跳过：缺失 %s 只，超过上限 %s；仅使用批量结果",
                len(missing_codes),
                fallback_limit,
            )
            for item in merged:
                item.setdefault("code", item.get("ts_code"))
            return DataResult(data=merged, source="tushare:suspend")

        for code in missing_codes:
            row_added = False
            for kwargs in (
                {"ts_code": code, "suspend_date": d},
                {
                    "ts_code": code,
                    "start_date": (dt - timedelta(days=1)).strftime("%Y%m%d"),
                    "end_date": (dt + timedelta(days=1)).strftime("%Y%m%d"),
                },
            ):
                try:
                    part = self._query_records("suspend", **kwargs)
                except Exception as ex:
                    logger.debug("suspend 单票 %s %s: %s", code, kwargs, ex)
                    continue
                before = len(merged)
                _add_filtered(part)
                new_rows = merged[before:]
                if new_rows and any(_row_has_text_reason(r) for r in new_rows):
                    row_added = True
                    codes_done.add(code)
                    break
            if not row_added:
                logger.debug("suspend 单票未取到与 %s 匹配的停牌原因: %s", d, code)

        for item in merged:
            item.setdefault("code", item.get("ts_code"))
        return DataResult(data=merged, source="tushare:suspend")

    def get_stk_alert(self, date: str) -> DataResult:
        """交易所重点提示证券（stk_alert，重点监控期起止；约 6000 积分）。"""
        try:
            d = self._date_fmt(date)
            try:
                df = self.pro.stk_alert(trade_date=d)
            except AttributeError:
                df = self.pro.query("stk_alert", trade_date=d)
            if df is None or df.empty:
                return DataResult(data=[], source="tushare:stk_alert")
            records = self._df_to_records(df)
            for item in records:
                item.setdefault("code", item.get("ts_code"))
            return DataResult(data=records, source="tushare:stk_alert")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_stk_shock(self, date: str) -> DataResult:
        """交易所公布的个股异常波动（stk_shock，约 6000 积分）。"""
        try:
            d = self._date_fmt(date)
            df = self.pro.stk_shock(trade_date=d)
            if df is None or df.empty:
                return DataResult(data=[], source="tushare:stk_shock")
            records = self._df_to_records(df)
            for item in records:
                item.setdefault("code", item.get("ts_code"))
                td = item.get("trade_date")
                if td is not None:
                    s = str(td).replace("-", "")[:8]
                    if len(s) == 8:
                        item["trade_date_norm"] = f"{s[:4]}-{s[4:6]}-{s[6:8]}"
            return DataResult(data=records, source="tushare:stk_shock")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    @staticmethod
    def _regulatory_date_norm(raw) -> str | None:
        """监管接口日期统一为 YYYY-MM-DD；原始字段仍保留以兼容既有消费端。"""
        if raw is None:
            return None
        text = _to_clean_str(raw).replace("-", "").replace("/", "")
        if len(text) < 8 or not text[:8].isdigit():
            return None
        value = text[:8]
        try:
            datetime.strptime(value, "%Y%m%d")
        except ValueError:
            return None
        return f"{value[:4]}-{value[4:6]}-{value[6:8]}"

    @classmethod
    def _normalize_regulatory_record(
        cls,
        row: dict,
        *,
        source: str,
        date_fields: tuple[str, ...],
        normalize_period: bool,
    ) -> dict:
        """给监管区间接口补充稳定字段，不改写 Tushare 原始字段。"""
        item = dict(row)
        code = _to_clean_str(item.get("ts_code") or item.get("code")).upper()
        if code:
            item["ts_code"] = code
            item["code"] = code
        for field_name in date_fields:
            normalized = cls._regulatory_date_norm(item.get(field_name))
            if normalized:
                item[f"{field_name}_norm"] = normalized
        if normalize_period:
            raw_period = _to_clean_str(item.get("period"))
            dates = re.findall(
                r"(?:19|20)\d{2}(?:[-/.]?\d{2}){2}",
                raw_period,
            )
            if dates:
                start = cls._regulatory_date_norm(dates[0])
                end = cls._regulatory_date_norm(dates[-1])
                if start and end:
                    item["period_start"] = start
                    item["period_end"] = end
                    item["period_norm"] = f"{start}/{end}"
        item["source"] = source
        return item

    def _fetch_regulatory_range_records(
        self,
        api_name: str,
        start_date: str,
        end_date: str,
    ) -> list[dict]:
        """按返回上限递归切分日期区间，避免 1000 行被静默截断。"""
        api_method = getattr(self.pro, api_name, None)
        if callable(api_method):
            frame = api_method(start_date=start_date, end_date=end_date)
        else:
            frame = self.pro.query(
                api_name,
                start_date=start_date,
                end_date=end_date,
            )
        records = self._df_to_records(frame)
        if len(records) < 1000:
            return records

        start_dt = datetime.strptime(start_date, "%Y%m%d")
        end_dt = datetime.strptime(end_date, "%Y%m%d")
        if start_dt >= end_dt:
            raise RuntimeError(
                f"{api_name} 单日返回达到 1000 行上限，无法确认完整性"
            )
        midpoint = start_dt + (end_dt - start_dt) // 2
        right_start = midpoint + timedelta(days=1)
        return self._fetch_regulatory_range_records(
            api_name,
            start_dt.strftime("%Y%m%d"),
            midpoint.strftime("%Y%m%d"),
        ) + self._fetch_regulatory_range_records(
            api_name,
            right_start.strftime("%Y%m%d"),
            end_dt.strftime("%Y%m%d"),
        )

    def get_stk_alert_range(self, start_date: str, end_date: str) -> DataResult:
        """重点提示证券区间快照；查询窗口按监控开始日期语义审计。"""
        source = "tushare:stk_alert"
        try:
            start = self._date_fmt(start_date)
            end = self._date_fmt(end_date)
            records = self._fetch_regulatory_range_records(
                "stk_alert",
                start,
                end,
            )
            normalized = [
                self._normalize_regulatory_record(
                    row,
                    source=source,
                    date_fields=("start_date", "end_date"),
                    normalize_period=False,
                )
                for row in records
            ]
            return DataResult(data=normalized, source=source)
        except Exception as e:
            return DataResult(data=None, source=source, error=str(e))

    def get_stk_shock_range(self, start_date: str, end_date: str) -> DataResult:
        """个股异常波动区间快照（按交易所披露交易日查询）。"""
        source = "tushare:stk_shock"
        try:
            start = self._date_fmt(start_date)
            end = self._date_fmt(end_date)
            records = self._fetch_regulatory_range_records(
                "stk_shock",
                start,
                end,
            )
            normalized = [
                self._normalize_regulatory_record(
                    row,
                    source=source,
                    date_fields=("trade_date",),
                    normalize_period=True,
                )
                for row in records
            ]
            return DataResult(data=normalized, source=source)
        except Exception as e:
            return DataResult(data=None, source=source, error=str(e))

    def get_stk_high_shock_range(
        self,
        start_date: str,
        end_date: str,
    ) -> DataResult:
        """已确认严重异常波动区间快照（Tushare stk_high_shock）。"""
        source = "tushare:stk_high_shock"
        try:
            start = self._date_fmt(start_date)
            end = self._date_fmt(end_date)
            records = self._fetch_regulatory_range_records(
                "stk_high_shock",
                start,
                end,
            )
            normalized = [
                self._normalize_regulatory_record(
                    row,
                    source=source,
                    date_fields=("trade_date",),
                    normalize_period=True,
                )
                for row in records
            ]
            return DataResult(data=normalized, source=source)
        except Exception as e:
            return DataResult(data=None, source=source, error=str(e))

    def get_market_monthly_quotes(self, month_end: str) -> DataResult:
        """全市场指定月末月线行情，按官方 4500 行上限显式分页。

        Provider 仅保证完整拉取原始行，不在此处去重；代码唯一性和市场覆盖率由
        消费层结合股票宇宙校验。
        """
        guard = self._ensure_pro("get_market_monthly_quotes")
        if guard:
            return guard
        try:
            trade_date = self._normalize_financial_date(month_end, "month_end")
        except Exception as exc:
            return DataResult(data=None, source=self.name, error=str(exc))
        records: list[dict] = []
        offset = 0
        previous_first_row: dict | None = None
        try:
            for _page in range(MARKET_MONTHLY_MAX_PAGES):
                df = self.pro.query(
                    "monthly",
                    trade_date=trade_date,
                    fields=_MARKET_MONTHLY_FIELDS,
                    offset=offset,
                    limit=MARKET_MONTHLY_PAGE_LIMIT,
                )
                if df is None:
                    raise RuntimeError("API 返回 None")
                page = self._df_to_records(df)
                if not page:
                    break
                for item in page:
                    returned_date = _to_clean_str(
                        item.get("trade_date"),
                    ).replace("-", "")
                    if returned_date != trade_date:
                        raise RuntimeError(
                            f"monthly trade_date 错位: 请求 {trade_date}，"
                            f"返回 {returned_date or '<missing>'}"
                        )
                if previous_first_row is not None and page[0] == previous_first_row:
                    return DataResult(
                        data=None,
                        source=self.name,
                        error=(
                            f"monthly trade_date={trade_date} offset 未生效"
                            "（连续两页首行相同），疑似镜像不支持分页"
                        ),
                    )
                previous_first_row = page[0]
                records.extend(page)
                offset += len(page)
            else:
                return DataResult(
                    data=None,
                    source=self.name,
                    error=(
                        f"monthly trade_date={trade_date} 分页超过 "
                        f"{MARKET_MONTHLY_MAX_PAGES} 页上限，疑似异常"
                    ),
                )
            for item in records:
                item.setdefault("code", item.get("ts_code"))
            logger.info("[market_monthly_quotes] %s 返回 %d 行", trade_date, len(records))
            return DataResult(
                data=records,
                source="tushare:monthly",
                timeliness=Timeliness.HISTORICAL,
                note=f"trade_date={trade_date}",
            )
        except Exception as exc:
            return DataResult(
                data=None,
                source=self.name,
                error=f"monthly trade_date={trade_date} 查询失败: {exc}",
            )

    def get_market_daily_quotes(self, date: str) -> DataResult:
        """分页核验全市场个股当日 OHLC、量额和昨收。"""
        try:
            d = self._date_fmt(date)
            fields = "ts_code,trade_date,open,high,low,close,pre_close,pct_chg,vol,amount,name"

            def fresh():
                result = self._market_day_records("daily", d, fields=fields)
                for item in result.data:
                    item.setdefault("code", item.get("ts_code"))
                logger.info("[market_daily_quotes] %s", result.note)
                return result

            if os.environ.get("TRADE_POST_QUOTES_JOB") and not hasattr(self, "_window_listing_pages"):
                from .tushare_transport import TushareMirrorClient
                if type(self.pro) is TushareMirrorClient:
                    from .post_close_quotes import load_or_fetch
                    return load_or_fetch(d, fields, fresh)
            return fresh()
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_market_daily_changes(self, date: str) -> DataResult:
        """全市场个股当日涨跌幅。"""
        result = self.get_market_daily_quotes(date)
        if not result.success:
            return result
        return DataResult([{k: row[k] for k in ("ts_code", "code", "name", "pct_chg") if k in row}
                           for row in result.data], source=result.source, note=result.note,
                          fetched_at=result.fetched_at)

    def get_stock_daily_range(
        self, stock_code: str, start_date: str, end_date: str
    ) -> DataResult:
        """个股区间日线，含完整 OHLCV（open/high/low/close/pre_close/vol/amount）+ pct_chg。

        底层 Tushare daily 接口本就返回全列；趋势主升 scanner 的贴 MA5 / 缩量阴线 /
        远离 MA5 检测器需要 close 与 vol，故在此透传 OHLCV（旧消费方仅读 trade_date+pct_chg，向后兼容）。
        """
        try:
            ts_code = self._normalize_stock_code(stock_code)
            if not ts_code:
                raise ValueError("stock_code 为空")
            records = self._stock_range_records("daily", ts_code, start_date, end_date)

            # 说明：pandas NaN 已由 _df_to_records → _clean_scalar 清成 None（见 _clean_scalar），
            # 故此处只需 float 容错，下游 detectors 的 `is None` 守卫兜底，无需再判 NaN。
            def _f(v):
                try:
                    return float(v) if v is not None else None
                except (TypeError, ValueError):
                    return None

            out = []
            for item in records:
                out.append({
                    "trade_date": item["trade_date"],
                    "ts_code": item["ts_code"],
                    "open": _f(item.get("open")),
                    "high": _f(item.get("high")),
                    "low": _f(item.get("low")),
                    "close": _f(item.get("close")),
                    "pre_close": _f(item.get("pre_close")),
                    "vol": _f(item.get("vol")),
                    "amount": _f(item.get("amount")),
                    "pct_chg": _f(item.get("pct_chg")),
                })
            return DataResult(data=out, source="tushare:daily")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_index_daily_range(
        self, index_ts_code: str, start_date: str, end_date: str
    ) -> DataResult:
        """指数区间日线 OHLCV。返回每行含 open/high/low/close/vol/amount/pct_chg/ts_code。
        单位沿用 tushare index_daily 原生：vol=手、amount=千元（消费方负责换算）。
        保留 pct_chg/ts_code 向后兼容 regulatory 偏离度消费方。"""
        try:
            code = str(index_ts_code or "").strip().upper()
            if not code:
                return DataResult(data=None, source=self.name, error="index_ts_code 为空")
            sd = self._date_fmt(start_date)
            ed = self._date_fmt(end_date)
            df = self.pro.index_daily(ts_code=code, start_date=sd, end_date=ed)
            if df is None or df.empty:
                return DataResult(data=[], source="tushare:index_daily")

            if code == "000001.SH":
                _verify_shanghai_index_rows(df, sd, ed)

            def _f(row, key):
                v = row.get(key)
                try:
                    return float(v) if v is not None else None
                except (TypeError, ValueError):
                    return None

            out = []
            for _, row in df.iterrows():
                td = row.get("trade_date")
                s = str(td).replace("-", "")[:8]
                norm = f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) == 8 else str(td)
                out.append({
                    "trade_date": norm,
                    "open": _f(row, "open"),
                    "high": _f(row, "high"),
                    "low": _f(row, "low"),
                    "close": _f(row, "close"),
                    "vol": _f(row, "vol"),
                    "amount": _f(row, "amount"),
                    "pct_chg": _f(row, "pct_chg"),
                    "ts_code": code,
                })
            # tushare index_daily 默认倒序（最新在前）；统一升序（最旧在前、最新在末尾），
            # 与检测器 bars[-1]=今日 契约对齐，避免消费方把最旧行当今日算出错误信号。
            # trade_date 为 YYYY-MM-DD，字符串序即时间序。regulatory 按 trade_date 建 dict 取值，
            # 与顺序无关，不受影响。
            out.sort(key=lambda r: r["trade_date"])
            return DataResult(data=out, source="tushare:index_daily")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_index_weekly(self, index_code: str, start_date: str, end_date: str) -> DataResult:
        """获取指数周线数据（Tushare index_weekly）"""
        try:
            code_map = {
                "shanghai": "000001.SH",
                "shenzhen": "399001.SZ",
                "chinext": "399006.SZ",
                "star50": "000688.SH",
            }
            ts_code = code_map.get(index_code, index_code)
            sd = self._date_fmt(start_date)
            ed = self._date_fmt(end_date)
            df = self.pro.index_weekly(ts_code=ts_code, start_date=sd, end_date=ed)
            if df is None or df.empty:
                return DataResult(data=[], source="tushare:index_weekly")
            rows = []
            for _, row in df.iterrows():
                rows.append({
                    "trade_date": str(row["trade_date"]),
                    "close": float(row["close"]),
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                })
            return DataResult(data=rows, source="tushare:index_weekly")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_stock_st(self, date: str) -> DataResult:
        """获取当日 ST 股票列表。"""
        try:
            d = self._date_fmt(date)
            records = self._query_records("stock_st", trade_date=d)
            for item in records:
                item.setdefault("code", item.get("ts_code"))
            return DataResult(data=records, source="tushare:stock_st")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    # ---- 交易日历 ----

    def is_trade_day(self, date: str) -> DataResult:
        """判断是否为交易日"""
        try:
            d = self._date_fmt(date)
            df = self.pro.trade_cal(exchange="SSE", start_date=d, end_date=d)
            if df.empty:
                return DataResult(data=False, source="tushare:trade_cal")
            # pandas 比较返回 numpy.bool_；统一为 Python bool，避免下游
            # `data is False` 把已确认休市误报为交易日历鉴别失败。
            is_open = bool(df.iloc[0]["is_open"] == 1)
            return DataResult(data=is_open, source="tushare:trade_cal")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_trade_calendar(self, date: str) -> DataResult:
        """获取目标日期所在自然年的上交所交易日历。"""
        try:
            dt = datetime.strptime(date, "%Y-%m-%d")
            start = f"{dt.year}0101"
            end = f"{dt.year}1231"
            df = self.pro.trade_cal(exchange="SSE", start_date=start, end_date=end)
            return DataResult(data=self._df_to_records(df), source="tushare:trade_cal")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_stock_basic_list(self, _date: str) -> DataResult:
        """获取当前上市 A 股基础信息。"""
        missing = self._ensure_pro("get_stock_basic_list")
        if missing is not None:
            return missing
        try:
            df = self.pro.stock_basic(list_status="L")
            return DataResult(data=self._df_to_records(df), source="tushare:stock_basic")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_stock_universe_as_of(self, date: str, *, exact_day: bool = False, deadline: float | None = None,
                                 _delisted_snapshot: list[frozenset[str]] | None = None) -> DataResult:
        """返回目标月份曾上市的 A 股宇宙，历史月份包含后来退市股票。

        月线 API 会返回当月内曾交易、随后月中退市的股票，因此退市日只需不早于
        当月首日。L/D/P 三份静态历史在 provider 实例内缓存，48 月扫描不会重复
        发起 144 次 stock_basic 请求。盘中 exact_day 请求另外标记事实日，保留原始身份行供调用者对账。
        """
        missing = self._ensure_pro("get_stock_universe_as_of")
        if missing is not None:
            return missing
        try:
            target = self._normalize_financial_date(date, "date")
            month_start = f"{target[:6]}01"
            pages = {}
            page_size = 2000
            history = None if exact_day else getattr(self, "_stock_universe_history_cache", None)
            window = getattr(self, "_window_listing_pages", None) if exact_day else None
            if window:
                history, pages = window["history"], window["pages"]
            if history is None:
                raw_rows = []
                fields = (
                    "ts_code,symbol,name,area,industry,market,"
                    "list_date,delist_date,list_status"
                )
                seen = set()
                for list_status in ("L", "D", "P"):
                    params = dict(exchange="", list_status=list_status, fields=fields)
                    offset = 0
                    pages[list_status] = []
                    while True:
                        if exact_day:
                            if len(pages[list_status]) >= 16:
                                raise ValueError(f"stock_basic {list_status} 未在16页内到达末页")
                            params.update(limit=page_size, offset=offset)
                        if deadline is not None:
                            remaining = deadline - monotonic()
                            if remaining <= 0:
                                raise TimeoutError("证券名单分页超时")
                            params["_request_timeout"] = min(remaining, self._market_page_timeout())
                        df = self.pro.stock_basic(**params)
                        if deadline is not None and monotonic() >= deadline:
                            raise TimeoutError("证券名单分页超时")
                        if df is None:
                            raise RuntimeError(f"stock_basic list_status={list_status} 返回 None")
                        rows = self._df_to_records(df)
                        raw_rows.extend(rows)
                        if not exact_day:
                            break
                        pages[list_status].append(len(rows))
                        if not rows:
                            break
                        if any(row.get("list_status") != list_status for row in rows):
                            raise ValueError(f"stock_basic {list_status} 分页上市状态错位")
                        codes = {_to_clean_str(row.get("ts_code")) for row in rows}
                        if len(rows) > page_size or "" in codes or len(codes) != len(rows) or seen & codes:
                            raise ValueError(f"stock_basic {list_status} 分页身份重复、缺失或超限")
                        seen.update(codes)
                        offset += len(rows)
                if exact_day:
                    history = raw_rows  # 不继承月度清单的去重或缓存，异常明细由扫描器拒收
                else:
                    all_rows = {}
                    for row in raw_rows:
                        code = _to_clean_str(row.get("ts_code"))
                        if code:
                            all_rows.setdefault(code, dict(row))
                    history = list(all_rows.values())
                    self._stock_universe_history_cache = history

            selected: list[dict] = []
            delisted_as_of: set[str] = set()
            for row in history:
                list_date = _to_clean_str(row.get("list_date")).replace("-", "")
                if exact_day:
                    list_date = self._normalize_financial_date(row.get("list_date"), "list_date")
                if len(list_date) != 8 or not list_date.isdigit():
                    continue
                delist_date = _to_clean_str(row.get("delist_date")).replace("-", "")
                if exact_day and delist_date:
                    delist_date = self._normalize_financial_date(delist_date, "delist_date")
                    if delist_date < list_date:
                        raise ValueError("退市日早于上市日")
                if exact_day and row.get("list_status") == "D" and not delist_date:
                    raise ValueError("已退市股票缺退市日期")
                if delist_date and (
                    len(delist_date) != 8 or not delist_date.isdigit()
                ):
                    raise RuntimeError(
                        f"{row.get('ts_code')} delist_date 非法: "
                        f"{row.get('delist_date')!r}"
                    )
                if exact_day and row.get("list_status") == "D" and list_date <= target and delist_date <= target:
                    code = _to_clean_str(row.get("ts_code"))
                    if code:
                        delisted_as_of.add(code)
                if list_date <= target and (
                    not delist_date or delist_date >= (target if exact_day else month_start)
                ):
                    item = dict(row)
                    item.setdefault("code", item.get("ts_code"))
                    selected.append(item)

            if window is not None and not window:
                window.update(history=history, pages=pages)
            if exact_day and _delisted_snapshot is not None:
                _delisted_snapshot.append(frozenset(delisted_as_of))
            return DataResult(
                data=sorted(
                    selected,
                    key=lambda item: _to_clean_str(item.get("ts_code")),
                ),
                source="tushare:stock_basic:L+D+P:as_of",
                timeliness=Timeliness.HISTORICAL,
                note=(json.dumps({"trade_date": self._financial_iso_date(target), "pages": pages,
                                  "page_size": page_size, "selected": len(selected)})
                      if exact_day else f"as_of_month={target[:6]}"),
            )
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_stock_basic_batch(self, ts_codes: list[str]) -> DataResult:
        """按代码批量拉取简称与上市日（逗号分隔 ts_code，拆块避免超长）。"""
        if not ts_codes:
            return DataResult(data=[], source="tushare:stock_basic")
        missing = self._ensure_pro("get_stock_basic_batch")
        if missing is not None:
            return missing
        try:
            norm: list[str] = []
            seen: set[str] = set()
            for raw in ts_codes:
                c = str(raw or "").strip().upper()
                if not c or c in seen:
                    continue
                seen.add(c)
                norm.append(self._normalize_stock_code(c))
            if not norm:
                return DataResult(data=[], source="tushare:stock_basic")
            chunk_size = 50
            all_rows: list[dict] = []
            for i in range(0, len(norm), chunk_size):
                chunk = norm[i : i + chunk_size]
                df = self.pro.stock_basic(
                    ts_code=",".join(chunk),
                    fields="ts_code,name,symbol,list_date",
                )
                all_rows.extend(self._df_to_records(df))
            got = {
                str(r.get("ts_code") or "").strip().upper()
                for r in all_rows
                if isinstance(r, dict)
            }
            for c in norm:
                if c.upper() in got:
                    continue
                try:
                    one = self.pro.stock_basic(
                        ts_code=c,
                        fields="ts_code,name,symbol,list_date",
                    )
                    recs = self._df_to_records(one)
                    if recs:
                        all_rows.extend(recs)
                        got.add(c.upper())
                        continue
                    one_d = self.pro.stock_basic(
                        ts_code=c,
                        list_status="D",
                        fields="ts_code,name,symbol,list_date",
                    )
                    all_rows.extend(self._df_to_records(one_d))
                except Exception as ex:
                    logger.debug("stock_basic 单票补查 %s: %s", c, ex)
            return DataResult(data=all_rows, source="tushare:stock_basic")
        except Exception as e:
            return DataResult(data=None, source=self.name, error=str(e))

    def get_stock_business_profiles(self, ts_codes: list[str]) -> DataResult:
        """按交易所批量查询上市公司主营资料，逐票保留 ok/missing/source_failed。"""
        source = "tushare:stock_company"
        if not ts_codes:
            return DataResult(data={}, source=source)

        normalized: list[str] = []
        seen: set[str] = set()
        for raw in ts_codes:
            code = self._normalize_stock_code(str(raw or "").strip().upper())
            if not code or code in seen:
                continue
            seen.add(code)
            normalized.append(code)

        if not normalized:
            return DataResult(data={}, source=source)
        missing = self._ensure_pro("get_stock_business_profiles")
        if missing is not None:
            return missing

        exchange_by_suffix = {"SH": "SSE", "SZ": "SZSE", "BJ": "BSE"}
        groups: dict[str, list[str]] = {"SSE": [], "SZSE": [], "BSE": []}
        profiles: dict[str, dict] = {}
        for code in normalized:
            suffix = code.rsplit(".", 1)[-1] if "." in code else ""
            exchange = exchange_by_suffix.get(suffix)
            if exchange is None:
                profiles[code] = self._business_profile_record(
                    code,
                    status="source_failed",
                    source=source,
                    error=f"unsupported_exchange: {suffix or code}",
                )
                continue
            groups[exchange].append(code)

        attempted = 0
        failures: list[str] = []
        fields = "ts_code,introduction,main_business,business_scope"
        for exchange, requested_codes in groups.items():
            if not requested_codes:
                continue
            attempted += 1
            requested_set = set(requested_codes)
            try:
                df = self.pro.stock_company(exchange=exchange, fields=fields)
                rows_by_code: dict[str, dict] = {}
                for row in self._df_to_records(df):
                    row_code = str(row.get("ts_code") or "").strip().upper()
                    if row_code in requested_set:
                        rows_by_code[row_code] = row
                for code in requested_codes:
                    row = rows_by_code.get(code)
                    if row is None:
                        profiles[code] = self._business_profile_record(
                            code, status="missing", source=source
                        )
                        continue
                    introduction = _to_clean_str(row.get("introduction"))
                    main_business = _to_clean_str(row.get("main_business"))
                    business_scope = _to_clean_str(row.get("business_scope"))
                    profiles[code] = self._business_profile_record(
                        code,
                        status=(
                            "ok"
                            if any((introduction, main_business, business_scope))
                            else "missing"
                        ),
                        source=source,
                        introduction=introduction,
                        main_business=main_business,
                        business_scope=business_scope,
                    )
            except Exception as exc:
                error = str(exc)
                failures.append(f"{exchange}: {error}")
                for code in requested_codes:
                    profiles[code] = self._business_profile_record(
                        code,
                        status="source_failed",
                        source=source,
                        error=error,
                    )

        if attempted and len(failures) == attempted:
            return DataResult(
                data=None,
                source=source,
                error="all_exchanges_failed: " + "; ".join(failures),
            )
        return DataResult(
            data={code: profiles[code] for code in normalized},
            source=source,
        )

    @staticmethod
    def _business_profile_record(
        ts_code: str,
        *,
        status: str,
        source: str,
        introduction: str = "",
        main_business: str = "",
        business_scope: str = "",
        error: str = "",
    ) -> dict:
        return {
            "ts_code": ts_code,
            "profile_status": status,
            "introduction": introduction,
            "main_business": main_business,
            "business_scope": business_scope,
            "product_types": [],
            "product_names": [],
            "source": source,
            "error": error,
        }
