"""严重异动触发后的个股反馈计算。

纯统计层：给定事件（谁、哪天触发）与前复权日线，算出触发之后走成什么样。
全部为算术事实，不做成因归因、不给操作建议。
"""
from __future__ import annotations

import datetime
import logging
import sqlite3
import statistics

from services.shock_feedback import collector
from services.shock_feedback import constants as C
from utils.qfq import apply_qfq

logger = logging.getLogger(__name__)


def _compact(date: str) -> str:
    return date.replace("-", "")


def _pct(now: float, base: float) -> float:
    return round((now / base - 1) * 100, 2)


def compute_feedback(
    bars: list[dict],
    trigger_date: str,
    horizons: tuple[int, ...] = C.HORIZONS,
) -> dict | None:
    """按触发日收盘为基准，算触发之后的收盘反馈。

    `bars` 须已前复权且按 `trade_date` 升序。触发日不在序列内返回 None——
    调用方据此标不可判，不允许拿邻近日冒充基准。

    T+N 一律按**实际 bar 序列**推进（停牌日不占位）：停牌 3 天后复牌的那根是 T+1，
    不是 T+4。样本不足 N 根时该地平线返 None，绝不用最后一根冒充。
    """
    if not bars or not trigger_date:
        return None
    idx = next((i for i, b in enumerate(bars) if b.get("trade_date") == trigger_date), None)
    if idx is None:
        return None
    base = bars[idx].get("close")
    try:
        base = float(base)
    except (TypeError, ValueError):
        return None
    if base <= 0:
        return None

    after = bars[idx + 1:]
    out: dict = {"base_close": round(base, 3), "bars_after": len(after)}
    for h in horizons:
        close = after[h - 1].get("close") if len(after) >= h else None
        out[f"r{h}"] = _pct(float(close), base) if close is not None else None

    if after:
        highs = [b.get("high") for b in after if b.get("high") is not None]
        closes = [b.get("close") for b in after if b.get("close") is not None]
        out["max_up"] = _pct(max(float(v) for v in highs), base) if highs else None
        out["min_close"] = _pct(min(float(v) for v in closes), base) if closes else None
        out["last"] = _pct(float(after[-1]["close"]), base) if after[-1].get("close") is not None else None
        out["last_date"] = after[-1].get("trade_date")
        if highs:
            peak_i = max(range(len(after)), key=lambda i: float(after[i].get("high") or float("-inf")))
            out["peak_day"] = peak_i + 1

        # 上面三个是「触发日至今」的全区间极值，观察窗越长越极端，**跨样本不可比**
        # （2026-08-14 真跑实测：走满 42 日的票最低收盘 -53%，走满 10 日的 -13%，
        # 混在一起统计会把回撤中位从 -14% 拉到 -48%）。窗口对齐统计只能用下面这组
        # 截断到 T+1..T+FULL_WINDOW 的值。
        window = after[:C.FULL_WINDOW]
        w_highs = [b.get("high") for b in window if b.get("high") is not None]
        w_closes = [b.get("close") for b in window if b.get("close") is not None]
        out["window_max_up"] = _pct(max(float(v) for v in w_highs), base) if w_highs else None
        out["window_min_close"] = _pct(min(float(v) for v in w_closes), base) if w_closes else None
        if w_highs:
            w_peak = max(range(len(window)), key=lambda i: float(window[i].get("high") or float("-inf")))
            out["window_peak_day"] = w_peak + 1
        else:
            out["window_peak_day"] = None
    else:
        # 触发日就是序列末根（当天刚触发）：尚无任何反馈可算，不是失败。
        out.update({"max_up": None, "min_close": None, "last": None,
                    "last_date": None, "peak_day": None,
                    "window_max_up": None, "window_min_close": None, "window_peak_day": None})
    return out


def summarize(rows: list[dict], horizons: tuple[int, ...] = C.HORIZONS) -> dict:
    """跨样本汇总。

    两套口径分开给：
    - 逐地平线（T+N）只统计**已走满 N 根**的样本，样本数随 N 递减；
    - 窗口对齐口径只用走满 `FULL_WINDOW` 的样本，因为「窗口内最低收盘」对
      刚触发 1 天的样本恒接近 0，混进来会把回撤幅度系统性低估。
    """
    summary: dict = {"horizons": {}, "full_window": None}
    for h in horizons:
        vals = [r["feedback"][f"r{h}"] for r in rows
                if r.get("feedback") and r["feedback"].get(f"r{h}") is not None]
        if not vals:
            continue
        summary["horizons"][h] = {
            "n": len(vals),
            "median": round(statistics.median(vals), 2),
            "mean": round(statistics.mean(vals), 2),
            "positive": sum(1 for v in vals if v > 0),
            "best": max(vals),
            "worst": min(vals),
        }

    full = [r["feedback"] for r in rows
            if r.get("feedback") and r["feedback"].get("bars_after", 0) >= C.FULL_WINDOW]
    if full:
        # 一律用 window_* 截断值，不用全区间 max_up / min_close（见 compute_feedback 注释）。
        ups = [f["window_max_up"] for f in full if f.get("window_max_up") is not None]
        downs = [f["window_min_close"] for f in full if f.get("window_min_close") is not None]
        ends = [f[f"r{C.FULL_WINDOW}"] for f in full if f.get(f"r{C.FULL_WINDOW}") is not None]
        summary["full_window"] = {
            "n": len(full),
            "max_up_median": round(statistics.median(ups), 2) if ups else None,
            "min_close_median": round(statistics.median(downs), 2) if downs else None,
            "end_median": round(statistics.median(ends), 2) if ends else None,
            "end_positive": sum(1 for v in ends if v > 0),
            "end_n": len(ends),
            "recovered": sum(1 for f in full
                             if f.get("window_min_close") is not None and f["window_min_close"] < -10
                             and f.get(f"r{C.FULL_WINDOW}") is not None
                             and f[f"r{C.FULL_WINDOW}"] > 0),
            "kept_falling": sum(1 for f in full
                                if f.get("window_max_up") is not None and f["window_max_up"] < 5
                                and f.get(f"r{C.FULL_WINDOW}") is not None
                                and f[f"r{C.FULL_WINDOW}"] < 0),
            "peak_on_first_day": sum(1 for f in full if f.get("window_peak_day") == 1),
        }
    return summary


