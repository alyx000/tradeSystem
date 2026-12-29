"""四指数成交额：只在同一节点的一份分钟响应内重建两日已闭合的同窗。"""
from datetime import datetime, timedelta
from decimal import Decimal
import math


MINUTE_ZERO_SENTINEL = 2.0 ** -127  # pytdx.helper.get_volume(0)


def values(row, *, closing_auction=False):
    fields = {k: row.get(k) for k in ("open", "high", "low", "close", "amount")}
    if any(type(v) not in (int, float) or not math.isfinite(v) or v < 0.01
           for k, v in fields.items() if k != "amount"):
        raise ValueError("bad_value")
    amount = fields["amount"]
    if closing_auction and amount == row.get("vol") == MINUTE_ZERO_SENTINEL:
        fields["amount"] = 0
    elif type(amount) not in (int, float) or not math.isfinite(amount) or amount < 0.01:
        raise ValueError("bad_value")
    if not (fields["low"] <= min(fields["open"], fields["close"])
            <= max(fields["open"], fields["close"]) <= fields["high"]):
        raise ValueError("bad_ohlc")
    fields["amount"] = str(fields["amount"])
    return fields


def timestamp(row, code, market):
    if (not isinstance(row, dict) or row.get("code", code[:6]) != code[:6]
            or type(row.get("market", market)) is not int or row.get("market", market) != market):
        raise ValueError("wrong_identity")
    stamp = row.get("datetime")
    try:
        if not isinstance(stamp, str) or datetime.strptime(stamp, "%Y-%m-%d %H:%M").strftime("%Y-%m-%d %H:%M") != stamp:
            raise ValueError
    except ValueError:
        raise ValueError("malformed_time") from None
    return stamp


def minute_blocks(bars, code, market, previous, today, cutoff, width):
    # 由交易时段网格生成闭合标签。11:30 的下一段从 13:01 开始。
    # 只选请求的连续分钟，不把午间占位、未闭合分钟或窗口之外的行计入金额。
    labels = []
    for day in (previous, today):
        end = datetime.fromisoformat(f"{day} {cutoff}")
        labels.extend((end - timedelta(minutes=i)).strftime("%Y-%m-%d %H:%M")
                      for i in reversed(range(width)))
    wanted = set(labels)
    selected = {}
    for row in bars:
        stamp = timestamp(row, code, market)
        if stamp not in wanted:
            continue
        if stamp in selected:
            raise ValueError("duplicate_time")
        selected[stamp] = values(row, closing_auction=stamp.endswith(" 14:59"))
    if any(t not in selected for t in labels[width-5:width] + labels[-5:]):
        raise ValueError("missing_minutes")
    if list(selected) != [t for t in labels if t in selected]:
        raise ValueError("out_of_order")
    result = []
    for i in range(0, len(labels), 5):
        stamps = labels[i:i+5]
        if not all(t in selected for t in stamps):
            continue
        group = [selected[t] for t in stamps]
        result.append(dict(ts_code=code, trade_time=stamps[-1], period_minutes=5, amount_unit="CNY",
                           amount=str(sum(Decimal(r["amount"]) for r in group)),
                           open=group[0]["open"], high=max(r["high"] for r in group),
                           low=min(r["low"] for r in group), close=group[-1]["close"]))
    return result
