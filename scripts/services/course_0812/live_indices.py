"""只读查询缺失的东方财富五分钟线。原监控档案与送达账本保持不变。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from providers.eastmoney_provider import EastmoneyProvider
from services.board_break_intraday import data
from services.index_volume_monitor.bar_archive import EASTMONEY, ENDS, _extract


def supplement(items, codes, end, clock):
    """仅填同日缺根，公共区间量价不一致时标记冲突。每个缺档指数最多请求一次。"""
    day = end.date().isoformat()
    cutoff = end.strftime("%H:%M")
    needed = {t for t in ENDS if t <= cutoff}
    deadline = end + timedelta(seconds=data.LIVE_COLLECTION_GRACE_SECONDS)
    combined, receipts = dict(items), {}
    missing = []
    for code in codes:
        if code not in items:
            missing.append(code)
            continue
        item = items[code]
        if not (
            isinstance(item, dict)
            and item.get("name") == EASTMONEY.names[code]
            and isinstance(item.get("bars"), dict)
            and isinstance(item.get("conflicts"), dict)
        ):
            continue
        if needed.difference(item["bars"], item["conflicts"]):
            missing.append(code)
    if not missing:
        return combined, receipts

    def fetch(code):
        start = clock()
        if not end + timedelta(seconds=6) <= start < deadline:
            return code, None, None
        receipt = {"source": EASTMONEY.source, "requested_at": start.isoformat(), "status": "source_failed"}
        try:
            provider = EastmoneyProvider({})
            if not provider.initialize():
                raise ValueError
            result = provider.get_index_intraday_bars(code, day, day, period_minutes=5, max_attempts=1)
            received = clock()
            receipt["captured_at"] = received.isoformat()
            if (
                not start <= received < deadline
                or not result.success
                or result.source != EASTMONEY.source
                or not isinstance(result.data, list)
                or not result.data
                or any(not b["trade_time"].startswith(day + " ") for b in result.data)
            ):
                raise ValueError
            bars = _extract(result.data, code, day, cutoff, EASTMONEY)
            if not bars:
                raise ValueError
            receipt["sha256"] = data.digest(bars)
            return code, bars, receipt
        except Exception as exc:  # noqa: BLE001 - 单指数独立降级，不记录外部链接和请求内容。
            receipt["error_type"] = type(exc).__name__
            return code, None, receipt

    with ThreadPoolExecutor(max_workers=4) as pool:
        for code, bars, receipt in pool.map(fetch, missing):
            if receipt:
                receipts[code] = receipt
            if not bars:
                continue
            old = items.get(code, {})
            merged, conflicts = dict(old.get("bars", {})), dict(old.get("conflicts", {}))
            filled = []
            for t, row in bars.items():
                if t in conflicts:
                    continue
                if t not in merged:
                    merged[t] = dict(row, captured_at=receipt["captured_at"])
                    filled.append(t)
                elif not isinstance(merged[t], dict) or any(
                    merged[t].get(k) != row[k] for k in EASTMONEY.fields
                ):
                    conflicts[t] = row
            receipt["filled"] = sorted(filled)
            receipt["status"] = (
                "partial" if needed - merged.keys() or needed & conflicts.keys() else "complete"
            )
            combined[code] = {"name": EASTMONEY.names[code], "bars": merged, "conflicts": conflicts}
    return combined, receipts


def revised(earlier, current):
    """仅比较曾核实的共同价格和成交额，读取时间改变不属于行情修订。"""
    if earlier["pre_close"] != current["pre_close"]:
        return True
    a, b = earlier.get("bars", {}), current.get("bars", {})
    return any(
        a[t][field] != b[t][field]
        for t in a.keys() & b.keys()
        for field in ("open", "high", "low", "close", "amount")
    )
