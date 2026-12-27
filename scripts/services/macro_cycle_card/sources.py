"""「中美利率与美元周期」数据源抓取与严格解析层。

设计原则：
1. 纯解析函数与网络/IO 彻底分离，全部校验日期合法性（含 pd.NaT 防护）、重复键、NaN/Inf、OHLC 约束与 as_of 截断；
2. 主源与降级源独立标记真实 source 名称，绝不伪造或静默补零；
3. 本地 A 股板块传导仅以 `mode=ro` 只读打开 SQLite `sector_crowding_daily`，不写业务库。
"""
from __future__ import annotations

from contextlib import closing, contextmanager, redirect_stderr
from datetime import date as dt_date, datetime, timedelta, timezone
import io
import json
import logging
import math
import os
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_DB_PATH = REPO_ROOT / "data" / "trade.db"
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_UNSET = object()

SINA_FOREX_KLINE_URL = (
    "https://vip.stock.finance.sina.com.cn/forex/api/jsonp.php/"
    "var%20_macro_card=/NewForexService.getDayKLine"
)
SINA_GLOBAL_FUTURES_KLINE_URL = (
    "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/"
    "var%20_macro_card=/GlobalFuturesService.getGlobalFuturesDailyKLine"
)
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"

SINA_HEADERS = {
    "Referer": "https://finance.sina.com.cn/",
    "User-Agent": "Mozilla/5.0",
}
YAHOO_HEADERS = {
    "User-Agent": "Mozilla/5.0",
}

US_TYCR_CHUNK_YEARS = 4  # 规避 Tushare 单页 2000 行静默截断上限
AKSHARE_CALL_TIMEOUT_SECONDS = 25.0
MACRO_RELEASE_DAY_GUARD = 15  # 历史回看模式下，1..15 日尚未涵盖 M-1 完整月度披露，保守截断至 M-2

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_COMPACT_DATE_RE = re.compile(r"^\d{8}$")
_MONTH_RE = re.compile(r"^(\d{4})[-/.年](\d{1,2})(?:月份?|月)?$")


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return num if math.isfinite(num) else None


def _strict_optional_float(value: Any, *, field: str, context: str) -> float | None:
    """允许字段缺失/空串返回 None；但若存在非空值却无法转为有限浮点数（如 NaN/Inf/乱码），立即报错。"""
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    num = _finite_float(value)
    if num is None:
        raise ValueError(f"{context} 字段 {field} 含非法非有限值: {value!r}")
    return num


