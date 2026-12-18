"""按接口提取事实快照和关联实体。这里只转换字段，写入与异常处理由采集服务负责。"""
from __future__ import annotations

from typing import Any, NamedTuple

_INDUSTRY_FLOW = {"moneyflow_ind_ths", "moneyflow_ind_dc"}
_CONCEPT_FLOW = {"moneyflow_cnt_ths", "moneyflow_concept_dc"}
_SECTOR_FLOW = _INDUSTRY_FLOW | _CONCEPT_FLOW


class MarketSnapshot(NamedTuple):
    fact_type: str
    subject_name: str
    facts: dict[str, Any]
    subject_code: str = "CN"


def _institution_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    # 净额前十沿用完整榜单，只有 positive_net_count 限定正净额。
    top_positive = sorted(
        rows,
        key=lambda item: float(item.get("net_amount", 0) or 0),
        reverse=True,
    )[:10]
    return {
        "record_count": len(rows),
        "positive_net_count": sum(1 for item in rows if float(item.get("net_amount", 0) or 0) > 0),
        "top_positive_stocks": [
            {
                "code": item.get("code"),
                "name": item.get("name"),
                "reason": item.get("reason"),
                "net_amount": float(item.get("net_amount", 0) or 0),
            }
            for item in top_positive
        ],
    }


def _highest_board(rows: list[dict[str, Any]]) -> int:
    highest_board = 0
    for row in rows:
        for key in ("height", "step", "limit_times"):
            value = row.get(key)
            try:
                highest_board = max(highest_board, int(value))
                break
            except (TypeError, ValueError):
                continue
    return highest_board


def market_snapshot(name: str, data: Any, *, target_date: str) -> MarketSnapshot | None:
    if name == "margin":
        if not isinstance(data, dict):
            return None
        facts = {
            "trade_date": data.get("trade_date", target_date),
            "total_rzye_yi": data.get("total_rzye_yi"),
            "total_rqye_yi": data.get("total_rqye_yi"),
            "total_rzrqye_yi": data.get("total_rzrqye_yi"),
            "exchanges": data.get("exchanges", []),
        }
        return MarketSnapshot("margin_stats", "A股市场", facts)

    # 北向净额口径存疑，moneyflow_hsgt 仅归档原始回包，不派生资金流快照。
    if name not in _SECTOR_FLOW and name not in (
        "top_inst", "daily_info", "limit_step", "limit_cpt_list", "moneyflow_mkt_dc",
    ):
        return None
    rows = _dict_rows(data)
    if not rows:
        return None
    if name == "top_inst":
        return MarketSnapshot("watchlist_context", "龙虎榜机构席位", _institution_stats(rows))
    if name == "daily_info":
        return MarketSnapshot("market_stats", "A股市场交易统计", {"record_count": len(rows), "rows": rows[:30]})
    if name == "limit_step":
        return MarketSnapshot("limit_ladder", "连板天梯", {
            "record_count": len(rows), "highest_board": _highest_board(rows), "rows": rows[:50],
        })
    if name == "limit_cpt_list":
        return MarketSnapshot("strongest_sectors", "最强板块统计", {
            "record_count": len(rows), "top_sectors": rows[:20],
        })
    if name in _SECTOR_FLOW:
        code = "THS" if name.endswith("_ths") else "DC"
        facts = {"record_count": len(rows), "top_rows": rows[:20], "unit": "yi"}
        if name in _INDUSTRY_FLOW:
            return MarketSnapshot("sector_fund_flow", "板块资金流向", facts, code)
        return MarketSnapshot("concept_fund_flow", "概念板块资金流向", facts, code)
    if name == "moneyflow_mkt_dc":
        return MarketSnapshot("market_moneyflow", "大盘资金流向", rows[0] if len(rows) == 1 else {"rows": rows[:10]})
    return None


def _dict_rows(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    return [data] if isinstance(data, dict) else []


def fact_entities(interface_name: str, data: Any) -> list[dict[str, Any]]:
    """快照和实体分别截断，先按原序取行，再过滤缺少名称的对象。"""
    rows = _dict_rows(data)
    entities: list[dict[str, Any]] = []

    if interface_name == "top_inst":
        for row in rows:
            code = str(row.get("code", "") or "").upper()
            name = str(row.get("name", "") or "").strip()
            if not code or not name:
                continue
            entities.append(
                {
                    "entity_type": "stock",
                    "entity_code": code,
                    "entity_name": name,
                    "role": "top_ranked",
                    "attributes": {
                        "reason": row.get("reason", ""),
                        "buy_amount": float(row.get("buy_amount", 0) or 0),
                        "sell_amount": float(row.get("sell_amount", 0) or 0),
                        "net_amount": float(row.get("net_amount", 0) or 0),
                    },
                }
            )

    if interface_name == "block_trade":
        for row in rows:
            code = str(row.get("code") or row.get("ts_code") or "").upper()
            name = str(row.get("name", "") or "").strip()
            if not code or not name:
                continue
            entities.append(
                {
                    "entity_type": "stock",
                    "entity_code": code,
                    "entity_name": name,
                    "role": "mentioned",
                    "attributes": {
                        key: row.get(key)
                        for key in ("price", "vol", "amount", "buyer", "seller", "trade_date")
                        if key in row
                    },
                }
            )

    if interface_name == "limit_cpt_list":
        for row in rows[:20]:
            sector_code = str(row.get("ts_code") or row.get("code") or "").strip()
            sector_name = str(
                row.get("name")
                or row.get("concept_name")
                or row.get("industry_name")
                or row.get("sector_name")
                or ""
            ).strip()
            if not sector_name:
                continue
            entities.append(
                {
                    "entity_type": "sector",
                    "entity_code": sector_code or None,
                    "entity_name": sector_name,
                    "role": "top_ranked",
                    "attributes": {
                        key: row.get(key)
                        for key in ("trade_date", "amount", "up_num", "rank", "pct_chg")
                        if key in row
                    },
                }
            )

    if interface_name in _SECTOR_FLOW:
        for row in rows[:30]:
            sector_code = str(row.get("ts_code") or row.get("code") or "").strip()
            sector_name = str(
                row.get("name")
                or row.get("板块名称")
                or row.get("industry_name")
                or row.get("concept_name")
                or ""
            ).strip()
            if not sector_name:
                continue
            entities.append(
                {
                    "entity_type": "sector",
                    "entity_code": sector_code or None,
                    "entity_name": sector_name,
                    "role": "mentioned",
                    "attributes": row,
                }
            )
    return entities
