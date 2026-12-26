"""固定事前标准，盘中只保留本地首次满足的观测。盘后核对各槽原件。"""

from datetime import datetime, timedelta
from statistics import median

from services.board_break_intraday import store
from services.course_0408 import ERRORS, require
from services.course_0408_auction import publish
from services.intraday_events.evidence import digest
from services.intraday_events.limit_down_book import _read

from . import DIRECTORY, MODES, VERSION, facts, history, observe, statistics


def _gate(metric):
    """本地试算，只适用于有同口径回放的第一个双槽。"""
    if not metric or metric["after_count"] < 20 or metric["dates"] < 5:
        return "样本不足"
    if metric["after_positive"] is None or metric["after_median"] is None:
        return "结果未核"
    if metric["after_positive"] * 2 <= metric["after_count"] or metric["after_median"] <= 0:
        return "回放后续表现未通过"
    return "本地提醒"


def _baseline(root, prior, sha, stamp):
    require(len(sha) == 64 and all(c in "0123456789abcdef" for c in sha), "基准摘要不合法")
    record = _read(root / DIRECTORY / "replay" / prior / (sha + ".json"), prior)
    require(
        record.get("version") == VERSION
        and digest(record["report"]) == sha
        and record["report"]["days"] == 20
        and record["report"]["observed"]
        and datetime.fromisoformat(prior + "T15:00:00+08:00")
        <= datetime.fromisoformat(record["archived_at"])
        <= stamp,
        "基准档缺失、变更或日期不符",
    )
    evidence = record["report"]
    metrics = {
        k: group["groups"].get("condition", {}).get("yes") for k, group in evidence["aggregate"].items()
    }
    # 弱转强的过程回补口径不同，仅实采可以让该模式的提醒生效。
    if "by_source" in evidence:
        metrics["weak"] = (
            evidence["by_source"]
            .get("live", {})
            .get("weak", {})
            .get("groups", {})
            .get("condition", {})
            .get("yes")
        )
    return metrics


def freeze(root, prior, archive, day, actor, now):
    stamp = now()
    require(
        datetime.fromisoformat(prior + "T15:00:00+08:00")
        <= stamp
        < datetime.fromisoformat(day + "T09:15:00+08:00"),
        "只允许事前冻结",
    )
    require(archive["days"] == 20 and archive["observed"] and archive["aggregate"], "缺前序回放")
    path = root / DIRECTORY / "prepared" / day / "thresholds.json"
    if path.exists():
        return read_thresholds(root, day, prior)
    metrics = _baseline(root, prior, digest(archive), stamp)
    return publish(
        path,
        {
            "trade_date": day,
            "signal_day": prior,
            "version": VERSION,
            "input_by": actor,
            "frozen_at": stamp.isoformat(),
            "replay_sha256": digest(archive),
            "metrics": metrics,
            "gates": {k: _gate(metrics.get(k)) for k in MODES},
        },
    )


def read_thresholds(root, day, prior):
    obj = _read(root / DIRECTORY / "prepared" / day / "thresholds.json", day)
    if not obj:
        return None
    require(
        obj["signal_day"] == prior
        and obj["version"] == VERSION
        and datetime.fromisoformat(prior + "T15:00:00+08:00")
        <= datetime.fromisoformat(obj["frozen_at"])
        < datetime.fromisoformat(day + "T09:15:00+08:00")
        and obj["metrics"]
        == _baseline(root, prior, obj["replay_sha256"], datetime.fromisoformat(obj["frozen_at"]))
        and obj["gates"] == {k: _gate(obj["metrics"].get(k)) for k in MODES},
        "提醒阈值身份错误",
    )
    return obj


def _within(stamp, day, slot):
    t = datetime.fromisoformat(day + "T" + slot + ":00+08:00")
    return slot in facts.SLOTS[1:] and t <= stamp < t + timedelta(minutes=8)


def read_slot(path, day, parent):
    obj = _read(path, day)
    if obj:
        require(
            obj["version"] == VERSION
            and obj["selection_sha256"] == parent
            and obj["input_by"] == "launchd"
            and obj["slot"].replace(":", "") == path.stem
            and _within(datetime.fromisoformat(obj["observed_at"]), day, obj["slot"]),
            "盘中批次来源不符",
        )
    return obj


def read_slots(root, day, parent):
    result = {}
    for path in sorted((root / DIRECTORY / "live" / day).glob("[0-9][0-9][0-9][0-9].json")):
        obj = read_slot(path, day, parent)
        result[obj["slot"]] = obj
    return result


def _new(matrix, earlier, slot, thresholds):
    seen = {(p["mode"], p["code"]) for doc in earlier.values() for p in doc["first"]}
    first = []
    for mode, rows in matrix.items():
        for row in rows:
            if row["condition"] is not True or (mode, row["code"]) in seen:
                continue
            gate = thresholds["gates"][mode] if thresholds and slot == "09:42" else "仅观察"
            first.append({"mode": mode, "code": row["code"], "name": row["name"], "slot": slot, "gate": gate})
    return first


