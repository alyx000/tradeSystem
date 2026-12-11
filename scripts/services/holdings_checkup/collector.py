"""活跃持仓盘后深度体检数据采集（纯只读、逐项失败隔离）。

仅覆盖 trade.db 中 status='active' 的活跃持仓，围绕 5 个维度归集客观事实：
1. 腾讯 3 秒分笔盘口结构（大单/中单/小单净主动、分时段量价节奏、筹码 POC 价位；北交所显式跳过）
2. 同花顺近 7 日热榜排名轨迹（hot-stock-rank-trend）
3. 近 3 自然日公告及官方结构化解读（news/notice/list + detail，标 [来源陈述]）+ 监管状态（abnormal-monitor-list）
4. 当日单股机构龙虎榜明细（dragon-tiger-stock-institution）+ 同花顺异动归因（[来源陈述]）
5. 本地 trade_thesis 买入逻辑与失效锚对照（纯只读）
"""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, time as dtime, timedelta
import json
import math
from pathlib import Path
import re
from typing import Any
from zoneinfo import ZoneInfo

from analyzers.hithink_post_signals import KEY as HITHINK_POST_KEY, build_stock_lookup
from db import queries as Q
from db.connection import get_readonly_connection
from services.board_break_intraday.data import calendar
from services.opening_auction_brief.collector import to_thscode

SCHEMA = "holdings-checkup-v1"
TZ = ZoneInfo("Asia/Shanghai")
_DISCLAIMER_RE = re.compile(r"\s*（免责声明：.*", re.S)