def _call_once_retry(registry, method: str, code: str, start: str, end: str):
    """硬源各重试 1 次：单票偶发网络超时不该让整份报告落到 partial。

    只重试**调用失败**，不重试「成功但零行」：退市 / 长期停牌的票区间内本就没有 bar，
    那是数据本身没有，不是数据源坏了。把两者混为一谈会在窗口内恰好全是这类票时，
    得出「全部候选取数失败」的 `source_failed` 并推假告警。
    """
    for _ in range(2):
        res = registry.call(method, stock_code=code,
                            start_date=_compact(start), end_date=_compact(end))
        if res and getattr(res, "success", False) and res.data is not None:
            return res
    return None


def _fetch_bars(registry, code: str, start: str, end: str) -> tuple[list[dict] | None, str | None]:
    """取区间日线并前复权。返回 (bars, error)；error 非空即该票不可判。"""
    quote = _call_once_retry(registry, "get_stock_daily_range", code, start, end)
    if quote is None:
        return None, "quote_failed"
    if not quote.data:
        return None, "no_bars"
    bars = sorted(quote.data, key=lambda b: b.get("trade_date") or "")

    adj = _call_once_retry(registry, "get_stock_adj_factor_range", code, start, end)
    if adj is None:
        return None, "adj_failed"
    if not adj.data:
        return None, "no_bars"
    qfq = apply_qfq(bars, adj.data)
    if qfq is None:
        # fail-closed：因子对不齐时绝不退回未复权价，跨除权会把涨跌方向标反。
        return None, "qfq_failed"
    return qfq, None


def run_daily(
    conn: sqlite3.Connection,
    registry,
    target_date: str,
    *,
    lookback_days: int = C.DEFAULT_LOOKBACK_DAYS,
    reason: str = C.DEFAULT_REASON,
) -> dict:
    """回看窗口内严重异动样本的反馈观察。"""
    window_start = (datetime.date.fromisoformat(target_date)
                    - datetime.timedelta(days=lookback_days)).isoformat()
    result: dict = {
        "date": target_date,
        "reason": reason,
        "lookback_days": lookback_days,
        "window_start": window_start,
        "rows": [],
        "errors": [],
        "source_gaps": [],
        # 事件数未知与「0 例」是两回事：源不可用时从未数过，渲染成 0 会与
        # 「本报告不代表窗口内无个股触发」自相矛盾，正是最易被误读成空池的地方。
        "events_total": None,
        "status": "ok",
        "summary": {"horizons": {}, "full_window": None},
    }

    if not collector.has_source(conn, target_date=target_date, lookback_days=lookback_days):
        result["status"] = "source_failed"
        result["source_error"] = (
            f"本地 {C.RAW_INTERFACE_NAME} 在 {window_start} ~ {target_date} 无采集记录"
        )
        return result

    # 目标日无采集证据时，事件集只能由历史 payload 拼出，当日新触发的票会静默缺席。
    # 这不是「今天没有新触发」，必须降级并显式列缺口。
    stale_source = not collector.has_fresh_source(conn, target_date=target_date)
    if stale_source:
        result["source_gaps"] = [
            f"{target_date} 无 {C.RAW_INTERFACE_NAME} 采集记录，当日新触发的个股可能未纳入"
        ]

    events = collector.load_events(
        conn, target_date=target_date, lookback_days=lookback_days, reason=reason,
    )
    result["events_total"] = len(events)
    if not events:
        # 窗口内确实没有个股触发——采集是健康的，这是合法空池，不是失败。
        result["status"] = "partial" if stale_source else "empty"
        return result

    rows: list[dict] = []
    for ev in events:
        quote_start = (datetime.date.fromisoformat(ev["trigger_date"])
                       - datetime.timedelta(days=C.QUOTE_LEAD_DAYS)).isoformat()
        bars, err = _fetch_bars(registry, ev["code"], quote_start, target_date)
        row = dict(ev)
        if err:
            row["feedback"] = None
            row["error"] = err
            result["errors"].append({"code": ev["code"], "name": ev["name"], "error": err})
            logger.warning("[shock-feedback] %s %s 不可判：%s", ev["code"], ev["name"], err)
        else:
            fb = compute_feedback(bars, ev["trigger_date"])
            if fb is None:
                row["feedback"] = None
                row["error"] = "trigger_bar_missing"
                result["errors"].append({"code": ev["code"], "name": ev["name"],
                                         "error": "trigger_bar_missing"})
            else:
                row["feedback"] = fb
                row["error"] = None
        rows.append(row)

    result["rows"] = rows
    usable = [r for r in rows if r.get("feedback")]
    if not usable:
        # 有事件但一只都算不出来 = 行情源整体不可用，必须告警而不是报成空池。
        result["status"] = "source_failed"
        result["source_error"] = "全部候选行情或复权取数失败"
    elif result["errors"] or stale_source:
        result["status"] = "partial"
    result["summary"] = summarize(usable)
    return result