def normalize_iso_date(value: Any) -> str | None:
    """严格规范为 YYYY-MM-DD；显式拦截 pandas.NaT 等非有效日期对象。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        try:
            text = value.date().isoformat()
        except (ValueError, OverflowError, OSError):
            return None
    elif isinstance(value, dt_date):
        try:
            text = value.isoformat()
        except (ValueError, OverflowError, OSError):
            return None
    else:
        text = str(value).strip()
        if not text:
            return None
        if _COMPACT_DATE_RE.fullmatch(text):
            text = f"{text[:4]}-{text[4:6]}-{text[6:8]}"
        elif "T" in text:
            text = text.split("T", 1)[0]
        elif " " in text:
            text = text.split(" ", 1)[0]
    if not _DATE_RE.fullmatch(text):
        return None
    try:
        return dt_date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def normalize_year_month(value: Any) -> str | None:
    """严格锚定解析 YYYY-MM（支持 202611 / 2026-11 / 2026年11月份 等合法形态）。"""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) == 6 and text.isdigit():
        year, month = int(text[:4]), int(text[4:6])
    else:
        match = _MONTH_RE.fullmatch(text)
        if not match:
            return None
        year, month = int(match.group(1)), int(match.group(2))
    if not (1900 <= year <= 2100 and 1 <= month <= 12):
        return None
    return f"{year:04d}-{month:02d}"


def _extract_jsonp_payload(text: str) -> str:
    raw = str(text or "").strip()
    start = raw.find("(")
    end = raw.rfind(")")
    if start < 0 or end <= start:
        raise ValueError("JSONP 响应缺少括号载荷")
    return raw[start + 1 : end].strip()


def _validate_ohlc(
    open_v: float | None,
    low_v: float | None,
    high_v: float | None,
    close_v: float | None,
    *,
    min_price: float = 0.0,
    max_price: float = 1e9,
    close_band_tol_ratio: float = 0.0,
) -> bool:
    if close_v is None or not (min_price < close_v <= max_price):
        return False
    for val in (open_v, low_v, high_v):
        if val is not None and not (min_price < val <= max_price):
            return False
    if low_v is not None and high_v is not None and low_v > high_v + 1e-9:
        return False
    tol = abs(close_v) * close_band_tol_ratio + 1e-9
    if low_v is not None and close_v < low_v - tol:
        return False
    if high_v is not None and close_v > high_v + tol:
        return False
    return True


def parse_sina_forex_kline(
    raw_text: str,
    *,
    as_of_date: str,
    min_price: float = 0.0,
    max_price: float = 1e9,
) -> list[dict[str, Any]]:
    """解析新浪外汇/美元指数日K（`date,open,low,high,close,` 竖线分隔）。"""
    as_of = normalize_iso_date(as_of_date)
    if not as_of:
        raise ValueError(f"非法 as_of_date: {as_of_date!r}")
    payload = _extract_jsonp_payload(raw_text)
    if payload in ("null", '""', ""):
        raise ValueError("新浪外汇日K返回空载荷")
    body = json.loads(payload)
    if not isinstance(body, str) or not body.strip():
        raise ValueError("新浪外汇日K载荷不是非空字符串")

    by_date: dict[str, dict[str, Any]] = {}
    for entry in body.split("|"):
        entry = entry.strip()
        if not entry:
            continue
        parts = [p.strip() for p in entry.split(",")]
        if len(parts) < 5:
            raise ValueError(f"新浪外汇日K字段不足: {entry!r}")
        day = normalize_iso_date(parts[0])
        if not day:
            raise ValueError(f"新浪外汇日K日期非法: {parts[0]!r}")
        if day > as_of:
            continue
        ctx = f"新浪外汇日K ({day})"
        open_v = _strict_optional_float(parts[1], field="open", context=ctx)
        low_v = _strict_optional_float(parts[2], field="low", context=ctx)
        high_v = _strict_optional_float(parts[3], field="high", context=ctx)
        close_v = _strict_optional_float(parts[4], field="close", context=ctx)
        if not _validate_ohlc(
            open_v, low_v, high_v, close_v, min_price=min_price, max_price=max_price
        ):
            raise ValueError(f"新浪外汇日K OHLC 异常 ({day}): {parts[:5]}")
        rec = {
            "date": day,
            "open": open_v,
            "low": low_v,
            "high": high_v,
            "close": close_v,
        }
        if day in by_date and by_date[day] != rec:
            raise ValueError(f"新浪外汇日K同日冲突: {day}")
        by_date[day] = rec

    if not by_date:
        raise ValueError("新浪外汇日K截断后无有效记录")
    return [by_date[d] for d in sorted(by_date)]


def parse_sina_global_futures_kline(
    raw_text: str,
    *,
    as_of_date: str,
    start_date: str | None = None,
    scale: float = 1.0,
    min_price: float = 0.0,
    max_price: float = 1e9,
) -> list[dict[str, Any]]:
    """解析新浪全球期货日K（JSON 对象数组：`date/open/high/low/close`）。

    COMEX/ICE 连续合约日线中，官方结算价（close）偶发略微偏离场内 [low, high]（通常 <0.2%），
    此处允许 ≤1% 的结算价微差，同时仍严格拒绝 0/负价、low>high、NaN 及同日冲突。
    """
    as_of = normalize_iso_date(as_of_date)
    if not as_of:
        raise ValueError(f"非法 as_of_date: {as_of_date!r}")
    start_iso = normalize_iso_date(start_date) if start_date else None
    if start_date and not start_iso:
        raise ValueError(f"非法 start_date: {start_date!r}")
    if not math.isfinite(scale) or scale <= 0:
        raise ValueError(f"非法 scale: {scale!r}")

    payload = _extract_jsonp_payload(raw_text)
    rows = json.loads(payload)
    if not isinstance(rows, list) or not rows:
        raise ValueError("新浪全球期货日K返回空列表")

    by_date: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("新浪全球期货日K包含非对象记录")
        day = normalize_iso_date(row.get("date"))
        if not day:
            raise ValueError(f"新浪全球期货日K日期非法: {row.get('date')!r}")
        if day > as_of or (start_iso and day < start_iso):
            continue
        ctx = f"新浪全球期货日K ({day})"
        raw_open = _strict_optional_float(row.get("open"), field="open", context=ctx)
        raw_high = _strict_optional_float(row.get("high"), field="high", context=ctx)
        raw_low = _strict_optional_float(row.get("low"), field="low", context=ctx)
        raw_close = _strict_optional_float(row.get("close"), field="close", context=ctx)
        open_v = None if raw_open is None else round(raw_open * scale, 6)
        high_v = None if raw_high is None else round(raw_high * scale, 6)
        low_v = None if raw_low is None else round(raw_low * scale, 6)
        close_v = None if raw_close is None else round(raw_close * scale, 6)
        if not _validate_ohlc(
            open_v,
            low_v,
            high_v,
            close_v,
            min_price=min_price,
            max_price=max_price,
            close_band_tol_ratio=0.01,
        ):
            raise ValueError(f"新浪全球期货日K OHLC 异常 ({day})")
        rec = {
            "date": day,
            "open": open_v,
            "high": high_v,
            "low": low_v,
            "close": close_v,
        }
        if day in by_date and by_date[day] != rec:
            raise ValueError(f"新浪全球期货日K同日冲突: {day}")
        by_date[day] = rec

    if not by_date:
        raise ValueError("新浪全球期货日K截断后无有效记录")
    return [by_date[d] for d in sorted(by_date)]


def parse_yahoo_chart_daily(
    payload: dict[str, Any],
    *,
    expected_symbol: str,
    as_of_date: str,
    min_price: float = 0.0,
    max_price: float = 1e9,
) -> list[dict[str, Any]]:
    """解析 Yahoo Finance chart API 日线（作为 DXY 降级备用源）。"""
    as_of = normalize_iso_date(as_of_date)
    if not as_of:
        raise ValueError(f"非法 as_of_date: {as_of_date!r}")
    chart = payload.get("chart") if isinstance(payload, dict) else None
    results = chart.get("result") if isinstance(chart, dict) else None
    if not isinstance(results, list) or not results or not isinstance(results[0], dict):
        raise ValueError("Yahoo chart 返回结构缺失")
    item = results[0]
    meta = item.get("meta") or {}
    if meta.get("symbol") != expected_symbol:
        raise ValueError(
            f"Yahoo symbol 不匹配: expected={expected_symbol}, actual={meta.get('symbol')!r}"
        )
    timestamps = item.get("timestamp") or []
    indicators = (item.get("indicators") or {}).get("quote") or []
    if not timestamps or not indicators or not isinstance(indicators[0], dict):
        raise ValueError("Yahoo chart 缺少 timestamp 或 quote")
    quote_obj = indicators[0]
    closes = quote_obj.get("close")
    if not isinstance(closes, list) or len(closes) != len(timestamps):
        raise ValueError("Yahoo chart timestamp 与 close 长度不一致")

    def _aligned_col(name: str) -> list[Any]:
        col = quote_obj.get(name)
        if col is None:
            return [None] * len(timestamps)
        if not isinstance(col, list) or len(col) != len(timestamps):
            raise ValueError(f"Yahoo chart {name} 长度与 timestamp 不一致")
        return col

    opens = _aligned_col("open")
    highs = _aligned_col("high")
    lows = _aligned_col("low")

    by_date: dict[str, dict[str, Any]] = {}
    for ts, op, hi, lo, cl in zip(timestamps, opens, highs, lows, closes):
        ts_num = _finite_float(ts)
        close_v = _finite_float(cl)
        if ts_num is None or close_v is None:
            continue
        try:
            day = datetime.fromtimestamp(ts_num, tz=timezone.utc).date().isoformat()
        except (OverflowError, OSError, ValueError):
            raise ValueError(f"Yahoo chart 时间戳越界: {ts!r}")
        if day > as_of:
            continue
        open_v = _finite_float(op)
        high_v = _finite_float(hi)
        low_v = _finite_float(lo)
        if not _validate_ohlc(
            open_v,
            low_v,
            high_v,
            close_v,
            min_price=min_price,
            max_price=max_price,
            close_band_tol_ratio=0.01,
        ):
            continue
        rec = {
            "date": day,
            "open": round(open_v, 6) if open_v is not None else None,
            "high": round(high_v, 6) if high_v is not None else None,
            "low": round(low_v, 6) if low_v is not None else None,
            "close": round(close_v, 6),
        }
        if day in by_date and by_date[day] != rec:
            raise ValueError(f"Yahoo chart 同日冲突: {day}")
        by_date[day] = rec

    if not by_date:
        raise ValueError("Yahoo chart 截断后无有效记录")
    return [by_date[d] for d in sorted(by_date)]


def _valid_yield(value: Any) -> float | None:
    num = _finite_float(value)
    if num is None or not (-5.0 <= num <= 25.0):
        return None
    return round(num, 6)


def parse_akshare_bond_zh_us_rate(
    records: list[dict[str, Any]],
    *,
    as_of_date: str,
) -> dict[str, list[dict[str, Any]]]:
    """解析 `akshare.bond_zh_us_rate` 记录，拆分为独立的中国与美国收益率日序列。

    中美节假日错位时，单边为 NaN 属正常现象；严禁把缺失填 0 或把单边 NaN 当整行抛弃。
    """
    as_of = normalize_iso_date(as_of_date)
    if not as_of:
        raise ValueError(f"非法 as_of_date: {as_of_date!r}")
    if not isinstance(records, list) or not records:
        raise ValueError("bond_zh_us_rate 返回为空")

    cn_by_date: dict[str, dict[str, Any]] = {}
    us_by_date: dict[str, dict[str, Any]] = {}

    for row in records:
        if not isinstance(row, dict):
            continue
        day = normalize_iso_date(row.get("日期") if "日期" in row else row.get("date"))
        if not day or day > as_of:
            continue

        cn_y2 = _valid_yield(row.get("中国国债收益率2年"))
        cn_y5 = _valid_yield(row.get("中国国债收益率5年"))
        cn_y10 = _valid_yield(row.get("中国国债收益率10年"))
        cn_y30 = _valid_yield(row.get("中国国债收益率30年"))
        if any(v is not None for v in (cn_y2, cn_y5, cn_y10, cn_y30)):
            cn_rec = {
                "date": day,
                "y2": cn_y2,
                "y5": cn_y5,
                "y10": cn_y10,
                "y30": cn_y30,
            }
            if day in cn_by_date and cn_by_date[day] != cn_rec:
                raise ValueError(f"中国国债收益率同日冲突: {day}")
            cn_by_date[day] = cn_rec

        us_y2 = _valid_yield(row.get("美国国债收益率2年"))
        us_y5 = _valid_yield(row.get("美国国债收益率5年"))
        us_y10 = _valid_yield(row.get("美国国债收益率10年"))
        us_y30 = _valid_yield(row.get("美国国债收益率30年"))
        if any(v is not None for v in (us_y2, us_y5, us_y10, us_y30)):
            us_rec = {
                "date": day,
                "y2": us_y2,
                "y5": us_y5,
                "y10": us_y10,
                "y30": us_y30,
            }
            if day in us_by_date and us_by_date[day] != us_rec:
                raise ValueError(f"美国国债收益率同日冲突: {day}")
            us_by_date[day] = us_rec

    if not cn_by_date and not us_by_date:
        raise ValueError("bond_zh_us_rate 截断后无有效中/美收益率数据")

    return {
        "cn": [cn_by_date[d] for d in sorted(cn_by_date)],
        "us": [us_by_date[d] for d in sorted(us_by_date)],
    }


def parse_tushare_us_tycr(
    records: list[dict[str, Any]],
    *,
    as_of_date: str,
) -> list[dict[str, Any]]:
    """解析 Tushare `us_tycr` 美债收益率曲线记录。"""
    as_of = normalize_iso_date(as_of_date)
    if not as_of:
        raise ValueError(f"非法 as_of_date: {as_of_date!r}")
    if not isinstance(records, list) or not records:
        raise ValueError("us_tycr 返回为空")

    by_date: dict[str, dict[str, Any]] = {}
    for row in records:
        if not isinstance(row, dict):
            continue
        day = normalize_iso_date(row.get("date"))
        if not day or day > as_of:
            continue
        rec = {
            "date": day,
            "y2": _valid_yield(row.get("y2")),
            "y5": _valid_yield(row.get("y5")),
            "y10": _valid_yield(row.get("y10")),
            "y30": _valid_yield(row.get("y30")),
        }
        if not any(rec[k] is not None for k in ("y2", "y5", "y10", "y30")):
            continue
        if day in by_date and by_date[day] != rec:
            raise ValueError(f"us_tycr 同日冲突: {day}")
        by_date[day] = rec

    if not by_date:
        raise ValueError("us_tycr 截断后无有效记录")
    return [by_date[d] for d in sorted(by_date)]


def shift_year_month(year: int, month: int, delta_months: int) -> str:
    idx = year * 12 + (month - 1) + delta_months
    y, m0 = divmod(idx, 12)
    return f"{y:04d}-{m0 + 1:02d}"


def max_allowed_macro_month(as_of_date: str, *, is_live_today: bool = False) -> str:
    """计算允许纳入的最大宏观统计月（防月初历史回看引入未公告未来数据）。

    - 实时当日查询（`is_live_today=True`）：源站本身只含当前已披露月，截断至 `M-1`；
    - 历史回看模式（`is_live_today=False`）：国内 CPI/PPI 一般于次月 9~11 日披露、
      M1/M2 一般于次月 10~15 日披露，当 `as_of.day <= 15` 时保守截断至 `M-2`，
      `as_of.day > 15` 时截断至 `M-1`，杜绝月初历史回看泄漏尚未公布的月度数据。
    """
    as_of = dt_date.fromisoformat(as_of_date)
    if not is_live_today and as_of.day <= MACRO_RELEASE_DAY_GUARD:
        return shift_year_month(as_of.year, as_of.month, -2)
    return shift_year_month(as_of.year, as_of.month, -1)


def parse_tushare_cn_m(
    records: list[dict[str, Any]],
    *,
    as_of_date: str,
    is_live_today: bool = False,
) -> list[dict[str, Any]]:
    """解析 Tushare `cn_m` 中国月度货币供应量（M0/M1/M2，余额单位：亿元）。"""
    as_of = normalize_iso_date(as_of_date)
    if not as_of:
        raise ValueError(f"非法 as_of_date: {as_of_date!r}")
    max_month = max_allowed_macro_month(as_of, is_live_today=is_live_today)

    by_month: dict[str, dict[str, Any]] = {}
    for row in records or []:
        if not isinstance(row, dict):
            continue
        month = normalize_year_month(row.get("month"))
        if not month or month > max_month:
            continue
        m1_yoy = _finite_float(row.get("m1_yoy"))
        m2_yoy = _finite_float(row.get("m2_yoy"))
        if m1_yoy is None and m2_yoy is None:
            continue
        rec = {
            "month": month,
            "m1_yi_cny": _finite_float(row.get("m1")),
            "m2_yi_cny": _finite_float(row.get("m2")),
            "m1_yoy": m1_yoy,
            "m2_yoy": m2_yoy,
            "m0_yoy": _finite_float(row.get("m0_yoy")),
        }
        if month in by_month and by_month[month] != rec:
            raise ValueError(f"cn_m 同月冲突: {month}")
        by_month[month] = rec

    if not by_month:
        raise ValueError("cn_m 截断后无有效月度记录")
    return [by_month[m] for m in sorted(by_month)]


def parse_akshare_money_supply(
    records: list[dict[str, Any]],
    *,
    as_of_date: str,
    is_live_today: bool = False,
) -> list[dict[str, Any]]:
    """解析 AkShare `macro_china_money_supply`（作为 `cn_m` 降级源，余额单位：亿元）。"""
    as_of = normalize_iso_date(as_of_date)
    if not as_of:
        raise ValueError(f"非法 as_of_date: {as_of_date!r}")
    max_month = max_allowed_macro_month(as_of, is_live_today=is_live_today)

    by_month: dict[str, dict[str, Any]] = {}
    for row in records or []:
        if not isinstance(row, dict):
            continue
        month = normalize_year_month(row.get("月份") if "月份" in row else row.get("month"))
        if not month or month > max_month:
            continue
        m1_yoy = _finite_float(row.get("货币(M1)-同比增长"))
        m2_yoy = _finite_float(row.get("货币和准货币(M2)-同比增长"))
        if m1_yoy is None and m2_yoy is None:
            continue
        rec = {
            "month": month,
            "m1_yi_cny": _finite_float(row.get("货币(M1)-数量(亿元)")),
            "m2_yi_cny": _finite_float(row.get("货币和准货币(M2)-数量(亿元)")),
            "m1_yoy": m1_yoy,
            "m2_yoy": m2_yoy,
            "m0_yoy": _finite_float(row.get("流通中的现金(M0)-同比增长")),
        }
        if month in by_month and by_month[month] != rec:
            raise ValueError(f"macro_china_money_supply 同月冲突: {month}")
        by_month[month] = rec

    if not by_month:
        raise ValueError("macro_china_money_supply 截断后无有效月度记录")
    return [by_month[m] for m in sorted(by_month)]


def parse_tushare_cn_cpi(
    records: list[dict[str, Any]],
    *,
    as_of_date: str,
    is_live_today: bool = False,
) -> list[dict[str, Any]]:
    as_of = normalize_iso_date(as_of_date)
    if not as_of:
        raise ValueError(f"非法 as_of_date: {as_of_date!r}")
    max_month = max_allowed_macro_month(as_of, is_live_today=is_live_today)

    by_month: dict[str, dict[str, Any]] = {}
    for row in records or []:
        if not isinstance(row, dict):
            continue
        month = normalize_year_month(row.get("month"))
        if not month or month > max_month:
            continue
        yoy = _finite_float(row.get("nt_yoy"))
        if yoy is None:
            continue
        rec = {
            "month": month,
            "cpi_yoy": yoy,
            "cpi_mom": _finite_float(row.get("nt_mom")),
        }
        if month in by_month and by_month[month] != rec:
            raise ValueError(f"cn_cpi 同月冲突: {month}")
        by_month[month] = rec

    if not by_month:
        raise ValueError("cn_cpi 截断后无有效月度记录")
    return [by_month[m] for m in sorted(by_month)]


def parse_akshare_cpi(
    records: list[dict[str, Any]],
    *,
    as_of_date: str,
    is_live_today: bool = False,
) -> list[dict[str, Any]]:
    as_of = normalize_iso_date(as_of_date)
    if not as_of:
        raise ValueError(f"非法 as_of_date: {as_of_date!r}")
    max_month = max_allowed_macro_month(as_of, is_live_today=is_live_today)

    by_month: dict[str, dict[str, Any]] = {}
    for row in records or []:
        if not isinstance(row, dict):
            continue
        month = normalize_year_month(row.get("月份") if "月份" in row else row.get("month"))
        if not month or month > max_month:
            continue
        yoy = _finite_float(row.get("全国-同比增长"))
        if yoy is None:
            continue
        rec = {
            "month": month,
            "cpi_yoy": yoy,
            "cpi_mom": _finite_float(row.get("全国-环比增长")),
        }
        if month in by_month and by_month[month] != rec:
            raise ValueError(f"macro_china_cpi 同月冲突: {month}")
        by_month[month] = rec

    if not by_month:
        raise ValueError("macro_china_cpi 截断后无有效月度记录")
    return [by_month[m] for m in sorted(by_month)]


def parse_tushare_cn_ppi(
    records: list[dict[str, Any]],
    *,
    as_of_date: str,
    is_live_today: bool = False,
) -> list[dict[str, Any]]:
    as_of = normalize_iso_date(as_of_date)
    if not as_of:
        raise ValueError(f"非法 as_of_date: {as_of_date!r}")
    max_month = max_allowed_macro_month(as_of, is_live_today=is_live_today)

    by_month: dict[str, dict[str, Any]] = {}
    for row in records or []:
        if not isinstance(row, dict):
            continue
        month = normalize_year_month(row.get("month"))
        if not month or month > max_month:
            continue
        yoy = _finite_float(row.get("ppi_yoy"))
        if yoy is None:
            continue
        rec = {
            "month": month,
            "ppi_yoy": yoy,
            "ppi_mom": _finite_float(row.get("ppi_mom")),
            "ppi_mp_yoy": _finite_float(row.get("ppi_mp_yoy")),
            "ppi_cg_yoy": _finite_float(row.get("ppi_cg_yoy")),
        }
        if month in by_month and by_month[month] != rec:
            raise ValueError(f"cn_ppi 同月冲突: {month}")
        by_month[month] = rec

    if not by_month:
        raise ValueError("cn_ppi 截断后无有效月度记录")
    return [by_month[m] for m in sorted(by_month)]


def load_local_ashare_sector_history(
    db_path: Path | str,
    *,
    as_of_date: str,
    sector_codes: set[str],
    lookback_rows: int = 320,
) -> dict[str, Any]:
    """以严格只读方式从本地 `sector_crowding_daily` 加载指定申万 L1 行业日序列。"""
    as_of = normalize_iso_date(as_of_date)
    if not as_of:
        raise ValueError(f"非法 as_of_date: {as_of_date!r}")
    path = Path(db_path)
    if not path.exists():
        raise FileNotFoundError(f"本地数据库不存在: {path}")

    encoded_path = quote(str(path.resolve()), safe="/:")
    uri = f"file:{encoded_path}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        rows = conn.execute(
            """
            SELECT date, sectors_json
            FROM sector_crowding_daily
            WHERE date <= ?
            ORDER BY date DESC
            LIMIT ?
            """,
            (as_of, int(lookback_rows)),
        ).fetchall()

    if not rows:
        raise ValueError(f"sector_crowding_daily 在 {as_of} 及之前无快照")

    rows.reverse()
    series_by_code: dict[str, list[dict[str, Any]]] = {c: [] for c in sector_codes}
    names: dict[str, str] = {}
    snapshot_dates: list[str] = []

    for day_raw, payload_raw in rows:
        day = normalize_iso_date(day_raw)
        if not day:
            continue
        try:
            sectors = json.loads(payload_raw) if isinstance(payload_raw, str) else None
        except json.JSONDecodeError:
            continue
        if not isinstance(sectors, list):
            continue
        snapshot_dates.append(day)
        seen_day: dict[str, dict[str, Any]] = {}
        for item in sectors:
            if not isinstance(item, dict) or item.get("level") != "L1":
                continue
            code = str(item.get("code") or "").strip()
            if code not in sector_codes:
                continue
            close_v = _finite_float(item.get("close"))
            share_v = _finite_float(item.get("share_pct"))
            if close_v is None or close_v <= 0:
                continue
            if item.get("name"):
                names[code] = str(item["name"]).strip()
            seen_day[code] = {
                "date": day,
                "close": close_v,
                "share_pct": share_v,
            }
        for code, rec in seen_day.items():
            series_by_code[code].append(rec)

    if not snapshot_dates:
        raise ValueError(f"sector_crowding_daily 在 {as_of} 及之前无有效可解析快照")

    return {
        "source": f"sqlite:sector_crowding_daily({path.name})",
        "snapshot_count": len(snapshot_dates),
        "first_date": snapshot_dates[0],
        "latest_date": snapshot_dates[-1],
        "names": names,
        "series": series_by_code,
    }


def _http_get(
    url: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: tuple[float, float] = (5.0, 15.0),
    session: requests.Session | None = None,
) -> requests.Response:
    client = session or requests
    resp = client.get(url, params=params, headers=headers, timeout=timeout)
    resp.raise_for_status()
    return resp


@contextmanager
def _quiet_third_party_output():
    """静默 AkShare 内部 tqdm 进度条与 Tushare 初始化冗余 stderr 日志，防破坏 CLI 管道输出。"""
    prev_tqdm = os.environ.get("TQDM_DISABLE")
    os.environ["TQDM_DISABLE"] = "1"
    ts_logger = logging.getLogger("providers.tushare_provider")
    prev_level = ts_logger.level
    ts_logger.setLevel(logging.CRITICAL)
    try:
        with redirect_stderr(io.StringIO()):
            yield
    finally:
        ts_logger.setLevel(prev_level)
        if prev_tqdm is None:
            os.environ.pop("TQDM_DISABLE", None)
        else:
            os.environ["TQDM_DISABLE"] = prev_tqdm


def _call_with_timeout(fn, *args, timeout_sec: float = AKSHARE_CALL_TIMEOUT_SECONDS, **kwargs):
    """对不原生支持 timeout 参数的第三方接口以 daemon 线程加硬超时防护，避免阻塞进程退出。"""
    box: dict[str, Any] = {}

    def _worker() -> None:
        try:
            box["value"] = fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            box["error"] = exc

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    t.join(timeout=timeout_sec)
    if t.is_alive():
        raise TimeoutError(f"接口调用超时（>{timeout_sec:.0f}s）")
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _init_tushare_pro() -> Any | None:
    """尝试初始化本地 Tushare pro 客户端；无 token 或导入失败返回 None。"""
    token = os.getenv("TUSHARE_TOKEN", "").strip()
    if not token:
        return None
    try:
        with _quiet_third_party_output():
            from providers.tushare_provider import TushareProvider

            tp = TushareProvider({"token": token})
            if tp.initialize() and getattr(tp, "pro", None) is not None:
                return tp.pro
    except Exception:
        return None
    return None


def _df_to_records(df: Any) -> list[dict[str, Any]]:
    if df is None or getattr(df, "empty", True):
        return []
    return df.to_dict("records")


def _fetch_us_tycr_chunked(pro: Any, start_dt: dt_date, end_dt: dt_date) -> list[dict[str, Any]]:
    """按 ≤4 年分片拉取 Tushare `us_tycr`，避免单页 2000 行静默截断。"""
    records: list[dict[str, Any]] = []
    cur_start = start_dt
    while cur_start <= end_dt:
        chunk_end = min(dt_date(cur_start.year + US_TYCR_CHUNK_YEARS - 1, 12, 31), end_dt)
        df = pro.us_tycr(
            start_date=cur_start.strftime("%Y%m%d"),
            end_date=chunk_end.strftime("%Y%m%d"),
        )
        records.extend(_df_to_records(df))
        cur_start = dt_date(chunk_end.year + 1, 1, 1)
    return records


def collect_macro_cycle_inputs(
    *,
    as_of_date: str,
    today_date: str | None = None,
    lookback_years: int = 6,
    db_path: Path | str | None = DEFAULT_DB_PATH,
    include_local_db: bool = True,
    session: requests.Session | None = None,
    tushare_pro: Any = _UNSET,
    ak_module: Any = _UNSET,
    sector_codes: set[str] | None = None,
    ak_timeout_sec: float = AKSHARE_CALL_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """统一采集五大宏观参照面板原始输入；各通道独立容错，错误显式记入 `errors`。"""
    as_of = normalize_iso_date(as_of_date)
    if not as_of:
        raise ValueError(f"非法 as_of_date: {as_of_date!r}")
    if lookback_years < 3 or lookback_years > 20:
        raise ValueError("lookback_years 必须在 3..20 之间")

    ref_today = normalize_iso_date(today_date) if today_date else datetime.now(_SHANGHAI).date().isoformat()
    is_live_today = bool(ref_today and as_of == ref_today)

    as_of_dt = dt_date.fromisoformat(as_of)
    start_dt = as_of_dt - timedelta(days=lookback_years * 366)
    start_compact = start_dt.strftime("%Y%m%d")
    start_month = start_dt.strftime("%Y%m")
    end_month = as_of_dt.strftime("%Y%m")

    errors: list[dict[str, str]] = []
    sources: dict[str, str] = {}

    # 1. DXY 历史日线（新浪主源 -> Yahoo period1/period2 降级）
    dxy_bars: list[dict[str, Any]] = []
    try:
        resp = _http_get(
            SINA_FOREX_KLINE_URL,
            params={"symbol": "DINIW"},
            headers=SINA_HEADERS,
            session=session,
        )
        dxy_bars = parse_sina_forex_kline(
            resp.text, as_of_date=as_of, min_price=50.0, max_price=200.0
        )
        sources["dxy"] = "sina:forex:DINIW"
    except Exception as primary_exc:
        try:
            period1 = int(datetime(start_dt.year, start_dt.month, start_dt.day, tzinfo=timezone.utc).timestamp())
            period2 = int(
                datetime(as_of_dt.year, as_of_dt.month, as_of_dt.day, tzinfo=timezone.utc).timestamp()
            ) + 86400
            resp = _http_get(
                YAHOO_CHART_URL.format(symbol="DX-Y.NYB"),
                params={"interval": "1d", "period1": period1, "period2": period2},
                headers=YAHOO_HEADERS,
                session=session,
            )
            dxy_bars = parse_yahoo_chart_daily(
                resp.json(),
                expected_symbol="DX-Y.NYB",
                as_of_date=as_of,
                min_price=50.0,
                max_price=200.0,
            )
            sources["dxy"] = "yahoo:DX-Y.NYB"
        except Exception as fallback_exc:
            errors.append({
                "panel": "dxy",
                "error": f"主源失败({primary_exc}); 备用源失败({fallback_exc})",
            })

    # 准备 AkShare / Tushare 客户端（显式传 None 表示严格禁用，绝不隐式联网）
    if ak_module is _UNSET:
        try:
            import akshare as ak_pkg

            ak = ak_pkg
        except Exception:
            ak = None
    else:
        ak = ak_module

    pro = _init_tushare_pro() if tushare_pro is _UNSET else tushare_pro

    # 2. 中美国债收益率曲线（AkShare 主源 + Tushare us_tycr 分片降级/补充）
    cn_yields: list[dict[str, Any]] = []
    us_yields: list[dict[str, Any]] = []
    bond_err: str | None = None
    if ak is not None:
        try:
            with _quiet_third_party_output():
                df_bond = _call_with_timeout(
                    ak.bond_zh_us_rate, start_date=start_compact, timeout_sec=ak_timeout_sec
                )
            parsed = parse_akshare_bond_zh_us_rate(_df_to_records(df_bond), as_of_date=as_of)
            cn_yields = parsed["cn"]
            us_yields = parsed["us"]
            if cn_yields:
                sources["cn_yield"] = "akshare:bond_zh_us_rate"
            if us_yields:
                sources["us_yield"] = "akshare:bond_zh_us_rate"
        except Exception as exc:
            bond_err = f"akshare:bond_zh_us_rate 失败({exc})"
    else:
        bond_err = "akshare 不可用"

    if not us_yields and pro is not None:
        try:
            raw_us = _fetch_us_tycr_chunked(pro, start_dt, as_of_dt)
            us_yields = parse_tushare_us_tycr(raw_us, as_of_date=as_of)
            sources["us_yield"] = "tushare:us_tycr"
        except Exception as exc:
            errors.append({
                "panel": "us_yield",
                "error": f"{bond_err or '主源未返回美债'}; tushare:us_tycr 失败({exc})",
            })
    elif not us_yields:
        errors.append({"panel": "us_yield", "error": bond_err or "未获取到美国国债收益率"})

    if not cn_yields:
        errors.append({"panel": "cn_yield", "error": bond_err or "未获取到中国国债收益率"})

    # 3. 中国货币剪刀差 (M1/M2) 与通胀 (CPI/PPI)
    money_supply: list[dict[str, Any]] = []
    cpi_series: list[dict[str, Any]] = []
    ppi_series: list[dict[str, Any]] = []
    ms_primary_err: str | None = None
    cpi_primary_err: str | None = None

    if pro is not None:
        try:
            df_m = pro.cn_m(start_m=start_month, end_m=end_month)
            money_supply = parse_tushare_cn_m(
                _df_to_records(df_m), as_of_date=as_of, is_live_today=is_live_today
            )
            sources["money_supply"] = "tushare:cn_m"
        except Exception as exc:
            ms_primary_err = f"tushare:cn_m 失败({exc})"
        try:
            df_cpi = pro.cn_cpi(start_m=start_month, end_m=end_month)
            cpi_series = parse_tushare_cn_cpi(
                _df_to_records(df_cpi), as_of_date=as_of, is_live_today=is_live_today
            )
            sources["cpi"] = "tushare:cn_cpi"
        except Exception as exc:
            cpi_primary_err = f"tushare:cn_cpi 失败({exc})"
        try:
            df_ppi = pro.cn_ppi(start_m=start_month, end_m=end_month)
            ppi_series = parse_tushare_cn_ppi(
                _df_to_records(df_ppi), as_of_date=as_of, is_live_today=is_live_today
            )
            sources["ppi"] = "tushare:cn_ppi"
        except Exception as exc:
            errors.append({"panel": "ppi", "error": f"tushare:cn_ppi 失败({exc})"})
    else:
        errors.append({"panel": "ppi", "error": "tushare 未初始化，跳过 cn_ppi"})

    if not money_supply and ak is not None:
        try:
            with _quiet_third_party_output():
                df_m = _call_with_timeout(ak.macro_china_money_supply, timeout_sec=ak_timeout_sec)
            money_supply = parse_akshare_money_supply(
                _df_to_records(df_m), as_of_date=as_of, is_live_today=is_live_today
            )
            sources["money_supply"] = "akshare:macro_china_money_supply"
        except Exception as exc:
            prefix = f"{ms_primary_err}; " if ms_primary_err else ""
            errors.append({"panel": "money_supply", "error": f"{prefix}akshare 降级失败({exc})"})
    elif not money_supply:
        errors.append({
            "panel": "money_supply",
            "error": ms_primary_err or "Tushare 与 AkShare 均未能获取 M1/M2",
        })

    if not cpi_series and ak is not None:
        try:
            with _quiet_third_party_output():
                df_cpi = _call_with_timeout(ak.macro_china_cpi, timeout_sec=ak_timeout_sec)
            cpi_series = parse_akshare_cpi(
                _df_to_records(df_cpi), as_of_date=as_of, is_live_today=is_live_today
            )
            sources["cpi"] = "akshare:macro_china_cpi"
        except Exception as exc:
            prefix = f"{cpi_primary_err}; " if cpi_primary_err else ""
            errors.append({"panel": "cpi", "error": f"{prefix}akshare 降级失败({exc})"})
    elif not cpi_series:
        errors.append({
            "panel": "cpi",
            "error": cpi_primary_err or "Tushare 与 AkShare 均未能获取 CPI",
        })

    # 4. 全球非美商品参照（黄金 GC、铜 HG、布伦特原油 OIL）
    commodities: dict[str, dict[str, Any]] = {}
    commodity_specs = (
        ("gold", "COMEX 黄金", "GC", 1.0, "美元/盎司", 500.0, 20000.0),
        ("copper", "COMEX 铜", "HG", 0.01, "美元/磅", 1.0, 30.0),
        ("brent", "布伦特原油", "OIL", 1.0, "美元/桶", 10.0, 400.0),
    )
    for key, label, sym, scale, unit, pmin, pmax in commodity_specs:
        try:
            resp = _http_get(
                SINA_GLOBAL_FUTURES_KLINE_URL,
                params={"symbol": sym},
                headers=SINA_HEADERS,
                session=session,
            )
            bars = parse_sina_global_futures_kline(
                resp.text,
                as_of_date=as_of,
                start_date=start_dt.isoformat(),
                scale=scale,
                min_price=pmin,
                max_price=pmax,
            )
            commodities[key] = {
                "key": key,
                "name": label,
                "symbol": sym,
                "unit": unit,
                "source": f"sina:global_futures:{sym}",
                "bars": bars,
            }
            sources[f"commodity_{key}"] = f"sina:global_futures:{sym}"
        except Exception as exc:
            errors.append({"panel": f"commodity_{key}", "error": str(exc)})

    # 5. 本地 A 股申万 L1 传导参照（只读 SQLite）
    ashare_skipped = not include_local_db
    ashare_history: dict[str, Any] | None = None
    if include_local_db and db_path is not None:
        resolved_codes = sector_codes
        if resolved_codes is None:
            from .analyzer import all_ashare_sector_codes

            resolved_codes = all_ashare_sector_codes()
        try:
            ashare_history = load_local_ashare_sector_history(
                db_path,
                as_of_date=as_of,
                sector_codes=resolved_codes,
                lookback_rows=320,
            )
            sources["ashare_sectors"] = ashare_history["source"]
        except Exception as exc:
            errors.append({"panel": "ashare_sectors", "error": str(exc)})

    return {
        "as_of_date": as_of,
        "fetched_at": datetime.now(_SHANGHAI).isoformat(),
        "lookback_years": lookback_years,
        "macro_cutoff_month": max_allowed_macro_month(as_of, is_live_today=is_live_today),
        "is_live_today": is_live_today,
        "ashare_skipped": ashare_skipped,
        "sources": sources,
        "errors": errors,
        "dxy_bars": dxy_bars,
        "cn_yields": cn_yields,
        "us_yields": us_yields,
        "money_supply": money_supply,
        "cpi_series": cpi_series,
        "ppi_series": ppi_series,
        "commodities": commodities,
        "ashare_history": ashare_history,
    }
