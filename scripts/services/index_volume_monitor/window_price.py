"""成交额观察窗内，原生五分钟 K 线首开至末收的指数涨跌幅。"""
from datetime import datetime, timedelta
from decimal import Decimal

from .core import MAX_DELAY, MIN_DELAY, money, windows_at, verified_feed
from .rules import INDEX_NAMES

OHLC = ("open", "high", "low", "close")
BAD_EVIDENCE = (AttributeError, KeyError, TypeError, ValueError, OverflowError)


def _prices(row):
    prices = {field: money(row.get(field)) for field in OHLC}
    if not (0 < prices["low"] <= min(prices["open"], prices["close"])
            <= max(prices["open"], prices["close"]) <= prices["high"]):
        raise ValueError("OHLC 价格范围无效")
    return prices


def _stamps(end, period):
    return [(end - timedelta(minutes=offset)).strftime("%Y-%m-%d %H:%M")
            for offset in reversed(range(0, period, 5))]


def _take_bar(stamp, live, item, request_at, received_at):
    label = stamp[11:]
    conflict = item.get("conflicts", {}).get(label)
    if conflict is not None and datetime.fromisoformat(conflict["captured_at"]) <= request_at:
        raise ValueError(f"{stamp} 同源归档有冲突")
    saved = item.get("bars", {}).get(label)
    if saved is not None:
        taken = datetime.fromisoformat(saved["captured_at"])
        closed = datetime.fromisoformat(stamp).replace(tzinfo=request_at.tzinfo)
        if not closed <= taken <= request_at:
            saved = None
    if live is not None and saved is not None:
        if money(live["amount"]) != money(saved["amount"]):
            raise ValueError(f"{stamp} 本次行情与归档金额不一致")
        if any(field in live for field in OHLC) and _prices(live) != _prices(saved):
            raise ValueError(f"{stamp} 本次行情与归档价格不一致")
    if live is not None and any(field in live for field in OHLC):
        row, origin, captured = live, "live", received_at.isoformat()
    elif saved is not None:
        row, origin, captured = saved, "archive", saved["captured_at"]
    else:
        raise ValueError(f"{stamp} 缺少当时可用的五分钟价格")
    return {"trade_time": stamp, "origin": origin, "captured_at": captured, "amount": row["amount"],
            **{field: str(value) for field, value in _prices(row).items()}}


def _change(event, block):
    end = datetime.fromisoformat(event["window_end"])
    request_at = datetime.fromisoformat(event["captured_at"])
    received_at = datetime.fromisoformat(block["observed_at"])
    period = event["period_minutes"]
    if (type(period) is not int or period not in (5, 15, 30)
            or end.utcoffset() != timedelta(hours=8)
            or (period, end) not in windows_at(end + MIN_DELAY, periods=(period,))
            or event["trade_date"] != end.date().isoformat() or event["end_time"] != end.strftime("%H:%M")
            or event["start_time"] != (end - timedelta(minutes=period)).strftime("%H:%M")
            or not end + MIN_DELAY <= request_at <= received_at <= end + MAX_DELAY
            or not verified_feed(event) or block["source"] != event["source"] or event["amount_unit"] != "CNY"
            or block["code"] != event["code"] or INDEX_NAMES[event["code"]] != event["name"]):
        raise ValueError("指数价格来源或窗口不符")
    bars = block["bars"]
    stamps = _stamps(end, period)
    if not isinstance(bars, list) or [bar["trade_time"] for bar in bars] != stamps:
        raise ValueError("五分钟价格原值未覆盖完整窗口")
    for stamp, bar in zip(stamps, bars):
        taken = datetime.fromisoformat(bar["captured_at"])
        closed = datetime.fromisoformat(stamp).replace(tzinfo=end.tzinfo)
        if bar["origin"] == "live":
            valid = taken == received_at
        else:
            valid = (bar["origin"] == "archive" and "kline_endpoint" not in event
                     and closed <= taken <= request_at)
        if not valid:
            raise ValueError("五分钟价格取得时刻或来源不符")
        _prices(bar)
    if sum(money(bar["amount"]) for bar in bars) != money(event["current_amount"]):
        raise ValueError("价格与成交额的窗口原值不一致")
    return (money(bars[-1]["close"]) / money(bars[0]["open"]) - Decimal(1)) * 100


def window_price(event, live_rows, day_archive, received_at):
    """日档已由取数方校验哈希/日期/来源；只接受请求开始时已知的归档根。"""
    try:
        end = datetime.fromisoformat(event["window_end"])
        stamps = _stamps(end, event["period_minutes"])
        item = day_archive.get("indices", {}).get(event["code"], {})
        if item and item.get("name") != event["name"]:
            item = {}
        live = {}
        for row in live_rows or ():
            stamp = row["trade_time"]
            if stamp in stamps:
                if (stamp in live or row["ts_code"] != event["code"] or row["period_minutes"] != 5
                        or row["amount_unit"] != "CNY"):
                    raise ValueError("五分钟价格身份或时刻不符")
                live[stamp] = row
        request_at = datetime.fromisoformat(event["captured_at"])
        block = {"status": "complete", "code": event["code"], "source": event["source"],
                 "observed_at": received_at.isoformat(),
                 "bars": [_take_bar(stamp, live.get(stamp), item, request_at, received_at) for stamp in stamps]}
        block["change_pct"] = str(_change(event, block))
        return block
    except BAD_EVIDENCE as exc:
        reason = str(exc) if isinstance(exc, ValueError) else "价格原值或采集时间不完整"
        return {"status": "unavailable", "reason": reason}


def verified_window_change(event):
    """渲染时从逐根原值重算；旧待发和无效可选证据均保留原成交额提醒。"""
    try:
        block = event["window_price"]
        if block["status"] == "complete":
            value = _change(event, block)
            if str(value) == block["change_pct"]:
                return value
    except BAD_EVIDENCE:
        pass
    return None
