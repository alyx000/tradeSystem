"""单日周线回撤复算，仅输出本机现有数据能够核验的结果。"""

from pathlib import Path

from .data.point_in_time import Market
from .registry import strategy


def _batch(meta, signals):
    stage = meta["stage"]
    if not meta["verified"]:
        return {
            "stage": stage,
            "status": meta["status"],
            "reason": meta["reason"],
            "matches": None,
        }
    risk = meta.get("selection_risk", {})
    status = meta["status"] if risk.get("status") == "ok" else "partial"
    return {
        "stage": stage,
        "status": status,
        "available_at": meta["available_at"],
        "rules": meta["rules"],
        "lookback_start": meta.get("lookback_start"),
        "universe": meta["universe"],
        "evaluated": meta["evaluated"],
        "source_gaps": meta["source_gaps"],
        "selection_risk": {
            key: risk.get(key)
            for key in ("status", "cutoff", "cninfo_status", "kaipanla_status")
        },
        "excluded": meta["excluded"],
        "matches": [
            {"code": signal.code, "name": signal.name, "reason": signal.reason}
            for signal in signals
            if signal.stage == stage
        ],
    }


def scan(root: Path, day: str) -> dict:
    """复用周线原模型、交易日历和当时可用的风险筛选，不启动导入和评分。"""
    with Market(root, day, day) as market:
        book = strategy("weekly-dip").replay(market)
    batches = [_batch(row, book.signals) for row in book.batches]
    if not any(row["verified"] for row in book.batches):
        status = "source_failed"
    elif all(row["status"] == "complete" for row in batches):
        status = "complete"
    else:
        status = "partial"
    return {
        "date": day,
        "status": status,
        "local_only": True,
        "origin": "recomputed",
        "batches": batches,
    }
