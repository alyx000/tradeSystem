"""冲突时核验另一份完整日线。禁用错票、错日、不完整窗口和异常因子跳变。"""
from datetime import date
import re

from .adj_factor_evidence import positive_factor
from utils.qfq import OHLC_PRICE_KEYS


def _index(rows, code, start, end, *, factors):
    out = {}
    for row in rows:
        raw = row["trade_date"]
        if not re.fullmatch(r"[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}", raw):
            raise ValueError("日期格式错误")
        day = date.fromisoformat(raw).isoformat()
        if row["ts_code"] != code or not start <= day <= end:
            raise ValueError("复核来源股票或日期不符")
        prices = tuple(positive_factor(row[k]) for k in OHLC_PRICE_KEYS)
        op, close, high, low = prices
        if not low <= min(op, close) <= max(op, close) <= high:
            raise ValueError("复核日线价格越界")
        item = (prices, positive_factor(row["adj_factor"]) if factors else None)
        if out.setdefault(day, item) != item:
            raise ValueError("复核来源同日值冲突")
    return out


def verified_reference(provider, code, start, end, bars):
    """按交易日逐根绑定原始开高低收。只返回双方均有交易的完整、唯一序列。"""
    if provider._normalize_stock_concept_code(code) != code:
        raise ValueError("复核证券身份异常")
    daily = _index(bars, code, start, end, factors=False)
    if not daily:
        raise ValueError("缺少原始日线")
    refs = provider._query_records(
        "stk_factor_pro", ts_code=code, start_date=start.replace("-", ""),
        end_date=end.replace("-", ""), fields="ts_code,trade_date,open,high,low,close,adj_factor",
    )
    indexed = _index(refs, code, start, end, factors=True)
    if daily.keys() != indexed.keys() or any(daily[d][0] != indexed[d][0] for d in daily):
        raise ValueError("两份日线日期或价格不一致")
    factors = {day: indexed[day][1] for day in sorted(indexed)}
    # 允许小数位的版本差异，不能引入与除权参考昨收明显矛盾的跳变。
    previous = None
    for row in sorted(bars, key=lambda r: r["trade_date"]):
        day = date.fromisoformat(row["trade_date"]).isoformat()
        if previous is not None:
            last, factor = previous
            expected = last * (factor / factors[day])
            pre_close = positive_factor(row["pre_close"])
            if abs(expected - pre_close) > max(0.01, pre_close * 0.001):
                raise ValueError("复核因子变化与参考昨收不符")
        previous = daily[day][0][1], factors[day]
    return factors


def confirmed_cash_ex_date(provider, code, day, as_of, bars, ref, archived, candidates):
    """停牌跨纯现金除息时，只核验候选中可由实施公告和原始昨收精确复算的值。"""
    from decimal import Decimal, ROUND_HALF_UP
    from .adj_factor_evidence import interface_factors

    days = list(ref)
    i = days.index(day)
    if not 0 < i < len(days) - 1 or ref[day] not in candidates:
        return None
    prev, following = days[i - 1], days[i + 1]
    if archived != ref[prev] or ref[day] != ref[following] or ref[day] <= archived:
        return None
    values, source = interface_factors(prev, as_of)
    if values.get(code) != archived:
        return None
    rows = provider._query_records(
        "dividend", ts_code=code,
        fields="ts_code,imp_ann_date,div_proc,cash_div_tax,stk_div,stk_bo_rate,stk_co_rate,ex_date,record_date",
    )
    events = []
    for row in rows:
        if row["ts_code"] != code:
            return None
        if row.get("div_proc") != "实施":
            continue
        ex = date.fromisoformat(row["ex_date"]).isoformat()
        if prev < ex <= day:
            events.append(row)
    if len(events) != 1:
        return None
    event = events[0]
    ex = date.fromisoformat(event["ex_date"]).isoformat()
    announced = date.fromisoformat(event["imp_ann_date"]).isoformat()
    record = date.fromisoformat(event["record_date"]).isoformat()
    if not announced <= record < ex < day or not prev <= record or event.get("stk_div") != 0:
        return None
    if any(event.get(k) not in (None, 0) for k in ("stk_bo_rate", "stk_co_rate")):
        return None
    original = Decimal(str(bars[i - 1]["close"]))
    base = Decimal(str(bars[i]["pre_close"]))
    cash = Decimal(str(positive_factor(event["cash_div_tax"])))
    if original - cash != base:
        return None
    computed = (Decimal(str(archived)) * original / base).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    if computed != Decimal(str(ref[day])):
        return None
    return f"停牌跨除息 {ex}，每股现金 {cash}，前收 {original}，除息昨收 {base}，除息前因子 {archived}（{source}）"
