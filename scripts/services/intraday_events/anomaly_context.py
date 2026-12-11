"""盘中异动推送的同花顺实时归因与小时人气飙升补充（只读、失败隔离）。

职责边界：
- 仅在当批存在待推送个股异动（alert.anchors 非空）时触发，不拖慢静默采样批次；
- 严格核验响应时间戳落在当日上海自然日，拒绝陈旧跨日归因；
- 异动归因标为 [来源陈述]，小时飙升榜排名标为 [事实]；
- 任何来源缺失或异常均静默降级，绝不阻断采样归档或钉钉投递，不改写原始价量字段。
"""
from __future__ import annotations

from datetime import datetime
import re
from typing import Any
from zoneinfo import ZoneInfo

_TZ = ZoneInfo("Asia/Shanghai")
_DISCLAIMER_RE = re.compile(r"\s*（免责声明：.*", re.S)


def _same_shanghai_day(ts_ms: Any, target_day: str) -> bool:
    if isinstance(ts_ms, bool) or not isinstance(ts_ms, (int, float)) or ts_ms <= 0:
        return False
    dt = datetime.fromtimestamp(float(ts_ms) / 1000.0, _TZ)
    return dt.date().isoformat() == target_day


def _clean_text(text: Any, max_chars: int = 80) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    raw = _DISCLAIMER_RE.sub("", raw).strip()
    compact = re.sub(r"\s+", " ", raw)
    if len(compact) <= max_chars:
        return compact
    return compact[: max_chars - 1].rstrip() + "…"


def _has_capability(registry: Any, method_name: str) -> bool:
    providers = getattr(registry, "providers", None)
    if isinstance(providers, list):
        return any(getattr(p, "supports", lambda _: False)(method_name) for p in providers)
    return hasattr(registry, "call")


def enrich_anchor_alerts(registry: Any, alert: dict[str, Any], captured_at: str) -> dict[str, Any]:
    """为当批命中提醒的个股附加同花顺当日异动归因与小时飙升排名。"""
    anchors = alert.get("anchors") if isinstance(alert, dict) else None
    if not anchors or registry is None:
        return {"status": "skipped", "matched": 0}

    target_day = datetime.fromisoformat(captured_at).astimezone(_TZ).date().isoformat()
    codes = list(dict.fromkeys(
        str(row.get("code") or "").strip().upper()
        for row in anchors
        if isinstance(row, dict) and str(row.get("code") or "").strip()
    ))
    if not codes:
        return {"status": "skipped", "matched": 0}

    anomalies_by_code: dict[str, dict[str, Any]] = {}
    skyrocket_by_code: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    attempted = False

    if _has_capability(registry, "get_intraday_anomaly_stocks"):
        attempted = True
        try:
            res = registry.call("get_intraday_anomaly_stocks", codes)
            if res.success and isinstance(res.data, dict):
                if _same_shanghai_day(res.data.get("timestamp"), target_day):
                    for item in res.data.get("items") or []:
                        if not isinstance(item, dict):
                            continue
                        code = str(item.get("thscode") or "").strip().upper()
                        if not code or code in anomalies_by_code:
                            continue
                        keywords = [str(k).strip() for k in (item.get("keyword_list") or []) if str(k).strip()]
                        summary = _clean_text(item.get("analysis_content"), max_chars=80)
                        tag_name = str(item.get("tag_name") or "").strip()
                        if keywords or summary or tag_name:
                            anomalies_by_code[code] = {
                                "tag_name": tag_name,
                                "keywords": keywords[:4],
                                "summary": summary,
                            }
                else:
                    errors.append("同花顺盘中异动时间戳非当日")
            elif getattr(res, "error", None):
                errors.append(f"异动归因不可用({res.error})")
        except Exception as exc:
            errors.append(f"异动归因异常({type(exc).__name__})")

    if _has_capability(registry, "get_skyrocket_list"):
        attempted = True
        try:
            res = registry.call("get_skyrocket_list", period="hour", limit=50)
            if res.success and isinstance(res.data, dict):
                if _same_shanghai_day(res.data.get("timestamp"), target_day):
                    for item in res.data.get("items") or []:
                        if not isinstance(item, dict):
                            continue
                        code = str(item.get("thscode") or "").strip().upper()
                        rank = item.get("rank")
                        if not code or not isinstance(rank, int) or code in skyrocket_by_code:
                            continue
                        skyrocket_by_code[code] = {
                            "rank": rank,
                            "rank_change": item.get("rank_change") if isinstance(item.get("rank_change"), int) else None,
                            "rank_trend": item.get("rank_trend"),
                        }
                else:
                    errors.append("同花顺小时飙升榜时间戳非当日")
            elif getattr(res, "error", None):
                errors.append(f"飙升榜不可用({res.error})")
        except Exception as exc:
            errors.append(f"飙升榜异常({type(exc).__name__})")

    if not attempted:
        return {"status": "unavailable", "matched": 0}

    matched = 0
    for row in anchors:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip().upper()
        anom = anomalies_by_code.get(code)
        sky = skyrocket_by_code.get(code)
        if not anom and not sky:
            continue
        ctx: dict[str, Any] = {
            "source": "hithink:anomaly_analysis_stock",
            "captured_day": target_day,
        }
        if anom:
            ctx.update(
                data_label="[来源陈述]",
                tag_name=anom["tag_name"],
                keywords=anom["keywords"],
                summary=anom["summary"],
            )
        if sky:
            ctx.update(
                skyrocket_hour_rank=sky["rank"],
                skyrocket_rank_change=sky["rank_change"],
                skyrocket_rank_trend=sky["rank_trend"],
            )
        row["hithink_context"] = ctx
        matched += 1

    meta = {
        "status": "complete" if not errors else ("partial" if matched else "unavailable"),
        "matched": matched,
        "requested": len(codes),
        "errors": errors,
    }
    alert["hithink_enrichment"] = meta
    return meta


def format_hithink_context_line(row: dict[str, Any]) -> str:
    """将单只个股的同花顺实时归因/小时飙升榜压缩为 1 行可读附注；无资料返回空串。"""
    ctx = row.get("hithink_context") if isinstance(row, dict) else None
    if not isinstance(ctx, dict):
        return ""
    parts: list[str] = []
    keywords = [str(k).strip() for k in (ctx.get("keywords") or []) if str(k).strip()]
    summary = str(ctx.get("summary") or "").strip()
    tag_name = str(ctx.get("tag_name") or "").strip()
    reason_body = "、".join(keywords[:4]) if keywords else summary
    if reason_body:
        tag_label = f"（{tag_name}）" if tag_name else ""
        parts.append(f"[来源陈述] 同花顺异动{tag_label}：{reason_body}")

    rank = ctx.get("skyrocket_hour_rank")
    if isinstance(rank, int) and rank > 0:
        rc = ctx.get("skyrocket_rank_change")
        delta = ""
        if isinstance(rc, int) and rc > 0:
            delta = f"（↑{rc}）"
        elif isinstance(rc, int) and rc < 0:
            delta = f"（↓{abs(rc)}）"
        prefix = "" if parts else "[事实] "
        parts.append(f"{prefix}同花顺小时飙升榜第 {rank} 名{delta}")

    if not parts:
        return ""
    return "> " + "；".join(parts)
