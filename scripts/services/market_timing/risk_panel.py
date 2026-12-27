"""按复盘日读取三层市场观察。没有采集、落库、评分和推送。"""
from __future__ import annotations

import json
import sqlite3

from services.margin_index_correlation.history import balances, open_days, positive

ANCHOR = "000001.SH"
MAX_LAG = 2


def _series(rows, days, n, key):
    values = [positive(rows.get(day, {}).get(key)) for day in days[-n:]]
    return values if len(values) == n and None not in values else []


def _alert(days, points, quotes):
    """两融和上证各取连续六个开放日，分别披露真实末日。"""
    end = max(points, default=None)
    result = dict(tier="unknown", margin_asof_date=end, margin_change_pct=None,
                  index_change_pct=None, scope=None, sideways=None, reason=None)
    if not end:
        return dict(result, reason="无可核验的两融快照")
    if not points[end]:
        return dict(result, reason="最近披露的两融记录无法核验")
    if end not in days[-MAX_LAG - 1:]:
        return dict(result, reason="两融数据滞后超过两个开放日")
    span = days[:days.index(end) + 1][-6:]
    scope = points[end]["market_scope"]
    result["scope"] = scope
    margin = _series(points, span, 6, "total_yi")
    closes = _series(quotes, days, 6, "close")
    if not margin or any(points[d]["market_scope"] != scope for d in span):
        return dict(result, reason="两融近六个开放日数据或口径不连续")
    if not closes:
        return dict(result, reason="上证指数近六个开放日数据不连续")
    m_ratio, i_ratio = margin[-1] / margin[0], closes[-1] / closes[0]
    # 与旧分支相同，预警层只由杠杆因子判定。横盘型在匹配的两融窗口独立核对。
    same = _series(quotes, span, 6, "close")
    sideways = 0.98 < same[-1] / same[0] < 1.02 and m_ratio <= 0.99 if same else None
    return dict(result, tier="alarm" if m_ratio < 0.99 and i_ratio > 0.98 else "normal",
                margin_change_pct=round((m_ratio - 1) * 100, 3),
                index_change_pct=round((i_ratio - 1) * 100, 3), sideways=sideways)


def _reference(days, quotes):
    """量能不参与预警。窗口不完整时不能用较早交易日替代。"""
    closes = _series(quotes, days, 60, "close")
    amounts = _series(quotes, days, 20, "amount")
    if not closes or not amounts:
        return None
    return (closes[-1] / max(closes) > 0.96 and amounts[-1] / max(amounts) < 0.75
            and amounts[-1] / max(amounts[-10:]) < 0.8 and closes[-1] / max(closes[-10:]) > 0.97)


def _environment(state):
    weekly = state.get("weekly") if isinstance(state, dict) else None
    if not isinstance(weekly, dict) or type(weekly.get("above")) is not bool:
        return "unknown"
    if weekly["above"]:
        return "normal"
    if weekly.get("dir") not in ("up", "flat", "down"):
        return "unknown"
    return "weak" if weekly["dir"] == "down" else "below"


def _confirmation(days, facts, down):
    seal = facts.get(days[-1], (None, None))[0] if days else None
    if type(seal) not in (int, float) or not 0 <= seal <= 100:
        seal = None
    heights = [facts.get(day, (None, None))[1] for day in days[-3:]]
    if len(heights) != 3 or any(type(h) is not int or h < 0 for h in heights):
        collapse = None
    else:
        collapse = max(heights[:2]) >= 6 and heights[-1] <= 3
    count = down.get("count") if down.get("status") == "verified" and days and down.get("trade_date") == days[-1] else None
    return dict(limit_down=count > 100 if type(count) is int and count >= 0 else None,
                seal_rate=seal < 50 if seal is not None else None, board_collapse=collapse)


def _facts(conn, days):
    """已有盘后信封时核对来源，避免把失败日的情绪栏回退值当作确认。"""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(daily_market)")}
    if not {"date", "seal_rate", "highest_board"} <= cols:
        return {}
    raw = "raw_data" if "raw_data" in cols else "NULL"
    rows = conn.execute(
        f"SELECT date,seal_rate,highest_board,{raw} FROM daily_market WHERE date BETWEEN ? AND ?",
        (days[0], days[-1]))
    facts = {}
    for day, seal, height, envelope in rows:
        if envelope is not None:
            try:
                doc = json.loads(envelope)
                source = doc["raw_data"]
                block = source["limit_up"]
                if (doc["date"] != day or source["date"] != day or not isinstance(block, dict)
                        or any(str(block[k]).replace("-", "") != day.replace("-", "")
                               for k in ("date", "trade_date") if k in block)
                        or "error" in block or block.get("errors") or block.get("_error")
                        or any(block.get(k, "ok") not in ("ok", "complete", "success")
                               for k in ("status", "_status"))
                        or block.get("success", True) is not True or block.get("partial")):
                    continue
                reported = block.get("seal_rate_pct_ex_st")
                if reported is None and "broken_board_pool" not in source:
                    reported = block.get("seal_rate_pct")
                if reported != seal:
                    seal = None
                top = block.get("highest_board_ex_st")
                if (top if top is not None else block.get("highest_board")) != height:
                    height = None
            except (TypeError, ValueError, KeyError):
                continue
        facts[day] = seal, height
    return facts


def build_panel(conn: sqlite3.Connection, day, signals, down):
    days = open_days(conn, day, 60)
    points = balances(conn, day, days)
    quotes, facts = {}, {}
    if days:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(market_timing_signal)")}
        close_col = "close" if "close" in cols else "NULL"
        amount_col = "market_amount_yi" if "market_amount_yi" in cols else "NULL"
        # 价格只看上证，市场成交额须同日所有已存指数一致。
        quotes = {d: {"close": close, "amount": amount} for d, close, amount in conn.execute(
            f"SELECT trade_date,MAX(CASE WHEN index_code=? THEN {close_col} END),"
            f"CASE WHEN COUNT({amount_col})=COUNT(*) AND MIN({amount_col})=MAX({amount_col}) "
            f"THEN MIN({amount_col}) END FROM market_timing_signal "
            "WHERE trade_date BETWEEN ? AND ? GROUP BY trade_date", (ANCHOR, days[0], day))}
        facts = _facts(conn, days[-3:])
    anchor = next((s for s in signals if s.get("index_code") == ANCHOR), {})
    env = _environment(anchor.get("ma_state")) if days and positive(anchor.get("close")) else "unknown"
    alert = _alert(days, points, quotes)
    confirm = _confirmation(days, facts, down)
    reference = _reference(days, quotes)
    gaps = alert["tier"] == "unknown" or None in confirm.values() or env == "unknown"
    return dict(trade_date=day, status="partial" if gaps else "complete", alert=alert,
                confirm=confirm, environment=env, reference={"volume_high_position": reference})
