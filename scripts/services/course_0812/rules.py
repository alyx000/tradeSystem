"""仅计算已核验的同日闭合行情。首次越线、回落和再越线必须分属不同分钟。"""

from datetime import datetime
from decimal import Decimal
from statistics import mean

from services.board_break_intraday.data import number


def price(value):
    return Decimal(str(number(value, positive=True)))


def break_day(close, pre_close, up, down):
    if up and price(close) <= price(pre_close) or down and price(close) >= price(pre_close):
        return "invalid"
    if up:
        return "resealed"
    if price(close) > price(pre_close) * Decimal("1.06"):
        return "above"
    return "limit_down" if down else "eligible"


def pct(value, reference):
    return float(round((price(value) / price(reference) - 1) * 100, 4))


def path(rows, pre_close, *, opening_auction=None):
    """开盘跳空单列。分钟价格均以当日参考昨收为分母，分时均价按当日累计元/股。"""
    line = price(pre_close) * Decimal("1.06")
    traded = [r for r in rows if r["vol"] > 0]
    if not traded:
        raise ValueError("无真实成交")
    facts = []
    # 独立竞价成交仅计入累计量额和开盘判断，不参与分钟越线、阶段比较或分钟计数。
    opening_print = opening_auction or rows[0]
    volume = Decimal(str(opening_auction["vol"])) if opening_auction else Decimal(0)
    amount = Decimal(str(opening_auction["amount"])) if opening_auction else Decimal(0)
    unreliable = []
    for r in traded:
        shares, yuan = Decimal(str(r["vol"])), Decimal(str(r["amount"]))
        # 容许一分钱的分桶/取整差。异常起累计均价留空，绝不删掉该分钟后拼接。
        tick = Decimal("0.01")
        if not price(r["low"]) - tick <= yuan / shares <= price(r["high"]) + tick:
            unreliable.append(r["time"][11:16])
        volume += shares
        amount += yuan
        avg = amount / volume
        close = price(r["close"])
        facts.append(
            {
                "at": r["time"][11:16],
                "high_pct": pct(r["high"], pre_close),
                "close_pct": pct(close, pre_close),
                "vol": r["vol"],
                "vwap": None if unreliable else float(round(avg, 4)),
                "vs_vwap": None if unreliable else (close > avg) - (close < avg),
            }
        )
    first = next((i for i, b in enumerate(traded) if price(b["high"]) > line), None)
    pull = next(
        (i for i, b in enumerate(traded) if first is not None and i > first and price(b["close"]) <= line),
        None,
    )
    again = next(
        (i for i, b in enumerate(traded) if pull is not None and i > pull and price(b["high"]) > line),
        None,
    )
    half = [b for b in facts if b["at"] <= "10:00"]
    opening = None
    if rows[-1]["time"][11:16] >= "10:00" and half:
        opening = {"high_pct": max(r["high_pct"] for r in half), "last_trade": half[-1]}
    expanded = contracted = reexpanded = avg_vol = held = recovered = None
    if first:
        gap = datetime.fromisoformat(traded[first]["time"]) - datetime.fromisoformat(
            traded[first - 1]["time"]
        )
        if gap.total_seconds() == 60:
            expanded = traded[first]["vol"] > traded[first - 1]["vol"]
    if pull is not None:
        # 回落阶段包含首次越线后至再越线前的成交分钟，未再越线时仅作动态观察。
        avg_vol = mean(r["vol"] for r in traded[first + 1 : again])
        contracted = avg_vol < traded[first]["vol"]
        if again is not None:
            reexpanded = traded[again]["vol"] > avg_vol
        phase = facts[first + 1 : again + 1 if again is not None else None]
        if all(b["vs_vwap"] is not None for b in phase):
            below = next((i for i, b in enumerate(phase) if b["vs_vwap"] < 0), None)
            held = below is None
            if not held:
                recovered = next((r["at"] for r in phase[below + 1 :] if r["vs_vwap"] > 0), None)
    return {
        "pre_close": pre_close,
        "line": float(line),
        "minutes": len(rows),
        "traded_minutes": len(traded),
        **({"opening_auction": opening_auction} if opening_auction else {}),
        "open_above": price(opening_print["open"]) > line if opening_print["vol"] > 0 else None,
        "first": facts[first] if first is not None else None,
        "pullback": facts[pull] if pull is not None else None,
        "recross": facts[again] if again is not None else None,
        "intrabar_uncertain": first is not None
        and price(traded[first]["low"]) <= line
        and price(traded[first]["close"]) <= line,
        "first_expanded": expanded,
        "contracted": contracted,
        "reexpanded": reexpanded,
        "pullback_mean_vol": round(avg_vol, 2) if avg_vol is not None else None,
        "held_vwap": held,
        "vwap_gaps": unreliable,
        "reclaimed_at": recovered,
        "first_half_hour": opening,
        "last": facts[-1],
    }


def leaders(rows):
    """正涨幅前两席，第二名同值全部保留。"""
    ranked = sorted(
        (v for v in rows if v["change_pct"] > 0),
        key=lambda v: (-v["change_pct"], v["name"]),
    )
    return [v for i, v in enumerate(ranked) if i < 2 or v["change_pct"] == ranked[1]["change_pct"]]
