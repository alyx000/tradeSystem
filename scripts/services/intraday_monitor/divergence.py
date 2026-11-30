"""同一轮盘中采样的组合条件；不以其他规则的历史命中代替当前行情。"""
from datetime import time, timedelta
import math

from .guards import is_close_finalization_window, is_intraday_session, quote_is_fresh
from .rules import SHANGHAI_BREADTH_DIVERGENCE


PEERS = (("880003.TDX", "平均股价", 21.17), ("880823.TDX", "微盘股", 5580.56))
CONDITION = "上证指数 ≥ 3544.431，且平均股价 < 21.17 或微盘股 < 5580.56（后两者任一）"
INTERVAL = timedelta(minutes=3)


def applies(rule):
    return rule.rule_id == SHANGHAI_BREADTH_DIVERGENCE.rule_id


def evaluate(rule, quotes, now, seen):
    """返回三值结果、当轮有效证据和缺口；seen 只用于拒绝倒序/同刻冲突。"""
    legs = ((rule.code, rule.instrument_name, rule.threshold), *PEERS)
    evidence, gaps = {}, []
    if not rule.is_effective_on(now.date()) or not (is_intraday_session(now) or is_close_finalization_window(now)):
        return None, {}, ["行情收齐时已过检查时段"]
    for code, name, line in legs:
        quote = quotes.get(code) or {}
        fresh, reason, stamp = quote_is_fresh(quote, now)
        try:
            price = float(quote.get("price"))
        except (ValueError, TypeError, OverflowError):
            price = math.nan
        if (not fresh or not stamp or not timedelta(0) <= now - stamp <= INTERVAL
                or not is_intraday_session(stamp)
                or (now.time() >= time(15) and stamp.time() < time(15))
                or isinstance(quote.get("price"), bool) or not math.isfinite(price) or price <= 0
                or quote.get("_ambiguous")):
            gaps.append(f"{name}：{reason or '缺少本轮有效行情'}")
            continue
        tick = [stamp.isoformat(), price]
        prior = seen.get(code)
        if prior and (tick[0] < prior[0] or (tick[0] == prior[0] and tick[1] != prior[1])):
            gaps.append(f"{name}：倒序或同时间戳行情冲突")
            continue
        seen[code] = tick
        evidence[code] = dict(code=code, name=name, value=price, threshold=line,
                              quote_at=tick[0], source=quote["_source"])
    anchor = evidence.get(rule.code)
    if anchor and anchor["value"] < anchor["threshold"]:
        return False, evidence, gaps
    if all(c in evidence and evidence[c]["value"] >= line for c, _, line in PEERS):
        return False, evidence, gaps
    if not anchor:
        return None, evidence, gaps
    if any(evidence[c]["value"] < line for c, _, line in PEERS if c in evidence):
        return True, evidence, gaps
    return None, evidence, gaps
