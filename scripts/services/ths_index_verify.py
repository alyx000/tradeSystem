"""同花顺一手概念 / 地域 / 特色指数 / 行业目录与成分核验服务（纯只读）。

功能：
1. 查询扶摇一手目录（cn_concept / region / tszs / industry），支持关键词过滤；
2. 查询单只指数/板块当前成分股，可选与 Tushare `ths_member` 并排对账；
3. 将扶摇 `cn_concept` 目录及指定概念成分股与 Tushare `ths_index(type='N')` / `ths_member` 做差异核验。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from utils.theme_membership import member_basis, MemberEvidenceError

_TZ = ZoneInfo("Asia/Shanghai")
TAGS = ("cn_concept", "region", "tszs", "industry")


def fetch_catalog(registry: Any, tag: str = "cn_concept", *, keyword: str = "") -> dict[str, Any]:
    """查询指定 tag（或 all）的同花顺一手目录。"""
    norm_tag = str(tag or "cn_concept").strip().lower()
    tags = TAGS if norm_tag == "all" else (norm_tag,)
    kw = str(keyword or "").strip().lower()
    catalogs: dict[str, Any] = {}
    gaps: list[str] = []

    for t in tags:
        res = registry.call("get_ths_index_catalog_hithink", t)
        if not res.success or not isinstance(res.data, dict):
            catalogs[t] = {"status": "source_failed", "count": None, "items": [], "error": res.error}
            gaps.append(f"{t}: {res.error}")
            continue
        items = list(res.data.get("items") or [])
        filtered = [x for x in items if not kw or kw in x["name"].lower() or kw in x["thscode"].lower()]
        catalogs[t] = {
            "status": "complete",
            "source": res.source,
            "timestamp": res.data.get("timestamp"),
            "total_count": len(items),
            "count": len(filtered),
            "items": filtered,
        }

    ok_cnt = sum(1 for v in catalogs.values() if v["status"] == "complete")
    status = "complete" if ok_cnt == len(tags) else ("partial" if ok_cnt > 0 else "source_failed")
    return {
        "schema": "ths-index-catalog-v1",
        "checked_at": datetime.now(_TZ).isoformat(),
        "status": status,
        "keyword": keyword or None,
        "catalogs": catalogs,
        "gaps": gaps,
    }


def fetch_members(registry: Any, code: str, *, compare_tushare: bool = False) -> dict[str, Any]:
    """查询单只同花顺指数/板块一手成分股；可选与 Tushare 当日快照交叉对账。"""
    norm_code = str(code or "").strip().upper()
    res = registry.call("get_ths_index_constituents_hithink", norm_code)
    if not res.success or not isinstance(res.data, dict):
        return {
            "schema": "ths-index-members-v1",
            "checked_at": datetime.now(_TZ).isoformat(),
            "code": norm_code,
            "status": "source_failed",
            "count": None,
            "items": [],
            "gaps": [res.error or "同花顺成分获取失败"],
        }

    items = list(res.data.get("items") or [])
    result: dict[str, Any] = {
        "schema": "ths-index-members-v1",
        "checked_at": datetime.now(_TZ).isoformat(),
        "code": norm_code,
        "status": "complete",
        "source": res.source,
        "timestamp": res.data.get("timestamp"),
        "count": len(items),
        "items": items,
        "gaps": [],
    }
    if compare_tushare:
        result["tushare_comparison"] = _compare_members_with_tushare(registry, norm_code, items)
    return result


def _compare_members_with_tushare(registry: Any, code: str, ht_items: list[dict[str, Any]]) -> dict[str, Any]:
    today = datetime.now(_TZ).date().isoformat()
    ts_res = registry.call_specific("tushare", "get_theme_member_snapshot", today, [code])
    if not ts_res.success or not isinstance(ts_res.data, dict):
        return {"status": "unavailable", "error": ts_res.error}
    theme_block = (ts_res.data.get("themes") or {}).get(code) or {}
    if theme_block.get("status") != "complete":
        return {"status": "unavailable", "error": theme_block.get("error") or "tushare 成分不完整"}

    rows = theme_block.get("rows") or []
    try:
        basis = member_basis(rows, today)
    except MemberEvidenceError as exc:
        return {"status": "unavailable", "error": str(exc)}
    if basis != theme_block.get("basis", "is_new"):
        return {"status": "unavailable", "error": "成分有效性依据不一致"}
    ht_map = {x["thscode"]: x["name"] for x in ht_items}
    ts_map = {
        r["con_code"]: str(r.get("con_name") or "").strip()
        for r in rows if (basis == "trade_date" or r.get("is_new") == "Y") and r.get("con_code")
    }
    overlap = sorted(ht_map.keys() & ts_map.keys())
    only_ht = [{"code": c, "name": ht_map[c]} for c in sorted(ht_map.keys() - ts_map.keys())]
    only_ts = [{"code": c, "name": ts_map[c]} for c in sorted(ts_map.keys() - ht_map.keys())]
    return {
        "status": "complete",
        "hithink_count": len(ht_map),
        "tushare_count": len(ts_map),
        "overlap_count": len(overlap),
        "only_in_hithink_count": len(only_ht),
        "only_in_tushare_count": len(only_ts),
        "exact_match": len(only_ht) == 0 and len(only_ts) == 0,
        "only_in_hithink": only_ht[:50],
        "only_in_tushare": only_ts[:50],
    }


def verify_concepts_against_tushare(registry: Any, codes: list[str] | None = None) -> dict[str, Any]:
    """将同花顺一手 cn_concept 目录与 Tushare 概念目录对账，并可选逐板块对账成分股。"""
    today = datetime.now(_TZ).date().isoformat()
    ht_cat = registry.call("get_ths_index_catalog_hithink", "cn_concept")
    ts_cat = registry.call_specific("tushare", "get_concept_catalog_snapshot", today)

    catalog_diff: dict[str, Any] = {"status": "source_failed"}
    gaps: list[str] = []
    if not ht_cat.success or not isinstance(ht_cat.data, dict):
        gaps.append(f"同花顺概念目录失败：{ht_cat.error}")
    if not ts_cat.success or not isinstance(ts_cat.data, dict):
        gaps.append(f"Tushare概念目录失败：{ts_cat.error}")

    if ht_cat.success and ts_cat.success:
        ht_map = {x["thscode"]: x["name"] for x in (ht_cat.data.get("items") or [])}
        ts_map = {r["ts_code"]: str(r.get("name") or "").strip() for r in (ts_cat.data.get("rows") or [])}
        overlap = sorted(ht_map.keys() & ts_map.keys())
        only_ht = [{"code": c, "name": ht_map[c]} for c in sorted(ht_map.keys() - ts_map.keys())]
        only_ts = [{"code": c, "name": ts_map[c]} for c in sorted(ts_map.keys() - ht_map.keys())]
        name_diffs = [
            {"code": c, "hithink_name": ht_map[c], "tushare_name": ts_map[c]}
            for c in overlap
            if ht_map[c] != ts_map[c]
        ]
        catalog_diff = {
            "status": "complete",
            "hithink_count": len(ht_map),
            "tushare_count": len(ts_map),
            "overlap_count": len(overlap),
            "only_in_hithink_count": len(only_ht),
            "only_in_tushare_count": len(only_ts),
            "name_diff_count": len(name_diffs),
            "only_in_hithink": only_ht[:50],
            "only_in_tushare": only_ts[:50],
            "name_diffs": name_diffs[:50],
        }

    member_diffs: dict[str, Any] = {}
    for raw_code in codes or []:
        c = str(raw_code or "").strip().upper()
        if not c:
            continue
        m = fetch_members(registry, c, compare_tushare=True)
        member_diffs[c] = m.get("tushare_comparison") or {"status": m["status"], "gaps": m.get("gaps")}

    overall = "complete" if catalog_diff.get("status") == "complete" and not gaps else (
        "partial" if catalog_diff.get("status") == "complete" or any(v.get("status") == "complete" for v in member_diffs.values()) else "source_failed"
    )
    return {
        "schema": "ths-concept-cross-verify-v1",
        "trade_date": today,
        "checked_at": datetime.now(_TZ).isoformat(),
        "status": overall,
        "catalog_comparison": catalog_diff,
        "member_comparisons": member_diffs,
        "gaps": gaps,
    }
