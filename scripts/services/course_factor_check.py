"""仅供课程单日事后扫描核验相对复权价格，不修订历史绝对因子。"""
from __future__ import annotations

from datetime import date, datetime
import hashlib
import json
import re
from zoneinfo import ZoneInfo

from providers.adj_factor_evidence import positive_factor
from utils.qfq import OHLC_PRICE_KEYS, apply_qfq


def _day(row, code):
    raw = row["trade_date"]
    if row["ts_code"] != code or not re.fullmatch(r"[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}", raw):
        raise ValueError("证券或日期不符")
    return date.fromisoformat(raw).isoformat()


def _unique(rows, code, days):
    indexed = {_day(row, code): row for row in rows}
    if len(indexed) != len(rows) or set(indexed) != days:
        raise ValueError("行情重复或未覆盖全部开放日")
    return indexed


def verify_flat_window(provider, code, start, end, daily, error, *, calendar_loader, day_evidence):
    """只接受全窗唯一的恒定候选，且逐日价格、昨收、逐冲突日历史凭证均能复验。"""
    match = re.fullmatch(
        rf"adj_factor 同日记录冲突: {re.escape(code)} (\d{{4}}-\d{{2}}-\d{{2}})，同日证据与所有区间值均不一致",
        error or "",
    )
    zone = ZoneInfo("Asia/Shanghai")
    if not match or end >= datetime.now(zone).date().isoformat():
        raise ValueError("不适用历史同日冲突核验")
    calendar = calendar_loader(provider, set(range(int(start[:4]), int(end[:4]) + 1)))
    days = {d for d, opened in calendar.items() if start <= d <= end and opened}
    bars = _unique(daily, code, days)
    if end not in days or len(days) < 3:
        raise ValueError("末日或区间不完整")

    params = dict(ts_code=code, start_date=start.replace("-", ""), end_date=end.replace("-", ""))
    choices = {day: set() for day in days}
    for row in provider._query_records("adj_factor", **params):
        choices[_day(row, code)].add(positive_factor(row["adj_factor"]))
    if len(choices[end]) != 1 or len(choices[min(days)]) != 1:
        raise ValueError("首尾因子不唯一")
    anchor = next(iter(choices[end]))
    if not all(anchor in values for values in choices.values()):
        raise ValueError("缺因子或存在复权比例变化")
    conflicts = sorted(day for day in days if len(choices[day]) > 1)
    if match[1] not in conflicts:
        raise ValueError("未能复现原冲突")

    fields = "ts_code,trade_date,adj_factor,open,high,low,close,open_qfq,high_qfq,low_qfq,close_qfq,pre_close"
    reference = _unique(provider._query_records("stk_factor", fields=fields, **params), code, days)
    if positive_factor(reference[end]["adj_factor"]) != anchor:
        raise ValueError("末日因子与技术指标接口不一致")
    evidence = []
    for day in conflicts:
        local, source = day_evidence.for_stock(provider, day, end, code)
        if local in choices[day] or positive_factor(reference[day]["adj_factor"]) != local:
            raise ValueError(f"{day} 冲突日证据不一致")
        evidence.append(dict(trade_date=day, candidates=sorted(choices[day]),
                             archived_factor=local, source=source))

    ordered = sorted(days)
    factors = [dict(trade_date=d, adj_factor=anchor) for d in ordered]
    adjusted = apply_qfq([bars[d] for d in ordered], factors, keys=OHLC_PRICE_KEYS)
    if not adjusted:
        raise ValueError("前复权计算失败")
    previous = None
    for day, bar in zip(ordered, adjusted):
        ref = reference[day]
        positive_factor(ref["adj_factor"])
        pre = positive_factor(bars[day]["pre_close"])
        if pre != positive_factor(ref["pre_close"]) or (previous is not None and previous != pre):
            raise ValueError(f"{day} 昨收不连续")
        for key in OHLC_PRICE_KEYS:
            if not (positive_factor(bars[day][key]) == positive_factor(ref[key])
                    == bar[key] == positive_factor(ref[key + "_qfq"])):
                raise ValueError(f"{day} {key} 前复权核对失败")
        if not (bar["low"] <= min(bar["open"], bar["close"])
                <= max(bar["open"], bar["close"]) <= bar["high"]):
            raise ValueError(f"{day} 开收盘价超出高低价范围")
        previous = bar["close"]

    return factors, {
        "method": "tushare:daily+adj_factor+stk_factor/flat_qfq_v1",
        "verified_at": datetime.now(zone).isoformat(), "start": ordered[0], "end": end,
        "days": len(days), "relative_multiplier": 1, "anchor": anchor, "conflicts": evidence,
        "reference_sha256": hashlib.sha256(json.dumps(reference, sort_keys=True, allow_nan=False).encode()).hexdigest(),
    }
