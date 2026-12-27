"""同花顺金融数据开放平台（扶摇 https://fuyao.aicubes.cn）Provider。

仅封装公开可用的 REST 接口（不含端内专用接口）：
- 集合竞价快照（含北交所、未匹配量）、短线风向标基准、集合竞价机会
- 炸板股票池、涨停强度与晋级统计
- 历史热股排行 Top30、个股热榜排名走势
- 资讯域个股异动归因（按日期区间）
- 龙虎榜（全部 / 机构 / 游资聚合）、异动重点监控列表

凭据加载优先级（绝不写入仓库、日志或异常文本）：
1. config["api_key"]
2. 环境变量 HITHINK_FINANCE_API_KEY
3. 用户级凭据文件（macOS: ~/Library/Application Support/hithink-finance/credentials.env）
"""
from __future__ import annotations

from datetime import date, datetime
import logging
import os
from pathlib import Path
import re
import sys
import time
from typing import Any
from zoneinfo import ZoneInfo

import requests

from .base import Confidence, DataProvider, DataResult, DataType, Timeliness

logger = logging.getLogger(__name__)

HITHINK_BASE_URL = "https://fuyao.aicubes.cn"
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_CODE_RE = re.compile(r"^\d{6}\.(SH|SZ|BJ)$")
_INDEX_CODE_RE = re.compile(r"^[0-9A-Za-z]{4,12}\.[A-Za-z]{2,4}$")
_TI_CODE_RE = re.compile(r"^\d{6}\.TI$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_COMPACT_DATE_RE = re.compile(r"^\d{8}$")
_AUCTION_BATCH_SIZE = 100
_ANOMALY_STOCK_BATCH_SIZE = 50
_THS_INDEX_TAGS = ("cn_concept", "region", "tszs", "industry")
_DEFAULT_TIMEOUT = (4, 15)
_MAX_RATE_LIMIT_RETRIES = 2


def default_credentials_path() -> Path:
    """同花顺官方推荐的单一用户级凭据路径。"""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "hithink-finance" / "credentials.env"
    if sys.platform.startswith("win"):
        appdata = os.environ.get("APPDATA") or str(Path.home())
        return Path(appdata) / "hithink-finance" / "credentials.env"
    xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(xdg) / "hithink-finance" / "credentials.env"


def load_hithink_api_key(config: dict | None = None) -> str:
    """按安全优先级读取 API Key；缺失返回空串，绝不回显明文。"""
    cfg = config or {}
    direct = str(cfg.get("api_key") or "").strip()
    if direct:
        return direct
    env_val = str(os.environ.get("HITHINK_FINANCE_API_KEY") or "").strip()
    if env_val:
        return env_val
    cred_path_raw = cfg.get("credentials_file")
    cred_path = Path(cred_path_raw).expanduser() if cred_path_raw else default_credentials_path()
    try:
        if cred_path.is_file():
            for raw_line in cred_path.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() == "HITHINK_FINANCE_API_KEY":
                    token = v.strip().strip('"').strip("'").strip()
                    if token:
                        return token
    except OSError:
        return ""
    return ""


def normalize_trade_date(raw: str) -> str:
    """标准化日期为 YYYY-MM-DD，非法日期抛出 ValueError。"""
    text = str(raw or "").strip()
    if _COMPACT_DATE_RE.fullmatch(text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    if not _DATE_RE.fullmatch(text):
        raise ValueError(f"非法日期格式: {raw!r}")
    date.fromisoformat(text)
    return text


def date_to_shanghai_midnight_ms(day: str) -> int:
    """目标日期在 Asia/Shanghai 00:00:00 的 Unix 毫秒时间戳。"""
    norm = normalize_trade_date(day)
    dt = datetime.fromisoformat(f"{norm}T00:00:00+08:00").astimezone(_SHANGHAI)
    return int(dt.timestamp() * 1000)


def normalize_thscode(raw: str) -> str:
    """校验并返回大写标准 A 股代码（如 600519.SH / 920185.BJ）。"""
    code = str(raw or "").strip().upper()
    if not _CODE_RE.fullmatch(code):
        raise ValueError(f"非法 A 股标准代码: {raw!r}")
    return code


class HithinkProvider(DataProvider):
    """同花顺扶摇开放平台数据源。"""

    name = "hithink"
    priority = 5

    def __init__(self, config: dict | None = None):
        super().__init__(config)
        self._base_url = str(self.config.get("base_url") or HITHINK_BASE_URL).rstrip("/")
        self._timeout = self.config.get("timeout", _DEFAULT_TIMEOUT)
        self._api_key = ""
        self._sleep = self.config.get("_sleep", time.sleep)
        self._request_fn = self.config.get("_request_fn")

    def initialize(self) -> bool:
        self._api_key = load_hithink_api_key(self.config)
        self._initialized = bool(self._api_key)
        if not self._initialized:
            logger.info("HithinkProvider 未检测到 HITHINK_FINANCE_API_KEY，跳过初始化")
        return self._initialized

    def get_capabilities(self) -> list[str]:
        return [
            "get_auction_snapshot",
            "get_auction_short_term_benchmark",
            "get_auction_opportunities",
            "get_limit_break_pool",
            "get_limit_up_statistics",
            "get_hot_stock_list_history",
            "get_hot_stock_rank_trend",
            "get_anomaly_analysis_range",
            "get_dragon_tiger_hithink",
            "get_abnormal_monitor_list",
            "get_intraday_anomaly_stocks",
            "get_skyrocket_list",
            "get_ths_index_catalog_hithink",
            "get_ths_index_constituents_hithink",
            "get_concept_catalog_snapshot",
            "get_theme_member_snapshot",
            "get_stock_notices_hithink",
            "get_notice_detail_hithink",
            "get_dragon_tiger_stock_institution",
        ]

    def _ensure_key(self) -> str:
        if not self._api_key:
            self.initialize()
        if not self._api_key:
            raise RuntimeError("HITHINK_FINANCE_API_KEY 未配置")
        return self._api_key

    def _get(self, path: str, params: dict[str, Any] | None = None) -> tuple[Any, dict[str, Any]]:
        """执行一次带限频重试与脱敏报错的 GET 请求，返回 (data, full_envelope)。"""
        api_key = self._ensure_key()
        url = f"{self._base_url}{path}"
        headers = {
            "X-api-key": api_key,
            "Accept": "application/json",
        }
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}

        last_err = ""
        for attempt in range(_MAX_RATE_LIMIT_RETRIES + 1):
            try:
                if self._request_fn is not None:
                    resp = self._request_fn(url, params=clean_params, headers=headers, timeout=self._timeout)
                else:
                    resp = requests.get(url, params=clean_params, headers=headers, timeout=self._timeout)
            except requests.RequestException as exc:
                raise RuntimeError(f"同花顺接口连接失败（{type(exc).__name__}）") from None

            status_code = getattr(resp, "status_code", None)
            resp_headers = getattr(resp, "headers", {}) or {}
            if status_code == 429:
                last_err = "同花顺接口触发限频（HTTP 429）"
                if attempt < _MAX_RATE_LIMIT_RETRIES:
                    retry_after = self._parse_retry_after(resp_headers, attempt)
                    self._sleep(retry_after)
                    continue
                raise RuntimeError(last_err)
            if status_code in (401, 403):
                raise RuntimeError(f"同花顺接口认证失败（HTTP {status_code}）")
            if status_code != 200:
                raise RuntimeError(f"同花顺接口 HTTP 异常（{status_code}）")

            try:
                body = resp.json()
            except ValueError:
                raise RuntimeError("同花顺接口响应非有效 JSON") from None
            if not isinstance(body, dict):
                raise RuntimeError("同花顺接口响应结构异常")

            code = body.get("code")
            if code == 4001:
                last_err = "同花顺接口触发限频（code=4001）"
                if attempt < _MAX_RATE_LIMIT_RETRIES:
                    retry_after = self._parse_retry_after(resp_headers, attempt)
                    self._sleep(retry_after)
                    continue
                raise RuntimeError(last_err)
            if code == 2003:
                raise RuntimeError("同花顺接口 API Key 无效或已撤销（code=2003）")
            if code != 0:
                msg = str(body.get("message") or "unknown").strip()[:120]
                raise RuntimeError(f"同花顺接口业务失败（code={code}: {msg}）")

            remaining = resp_headers.get("x-ratelimit-remaining") or resp_headers.get("X-Ratelimit-Remaining")
            if remaining is not None and str(remaining).strip() == "0":
                self._sleep(0.3)

            return body.get("data"), body

        raise RuntimeError(last_err or "同花顺接口请求失败")

    @staticmethod
    def _parse_retry_after(headers: dict[str, Any], attempt: int) -> float:
        raw = headers.get("Retry-After") or headers.get("retry-after")
        if raw is not None:
            try:
                sec = float(raw)
                if 0 < sec <= 5.0:
                    return sec
            except (TypeError, ValueError):
                pass
        return 0.8 * (attempt + 1)

    # ------------------------------------------------------------------
    # 集合竞价
    # ------------------------------------------------------------------
    def get_auction_snapshot(self, codes: list[str], stage: str = "final") -> DataResult:
        """批量查询 A 股集合竞价快照（支持沪深京，自动按 100 码分批）。"""
        source = "hithink:auction_snapshot"
        if stage not in ("live", "final"):
            return DataResult(data=None, source=source, error=f"无效 stage: {stage}")
        try:
            ordered_codes: list[str] = []
            seen: set[str] = set()
            for raw in codes or []:
                code = normalize_thscode(raw)
                if code not in seen:
                    seen.add(code)
                    ordered_codes.append(code)
            if not ordered_codes:
                return DataResult(data=None, source=source, error="codes 不能为空")

            items: list[dict[str, Any]] = []
            batches: list[dict[str, Any]] = []
            top_meta: dict[str, Any] = {}
            for i in range(0, len(ordered_codes), _AUCTION_BATCH_SIZE):
                chunk = ordered_codes[i:i + _AUCTION_BATCH_SIZE]
                data, env = self._get(
                    "/api/a-share/auction/snapshot",
                    {"thscodes": ",".join(chunk), "stage": stage},
                )
                if not isinstance(data, dict) or not isinstance(data.get("item"), list):
                    raise RuntimeError("集合竞价快照数据结构异常")
                batch_items = data["item"]
                items.extend(batch_items)
                batch_meta = {
                    "requested": len(chunk),
                    "returned": len(batch_items),
                    "timestamp": data.get("timestamp"),
                    "auction_phase": data.get("auction_phase"),
                    "data_status": data.get("data_status"),
                    "request_id": env.get("request_id"),
                }
                batches.append(batch_meta)
                if not top_meta:
                    top_meta = {
                        "timestamp": data.get("timestamp"),
                        "auction_phase": data.get("auction_phase"),
                        "data_status": data.get("data_status"),
                    }

            return DataResult(
                data={
                    "stage": stage,
                    "timestamp": top_meta.get("timestamp"),
                    "auction_phase": top_meta.get("auction_phase"),
                    "data_status": top_meta.get("data_status"),
                    "total": len(items),
                    "items": items,
                    "batches": batches,
                },
                source=source,
                timeliness=Timeliness.REALTIME if stage == "live" else Timeliness.RECENT,
            )
        except Exception as exc:
            return DataResult(data=None, source=source, error=str(exc))

    def get_auction_short_term_benchmark(self, date: str) -> DataResult:
        """短线风向标集合竞价基准。"""
        source = "hithink:auction_short_term_benchmark"
        try:
            day = normalize_trade_date(date)
            data, _ = self._get("/api/a-share/auction/short-term-benchmark", {"date": day})
            if not isinstance(data, dict) or not isinstance(data.get("item"), list):
                raise RuntimeError("短线风向标竞价基准结构异常")
            if data.get("date") != day:
                raise RuntimeError(f"短线风向标日期不符: expected={day}, got={data.get('date')}")
            return DataResult(
                data={
                    "trade_date": day,
                    "timestamp": data.get("timestamp"),
                    "items": data["item"],
                    "count": len(data["item"]),
                },
                source=source,
            )
        except Exception as exc:
            return DataResult(data=None, source=source, error=str(exc))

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
        """集合竞价个股机会筛选（按日期分页；传 thscodes 时自动按 50 码分批）。"""
        source = "hithink:auction_opportunities"
        try:
            day = normalize_trade_date(date)
            code_batches: list[list[str] | None] = [None]
            if thscodes is not None:
                ordered: list[str] = []
                seen_codes: set[str] = set()
                for raw in thscodes:
                    c = normalize_thscode(raw)
                    if c not in seen_codes:
                        seen_codes.add(c)
                        ordered.append(c)
                if not ordered:
                    return DataResult(
                        data={"trade_date": day, "mode": None, "timestamp": None, "total": 0, "truncated": False, "items": []},
                        source=source,
                    )
                code_batches = [ordered[i:i + 50] for i in range(0, len(ordered), 50)]

            items: list[dict[str, Any]] = []
            total: int | None = 0 if thscodes is not None else None
            mode: str | None = None
            timestamp: int | None = None
            truncated = False
            for batch_codes in code_batches:
                batch_total: int | None = None
                for page in range(1, max(1, int(max_pages)) + 1):
                    params: dict[str, Any] = {
                        "date": day,
                        "market": market,
                        "exclude_st": "true" if exclude_st else "false",
                        "page": page,
                        "size": 20,
                    }
                    if warn_types:
                        params["warn_types"] = ",".join(str(x).strip() for x in warn_types if str(x).strip())
                    if batch_codes:
                        params["thscodes"] = ",".join(batch_codes)
                    try:
                        data, _ = self._get("/api/a-share/special-data/auction-stock-opportunities", params)
                    except RuntimeError as exc:
                        # 上游对该筛选条件当日无记录时返回 code=3002 (Data not ready)
                        if "code=3002" in str(exc) and page == 1 and (warn_types or batch_codes):
                            batch_total = 0
                            break
                        raise
                    if not isinstance(data, dict) or not isinstance(data.get("item"), list):
                        raise RuntimeError("集合竞价机会结构异常")
                    if data.get("trade_date") != day:
                        raise RuntimeError(f"集合竞价机会日期不符: expected={day}, got={data.get('trade_date')}")
                    items.extend(data["item"])
                    mode = data.get("mode")
                    timestamp = data.get("timestamp")
                    pagination = data.get("pagination") or {}
                    batch_total = pagination.get("total")
                    if not pagination.get("has_next"):
                        break
                    if page == max_pages:
                        truncated = True
                if thscodes is not None:
                    if isinstance(batch_total, int) and isinstance(total, int):
                        total += batch_total
                else:
                    total = batch_total
            return DataResult(
                data={
                    "trade_date": day,
                    "mode": mode,
                    "timestamp": timestamp,
                    "total": total,
                    "truncated": truncated,
                    "items": items,
                },
                source=source,
            )
        except Exception as exc:
            return DataResult(data=None, source=source, error=str(exc))

    # ------------------------------------------------------------------
    # 涨跌停与炸板池
    # ------------------------------------------------------------------
    def get_limit_break_pool(self, date: str) -> DataResult:
        """按交易日完整拉取同花顺炸板股票池（自动分页并核齐总数）。"""
        source = "hithink:limit_break_pool"
        try:
            day = normalize_trade_date(date)
            date_ms = date_to_shanghai_midnight_ms(day)
            items: list[dict[str, Any]] = []
            page_responses: list[dict[str, Any]] = []
            total: int | None = None
            pages = 1
            timestamp: int | None = None
            page = 1
            while page <= pages:
                if page > 30:
                    raise RuntimeError("炸板股池分页数超过安全上限")
                data, env = self._get(
                    "/api/a-share/special-data/limit-break-pool",
                    {
                        "date_ms": date_ms,
                        "page": page,
                        "size": 200,
                        "sort_field": "price_change_ratio_pct",
                        "sort_dir": "desc",
                    },
                )
                if not isinstance(data, dict) or not isinstance(data.get("item"), list):
                    raise RuntimeError("同花顺炸板股池响应结构异常")
                pagination = data.get("pagination")
                if not isinstance(pagination, dict):
                    raise RuntimeError("同花顺炸板股池缺少分页元信息")
                page_total = pagination.get("total")
                page_pages = pagination.get("pages")
                if not isinstance(page_total, int) or page_total < 0 or not isinstance(page_pages, int) or page_pages < 0:
                    raise RuntimeError("同花顺炸板股池分页计数字段非法")
                if total is None:
                    total = page_total
                    pages = max(1, page_pages)
                    timestamp = data.get("timestamp")
                elif page_total != total:
                    raise RuntimeError("同花顺炸板股池翻页期间总数变化")
                items.extend(data["item"])
                page_responses.append(env)
                page += 1
            if total is None or len(items) != total:
                raise RuntimeError(f"同花顺炸板股池条数未核齐: expected={total}, got={len(items)}")
            return DataResult(
                data={
                    "trade_date": day,
                    "date_ms": date_ms,
                    "timestamp": timestamp,
                    "total": total,
                    "pages": pages,
                    "items": items,
                    "page_responses": page_responses,
                },
                source=source,
            )
        except Exception as exc:
            return DataResult(data=None, source=source, error=str(exc))

    def get_limit_up_statistics(self, date: str) -> DataResult:
        """涨停强度、封板率与各板晋级统计。"""
        source = "hithink:limit_up_statistics"
        try:
            day = normalize_trade_date(date)
            data, _ = self._get("/api/a-share/special-data/limit-up-statistics", {"date": day})
            if not isinstance(data, dict):
                raise RuntimeError("涨停统计响应结构异常")
            if data.get("trade_date") != day:
                raise RuntimeError(f"涨停统计日期不符: expected={day}, got={data.get('trade_date')}")
            return DataResult(data=data, source=source)
        except Exception as exc:
            return DataResult(data=None, source=source, error=str(exc))

    # ------------------------------------------------------------------
    # 同花顺人气热榜
    # ------------------------------------------------------------------
    def get_hot_stock_list_history(self, date: str) -> DataResult:
        """历史热股榜 Top 30（按自然日，支持近一年）。"""
        source = "hithink:hot_stock_list_history"
        try:
            day = normalize_trade_date(date)
            data, _ = self._get("/api/a-share/special-data/hot-stock-list-history", {"date": day})
            if not isinstance(data, dict) or not isinstance(data.get("item"), list):
                raise RuntimeError("历史热股榜响应结构异常")
            if data.get("date") != day:
                raise RuntimeError(f"历史热股榜日期不符: expected={day}, got={data.get('date')}")
            return DataResult(
                data={
                    "date": day,
                    "date_ms": data.get("date_ms"),
                    "count": len(data["item"]),
                    "items": data["item"],
                },
                source=source,
            )
        except Exception as exc:
            return DataResult(data=None, source=source, error=str(exc))

    def get_hot_stock_rank_trend(self, thscode: str, start_date: str, end_date: str) -> DataResult:
        """单只 A 股历史热榜排名日线走势。"""
        source = "hithink:hot_stock_rank_trend"
        try:
            code = normalize_thscode(thscode)
            s_day = normalize_trade_date(start_date)
            e_day = normalize_trade_date(end_date)
            data, _ = self._get(
                "/api/a-share/special-data/hot-stock-rank-trend",
                {"thscode": code, "start_date": s_day, "end_date": e_day},
            )
            if not isinstance(data, dict) or not isinstance(data.get("item"), list):
                raise RuntimeError("个股热榜排名走势结构异常")
            return DataResult(
                data={
                    "thscode": code,
                    "start_date": s_day,
                    "end_date": e_day,
                    "items": data["item"],
                },
                source=source,
            )
        except Exception as exc:
            return DataResult(data=None, source=source, error=str(exc))

    # ------------------------------------------------------------------
    # 资讯域个股异动归因（支持历史日期区间）
    # ------------------------------------------------------------------
    def get_anomaly_analysis_range(
        self,
        begin_date: str,
        end_date: str,
        thscode: str | None = None,
    ) -> DataResult:
        """按日期区间获取同花顺个股异动归因（来源陈述，含 AI 汇总公开信息）。"""
        source = "hithink:news_anomaly_analysis"
        try:
            b_day = normalize_trade_date(begin_date)
            e_day = normalize_trade_date(end_date)
            params: dict[str, Any] = {"begin_date": b_day, "end_date": e_day}
            if thscode:
                params["thscode"] = normalize_thscode(thscode)
            data, _ = self._get("/api/news/anomaly/analysis", params)
            if not isinstance(data, dict) or not isinstance(data.get("items"), list):
                raise RuntimeError("个股异动归因响应结构异常")
            return DataResult(
                data={
                    "begin_date": b_day,
                    "end_date": e_day,
                    "thscode": params.get("thscode"),
                    "was_truncated": bool(data.get("was_truncated")),
                    "count": len(data["items"]),
                    "items": data["items"],
                },
                source=source,
                data_type=DataType.OPINION,
                confidence=Confidence.MEDIUM,
                note="同花顺公开信息汇总（来源陈述），非交易所直接公告原文",
            )
        except Exception as exc:
            return DataResult(data=None, source=source, error=str(exc))

    # ------------------------------------------------------------------
    # 龙虎榜（含游资聚合）与异动监控列表
    # ------------------------------------------------------------------
    def get_dragon_tiger_hithink(self, date: str, board_type: str = "all") -> DataResult:
        """同花顺龙虎榜（all=全量股票榜 / org=机构榜 / hot_money=游资聚合榜）。"""
        source = f"hithink:dragon_tiger:{board_type}"
        if board_type not in ("all", "org", "hot_money"):
            return DataResult(data=None, source=source, error=f"无效 board_type: {board_type}")
        try:
            day = normalize_trade_date(date)
            data, _ = self._get(
                "/api/a-share/special-data/dragon-tiger-list",
                {"board_type": board_type, "date": day},
            )
            if not isinstance(data, dict):
                raise RuntimeError("同花顺龙虎榜响应结构异常")
            if data.get("trade_date") != day:
                raise RuntimeError(f"同花顺龙虎榜日期不符: expected={day}, got={data.get('trade_date')}")
            return DataResult(data=data, source=source)
        except Exception as exc:
            return DataResult(data=None, source=source, error=str(exc))

    def get_abnormal_monitor_list(self, state: str = "current", max_pages: int = 20) -> DataResult:
        """同花顺异动/重点监控证券列表（注意含可转债，消费方按标的过滤）。"""
        source = "hithink:abnormal_monitor_list"
        if state not in ("current", "history"):
            return DataResult(data=None, source=source, error=f"无效 state: {state}")
        try:
            items: list[dict[str, Any]] = []
            total: int | None = None
            truncated = False
            for page in range(1, max(1, int(max_pages)) + 1):
                data, _ = self._get(
                    "/api/a-share/special-data/abnormal-monitor-list",
                    {"state": state, "page": page, "size": 30},
                )
                if not isinstance(data, dict) or not isinstance(data.get("item"), list):
                    raise RuntimeError("重点监控列表响应结构异常")
                items.extend(data["item"])
                pagination = data.get("pagination") or {}
                total = pagination.get("total")
                if not pagination.get("has_next"):
                    break
                if page == max_pages:
                    truncated = True
            return DataResult(
                data={
                    "state": state,
                    "total": total,
                    "truncated": truncated,
                    "items": items,
                },
                source=source,
            )
        except Exception as exc:
            return DataResult(data=None, source=source, error=str(exc))

    # ------------------------------------------------------------------
    # 盘中实时异动归因与小时人气飙升榜
    # ------------------------------------------------------------------
    def get_intraday_anomaly_stocks(self, codes: list[str]) -> DataResult:
        """按股票代码批量查询当日实时异动归因（自动按 50 码分批）。"""
        source = "hithink:anomaly_analysis_stock"
        try:
            ordered: list[str] = []
            seen: set[str] = set()
            for raw in codes or []:
                code = normalize_thscode(raw)
                if code not in seen:
                    seen.add(code)
                    ordered.append(code)
            if not ordered:
                return DataResult(data=None, source=source, error="codes 不能为空")

            items: list[dict[str, Any]] = []
            timestamp: int | None = None
            for i in range(0, len(ordered), _ANOMALY_STOCK_BATCH_SIZE):
                chunk = ordered[i:i + _ANOMALY_STOCK_BATCH_SIZE]
                data, _ = self._get(
                    "/api/a-share/special-data/anomaly-analysis-stock",
                    {"thscodes": ",".join(chunk)},
                )
                if not isinstance(data, dict) or not isinstance(data.get("item"), list):
                    raise RuntimeError("盘中个股异动归因响应结构异常")
                if timestamp is None:
                    timestamp = data.get("timestamp")
                items.extend(data["item"])

            return DataResult(
                data={"timestamp": timestamp, "count": len(items), "items": items},
                source=source,
                data_type=DataType.OPINION,
                confidence=Confidence.MEDIUM,
                timeliness=Timeliness.REALTIME,
                note="同花顺当日实时异动归因（来源陈述）",
            )
        except Exception as exc:
            return DataResult(data=None, source=source, error=str(exc))

    def get_skyrocket_list(self, period: str = "hour", limit: int = 50) -> DataResult:
        """同花顺人气飙升榜（hour=小时榜 / day=日榜）。"""
        source = "hithink:skyrocket_list"
        if period not in ("hour", "day"):
            return DataResult(data=None, source=source, error=f"无效 period: {period}")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
            return DataResult(data=None, source=source, error=f"无效 limit: {limit}")
        try:
            data, _ = self._get(
                "/api/a-share/special-data/skyrocket-list",
                {"period": period, "limit": limit},
            )
            if not isinstance(data, dict) or not isinstance(data.get("item"), list):
                raise RuntimeError("同花顺飙升榜响应结构异常")
            return DataResult(
                data={
                    "period": period,
                    "timestamp": data.get("timestamp"),
                    "count": len(data["item"]),
                    "items": data["item"],
                },
                source=source,
                timeliness=Timeliness.REALTIME,
            )
        except Exception as exc:
            return DataResult(data=None, source=source, error=str(exc))

    # ------------------------------------------------------------------
    # 同花顺一手指数/板块目录与成分（支持概念/地域/特色指数/行业）
    # ------------------------------------------------------------------
    def get_ths_index_catalog_hithink(self, tag: str = "cn_concept") -> DataResult:
        """查询同花顺一手板块/指数目录（cn_concept / region / tszs / industry）。"""
        norm_tag = str(tag or "").strip().lower()
        source = f"hithink:ths_index_list:{norm_tag}"
        if norm_tag not in _THS_INDEX_TAGS:
            return DataResult(data=None, source=source, error=f"无效 tag: {tag}")
        try:
            data, _ = self._get("/api/a-share-index/catalog/ths-index-list", {"tag": norm_tag})
            if not isinstance(data, dict) or not isinstance(data.get("item"), list):
                raise RuntimeError("同花顺指数目录响应结构异常")
            items: list[dict[str, Any]] = []
            seen: set[str] = set()
            for row in data["item"]:
                if not isinstance(row, dict):
                    raise RuntimeError("同花顺指数目录行格式非法")
                code = str(row.get("thscode") or "").strip().upper()
                name = str(row.get("name") or "").strip()
                if not code or not _INDEX_CODE_RE.fullmatch(code) or code in seen or not name:
                    raise RuntimeError(f"同花顺指数目录身份冲突或缺失: {code!r}")
                seen.add(code)
                items.append({"thscode": code, "name": name})
            if not items:
                raise RuntimeError("同花顺指数目录为空")
            return DataResult(
                data={
                    "tag": norm_tag,
                    "timestamp": data.get("timestamp"),
                    "count": len(items),
                    "items": items,
                },
                source=source,
            )
        except Exception as exc:
            return DataResult(data=None, source=source, error=str(exc))

    def get_ths_index_constituents_hithink(self, thscode: str) -> DataResult:
        """查询单只同花顺指数/板块当前成分股清单。"""
        source = "hithink:ths_stock_list"
        code = str(thscode or "").strip().upper()
        if not code or "," in code or not _INDEX_CODE_RE.fullmatch(code):
            return DataResult(data=None, source=source, error=f"非法指数代码: {thscode!r}")
        try:
            data, _ = self._get("/api/a-share-index/constituents/ths-stock-list", {"thscode": code})
            if not isinstance(data, dict) or not isinstance(data.get("item"), list):
                raise RuntimeError("同花顺指数成分响应结构异常")
            if (data.get("thscode", code) != code or any(
                    key in data and str(data[key]) != str(len(data["item"])) for key in ("count", "total"))):
                raise RuntimeError("同花顺指数成分代码或总数冲突")
            items: list[dict[str, Any]] = []
            seen: set[str] = set()
            for row in data["item"]:
                if not isinstance(row, dict):
                    raise RuntimeError("同花顺指数成分行格式非法")
                m_code = str(row.get("thscode") or "").strip().upper()
                m_name = str(row.get("name") or "").strip()
                if not m_code or m_code in seen or not m_name:
                    raise RuntimeError(f"同花顺指数成分身份冲突或缺失: {m_code!r}")
                seen.add(m_code)
                items.append({
                    "thscode": m_code,
                    "ticker": str(row.get("ticker") or m_code.split(".", 1)[0]).strip(),
                    "name": m_name,
                })
            return DataResult(
                data={
                    "thscode": code,
                    "timestamp": data.get("timestamp"),
                    "count": len(items),
                    "items": items,
                },
                source=source,
            )
        except Exception as exc:
            return DataResult(data=None, source=source, error=str(exc))

    def get_concept_catalog_snapshot(self, date: str) -> DataResult:
        """当日同花顺 A 股概念目录快照（与 Tushare 同契约，用作官方兜底源，禁止历史回填）。"""
        source = "hithink:ths_index:concept_snapshot"
        now = datetime.now(_SHANGHAI)
        try:
            day = normalize_trade_date(date)
        except ValueError as exc:
            return DataResult(data=None, source=source, error=str(exc))
        if day != now.date().isoformat():
            return DataResult(data=None, source=source, error="仅采集当日概念目录，禁止以当前目录回填历史")
        res = self.get_ths_index_catalog_hithink("cn_concept")
        if not res.success or not isinstance(res.data, dict):
            return DataResult(data=None, source=source, error=res.error or "同花顺概念目录不可用")
        rows = []
        for item in res.data["items"]:
            code = item["thscode"]
            if not _TI_CODE_RE.fullmatch(code):
                continue
            rows.append({"ts_code": code, "name": item["name"], "exchange": "A", "type": "N"})
        if not rows or datetime.now(_SHANGHAI).date().isoformat() != day:
            return DataResult(data=None, source=source, error="概念目录为空或采集跨日")
        pages: list[int] = []
        rem = len(rows)
        while rem > 0:
            step = min(1000, rem)
            pages.append(step)
            rem -= step
        pages.append(0)
        return DataResult(
            data={"date": day, "fetched_at": now.isoformat(), "rows": rows, "pages": pages},
            source=source,
        )

    def get_theme_member_snapshot(self, date: str, theme_codes: list[str]) -> DataResult:
        """当日同花顺题材成分快照（与 Tushare 同契约，用作官方兜底源，禁止历史回填）。"""
        from utils.theme_membership import same_day_response
        source = "hithink:ths_member:snapshot"
        now = datetime.now(_SHANGHAI)
        try:
            day = normalize_trade_date(date)
        except ValueError as exc:
            return DataResult(data=None, source=source, error=str(exc))
        if (
            day != now.date().isoformat()
            or not isinstance(theme_codes, list)
            or not 1 <= len(theme_codes) <= 10
            or len(set(theme_codes)) != len(theme_codes)
            or any(not isinstance(c, str) or not _TI_CODE_RE.fullmatch(c) for c in theme_codes)
        ):
            return DataResult(
                data=None,
                source=source,
                error="仅支持当日1至10个唯一题材代码，不以当前成分回填历史",
            )
        themes: dict[str, Any] = {}
        for code in theme_codes:
            res = self.get_ths_index_constituents_hithink(code)
            items = res.data.get("items") if isinstance(res.data, dict) else None
            if (not res.success or res.source != "hithink:ths_stock_list" or not isinstance(items, list)
                    or res.data.get("thscode") != code or not items or res.data.get("count") != len(items)):
                themes[code] = {
                    "status": "source_failed",
                    "rows": [],
                    "pages": [],
                    "error": "同花顺题材成分不可用或数量不符",
                }
                continue
            if not same_day_response(res.data.get("timestamp"), day):
                themes[code] = dict(status="source_failed", pages=[], rows=[], error="同花顺应答日期未核验")
                continue
            rows, seen = [], set()
            for item in items:
                m_code = item.get("thscode") if isinstance(item, dict) else None
                if (not isinstance(m_code, str) or not _CODE_RE.fullmatch(m_code) or m_code in seen
                        or not isinstance(item.get("name"), str) or not item["name"].strip()):
                    break
                seen.add(m_code)
                rows.append({
                    "ts_code": code,
                    "con_code": m_code,
                    "con_name": item["name"],
                    "is_new": "Y",
                })
            if len(rows) != len(items) or datetime.now(_SHANGHAI).date().isoformat() != day:
                themes[code] = {
                    "status": "source_failed",
                    "rows": [],
                    "pages": [],
                    "error": "同花顺成分身份未核验或采集跨日",
                }
                continue
            pages: list[int] = []
            rem = len(rows)
            while rem > 0:
                step = min(2000, rem)
                pages.append(step)
                rem -= step
            pages.append(0)
            themes[code] = {"status": "complete", "rows": rows, "pages": pages,
                            "response_timestamp": res.data["timestamp"]}
        return DataResult(
            data={"date": day, "fetched_at": now.isoformat(), "themes": themes, "budget_seconds": 60},
            source=source,
            error="" if any(b["status"] == "complete" for b in themes.values()) else
                "同花顺全部题材成员未核实：" + "、".join(sorted({b["error"] for b in themes.values()})),
        )

    # ------------------------------------------------------------------
    # 个股公告与解读、单股机构龙虎榜明细
    # ------------------------------------------------------------------
    def get_stock_notices_hithink(self, thscode: str, limit: int = 10) -> DataResult:
        """查询单只 A 股近期公告列表（首屏最新公告）。"""
        source = "hithink:news_notice_list"
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
            return DataResult(data=None, source=source, error=f"无效 limit: {limit}")
        try:
            code = normalize_thscode(thscode)
            data, _ = self._get(
                "/api/news/notice/list",
                {"thscode": code, "ctime": "0", "limit": limit, "classify": "all"},
            )
            if not isinstance(data, dict) or not isinstance(data.get("items"), list):
                raise RuntimeError("同花顺个股公告列表结构异常")
            return DataResult(
                data={
                    "thscode": code,
                    "total": data.get("total"),
                    "count": len(data["items"]),
                    "items": data["items"],
                },
                source=source,
            )
        except Exception as exc:
            return DataResult(data=None, source=source, error=str(exc))

    def get_notice_detail_hithink(self, seq: str) -> DataResult:
        """查询单条公告详情及同花顺结构化解读（来源陈述）。"""
        source = "hithink:news_notice_detail"
        clean_seq = str(seq or "").strip()
        if not clean_seq or clean_seq in (".", "..") or not re.fullmatch(r"[A-Za-z0-9._~+=-]+", clean_seq):
            return DataResult(data=None, source=source, error=f"非法公告序号: {seq!r}")
        try:
            data, _ = self._get("/api/news/notice/detail", {"seq": clean_seq})
            if not isinstance(data, dict):
                raise RuntimeError("同花顺公告详情结构异常")
            return DataResult(
                data=data,
                source=source,
                data_type=DataType.OPINION,
                confidence=Confidence.MEDIUM,
                note="同花顺公告结构化摘要（来源陈述），以交易所公告原文为准",
            )
        except Exception as exc:
            return DataResult(data=None, source=source, error=str(exc))

    def get_dragon_tiger_stock_institution(self, thscode: str, date: str) -> DataResult:
        """查询单只 A 股指定交易日的龙虎榜机构买卖明细。"""
        source = "hithink:dragon_tiger_stock_institution"
        try:
            code = normalize_thscode(thscode)
            day = normalize_trade_date(date)
            data, _ = self._get(
                "/api/a-share/special-data/dragon-tiger-stock-institution",
                {"thscode": code, "date": day},
            )
            if not isinstance(data, dict) or not isinstance(data.get("item"), list):
                raise RuntimeError("个股机构龙虎榜响应结构异常")
            if data.get("trade_date") != day:
                raise RuntimeError(f"个股机构龙虎榜日期不符: expected={day}, got={data.get('trade_date')}")
            return DataResult(
                data={
                    "thscode": code,
                    "trade_date": day,
                    "count": len(data["item"]),
                    "items": data["item"],
                },
                source=source,
            )
        except Exception as exc:
            return DataResult(data=None, source=source, error=str(exc))
