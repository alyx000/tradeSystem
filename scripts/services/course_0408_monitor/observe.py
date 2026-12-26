"""用前一开放日的固定名单和相邻两槽做条件核对。历史补取与原实采分列。"""

from services import course_0408_auction as auction
from services import course_0408_auction_run as runs
from services import course_0408_observe as original
from services.course_0408 import ERRORS, require
from services.intraday_events.evidence import digest

from . import MODES, audit, facts, metrics


def _points(row, replay):
    return ((row.get("auction") or {}).get("checkpoints") if replay else row["live"].get("slots")) or {}


def auction_rows(root, day, prepared, now, *, replay=False, today=None):
    """实时分支仅读 09:42 封存批次，逐项对照联合名单和原四槽。"""
    plan = prepared["signal"]
    packet = plan.get("weak_packet")
    if not packet:
        return {}, {"status": "missing_data", "reason": "前日分歧覆盖缺失"}
    try:
        if replay:
            doc = runs._observe_once(root, day, "replay", packet, today or {}, 0, None, False, now)
        else:
            packet = auction.read_packet(root, day, plan["date"])
            require(
                digest(packet) == prepared["auction_sha256"] and facts.check_auction(plan, packet),
                "分歧名单不一致",
            )
            sha, _ = runs.read_core(root, day, packet, "morning", [])
            path = root / auction.DIRECTORY / "live" / day / "morning.json"
            doc = runs._cached(path, day, "morning")
            require(
                sha and doc["actual_selection_sha256"] == sha and doc["input_by"] == "launchd",
                "联合名单或采集身份不符",
            )
            cutoff = original._clock(day, doc["review_cutoff"])
            stamp = original._clock(day, doc["recorded_at"])
            require(
                runs.in_morning(day, cutoff)
                and cutoff <= stamp <= now()
                and all(r["close"] is None for r in doc["rows"]),
                "早盘身份或价源异常",
            )
            receipts, check = audit.recorded(root, day, packet, cutoff)
            require(
                sha == receipts["selection_sha256"]
                and all(
                    r["live"]["listed"] is True
                    and {s: q[r["code"]] for s, q in check.items() if r["code"] in q} == r["live"]["slots"]
                    for r in doc["rows"]
                ),
                "早盘与逐槽原件冲突",
            )
        rows = {r["code"]: r for r in doc["rows"]}
        require(
            doc["trade_date"] == day
            and digest(packet) == digest(doc["packet"])
            and len(rows) == len(doc["rows"])
            and set(rows) == {r["code"] for r in packet["candidates"]},
            "竞价父批次或明细不符",
        )
        counts = {slot: sum(slot in _points(r, replay) for r in rows.values()) for slot in original.SLOTS}
        proof = {
            "status": doc["status"],
            "sha256": digest(doc),
            "slots": counts,
            "expected": len(rows),
            "source": "replay" if replay else "morning",
            "recorded_at": doc["recorded_at"],
            "listed": sum(r["live"].get("listed") is True for r in rows.values())
            if all(r["live"].get("listed") is not None for r in rows.values())
            else None,
            "final": sum(bool(r["trade"]) for r in rows.values()),
            "confirmed": sum(bool((r["trade"] or {}).get("cross_checked")) for r in rows.values()),
            "minute": {
                s: sum(r["intraday"].get("price_" + s) is not None for r in rows.values())
                for s in ("0935", "0940")
            },
        }
        if not replay:
            proof["receipts"] = receipts["slots"]
            proof["all_four"] = receipts["all_four"]
            proof["slots"] = {slot: obj["observed"] for slot, obj in receipts["slots"].items()}
        return rows, proof
    except ERRORS as exc:
        return {}, {
            "status": "source_failed",
            "reason": "竞价时点或名单证据未核验",
            "error": type(exc).__name__,
        }


def _aligned(signal, quotes):
    valid = {}
    for code, q in quotes.items():
        try:
            if metrics._valid(q) and abs(q["pre_close"] - signal["catalog"][code]["close"]) < 0.005:
                valid[code] = q
        except ERRORS:
            pass
    return valid


def _joint(*values):
    return all(values) if all(type(v) is bool for v in values) else None


