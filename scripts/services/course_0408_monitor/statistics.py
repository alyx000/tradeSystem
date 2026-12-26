"""固定样本按股日或题材日统计。次日、持续性与盘中出现后的结果各自保留分母。"""

from collections import Counter
from statistics import median

from . import MODES, metrics

LABELS = {
    "condition": "09:42 条件",
    "strong": "量达 5 日均量 1.5 倍",
    "reexpand": "缩量再放量",
    "over_max": "超过整段阳线最大量",
    "above_trend": "多头排列",
    "mixed": "10% 与 20% 同现",
    "at_least_ten": "至少十家涨停",
    "preferred": "优先分歧",
    "rising": "竞价抬升",
    "continued": "两次高于开盘",
    "theme": "细题材同步",
    "industry": "同行业同步",
    "core": "细题材与事前核心同步",
}


def _basket(seed, catalog, row, future):
    members = seed["limits"]
    result = {}
    for n in (1, 3, 5):
        if len(future) < n:
            result[str(n)] = {"status": "not_due"}
            continue
        outcome = {"status": "missing_data", "reason": "涨停组空缺、冲突或成分行情未齐"}
        result[str(n)] = outcome
        if not members or seed["uncertain"] or any(c not in catalog for c in members):
            continue
        prev = {c: catalog[c]["close"] for c in members}
        path = []
        for d, bars in future[:n]:
            if any(
                c not in bars
                or bars[c]["trade_date"] != d
                or bars[c]["adj_factor"] != catalog[c]["factor"]
                or abs(bars[c]["pre_close"] - prev[c]) >= 0.005
                for c in members
            ):
                break
            prev = {c: bars[c]["close"] for c in members}
            path.append(median((prev[c] / catalog[c]["close"] - 1) * 100 for c in members))
        if len(path) != n:
            continue
        # 题材不持有一只股票的高低点。单独记中位数由正转非正。
        changes = row["basket"]["prices"]
        after = None
        if all(c in changes for c in members):
            after = round(median((prev[c] / changes[c] - 1) * 100 for c in members), 4)
        outcome.pop("reason")
        outcome.update(
            status="complete",
            date=future[n - 1][0],
            ret=round(path[-1], 4),
            positive=path[-1] > 0,
            held=min(path) > 0,
            after=after,
            broke=min(path) <= 0,
        )
    return result


def _features(mode, seed, row):
    flags = {"condition": row["condition"]}
    if mode == "mainline":
        flags.update(mixed=seed.get("mixed"), at_least_ten=seed.get("at_least_ten"))
        return flags
    for key in ("theme", "industry"):
        flags[key] = (row[key] or {}).get("sync")
    flags["core"] = (row["theme"] or {}).get("core_sync")
    if mode == "weak":
        flags.update(
            preferred=seed["preferred"],
            rising=row["early"].get("rising"),
            continued=row["early"].get("continued"),
        )
    if mode == "volume":
        flags.update(strong=seed.get("strong"), reexpand=seed.get("reexpand", False))
    if mode == "string":
        flags.update(
            over_max=seed.get("over_max"),
            above_trend=seed["trend"] == "多头" if seed.get("trend") in ("多头", "空头", "交错") else None,
        )
    return flags


def _paired(seeds, rows, excluded):
    """事前名单保持完整。仅允许本槽有剔除凭证的证券缺行，其余仍须顺序、身份完全相符。"""
    expected = [s["code"] for s in seeds if s["code"][:6] not in excluded]
    indexed = {r["code"]: r for r in rows}
    if len(indexed) != len(rows) or expected != list(indexed):
        raise ValueError("逐项跟踪顺序不符")
    for seed in seeds:
        yield seed, indexed.get(seed["code"])


def measure(signal, matrix, future, *, proof=None):
    excluded = (proof or {}).get("selection_risk", {}).get("excluded", {})
    if not isinstance(excluded, dict) or any(
        not isinstance(v, dict) or not v.get("reason") for v in excluded.values()
    ):
        raise ValueError("风险剔除凭证不完整")
    events = []
    for mode in MODES:
        blocked = {} if mode == "mainline" else excluded
        for seed, row in _paired(signal["models"][mode], matrix[mode], blocked):
            if mode == "mainline":
                outcomes = _basket(seed, signal["catalog"], row, future)
            else:
                outcomes = metrics.horizons(seed, future)
                for obj in outcomes.values():
                    if obj["status"] == "complete":
                        obj["after"] = (
                            round((obj["price"] / row["price"] - 1) * 100, 4)
                            if row and row["price"]
                            else None
                        )
            # 被剔除的对象保留信号日和后续收盘，不能推断当时满足或不满足。
            if row is None:
                flags = _features(
                    mode, seed, {"condition": None, "theme": None, "industry": None, "early": {}}
                )
                flags["selection_excluded"] = True
            else:
                flags = _features(mode, seed, row)
            events.append(
                {
                    "mode": mode,
                    "code": seed["code"],
                    "name": seed["name"],
                    "signal_date": signal["date"],
                    "flags": flags,
                    "outcomes": outcomes,
                }
            )
    return events


def summary(rows, days):
    records = [r["outcomes"][str(days)] for r in rows]
    valid = [x for x in records if x["status"] == "complete"]
    after = [x["after"] for x in valid if x.get("after") is not None]
    return {
        "total": len(records),
        "known": len(valid),
        "pending": sum(x["status"] == "not_due" for x in records),
        "missing": sum(x["status"] == "missing_data" for x in records),
        "missing_reasons": dict(Counter(x["reason"] for x in records if x["status"] == "missing_data")),
        "positive": sum(x["positive"] for x in valid) if valid else None,
        "held": sum(x["held"] for x in valid) if valid else None,
        "broke": sum(x["broke"] for x in valid) if valid else None,
        "median": round(median(x["ret"] for x in valid), 4) if valid else None,
        "after_count": len(after),
        "after_positive": sum(x > 0 for x in after) if after else None,
        "after_median": round(median(after), 4) if after else None,
    }


def aggregate(rows):
    result = {}
    for mode in MODES:
        subset = [r for r in rows if r["mode"] == mode]
        groups = {}
        for key in LABELS:
            if not any(key in r["flags"] for r in subset):
                continue
            groups[key] = {}
            for label, val in (("yes", True), ("no", False), ("unknown", None)):
                match = [r for r in subset if r["flags"].get(key) is val]
                usable = {r["signal_date"] for r in match if r["outcomes"]["1"].get("after") is not None}
                groups[key][label] = dict(
                    summary(match, 1), dates=len(usable), signal_dates=len({r["signal_date"] for r in match})
                )
        result[mode] = {"horizons": {str(n): summary(subset, n) for n in (1, 3, 5)}, "groups": groups}
    return result
