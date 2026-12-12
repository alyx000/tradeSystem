"""Bounded, factual role evidence for a single candidate run; no extra fetching."""
from __future__ import annotations

import math
from typing import Any

from services.daily_leaders.selection import normalize_sector_key, stock_identity_key


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def attach_role_evidence(items: list[dict[str, Any]], date: str) -> list[dict[str, Any]]:
    """Compare only admitted candidates; never claim complete sector coverage.

    This path has no dated multi-bar price evidence. Trend remains uncomputed;
    neither a pool identity, a model statement nor today's turnover proves it.
    """
    result = []
    for original in items:
        item = dict(original)
        sector = normalize_sector_key(item.get("sector"))
        peers = {stock_identity_key(peer): peer for peer in items
                 if normalize_sector_key(peer.get("sector")) == sector}
        amounts = {key: _number(peer.get("amount_yi")) for key, peer in peers.items()}
        valid = {key: value for key, value in amounts.items() if value is not None and value >= 0}
        complete = bool(peers) and len(valid) == len(peers) and sector not in {"", "未分类"}
        max_amount = max(valid.values()) if valid else None
        winners = [key for key, value in valid.items() if value == max_amount]
        capacity_leading = complete and len(peers) >= 2 and stock_identity_key(item) in winners
        item["role_evidence"] = {
            "version": 1, "trade_date": date, "scope": "admitted_candidates_only",
            "sector": sector, "peer_codes": list(peers), "peer_count": len(peers),
            "capacity": {"status": "complete" if complete else "partial",
                         "leading": capacity_leading, "tied": len(winners) > 1,
                         "amount_yi": _number(item.get("amount_yi")),
                         "max_amount_yi": max_amount},
            "trend": {"status": "uncomputed", "reason": "missing_dated_multibar_evidence"},
            "limit_height": _number(item.get("limit_height")),
            "pct_chg": _number(item.get("pct_chg")),
            "board_type": item.get("board_type"),
        }
        result.append(item)
    return result


def enforce_role_evidence(items: list[dict[str, Any]], *, llm_ok: bool) -> list[dict[str, Any]]:
    """Downgrade unsupported capacity/trend claims, without inventing another role."""
    result = []
    for original in items:
        item = dict(original)
        card = item.get("role_evidence") or {}
        role = item.get("llm_role") if llm_ok else item.get("fallback_role")
        if role in {"趋势中军", "容量领先"}:
            capacity = card.get("capacity") or {}
            # No trend producer is integrated yet, so even an injected 'complete'
            # field cannot grant a trend identity. Enabling it needs dated evidence.
            if role == "趋势中军" or capacity.get("leading") is not True:
                item["review_status"] = "备选"
                item["role_evidence_gap"] = (
                    "缺少可核验的多日日线趋势证据" if role == "趋势中军"
                    else "缺少完整的候选内容量对照（至少两只同板块候选）"
                )
        result.append(item)
    return result
