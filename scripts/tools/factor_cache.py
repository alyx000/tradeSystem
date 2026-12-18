"""北交所日线缓存计算视图。只在价格与同股区间因子都证实除权比例为 1 时跨基准。"""
from decimal import Decimal
from datetime import date
from datetime import datetime, timezone
import logging
from math import isfinite
from time import monotonic, sleep

import numpy as np
import pandas as pd

from providers.adj_factor_evidence import positive_factor
from utils.qfq import OHLC_PRICE_KEYS

logger = logging.getLogger(__name__)


def align_for_run(frame, *, receipt, folder):
    """新批次专用。失败时缓存不会生成，另存已核到的来源与失败位置。"""
    offset = len(receipt)
    try:
        return align_beijing(frame, receipt=receipt)
    except Exception as exc:
        # 只保存本次核验元数据，不记录远端异常正文或连接参数。
        with (folder / "factor-check-failure.log").open("a", encoding="utf-8") as stream:
            print(datetime.now(timezone.utc).isoformat(), "source_failed", type(exc).__name__, file=stream)
            for item in receipt[offset:]:
                print(repr(item), file=stream)
        raise


def _reference(provider, code, pairs):
    days = {day for pair in pairs for day in pair}
    rows = provider._query_records(
        "adj_factor", ts_code=code, start_date=min(days).replace("-", ""),
        end_date=max(days).replace("-", ""),
    )
    found = {}
    for row in rows:
        day = date.fromisoformat(row["trade_date"]).isoformat()
        if row["ts_code"] != code or not min(days) <= day <= max(days):
            raise ValueError("北交所区间因子身份或日期不符")
        if day in days:
            value = positive_factor(row["adj_factor"])
            if found.setdefault(day, value) != value:
                raise ValueError(f"{code} {day} 核验来源因子不唯一")
    if found.keys() != days or any(found[a] != found[b] for a, b in pairs):
        raise ValueError(f"{code} 无法证明相邻交易日复权比例为 1")
    return found


def _fill_quotes(bj, missing, provider, receipt):
    for i, row in bj[missing].iterrows():
        started = monotonic()
        code, day = row.ts_code, row.trade_date
        receipt.append(("get_stock_daily_range", str((code, day)), "source_failed", 1))
        result = provider.get_stock_daily_range(code, day, day)
        if (not result.success or result.source != "tushare:daily"
                or not result.data or len(result.data) != 1):
            raise ValueError(f"{code} {day} 无法核对昨收")
        quote = result.data[0]
        if (quote["ts_code"] != code or quote["trade_date"] != day
                or any(positive_factor(quote[k]) != row[k] for k in OHLC_PRICE_KEYS)):
            raise ValueError(f"{code} {day} 补核日线不一致")
        for k in ("pre_close", "pct_chg"):
            if not pd.isna(row[k]) and row[k] != quote[k]:
                raise ValueError(f"{code} {day} {k} 与日线不一致")
            bj.at[i, k] = quote[k]
        receipt[-1] = ("get_stock_daily_range", str((code, day, quote["pre_close"], quote["pct_chg"])),
                       result.source, 1)
        sleep(max(0, 0.15 - (monotonic() - started)))


def align_beijing(frame, *, provider=None, receipt=None):
    """保留 source_adj_factor，按末日坐标向前换算，其他交易日的因子比值保持不变。"""
    if frame.duplicated(["ts_code", "trade_date"]).any():
        raise ValueError("日线缓存存在同股同日多行")
    out = frame.copy()
    index = out.index
    out = out.reset_index(drop=True)
    bj = out[out.ts_code.str.endswith(".BJ")].sort_values(["ts_code", "trade_date"])
    if bj.empty:
        return frame.copy()
    if not (np.isfinite(bj.adj_factor) & (bj.adj_factor > 0)
            & np.isfinite(bj.close) & (bj.close > 0)).all():
        raise ValueError("北交所因子或收盘缺失或非法")
    previous = bj.groupby("ts_code")[["trade_date", "close", "adj_factor"]].shift()
    changed = previous.close.notna() & bj.adj_factor.ne(previous.adj_factor)
    if receipt is None:
        receipt = []
    if changed.any() and provider is None:
        from tools.course_models import _init_tushare_provider
        from utils.network_env import without_standard_http_proxy
        with without_standard_http_proxy():
            _check_changes(out, bj, previous, changed, _init_tushare_provider(), receipt)
    elif changed.any():
        _check_changes(out, bj, previous, changed, provider, receipt)
    if "source_adj_factor" in out:
        out["source_adj_factor"] = out.source_adj_factor.fillna(out.adj_factor)
    out.index = index
    return out


def _check_changes(out, bj, previous, changed, provider, receipt):
    missing = changed & (bj.pre_close.isna() | bj.pct_chg.isna())
    _fill_quotes(bj, missing, provider, receipt)
    out.loc[bj.index[missing], ["pre_close", "pct_chg"]] = bj.loc[missing, ["pre_close", "pct_chg"]]
    implied = previous.close * previous.adj_factor / bj.adj_factor
    suspicious = changed & ((implied - bj.pre_close).abs() > 0.01)
    pairs = {}
    for i, row in bj[changed].iterrows():
        code = row.ts_code
        if (not isfinite(row.pct_chg) or not isfinite(row.pre_close) or row.pre_close <= 0
                or abs((row.close / row.pre_close - 1) * 100 - row.pct_chg) > 0.000051):
            raise ValueError(f"{code} {row.trade_date} 涨幅不支持昨收")
        if not suspicious.at[i]:
            continue
        if row.pre_close != previous.at[i, "close"]:
            raise ValueError(f"{code} {row.trade_date} 涉及除权，无法确认换算比例")
        pairs.setdefault(code, []).append((previous.at[i, "trade_date"], row.trade_date))
    if pairs:
        _align_pairs(out, bj, pairs, suspicious, previous, provider, receipt)


def _align_pairs(out, bj, pairs, suspicious, previous, provider, receipt):
    if "source_adj_factor" not in out:
        out["source_adj_factor"] = out.adj_factor
    else:
        out["source_adj_factor"] = out.source_adj_factor.fillna(out.adj_factor)
    for code, group in bj[bj.ts_code.isin(pairs)].groupby("ts_code"):
        started = monotonic()
        receipt.append(("adj_factor", str((code, pairs[code])), "source_failed", 1))
        try:
            values = _reference(provider, code, pairs[code])
        except Exception as exc:
            logger.error("北交所区间因子核验失败 %s %s %s", code, pairs[code], type(exc).__name__)
            raise
        receipt[-1] = ("adj_factor", str((code, pairs[code], values)), "tushare:adj_factor", 1)
        scale = Decimal(1)
        for i in reversed(group.index):
            value = Decimal(str(group.at[i, "adj_factor"]))
            adjusted = value * scale
            out.at[i, "adj_factor"] = positive_factor(adjusted)
            if suspicious.at[i]:
                scale = adjusted / Decimal(str(previous.at[i, "adj_factor"]))
        sleep(max(0, 0.15 - (monotonic() - started)))
