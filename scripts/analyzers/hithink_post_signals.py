"""同花顺扶摇盘后增量只读事实块：历史热股榜 Top30、游资龙虎榜聚合、A股异动归因。

定位与约束：
- 仅随现有 20:00 盘后主流程采集并落入 post-market.yaml / daily_market.raw_data 信封；
- 单项失败独立隔离，不阻断盘后主流程；缺失显式留空与记录 gaps，不补零；
- 热股榜与游资龙虎榜按 [事实] 展示，异动归因含同花顺公开信息 AI 摘要，统一标为 [来源陈述]；
- 不写新业务表、不入关注池/持仓、不写 TradeDraft/TradePlan、不参与每日最票准入/排序/LLM白名单。
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import math
import re
from typing import Any
import urllib.parse
from zoneinfo import ZoneInfo

KEY = "hithink_post_signals"
SCHEMA = "hithink-post-signals-v1"
_TZ = ZoneInfo("Asia/Shanghai")
_MARKET_ID_TO_EXCHANGE = {
    "17": "SH",
    "33": "SZ",
    "151": "BJ",
}
_DISCLAIMER_RE = re.compile(r"\s*（免责声明：.*", re.S)


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _extract_a_share_code(item: dict[str, Any]) -> str | None:
    """从异动条目（优先显式 thscode，其次 link_url 的 marketId + thsHqCode）解析标准 A 股代码。"""
    for key in ("thscode", "ts_code", "code"):
        raw = str(item.get(key) or "").strip().upper()
        if re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", raw):
            return raw
    link = str(item.get("link_url") or "")
    if not link:
        return None
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(link).query)
    digits = ((qs.get("thsHqCode") or [""])[0]).strip()
    if not re.fullmatch(r"\d{6}", digits):
        return None
    mid = ((qs.get("marketId") or [""])[0]).strip()
    exch = _MARKET_ID_TO_EXCHANGE.get(mid)
    if exch is None:
        if digits.startswith(("4", "8", "92")):
            exch = "BJ"
        elif digits.startswith(("6",)):
            exch = "SH"
        elif digits.startswith(("0", "2", "3")):
            exch = "SZ"
        else:
            return None
    return f"{digits}.{exch}"


def _clean_summary(text: Any, max_chars: int = 240) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    raw = _DISCLAIMER_RE.sub("", raw).strip()
    compact = re.sub(r"\s+", " ", raw)
    if len(compact) <= max_chars:
        return compact
    return compact[: max_chars - 1].rstrip() + "…"


def _collect_hot_stocks(registry: Any, date: str) -> tuple[dict[str, Any], list[str]]:
    res = registry.call("get_hot_stock_list_history", date)
    if not res.success or not isinstance(res.data, dict):
        err = getattr(res, "error", None) or "热股榜获取失败"
        return {"status": "source_failed", "source": "hithink:hot_stock_list_history", "count": None, "items": [], "error": err}, [f"同花顺历史热股榜不可用：{err}"]
    raw_items = res.data.get("items") or []
    items = []
    for row in raw_items:
        if not isinstance(row, dict):
            continue
        code = str(row.get("thscode") or "").strip().upper()
        name = str(row.get("name") or "").strip()
        rank = row.get("rank")
        if not code or not name or not isinstance(rank, int):
            continue
        items.append({"rank": rank, "code": code, "name": name})
    items.sort(key=lambda x: x["rank"])
    return {
        "status": "complete",
        "source": res.source,
        "data_label": "[事实]",
        "count": len(items),
        "items": items[:30],
    }, []


def _collect_hot_money(registry: Any, date: str) -> tuple[dict[str, Any], list[str]]:
    res = registry.call("get_dragon_tiger_hithink", date, board_type="hot_money")
    if not res.success or not isinstance(res.data, dict):
        err = getattr(res, "error", None) or "游资龙虎榜获取失败"
        return {
            "status": "source_failed",
            "source": "hithink:dragon_tiger:hot_money",
            "group_count": None,
            "groups": [],
            "by_stock": [],
            "error": err,
        }, [f"同花顺游资龙虎榜不可用：{err}"]

    raw_groups = res.data.get("hot_money_items") or []
    groups: list[dict[str, Any]] = []
    stock_agg: dict[str, dict[str, Any]] = {}

    for grp in raw_groups:
        if not isinstance(grp, dict):
            continue
        gname = str(grp.get("name") or "").strip()
        if not gname:
            continue
        buying = _finite(grp.get("buying"))
        rows_out = []
        for row in grp.get("rows") or []:
            if not isinstance(row, dict):
                continue
            code = str(row.get("thscode") or "").strip().upper()
            sname = str(row.get("name") or "").strip()
            if not code or not sname:
                continue
            chg = _finite(row.get("change"))
            item_net = _finite(row.get("hot_money_item_net_value"))
            stock_hm_net = _finite(row.get("hot_money_net_value"))
            concepts = [
                str(c.get("name")).strip()
                for c in (row.get("concept_list") or [])
                if isinstance(c, dict) and str(c.get("name") or "").strip()
            ]
            row_entry = {
                "code": code,
                "name": sname,
                "change_pct": round(chg * 100, 2) if chg is not None else None,
                "hot_money_item_net_yuan": item_net,
                "hot_money_net_yuan": stock_hm_net,
                "hot_rank": row.get("hot_rank") if isinstance(row.get("hot_rank"), int) else None,
                "range_days": row.get("range_days") if isinstance(row.get("range_days"), int) else None,
                "concepts": concepts[:5],
            }
            rows_out.append(row_entry)

            bucket = stock_agg.setdefault(
                code,
                {
                    "code": code,
                    "name": sname,
                    "change_pct": row_entry["change_pct"],
                    "hot_money_net_yuan": stock_hm_net,
                    "hot_rank": row_entry["hot_rank"],
                    "groups": [],
                },
            )
            if bucket["hot_money_net_yuan"] is None and stock_hm_net is not None:
                bucket["hot_money_net_yuan"] = stock_hm_net
            bucket["groups"].append({"name": gname, "net_yuan": item_net, "range_days": row_entry["range_days"]})

        groups.append({
            "name": gname,
            "buying_yuan": buying,
            "stock_count": len(rows_out),
            "stocks": rows_out[:10],
        })

    groups.sort(key=lambda g: -(g["buying_yuan"] if g["buying_yuan"] is not None else -1e18))
    by_stock = sorted(
        stock_agg.values(),
        key=lambda s: -abs(s["hot_money_net_yuan"] if s["hot_money_net_yuan"] is not None else 0.0),
    )[:40]

    return {
        "status": "complete",
        "source": res.source,
        "data_label": "[事实]",
        "group_count": len(groups),
        "groups": groups,
        "by_stock": by_stock,
    }, []


def _collect_anomalies(registry: Any, date: str) -> tuple[dict[str, Any], list[str]]:
    res = registry.call("get_anomaly_analysis_range", date, date)
    if not res.success or not isinstance(res.data, dict):
        err = getattr(res, "error", None) or "个股异动归因获取失败"
        return {
            "status": "source_failed",
            "source": "hithink:news_anomaly_analysis",
            "data_label": "[来源陈述]",
            "raw_total": None,
            "a_share_count": None,
            "was_truncated": None,
            "tag_counts": {},
            "items": [],
            "error": err,
        }, [f"同花顺异动归因不可用：{err}"]

    raw_items = res.data.get("items") or []
    was_truncated = bool(res.data.get("was_truncated"))
    tag_counter: Counter[str] = Counter()
    a_items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for row in raw_items:
        if not isinstance(row, dict):
            continue
        domain = str(row.get("domain") or "").strip().upper()
        if domain and domain != "A_SHARES":
            continue
        code = _extract_a_share_code(row)
        if not code:
            continue
        aid = str(row.get("analysis_id") or "").strip()
        if aid and aid in seen_ids:
            continue
        if aid:
            seen_ids.add(aid)
        tag_name = str(row.get("tag_name") or row.get("tag_code") or "其他").strip()
        tag_counter[tag_name] += 1
        keywords = [str(k).strip() for k in (row.get("key_word_list") or []) if str(k).strip()]
        a_items.append({
            "analysis_id": aid or None,
            "code": code,
            "tag_code": row.get("tag_code"),
            "tag_name": tag_name,
            "keywords": keywords[:6],
            "summary": _clean_summary(row.get("analysis_content"), max_chars=220),
            "first_publish_time": row.get("first_publish_time"),
            "link_url": row.get("link_url"),
        })

    gaps = ["同花顺异动归因返回已截断（was_truncated=true）"] if was_truncated else []
    return {
        "status": "partial" if was_truncated else "complete",
        "source": res.source,
        "data_label": "[来源陈述]",
        "note": "同花顺公开信息汇总（来源陈述），非交易所直接公告原文",
        "raw_total": len(raw_items),
        "a_share_count": len(a_items),
        "was_truncated": was_truncated,
        "tag_counts": dict(tag_counter.most_common()),
        "items": a_items,
    }, gaps


def collect(registry: Any, date: str, *, now: datetime | None = None) -> dict[str, Any]:
    """采集当日同花顺盘后三项只读增量事实，单项失败隔离。"""
    clock = (now or datetime.now(_TZ)).astimezone(_TZ)
    gaps: list[str] = []

    hot_stocks, g1 = _collect_hot_stocks(registry, date)
    hot_money, g2 = _collect_hot_money(registry, date)
    anomalies, g3 = _collect_anomalies(registry, date)
    gaps.extend(g1 + g2 + g3)

    statuses = [hot_stocks["status"], hot_money["status"], anomalies["status"]]
    if all(s == "complete" for s in statuses):
        overall = "complete"
    elif any(s in ("complete", "partial") for s in statuses):
        overall = "partial"
    else:
        overall = "source_failed"

    return {
        "schema": SCHEMA,
        "trade_date": date,
        "fetched_at": clock.isoformat(),
        "status": overall,
        "hot_stocks": hot_stocks,
        "hot_money": hot_money,
        "anomaly_analysis": anomalies,
        "gaps": gaps,
    }


def failed(date: str, reason: str, *, now: datetime | None = None) -> dict[str, Any]:
    clock = (now or datetime.now(_TZ)).astimezone(_TZ)
    return {
        "schema": SCHEMA,
        "trade_date": date,
        "fetched_at": clock.isoformat(),
        "status": "source_failed",
        "hot_stocks": {"status": "source_failed", "count": None, "items": []},
        "hot_money": {"status": "source_failed", "group_count": None, "groups": [], "by_stock": []},
        "anomaly_analysis": {
            "status": "source_failed",
            "data_label": "[来源陈述]",
            "raw_total": None,
            "a_share_count": None,
            "was_truncated": None,
            "tag_counts": {},
            "items": [],
        },
        "gaps": [reason],
    }


def _code_aliases(code: Any) -> tuple[str, ...]:
    full = str(code or "").strip().upper()
    if not full:
        return ()
    bare = full.split(".", 1)[0]
    return (full,) if bare == full else (full, bare)


def build_stock_lookup(block: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """按标准代码与 6 位裸码构建只读个股对照字典。"""
    if not isinstance(block, dict) or block.get("schema") != SCHEMA:
        return {}
    index: dict[str, dict[str, Any]] = {}

    def slot(code: str) -> dict[str, Any]:
        entry = index.get(code)
        if entry is None:
            entry = {
                "code": code,
                "hot_rank": None,
                "hot_money_net_yuan": None,
                "hot_money_groups": [],
                "anomalies": [],
            }
            for alias in _code_aliases(code):
                index[alias] = entry
        return entry

    hot = block.get("hot_stocks") or {}
    if hot.get("status") in ("complete", "partial"):
        for item in hot.get("items") or []:
            code = str(item.get("code") or "").strip().upper()
            if code and isinstance(item.get("rank"), int):
                slot(code)["hot_rank"] = item["rank"]

    hm = block.get("hot_money") or {}
    if hm.get("status") in ("complete", "partial"):
        for item in hm.get("by_stock") or []:
            code = str(item.get("code") or "").strip().upper()
            if not code:
                continue
            e = slot(code)
            e["hot_money_net_yuan"] = item.get("hot_money_net_yuan")
            e["hot_money_groups"] = list(item.get("groups") or [])

    anom = block.get("anomaly_analysis") or {}
    if anom.get("status") in ("complete", "partial"):
        for item in anom.get("items") or []:
            code = str(item.get("code") or "").strip().upper()
            if not code:
                continue
            slot(code)["anomalies"].append({
                "tag_name": item.get("tag_name"),
                "keywords": list(item.get("keywords") or []),
                "summary": item.get("summary") or "",
                "data_label": "[来源陈述]",
            })

    return index


def build_review_summary(block: dict[str, Any] | None) -> dict[str, Any] | None:
    """为每日复盘 prefill API 生成有界只读摘要（避免把全量异动全文塞进响应）。"""
    if not isinstance(block, dict) or block.get("schema") != SCHEMA:
        return None
    hot = block.get("hot_stocks") or {}
    hm = block.get("hot_money") or {}
    anom = block.get("anomaly_analysis") or {}
    anom_items = anom.get("items") or []
    limit_up_anomalies = [x for x in anom_items if x.get("tag_code") == "LIMIT_UP"][:30]
    limit_down_anomalies = [x for x in anom_items if x.get("tag_code") == "LIMIT_DOWN"][:20]
    return {
        "schema": SCHEMA,
        "trade_date": block.get("trade_date"),
        "status": block.get("status"),
        "gaps": list(block.get("gaps") or []),
        "hot_stocks": {
            "status": hot.get("status"),
            "data_label": "[事实]",
            "count": hot.get("count"),
            "items": list(hot.get("items") or [])[:30],
        },
        "hot_money": {
            "status": hm.get("status"),
            "data_label": "[事实]",
            "group_count": hm.get("group_count"),
            "groups": list(hm.get("groups") or [])[:12],
            "by_stock": list(hm.get("by_stock") or [])[:20],
        },
        "anomaly_analysis": {
            "status": anom.get("status"),
            "data_label": "[来源陈述]",
            "a_share_count": anom.get("a_share_count"),
            "was_truncated": anom.get("was_truncated"),
            "tag_counts": dict(anom.get("tag_counts") or {}),
            "limit_up_anomalies": limit_up_anomalies,
            "limit_down_anomalies": limit_down_anomalies,
        },
    }


def build_daily_leaders_comparison(
    candidates: list[dict[str, Any]],
    block: dict[str, Any] | None,
) -> dict[str, Any]:
    """为每日最票最终名单（准入与排序确定后）附加只读同花顺对照。"""
    if not isinstance(block, dict) or block.get("schema") != SCHEMA or block.get("status") == "source_failed":
        return {"status": "unavailable", "items": []}
    lookup = build_stock_lookup(block)
    matched_items: list[dict[str, Any]] = []
    for cand in candidates or []:
        if not isinstance(cand, dict):
            continue
        code = str(cand.get("stock_code") or cand.get("code") or "").strip().upper()
        if not code:
            stock_text = str(cand.get("stock") or "")
            m = re.search(r"(\d{6}(?:\.(?:SH|SZ|BJ))?)", stock_text, re.I)
            if m:
                code = m.group(1).upper()
        entry = None
        for alias in _code_aliases(code):
            if alias in lookup:
                entry = lookup[alias]
                break
        if entry is None:
            continue
        if entry["hot_rank"] is None and not entry["hot_money_groups"] and not entry["anomalies"]:
            continue
        matched_items.append({
            "stock": cand.get("stock"),
            "stock_code": entry["code"],
            "sector": cand.get("sector"),
            "hot_rank": entry["hot_rank"],
            "hot_money_net_yuan": entry["hot_money_net_yuan"],
            "hot_money_groups": entry["hot_money_groups"],
            "anomalies": entry["anomalies"][:2],
        })
    return {
        "status": block.get("status"),
        "trade_date": block.get("trade_date"),
        "items": matched_items,
    }


def _fmt_yi(yuan: Any) -> str:
    val = _finite(yuan)
    if val is None:
        return "—"
    if abs(val) >= 1e8:
        return f"{val / 1e8:+.2f}亿"
    return f"{val / 1e4:+.0f}万"


def render_markdown(block: dict[str, Any], date: str) -> str:
    """渲染盘后报告 Markdown 段落。"""
    if not isinstance(block, dict) or block.get("trade_date") != date:
        return "- [事实] 同花顺增量盘后数据日期不符或缺失，待核。"

    lines: list[str] = []
    hot = block.get("hot_stocks") or {}
    if hot.get("status") in ("complete", "partial") and hot.get("items"):
        top_str = "、".join(f"{x['rank']}.{x['name']}({x['code'][:6]})" for x in hot["items"][:15])
        lines.append(f"- **[事实] 同花顺热股榜（Top 15 / 共 {hot.get('count')} 只）**：{top_str}")
    else:
        lines.append("- **[事实] 同花顺热股榜**：待核（来源不可用）")

    hm = block.get("hot_money") or {}
    if hm.get("status") in ("complete", "partial"):
        groups = hm.get("groups") or []
        if groups:
            lines.append(f"- **[事实] 游资龙虎榜聚合（共 {hm.get('group_count')} 组）**：")
            for g in groups[:8]:
                top_stocks = "、".join(
                    f"{s['name']}({_fmt_yi(s.get('hot_money_item_net_yuan'))})"
                    for s in (g.get("stocks") or [])[:4]
                )
                lines.append(
                    f"  - **{g['name']}**（聚合净买 {_fmt_yi(g.get('buying_yuan'))}，上榜 {g.get('stock_count')} 股）：{top_stocks}"
                )
        else:
            lines.append("- **[事实] 游资龙虎榜聚合**：当日无上榜游资席位组。")
    else:
        lines.append("- **[事实] 游资龙虎榜聚合**：待核（来源不可用）")

    anom = block.get("anomaly_analysis") or {}
    if anom.get("status") in ("complete", "partial"):
        tags = anom.get("tag_counts") or {}
        tag_str = " / ".join(f"{k} {v}" for k, v in list(tags.items())[:6]) or "无"
        trunc = "（已截断）" if anom.get("was_truncated") else ""
        lines.append(
            f"- **[来源陈述] 同花顺 A 股异动归因（共 {anom.get('a_share_count')} 条{trunc}）**：{tag_str}"
        )
        lu_samples = [x for x in (anom.get("items") or []) if x.get("tag_code") == "LIMIT_UP"][:6]
        for s in lu_samples:
            kw = "、".join(s.get("keywords") or []) or _clean_summary(s.get("summary"), max_chars=48)
            lines.append(f"  - `{s['code']}` [{s.get('tag_name')}]：{kw}")
    else:
        lines.append("- **[来源陈述] 同花顺 A 股异动归因**：待核（来源不可用）")

    for gap in block.get("gaps") or []:
        lines.append(f"- 缺口提示：{gap}")

    return "\n".join(lines)
