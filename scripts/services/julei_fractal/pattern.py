"""与低位分型研究版一致。输入按 SSE 开放日升序，价格已统一复权。"""

from dataclasses import dataclass
from statistics import mean


@dataclass(frozen=True, slots=True)
class Bar:
    open: float
    high: float
    low: float
    close: float
    vol: float
    gain: float | None
    up: float | None


def pullback(tail):
    """先检查必要条件。缺少首阴证据时，不能越过它直接确认二阴。"""
    if any(b is None for b in tail):
        raise ValueError("突破或回踩行情缺失")
    return tail[0].close > tail[0].open and all(
        today.close < today.open and today.vol < prior.vol
        for prior, today in zip(tail, tail[1:])
    )


def evaluate(bars, leg):
    """返回锚点在输入中的位置。None 表示已排除，缺口单独抛出。"""
    if leg not in (1, 2) or len(bars) != 60 + leg:
        raise ValueError("缺少连续交易日")
    if not pullback(bars[59:]):
        return None
    # 只在最后一个缺口之后寻找完整形态。最后一根突破日为位置 59。
    start = 1 + max((k for k, b in enumerate(bars[:59]) if b is None), default=-1)
    if start > 47:
        raise ValueError("缺均量样本")
    end = bars[59]
    ma5, ma13 = (mean(b.vol for b in bars[60 - n : 60]) for n in (5, 13))
    if end.vol <= max(ma5, ma13):
        return None
    u = 59
    while u > start and bars[u - 1].close > bars[u - 1].open:
        u -= 1
    if u > 55:
        if u == start:
            raise ValueError("缺连阳样本")
        return None

    low = [b.low if b else None for b in bars[:60]]
    high = [b.high if b else None for b in bars[:60]]
    troughs = [
        i for i in range(start + 19, 59) if low[i] + 1e-9 < min(low[i - 1], low[i + 1])
    ]
    for j in reversed(range(len(troughs) - 2)):
        a, b, e = troughs[j : j + 3]
        if not (low[a] + 1e-9 < low[b] and low[b] + 1e-9 < low[e] and e <= 57):
            continue
        peak = max(high[a - 19 : a])
        if (
            low[a] > min(low[a - 19 : a]) + 1e-9
            or low[a] > 0.9 * peak + 1e-9
            or min(low[e + 1 :]) < low[e] - 1e-9
        ):
            continue
        x = max(range(a + 1, b), key=high.__getitem__)
        y = max(range(b + 1, e), key=high.__getitem__)
        if (
            high[x] <= max(high[x - 1], high[x + 1]) + 1e-9
            or high[y] <= max(high[y - 1], high[y + 1], high[x]) + 1e-9
            or end.close <= high[y] + 1e-9
            or any(q.close > high[y] + 1e-9 for q in bars[y + 1 : 59])
        ):
            continue
        run = bars[max(e, u) : 60]
        if any(d.up is None or d.gain is None for d in run):
            raise ValueError("连阳区间限价或涨幅缺失")
        if any(d.close >= d.up - 1e-9 or d.gain > 0.07 for d in run):
            continue
        pos = [q.vol for q in bars[a:60] if q.close > q.open]
        neg = [q.vol for q in bars[a:60] if q.close < q.open]
        if not neg or mean(pos) <= mean(neg):
            continue
        # 研究版先确定最近有效的三低两高，再判主样本五阳，不回退到更旧的形态。
        if len(run) < 5:
            return None
        return dict(
            pivots=[a, x, b, y, e],
            streak=len(run),
            vs5=end.vol / ma5,
            vs13=end.vol / ma13,
            vol_ratio=bars[-1].vol / bars[-2].vol,
            vs_break=bars[-1].vol / end.vol,
            vs_high=bars[-1].close / high[y] - 1,
        )
    if start:
        raise ValueError("前序行情不连续")
    return None
