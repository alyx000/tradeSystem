"""同批十五分钟成交额拆为互不重叠的前十分钟、末五分钟。"""
from collections import defaultdict
from datetime import datetime

from .core import MAX_DELAY, MIN_DELAY, event_id, meets_growth, money, windows_at
from .rules import INDEX_NAMES


IDENTITY = ("code", "trade_date", "previous_trade_date", "window_end", "source", "amount_unit",
            "rule_id", "threshold_pct", "captured_at")


def attach_volume_splits(evaluations):
    """绑定本次取数的原值；未命中的另一周期也可以为已命中事件提供证据。"""
    batches = defaultdict(dict)
    for event in evaluations:
        if event["period_minutes"] in (5, 15):
            key = tuple(event[k] for k in IDENTITY)
            batches[key][event["period_minutes"]] = event
    for pair in batches.values():
        fifteen = pair.get(15)
        if fifteen is None or fifteen["source"] != "eastmoney:index_5min":
            continue
        tail = fifteen.get("last_5m_amounts")
        five = pair.get(5)
        if five is not None:
            checked_tail = {"current": five["current_amount"], "previous": five["previous_amount"]}
            if tail is not None and any(money(tail[k]) != money(checked_tail[k]) for k in checked_tail):
                continue
            tail = checked_tail
        if tail is None:
            continue
        evidence = {k: fifteen[k] for k in IDENTITY}
        evidence.update(current_15m=fifteen["current_amount"], previous_15m=fifteen["previous_amount"],
                        current_5m=tail["current"], previous_5m=tail["previous"],
                        uses_stored_amounts=any(e.get("data_origin") for e in pair.values()))
        for event in pair.values():
            event["volume_split"] = evidence


def _verified(event):
    try:
        data = event["volume_split"]
        period = event["period_minutes"]
        end = datetime.fromisoformat(event["window_end"])
        taken = datetime.fromisoformat(event["captured_at"])
        if (period not in (5, 15) or any(data[k] != event[k] for k in IDENTITY)
                or event["source"] != "eastmoney:index_5min" or event["amount_unit"] != "CNY"
                or event["name"] != INDEX_NAMES[event["code"]]
                or event["trade_date"] != end.date().isoformat()
                or not end + MIN_DELAY <= taken <= end + MAX_DELAY
                or (15, end) not in windows_at(taken, periods=(15,))):
            return None
        total, base = money(data["current_15m"]), money(data["previous_15m"])
        tail, tail_base = money(data["current_5m"]), money(data["previous_5m"])
        current, previous = (total, base) if period == 15 else (tail, tail_base)
        if (current != money(event["current_amount"]) or previous != money(event["previous_amount"])
                or tail > total or not 0 < tail_base < base):
            return None
        head, head_base = total - tail, base - tail_base
        threshold = event["threshold_pct"]
        different = meets_growth(head, head_base, threshold) != meets_growth(tail, tail_base, threshold)
        return different, (head / head_base - 1) * 100, (tail / tail_base - 1) * 100
    except (ValueError, TypeError, KeyError, OverflowError):
        return None


def split_lines(events):
    """每个共同窗末只展示一行，优先列出前后两段达标状态不同的指数。"""
    windows = defaultdict(dict)
    archived = set()
    amounts = {event["event_id"]: (money(event["current_amount"]), money(event["previous_amount"]))
               for event in events}
    for event in events:
        split = _verified(event)
        if split is not None:
            # 同窗失败重发可能混有另一批已核验的周期，不能让附注与该批待发原值相矛盾。
            other_period = 15 if event["period_minutes"] == 5 else 5
            end = datetime.fromisoformat(event["window_end"])
            other = amounts.get(event_id(event["code"], other_period, end, event["rule_id"]))
            evidence = event["volume_split"]
            if other is not None and other != (money(evidence[f"current_{other_period}m"]),
                                               money(evidence[f"previous_{other_period}m"])):
                continue
            window = windows[event["window_end"]]
            name = event["name"]
            if name in window and window[name] != split:
                window[name] = None  # 待发来自多次尝试时，冲突的分段说明单独降级。
            else:
                window[name] = split
            if evidence.get("uses_stored_amounts") is True:
                archived.add((event["window_end"], name))
    for stamp, observations in sorted(windows.items()):
        entries = [(name, split) for name, split in observations.items() if split is not None]
        if not entries:
            continue
        entries.sort(key=lambda entry: (entry[1][0], abs(entry[1][2] - entry[1][1])), reverse=True)
        summary = "，".join(f"{name} {head:+.1f}% → {tail:+.1f}%" for name, (_, head, tail) in entries[:2])
        prefix = f"{datetime.fromisoformat(stamp):%H:%M} " if len(windows) > 1 else ""
        scope = f"（列2/{len(entries)}项）" if len(entries) > 2 else ""
        origin = " · 含同源存档金额" if any((stamp, name) in archived for name, _ in entries[:2]) else ""
        yield f"{prefix}前10分 → 末5分 · {summary}{scope}{origin}"
