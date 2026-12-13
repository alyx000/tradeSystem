"""按归档身份分别统计信号、候选、名单、对局与反馈覆盖。"""

from __future__ import annotations

from collections import Counter, defaultdict

from ..metrics.study import METRICS
from ..registry import strategy


def describe(market, book, job):
    by_slot = []
    index = defaultdict(list)
    for b in book.batches:
        if not b.get("outside_session"):
            index[b["strategy"], b["day"], b["stage"]].append(b)
    for day in market.days:
        for name in job.strategies:
            for stage in strategy(name).stages:
                batches = index[name, day, stage]
                active = [b for b in batches if b["status"] != "skipped"]
                ok = [b for b in active if b["verified"]]
                state = (
                    "unarchived"
                    if not batches
                    else "skipped"
                    if not active
                    else "ambiguous"
                    if len(active) > 1
                    else "unverified"
                    if not ok and active[0]["status"] == "complete"
                    else active[0]["status"]
                )
                by_slot.append(
                    {
                        "strategy": name,
                        "day": day,
                        "stage": stage,
                        "state": state,
                        "batches": [b["batch"] for b in batches],
                        "verified": len(ok),
                        "candidates": sum(b["candidates"] for b in ok) if ok else None,
                    }
                )
    unarchived = sum(b["state"] == "unarchived" for b in by_slot)
    verified = [b for b in book.batches if b["verified"]]
    valid = [b for b in verified if b["status"] == "complete"]
    status = "complete"
    if not verified:
        status = (
            "source_failed"
            if any(
                b["status"] not in ("skipped", "unarchived", "missing_data")
                for b in book.batches
            )
            else "missing_data"
        )
    elif any(b["state"] != "complete" for b in by_slot) or not valid:
        status = "partial"
    opening = [b for b in verified if b["stage"] == "open-review"]
    compared = sum(b.get("opening_compared") or 0 for b in opening)
    formal = sum(b.get("observations") is not None for b in valid)
    signals = book.signals
    return {
        "status": status,
        "signal_source": getattr(market, "signal_source", "legacy_archives"),
        "days": market.days,
        "open_days": len(market.days),
        "batches": len(book.batches),
        "verified_batches": len(verified),
        "complete_batches": len(valid),
        "status_counts": dict(Counter(b["status"] for b in book.batches)),
        "unarchived": unarchived,
        "by_slot": by_slot,
        "population": len(book.population),
        "roles": dict(Counter(r["role"] for r in book.population)),
        "matches": len(book.matches),
        "verified_matches": sum(b.get("matches") or 0 for b in verified),
        "ranked_batches": sum(bool(b.get("ranks")) for b in verified),
        "model_batches": sum(b.get("model_status") == "complete" for b in verified),
        "model_providers": dict(
            Counter(
                (b.get("provider") or "unknown")
                for b in verified
                if b.get("model_status") == "complete"
            )
        ),
        "opening_compared": compared,
        "changes": sum(
            b["opening_changes"] for b in opening if b.get("opening_compared")
        )
        if compared
        else None,
        "missing_comparisons": sum(
            b.get("opening_comparison") != "complete" for b in opening
        ),
        "verified_signals": len(signals),
        "signal_days": len({s.day for s in signals}),
        "complete_signals": sum(s.status == "complete" for s in signals),
        "partial_signals": sum(s.status == "partial" for s in signals),
        "ranked_signals": sum(s.rank is not None for s in signals),
        "observations": sum(s.observed is True for s in signals) if formal else None,
        "formal_batches": formal,
        "securities": len({s.code for s in signals}),
        "features": {
            key: sum(
                getattr(s, key) is not None
                and (key != "sector_pct" or s.sector_status == "complete")
                for s in signals
            )
            for key in (
                "index_above_ma5",
                "index_above_ma20",
                "above_ma5",
                "advance_share",
                "amount_yi",
                "prior_pct",
                "sector_pct",
            )
        },
        "data_gaps": dict(market.gaps),
        "notes": [
            "时槽按区间内所有开放日与策略已知时点列示。未归档可能早于功能上线，不能推断其被调度、发送失败或没有候选。",
            "人次与对局保留可读取的失败批次。只把通过验签及业务核验的记录计作信号，部分批次单列。",
            "数据项缺口包括预热期特征、可选来源与非入选证券。成交缺口和反馈缺口分别统计。",
        ],
    }


def outcome_coverage(market, signals, labels):
    rows = {}
    for n in METRICS:
        horizon = (
            1
            if n.startswith("next_")
            else 5
            if n in ("mfe5", "mae5")
            else int(n[1:])
            if n.startswith("t")
            else 0
        )
        valid = sum(r[n] is not None for r in labels)
        censored = (
            sum(market.shift(s.day, horizon) is None for s in signals) if horizon else 0
        )
        rows[n] = {
            "valid": valid,
            "censored": censored,
            "unavailable": len(signals) - valid - censored,
        }
    return rows