def _finite(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _clean_text(text: Any, max_chars: int = 200) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    raw = _DISCLAIMER_RE.sub("", raw).strip()
    compact = re.sub(r"\s+", " ", raw)
    if len(compact) <= max_chars:
        return compact
    return compact[: max_chars - 1].rstrip() + "…"


def _load_active_holdings_and_theses(conn) -> tuple[list[dict[str, Any]], list[str]]:
    """读取活跃持仓并按 thesis_id 或规范代码匹配 open 交易思路。"""
    gaps: list[str] = []
    try:
        rows = Q.get_holdings(conn, status="active")
    except Exception as exc:
        return [], [f"活跃持仓读取失败({type(exc).__name__})"]

    theses_by_id: dict[int, dict[str, Any]] = {}
    theses_by_code: dict[str, dict[str, Any]] = {}
    try:
        cur = conn.execute(
            "SELECT id, stock_code, stock_name, opened_at, entry_reason, failure_condition, "
            "target_price, stop_loss, trade_mode, sector, planned_position_pct, notes "
            "FROM trade_thesis WHERE status='open' ORDER BY id DESC"
        )
        cols = [d[0] for d in cur.description]
        for raw_row in cur.fetchall():
            item = dict(zip(cols, raw_row))
            theses_by_id[int(item["id"])] = item
            norm = to_thscode(item.get("stock_code"))
            if norm and norm not in theses_by_code:
                theses_by_code[norm] = item
    except Exception:
        # 精简测试库或无 trade_thesis 表时静默降级
        pass

    holdings: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        code = to_thscode(row.get("stock_code"))
        if not code or code in seen:
            continue
        seen.add(code)
        tid = row.get("thesis_id")
        thesis = theses_by_id.get(int(tid)) if tid is not None else None
        if thesis is None:
            thesis = theses_by_code.get(code)
        holdings.append({
            "code": code,
            "name": str(row.get("stock_name") or (thesis or {}).get("stock_name") or code).strip(),
            "sector": str(row.get("sector") or (thesis or {}).get("sector") or "").strip() or None,
            "shares": row.get("shares"),
            "entry_date": row.get("entry_date") or (thesis or {}).get("opened_at"),
            "entry_price": _finite(row.get("entry_price")),
            "db_current_price": _finite(row.get("current_price")),
            "position_ratio": _finite(row.get("position_ratio")),
            "stop_loss": _finite(row.get("stop_loss")) or _finite((thesis or {}).get("stop_loss")),
            "target_price": _finite(row.get("target_price")) or _finite((thesis or {}).get("target_price")),
            "entry_reason": str(row.get("entry_reason") or (thesis or {}).get("entry_reason") or "").strip() or None,
            "failure_condition": str((thesis or {}).get("failure_condition") or "").strip() or None,
            "trade_mode": str((thesis or {}).get("trade_mode") or "").strip() or None,
            "thesis_id": (thesis or {}).get("id") or tid,
        })
    return holdings, gaps


def _load_daily_hithink_lookup(conn, day: str) -> dict[str, dict[str, Any]]:
    try:
        row = Q.get_daily_market(conn, day)
        if not row or not row.get("raw_data"):
            return {}
        outer = json.loads(row["raw_data"]) if isinstance(row["raw_data"], str) else row["raw_data"]
        inner = outer.get("raw_data") if isinstance(outer, dict) and isinstance(outer.get("raw_data"), dict) else outer
        blk = (inner or {}).get(HITHINK_POST_KEY)
        return build_stock_lookup(blk)
    except Exception:
        return {}


def _default_tick_summarizer():
    try:
        from services.stock_ticks import summarize_ticks
        return summarize_ticks
    except Exception:
        return None


def _collect_ticks(registry: Any, code: str, day: str, summarizer) -> dict[str, Any]:
    if code.endswith(".BJ"):
        return {"status": "skipped", "reason": "北交所暂不支持腾讯3秒分笔"}
    if summarizer is None:
        return {"status": "unavailable", "reason": "本地未安装 stock_ticks 汇总器"}
    res = registry.call("get_stock_ticks", code, trade_date=day)
    if not res.success or not isinstance(res.data, dict):
        return {"status": "unavailable", "reason": getattr(res, "error", None) or "3秒分笔不可用"}
    try:
        s = summarizer(res.data)
    except Exception as exc:
        return {"status": "source_failed", "reason": f"分笔汇总失败({type(exc).__name__})"}

    ov = s.get("overview") or {}
    af = s.get("active_flow") or {}
    st = s.get("size_tiers") or {}
    large = st.get("large") or {}
    medium = st.get("medium") or {}
    small = st.get("small") or {}
    top_prices = s.get("price_profile_top") or []
    poc_row = top_prices[0] if top_prices else {}
    periods = [
        {
            "key": p.get("key"),
            "label": p.get("label"),
            "amount": _finite(p.get("amount")),
            "share_pct": _finite(p.get("share_pct")),
            "net_active": _finite(p.get("net_active")),
            "window_move_pct": _finite(p.get("window_move_pct")),
        }
        for p in (s.get("periods") or [])
    ]

    last_price = _finite(ov.get("last_price"))
    poc_price = _finite(s.get("poc_price"))
    large_net = _finite(large.get("net_active"))
    small_net = _finite(small.get("net_active"))
    divergence = None
    if large_net is not None and small_net is not None:
        if large_net < 0 < small_net:
            divergence = "大单净流出、小单净买入"
        elif large_net > 0 > small_net:
            divergence = "大单净流入、小单净卖出"

    poc_position = None
    if last_price is not None and poc_price is not None and poc_price > 0:
        diff_pct = round((last_price - poc_price) / poc_price * 100.0, 2)
        poc_position = {
            "diff_pct": diff_pct,
            "relation": "高于POC" if diff_pct > 0.1 else ("低于POC" if diff_pct < -0.1 else "贴近POC"),
        }

    return {
        "status": "complete" if s.get("complete") else "partial",
        "source": res.source,
        "complete": bool(s.get("complete")),
        "complete_reason": s.get("complete_reason"),
        "session_amount": _finite(ov.get("session_amount")),
        "amount_diff": _finite(ov.get("amount_diff")),
        "first_price": _finite(ov.get("first_price")),
        "last_price": last_price,
        "high_price": _finite(ov.get("high_price")),
        "low_price": _finite(ov.get("low_price")),
        "open_auction_amount": _finite(ov.get("open_auction_amount")),
        "close_auction_amount": _finite(ov.get("close_auction_amount")),
        "net_active": _finite(af.get("net_active")),
        "buy_pct": _finite(af.get("buy_pct")),
        "sell_pct": _finite(af.get("sell_pct")),
        "large_share_pct": _finite(large.get("share_pct")),
        "large_net_active": large_net,
        "medium_net_active": _finite(medium.get("net_active")),
        "small_net_active": small_net,
        "large_vs_small_note": divergence,
        "poc_price": poc_price,
        "poc_amount": _finite(poc_row.get("amount")),
        "poc_net_active": _finite(poc_row.get("net_active")),
        "poc_position": poc_position,
        "periods": periods,
    }


def _collect_hot_rank_trend(registry: Any, code: str, day: str) -> dict[str, Any]:
    start_day = (date.fromisoformat(day) - timedelta(days=6)).isoformat()
    res = registry.call("get_hot_stock_rank_trend", code, start_day, day)
    if not res.success or not isinstance(res.data, dict):
        return {"status": "unavailable", "points": [], "latest_rank": None, "best_rank_7d": None, "error": getattr(res, "error", None)}
    pts = [
        {"date": str(x.get("date") or ""), "rank": x.get("rank")}
        for x in (res.data.get("items") or [])
        if isinstance(x, dict) and isinstance(x.get("rank"), int) and x.get("date")
    ]
    pts.sort(key=lambda x: x["date"])
    return {
        "status": "complete",
        "source": res.source,
        "points": pts,
        "latest_rank": pts[-1]["rank"] if pts else None,
        "best_rank_7d": min((p["rank"] for p in pts), default=None),
    }


def _extract_summary_items(detail_data: dict[str, Any]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    sm = detail_data.get("summary")
    if isinstance(sm, dict):
        for it in sm.get("items") or []:
            if not isinstance(it, dict):
                continue
            t = str(it.get("title") or "").strip()
            c = _clean_text(it.get("content"), max_chars=160)
            if t or c:
                out.append({"title": t, "content": c})
    return out[:4]


def _collect_notices(registry: Any, code: str, day: str) -> dict[str, Any]:
    res = registry.call("get_stock_notices_hithink", code, limit=10)
    if not res.success or not isinstance(res.data, dict):
        return {"status": "unavailable", "recent_3d": [], "latest_prior": None, "error": getattr(res, "error", None)}
    cutoff_3d = (date.fromisoformat(day) - timedelta(days=3)).isoformat()
    recent: list[dict[str, Any]] = []
    latest_prior: dict[str, Any] | None = None

    for item in res.data.get("items") or []:
        if not isinstance(item, dict):
            continue
        ndate = str(item.get("date") or "")[:10]
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        rec: dict[str, Any] = {
            "date": ndate,
            "title": title,
            "type": item.get("type") or item.get("note_type"),
            "seq": item.get("seq"),
            "url": item.get("pc_url"),
            "summary_items": [],
        }
        if ndate and cutoff_3d <= ndate <= day:
            recent.append(rec)
        elif ndate and ndate < cutoff_3d and latest_prior is None:
            latest_prior = rec

    # 为近 3 天内公告（最多 3 篇）拉取官方结构化摘要，无摘要时保留空列表不编造
    for rec in recent[:3]:
        seq = rec.get("seq")
        if not seq:
            continue
        det = registry.call("get_notice_detail_hithink", str(seq))
        if det.success and isinstance(det.data, dict):
            items = _extract_summary_items(det.data)
            if items:
                rec["summary_items"] = items
                rec["summary_label"] = "[来源陈述]"

    return {
        "status": "complete",
        "source": res.source,
        "recent_3d_count": len(recent),
        "recent_3d": recent[:5],
        "latest_prior": latest_prior,
    }


def _collect_institution_lhb(registry: Any, code: str, day: str) -> dict[str, Any]:
    res = registry.call("get_dragon_tiger_stock_institution", code, day)
    if not res.success or not isinstance(res.data, dict):
        return {"status": "unavailable", "on_list": None, "items": [], "error": getattr(res, "error", None)}
    items = []
    for row in res.data.get("items") or []:
        if not isinstance(row, dict):
            continue
        items.append({
            "range_days": row.get("range_days"),
            "org_buy_value": _finite(row.get("org_buy_value")),
            "org_sell_value": _finite(row.get("org_sell_value")),
            "org_net_value": _finite(row.get("org_net_value")),
            "org_buy_num": row.get("org_buy_num"),
            "org_sell_num": row.get("org_sell_num"),
            "org_net_rate": _finite(row.get("org_net_rate")),
        })
    return {
        "status": "complete",
        "source": res.source,
        "on_list": bool(items),
        "items": items,
    }


def _collect_anomalies_for_stock(registry: Any, code: str, day: str, daily_lookup: dict[str, dict[str, Any]]) -> dict[str, Any]:
    cached = daily_lookup.get(code)
    if cached and (cached.get("anomalies") or cached.get("hot_money_groups")):
        return {
            "status": "complete",
            "source": "daily_market:hithink_post_signals",
            "data_label": "[来源陈述]",
            "anomalies": list(cached.get("anomalies") or [])[:3],
            "hot_money_groups": list(cached.get("hot_money_groups") or []),
            "hot_money_net_yuan": cached.get("hot_money_net_yuan"),
        }
    res = registry.call("get_anomaly_analysis_range", day, day, thscode=code)
    if not res.success or not isinstance(res.data, dict):
        return {"status": "unavailable", "data_label": "[来源陈述]", "anomalies": [], "hot_money_groups": []}
    anoms = []
    for row in res.data.get("items") or []:
        if not isinstance(row, dict):
            continue
        anoms.append({
            "tag_name": row.get("tag_name") or row.get("tag_code"),
            "keywords": [str(k).strip() for k in (row.get("key_word_list") or []) if str(k).strip()][:5],
            "summary": _clean_text(row.get("analysis_content"), max_chars=180),
            "data_label": "[来源陈述]",
        })
    return {
        "status": "complete",
        "source": res.source,
        "data_label": "[来源陈述]",
        "anomalies": anoms[:3],
        "hot_money_groups": [],
        "hot_money_net_yuan": None,
    }


def _load_abnormal_monitor_map(registry: Any) -> tuple[dict[str, dict[str, Any]], str]:
    res = registry.call("get_abnormal_monitor_list", state="current", max_pages=10)
    if not res.success or not isinstance(res.data, dict):
        return {}, "unavailable"
    out: dict[str, dict[str, Any]] = {}
    for row in res.data.get("items") or []:
        if not isinstance(row, dict):
            continue
        code = to_thscode(row.get("thscode"))
        if not code:
            continue
        start_ms = row.get("start_date_ms")
        end_ms = row.get("end_date_ms")
        out[code] = {
            "label": str(row.get("monitor_label") or "重点监控"),
            "start_date": datetime.fromtimestamp(start_ms / 1000.0, TZ).date().isoformat() if isinstance(start_ms, (int, float)) else None,
            "end_date": datetime.fromtimestamp(end_ms / 1000.0, TZ).date().isoformat() if isinstance(end_ms, (int, float)) else None,
        }
    return out, "complete"


def collect(
    registry: Any,
    day: str,
    *,
    db_path: str | Path | None = None,
    now: datetime | None = None,
    tick_summarizer=None,
) -> dict[str, Any]:
    """采集当日全部活跃持仓的 5 维盘后深度体检。"""
    clock = (now or datetime.now(TZ)).astimezone(TZ)
    target = date.fromisoformat(day)

    if target > clock.date():
        return {"schema": SCHEMA, "trade_date": day, "status": "skipped", "reason": "未来日期", "holdings": [], "gaps": []}

    with closing(get_readonly_connection(db_path)) as conn:
        cal = calendar(conn, day)
        if not cal["is_open"]:
            return {"schema": SCHEMA, "trade_date": day, "status": "skipped", "reason": "休市日", "holdings": [], "gaps": []}
        if day == clock.date().isoformat() and clock.time() < dtime(15, 30):
            return {"schema": SCHEMA, "trade_date": day, "status": "skipped", "reason": "尚未收盘（需15:30后）", "holdings": [], "gaps": []}
        holdings, gaps = _load_active_holdings_and_theses(conn)
        daily_lookup = _load_daily_hithink_lookup(conn, day)

    if not holdings:
        return {
            "schema": SCHEMA,
            "trade_date": day,
            "captured_at": clock.isoformat(),
            "status": "empty" if not gaps else "source_failed",
            "count": 0,
            "holdings": [],
            "gaps": gaps,
        }

    summarizer = tick_summarizer if tick_summarizer is not None else _default_tick_summarizer()
    monitor_map, monitor_status = _load_abnormal_monitor_map(registry)
    if monitor_status != "complete":
        gaps.append("同花顺当前重点监控列表不可用")

    items: list[dict[str, Any]] = []
    any_partial = False
    for h in holdings:
        code = h["code"]
        ticks = _collect_ticks(registry, code, day, summarizer)
        hot_trend = _collect_hot_rank_trend(registry, code, day)
        notices = _collect_notices(registry, code, day)
        inst_lhb = _collect_institution_lhb(registry, code, day)
        anom = _collect_anomalies_for_stock(registry, code, day, daily_lookup)
        monitor = monitor_map.get(code)

        ref_price = ticks.get("last_price") if ticks.get("last_price") is not None else h.get("db_current_price")
        entry_price = h.get("entry_price")
        unrealized_pct = (
            round((ref_price - entry_price) / entry_price * 100.0, 2)
            if ref_price is not None and entry_price is not None and entry_price > 0
            else None
        )
        sub_statuses = [ticks["status"], hot_trend["status"], notices["status"], inst_lhb["status"], anom["status"]]
        if any(s in ("unavailable", "source_failed", "partial") for s in sub_statuses):
            any_partial = True

        items.append({
            "code": code,
            "name": h["name"],
            "sector": h["sector"],
            "shares": h["shares"],
            "position_ratio": h["position_ratio"],
            "entry_date": h["entry_date"],
            "entry_price": entry_price,
            "last_price": ref_price,
            "unrealized_pct": unrealized_pct,
            "stop_loss": h["stop_loss"],
            "target_price": h["target_price"],
            "entry_reason": h["entry_reason"],
            "failure_condition": h["failure_condition"],
            "trade_mode": h["trade_mode"],
            "monitor": monitor,
            "monitor_status": monitor_status,
            "ticks": ticks,
            "hot_rank_trend": hot_trend,
            "notices": notices,
            "institution_lhb": inst_lhb,
            "anomaly": anom,
        })

    overall = "partial" if (any_partial or gaps) else "complete"
    return {
        "schema": SCHEMA,
        "trade_date": day,
        "captured_at": clock.isoformat(),
        "status": overall,
        "count": len(items),
        "holdings": items,
        "gaps": gaps,
    }