def _weak(seed, row, q, replay):
    if not row:
        return None, {}
    direction = row["reconstructed" if replay else "recorded"]
    points = _points(row, replay)
    trade = row.get("trade")
    opening = row.get("opening")
    evidence = {
        "source": "replay" if replay else "morning",
        "rising": direction.get("rising"),
        "improving": direction.get("improving"),
        "continued": row["prices"].get("continued"),
        "repaired": row["prices"].get("body_repaired"),
        "vs_five": row["ratios"].get("vs_five"),
        "price_0935": row["intraday"].get("price_0935"),
        "price_0940": row["intraday"].get("price_0940"),
        "final": (trade or {}).get("price"),
        "cross_checked": (trade or {}).get("cross_checked"),
        "slots": {k: v.get("time") for k, v in points.items()},
    }
    if (
        not q
        or not opening
        or not trade
        or not row["reference"]
        or abs(q["open"] - opening) >= 0.005
        or abs(row["reference"] - seed["close"]) >= 0.005
        or abs(trade["price"] - opening) >= 0.005
        or trade["lots"] <= 0
        or set(points) != set(original.SLOTS)
    ):
        return None, evidence
    return _joint(evidence["rising"], evidence["continued"], q["price"] > opening), evidence


def evaluate(signal, previous, current, weak_map, cores, replay):
    prev, now = (_aligned(signal, q) for q in (previous, current))
    # 两槽的开盘参考必须一致。剔除冲突证券，不影响其他证券。
    for code in prev.keys() & now.keys():
        if abs(prev[code]["open"] - now[code]["open"]) >= 0.005:
            del prev[code], now[code]
    out = {k: [] for k in MODES}
    linked = {}
    for mode, items in signal["models"].items():
        for seed in items:
            code = seed["code"]
            row = {"code": code, "name": seed["name"]}
            if mode == "mainline":
                first, last = (metrics.theme(seed, q) for q in (prev, now))
                test = _joint(first["majority"], last["majority"]) if seed["at_least_ten"] else False
                if seed["uncertain"] or seed["at_least_ten"] is None:
                    test = None
                row.update(before=first, basket=last, condition=test)
            else:
                if code not in linked:
                    linked[code] = metrics.link(code, signal, now, cores)
                p, q = prev.get(code), now.get(code)
                row.update(
                    **linked[code],
                    price=(q or {}).get("price"),
                    prior_price=(p or {}).get("price"),
                    change=metrics.change(q),
                    quote_at=(q or {}).get("quote_at"),
                )
                if mode == "weak":
                    test, source = _weak(seed, weak_map.get(code), q, replay)
                    row.update(condition=test, early=source)
                else:
                    over = p["price"] > seed["high"] and q["price"] > seed["high"] if p and q else None
                    sync = (row.get("industry") or {}).get("sync")
                    row.update(condition=_joint(over, sync), over_both=over, threshold=seed["high"])
            out[mode].append(row)
    return out


def unavailable(signal):
    matrix = evaluate(signal, {}, {}, {}, set(), False)
    for rows in matrix.values():
        for row in rows:
            row["condition"] = None
    return matrix


def reviewable_weak(rows, risk):
    """只使用该槽记录的风险剔除项。事后重读不能按最新公告重新选样。"""
    excluded = risk.get("excluded", {})
    return {code: item for code, item in rows.items() if code[:6] not in excluded}


def window(root, prepared, day, slot, now, *, replay=False, today=None):
    plan = prepared["signal"]
    require(slot in facts.SLOTS[1:], "需要连续两个原时槽")
    before = facts.SLOTS[facts.SLOTS.index(slot) - 1]
    cutoff = now()
    prior, a = facts.snapshot(root, day, before, cutoff)
    current, b = facts.snapshot(root, day, slot, cutoff)
    cores, sha = facts.core_roster(root, day, plan["date"])
    weak, proof = auction_rows(root, day, prepared, now, replay=replay, today=today)
    from services.selection_risk import SelectionRisk

    risk = SelectionRisk(day, slot)
    matrix = evaluate(plan, prior, current, weak, cores, replay)
    for key in ("weak", "volume", "string"):
        matrix[key] = risk.keep(matrix[key])
    return (
        matrix,
        {
            "selection_risk": risk.audit,
            "prior": a,
            "current": b,
            "auction": proof,
            "core_sha256": sha,
            "core_count": len(cores) if sha else None,
        },
        reviewable_weak(weak, risk.audit),
    )
