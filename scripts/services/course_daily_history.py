"""0811 和 0823 共用的盘后日线校验。仅允许核实长窗缺少的最后一根。"""

from datetime import date
from time import monotonic

from services.board_break_intraday.data import number
from services.course_core_minutes import _daily_rows
from utils.qfq import OHLC_PRICE_KEYS

FIELDS = (*OHLC_PRICE_KEYS, "vol", "adj_factor")


def prices(tp, day, codes, *, deadline=None):
    # 日线整表最多需要 30 秒，剩余预算不足时不再启动。
    if deadline is not None and deadline - monotonic() < 30:
        raise TimeoutError
    bars = _daily_rows(
        tp.get_market_daily_quotes(day), "tushare:daily", day, codes, (*OHLC_PRICE_KEYS, "vol", "pre_close")
    )
    if deadline is not None and monotonic() >= deadline:
        raise TimeoutError
    response = tp.get_adj_factor(day) if deadline is None else tp.get_adj_factor(day, deadline=deadline)
    factors = _daily_rows(response, "tushare:adj_factor", day, codes, ("adj_factor",))
    if deadline is not None and monotonic() >= deadline:
        raise TimeoutError
    return {
        c: {**b, "adj_factor": factors[c]["adj_factor"]}
        for c, b in bars.items()
        if c in factors and b["low"] <= min(b["open"], b["close"]) <= max(b["open"], b["close"]) <= b["high"]
    }


def history_rows(tp, code, days, *, timeout, snapshots=None, universe=None, deadline=None, gaps=None):
    """不使用异日替代数据。已有末日行（包括坏行）由原校验处理，绝不覆盖。"""
    if deadline is not None:
        timeout = min(timeout, deadline - monotonic())
        if timeout <= 0:
            raise TimeoutError
    rows = tp._query_records(
        "stk_factor_pro", ts_code=code,
        fields="ts_code,trade_date,adj_factor,open,high,low,close,vol",
        start_date=days[0].replace("-", ""), end_date=days[-1].replace("-", ""),
        _request_timeout=timeout,
    )
    if deadline is not None and monotonic() >= deadline:
        raise TimeoutError
    if not rows or snapshots is None or len(days) < 2:
        return rows, False
    prev, end = days[-2:]
    overlap = []
    for row in rows:
        d = date.fromisoformat(row["trade_date"]).isoformat()
        if d == end:
            return rows, False
        if d == prev:
            overlap.append(row)
    if not overlap:
        return rows, False
    # 0823 按需读取整批的两日截面，0811 直接复用梯量计算已核实的截面。
    for day in (prev, end):
        if universe is not None and day not in snapshots:
            try:
                snapshots[day] = prices(tp, day, universe, deadline=deadline)
            except Exception as exc:  # noqa: BLE001 - 同日截面只查一次，不转发原始错误。
                snapshots[day] = {}
                if gaps is not None:
                    reason = "剩余时间不足" if isinstance(exc, TimeoutError) else "来源异常"
                    gaps.append(f"{day} 末日核验 daily / adj_factor {reason}")
        if code not in snapshots.get(day, {}):
            return rows, False
    before = snapshots.get(prev, {}).get(code)
    today = snapshots.get(end, {}).get(code)
    for day, item in ((prev, before), (end, today)):
        if (not item or item.get("code") != code or item.get("ts_code", code) != code
                or item.get("trade_date") != day):
            return rows, False
        try:
            values = {k: number(item.get(k), positive=True) for k in FIELDS}
        except ValueError:
            return rows, False
        if not (values["low"] <= min(values["open"], values["close"])
                <= max(values["open"], values["close"]) <= values["high"]):
            return rows, False
    if any(row["ts_code"] != code or any(
        number(row[k], positive=True) != before[k] for k in FIELDS
    ) for row in overlap):
        return rows, False
    # 除权、昨收口径或复权因子有疑点时留缺，禁止跨口径拼接。
    if today.get("pre_close") != before["close"] or today["adj_factor"] != before["adj_factor"]:
        return rows, False
    last = {"ts_code": code, "trade_date": end, **{k: today[k] for k in FIELDS}}
    return [*rows, last], True
