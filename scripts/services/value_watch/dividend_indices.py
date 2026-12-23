"""红利低波人民币价格指数。固定回放起点，逐个核对 SSE 开放日。"""
from __future__ import annotations

import datetime as dt
import json
import logging
import math
import re
from decimal import Decimal
from zoneinfo import ZoneInfo

import requests

from .config import BASIS_WINDOW, INDEX_ANCHOR, INDEX_START, CSI_LOW_VOL, SP_LOW_VOL

logger = logging.getLogger(__name__)


class StaleQuote(Exception):
    pass


def _get(url, **params):
    response = requests.get(url, params=params, timeout=(4, 10),
                            headers={"User-Agent": "Mozilla/5.0"})
    response.raise_for_status()
    return response


def _positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _csi(end):
    prices = {}
    for year in range(int(INDEX_ANCHOR[:4]), int(end[:4]) + 1):
        start_day = max(INDEX_ANCHOR, f"{year}-01-01")
        end_day = min(end, f"{year}-12-31")
        data = _get("https://www.csindex.com.cn/csindex-home/perf/index-perf",
                    indexCode=CSI_LOW_VOL, startDate=start_day.replace("-", ""),
                    endDate=end_day.replace("-", "")).json()
        if data.get("success") is not True:
            raise ValueError("中证接口失败")
        for row in data["data"]:
            day = dt.date.fromisoformat(row["tradeDate"]).isoformat()
            if (row["indexCode"] != CSI_LOW_VOL or day in prices
                    or not start_day <= day <= end_day):
                raise ValueError("中证代码、日期或唯一性异常")
            prices[day] = row["close"]
    return prices


def _sp_reference():
    # 只解析页面序列化的 JSON 数据，不运行脚本，不读 ETF 净值或估值曲线。
    html = _get("https://www.xushilu.com/valuation/SPCLLHCP").content.decode()
    chunks = re.findall(r'self\.__next_f\.push\((\[1,".*?"\])\)</script>', html, re.S)
    data = "".join(json.loads(chunk)[1] for chunk in chunks)
    detail, _ = json.JSONDecoder().raw_decode(data.split('"detail":', 1)[1])
    if detail["index_code"] != SP_LOW_VOL or detail["income_method"] != "价格指数":
        raise ValueError("标普历史指数身份异常")
    prices = {}
    for row in detail["price_series"]:
        day = row["trade_date"]
        if day in prices:
            raise ValueError("标普历史日期重复")
        prices[day] = row["close"]
    return prices


def _sp(conn, days):
    # Yahoo 的该品种未提供完整日线，逐次沿用最近有效快照中已核实的历史。
    end = days[-1]
    row = conn.execute("""
        SELECT json_extract(payload_json, '$.drawdown.SPCLLHCP.closes')
        FROM value_watch_daily WHERE date >= ? AND date <= ?
        AND json_type(payload_json, '$.drawdown.SPCLLHCP.closes') = 'object'
        ORDER BY date DESC LIMIT 1""", (INDEX_START, end)).fetchone()
    prices = json.loads(row[0]) if row else {}
    if end in prices:
        return prices
    meta = _get("https://query1.finance.yahoo.com/v8/finance/chart/%5ESPCLLHCP",
                interval="1d", range="5d").json()["chart"]["result"][0]["meta"]
    if (meta["symbol"], meta["currency"], meta["instrumentType"]) != ("^SPCLLHCP", "CNY", "INDEX"):
        raise ValueError("标普行情代码、币种或类型异常")
    stamp = dt.datetime.fromtimestamp(meta["regularMarketTime"], ZoneInfo("Asia/Shanghai"))
    as_of = stamp.date().isoformat()
    if as_of < end or stamp.hour < 15:
        raise StaleQuote
    if stamp > dt.datetime.now(ZoneInfo("Asia/Shanghai")):
        raise ValueError("标普行情日期超前")
    if as_of == end:
        prices[end] = meta["regularMarketPrice"]
    missing = set(days) - prices.keys()
    if missing:
        ref = _sp_reference()
        if end in prices and end in ref:
            if not _positive(ref[end]) or type(prices[end]) not in (int, float):
                raise ValueError("标普当日点位异常")
            # 恰差 0.01 点仍在容差内。主源 NaN 由 collect 统一标为 partial。
            gap = abs(Decimal(str(ref[end])) - Decimal(str(prices[end])))
            if not gap.is_nan() and gap > Decimal("0.01"):
                raise ValueError("标普当日点位冲突")
        prices.update({day: ref[day] for day in missing if day in ref})
    return prices


def collect(conn, code, end):
    """历史不全时不缩窗、不推断穿越，故障仅隔离当前指数。"""
    try:
        rows = conn.execute(
            "SELECT date, is_open FROM trade_calendar WHERE exchange='SSE' "
            "AND date BETWEEN ? AND ? ORDER BY date", (INDEX_ANCHOR, end)).fetchall()
        start = dt.date.fromisoformat(INDEX_ANCHOR)
        if (len(rows) != (dt.date.fromisoformat(end) - start).days + 1
                or any(flag not in (0, 1) or day != (start + dt.timedelta(days=i)).isoformat()
                       for i, (day, flag) in enumerate(rows))):
            return None, "calendar_missing"
        days = [d for d, flag in rows if flag]
        if len(days) < BASIS_WINDOW or days[BASIS_WINDOW - 1] != INDEX_START or days[-1] != end:
            return None, "calendar_missing"
        prices = _csi(end) if code == CSI_LOW_VOL else _sp(conn, days)
        if end not in prices:
            return None, "stale_source" if prices else "source_failed"
        if any(not _positive(prices.get(d)) for d in days):
            return None, "partial"
        return [{"date": d, "close": prices[d]} for d in days], "ok"
    except StaleQuote:
        return None, "stale_source"
    except Exception as exc:
        logger.warning("[value-watch] %s 采集失败 (%s)", code, type(exc).__name__)
        return None, "source_failed"