def track(conn, root, day, slot, actor, save, now):
    cal = facts.calendar(conn, day)
    require(cal["is_open"] and _within(now(), day, slot), "盘中槽位已过或未到")
    require(not save or actor == "launchd", "只允许原时钟保存实时结果")
    prior = cal["previous"]
    prepared = facts.read_plan(root, day, prior)
    parent = digest(prepared)
    target = root / DIRECTORY / "live" / day / (slot.replace(":", "") + ".json")

    def build():
        earlier = read_slots(root, day, parent)
        require(not any(s > slot for s in earlier), "禁止追补旧槽")
        if slot in earlier:
            return earlier[slot], None
        try:
            thresholds = read_thresholds(root, day, prior)
            threshold_status = "complete" if thresholds else "missing_data"
        except ERRORS:
            thresholds = None
            threshold_status = "source_failed"
        matrix, proof, weak = observe.window(root, prepared, day, slot, now)
        first = _new(matrix, earlier, slot, thresholds)
        coverage = history._coverage(matrix)
        stamp = now()
        require(_within(stamp, day, slot), "核对完成时已越窗")
        partial = (
            prepared["signal"]["status"] != "complete"
            or not thresholds
            or not proof["core_sha256"]
            or any(proof[k]["status"] != "complete" for k in ("prior", "current", "auction"))
            or any(r["known"] != r["expected"] for r in coverage.values())
        )
        doc = {
            "version": VERSION,
            "trade_date": day,
            "signal_day": prior,
            "slot": slot,
            "input_by": actor,
            "selection_sha256": parent,
            "status": "partial" if partial else "complete",
            "observed_at": stamp.isoformat(),
            "matrix": matrix,
            "coverage": coverage,
            "proof": proof,
            "first": first,
            "alerts": [r for r in first if r["gate"] == "本地提醒"],
            "gates": thresholds["gates"] if thresholds else None,
            "thresholds_sha256": digest(thresholds) if thresholds else None,
            "threshold_status": threshold_status,
        }
        return publish(target, doc) if save else doc, weak

    if not save:
        return build()
    with store.lock(target.parent, "slots"):
        return build()


def _after(mode, row, outcome, today):
    if outcome["status"] != "complete":
        return None
    if mode != "mainline":
        return round((outcome["price"] / row["price"] - 1) * 100, 4) if row["price"] else None
    prices = row["basket"]["prices"]
    if len(prices) != row["basket"]["expected"] or not prices:
        return None
    return round(median((today[c]["close"] / price - 1) * 100 for c, price in prices.items()), 4)


def alert_check(slots, *, as_of=None, outcomes=None, today=None):
    """只对 09:42 已提醒的对象做 09:52 对照。额外确认组和原组从同价起算。"""
    first = slots.get("09:42")
    if not first:
        return {"status": "missing_data", "modes": None}
    after_close = outcomes is not None
    result = {"status": "complete", "modes": {}, "after_close": after_close}
    if not first["alerts"]:
        return result
    later = slots.get("09:52")
    if not later:
        end = datetime.fromisoformat(first["trade_date"] + "T10:00:00+08:00")
        pending = not after_close and as_of is not None and as_of < end
        return {"status": "pending" if pending else "missing_data", "modes": None}
    require(first["trade_date"] == later["trade_date"], "提醒与复核日期不符")
    keys = [(a["mode"], a["code"]) for a in first["alerts"]]
    require(len(set(keys)) == len(keys), "本地提醒出现重复")
    matrix = {(m, r["code"]): r for m, rows in later["matrix"].items() for r in rows}
    groups = {}
    for key in keys:
        mode, _ = key
        row = matrix.get(key)
        condition = row.get("condition") if row else None
        tag = "kept" if condition is True else "dropped" if condition is False else "unknown"
        change = None
        if after_close and row and key in outcomes:
            change = _after(mode, row, outcomes[key], today)
        if tag == "unknown" or (after_close and change is None):
            result["status"] = "partial"
        group = groups.setdefault(mode, {"all": [], "kept": [], "dropped": [], "unknown": []})
        group["all"].append(change)
        group[tag].append(change)
    for mode, group in groups.items():
        result["modes"][mode] = {}
        for tag, values in group.items():
            known = [v for v in values if v is not None]
            result["modes"][mode][tag] = {
                "count": len(values),
                "known": len(known) if after_close else None,
                "positive": sum(v > 0 for v in known) if known else None,
                "median": round(median(known), 4) if known else None,
            }
    return result


def feedback(root, day, prior, today):
    prepared = facts.read_plan(root, day, prior)
    slots = read_slots(root, day, digest(prepared))
    signal = prepared["signal"]
    # 09:42 未封存就不计算该时点的条件。保留次日原名单的收盘表现。
    if "09:42" in slots:
        matrix = slots["09:42"]["matrix"]
    else:
        matrix = observe.unavailable(signal)
    events = statistics.measure(signal, matrix, [(day, today)], proof=slots.get("09:42", {}).get("proof"))
    outcomes = {(e["mode"], e["code"]): e["outcomes"]["1"] for e in events}
    first = []
    for doc in slots.values():
        keyed = {(k, r["code"]): r for k, rows in doc["matrix"].items() for r in rows}
        for item in doc["first"]:
            key = (item["mode"], item["code"])
            first.append(dict(item, after=_after(item["mode"], keyed[key], outcomes[key], today)))
    absent = [s for s in facts.SLOTS[1:] if s not in slots]
    return {
        "status": "partial"
        if absent
        or not today
        or any(s["status"] != "complete" for s in slots.values())
        or any(r["status"] != "complete" for r in outcomes.values())
        else "complete",
        "sampled": sorted(slots),
        "missing": absent,
        "first": first,
        "alert_check": alert_check(slots, outcomes=outcomes, today=today),
        "events": events,
        "summary": statistics.aggregate(events),
        "slot_sha256": {s: digest(obj) for s, obj in slots.items()},
    }
