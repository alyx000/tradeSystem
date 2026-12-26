"""课程实时行情限于目标分钟，保留首批有效报价和缺口。"""
from datetime import timedelta

from providers.base import DataResult
from services import course_model_scanner as scanner
from utils.realtime_quote import quote_datetime


def fetch_slot_quotes(provider, codes, cutoff, *, clock, wait_until):
    start = cutoff.replace(second=0, microsecond=0)
    end = start + timedelta(minutes=1)
    if not cutoff <= clock() < end:
        return DataResult(None, "sina", error="已错过采样分钟")
    result = provider.get_realtime_quotes(codes)
    if not result.success or not result.data:
        return result
    received = clock()
    if not cutoff <= received < end:
        return DataResult(None, result.source, error="报价返回时已错过采样分钟")
    # 保留首批重复行，交给原扫描器隔离。仅按代码重查缺行或未更新的报价。
    rows = result.data
    indexed = scanner._quotes_by_code(rows, start.date().isoformat(), kind="live")
    seen, stale = set(), {}
    for position, row in enumerate(rows):
        code = scanner._norm_ts_code(row.get("ts_code") or row.get("code"))
        seen.update((code, scanner._norm_ts_code(row.get("code"))))
        stamp = quote_datetime(row)
        if not stamp or not start <= stamp <= received:
            row["quote_time"] = ""
            if code in indexed and (not stamp or stamp < start):
                stale[code] = position
    pending = sorted((set(codes) - seen) | (stale.keys() & set(codes)))
    if not pending or received >= end - timedelta(seconds=12):
        return result
    wait_until(start + timedelta(seconds=18))
    if not cutoff <= clock() < end - timedelta(seconds=12):
        return result
    try:
        retry = provider.get_realtime_quotes(pending)
    except Exception:
        return result
    now = clock()
    if not retry.success or retry.source != result.source or not cutoff <= now < end:
        return result
    fresh = scanner._quotes_by_code(retry.data, start.date().isoformat(), kind="live")
    for code in pending:
        row = fresh.get(code)
        stamp = quote_datetime(row) if row else None
        if stamp and start <= stamp <= now:
            if code in stale:
                rows[stale[code]] = row
            else:
                rows.append(row)
    return result
