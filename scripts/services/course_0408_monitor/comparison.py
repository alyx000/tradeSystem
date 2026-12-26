"""只读正式意见与已到期结果。早盘复核严格从意见完成后的 09:52 实采价起算。"""

from collections import defaultdict
from datetime import datetime
from statistics import median

from services.course_0408 import ERRORS
from services.intraday_events.evidence import digest

from . import DIRECTORY, facts, sessions


def _later_quotes(root, day, prior):
    plan = facts.read_plan(root, day, prior)
    doc = sessions.read_slot(root / DIRECTORY / "live" / day / "0952.json", day, digest(plan))
    return {r["code"]: r for r in doc["matrix"]["weak"]} if doc else {}


def _value(batch, event, quote):
    if not event:
        return None
    outcome = event["outcomes"]["1"]
    if outcome["status"] != "complete":
        return None
    if batch["mode"] == "close":
        return outcome["ret"]
    if quote and quote.get("price") and quote.get("quote_at") and batch.get("finished_at"):
        stamp = datetime.fromisoformat(quote["quote_at"])
        end = datetime.fromisoformat(batch["finished_at"])
        if (
            end < stamp
            and stamp.date().isoformat() == batch["date"] == outcome["date"]
            and stamp.strftime("%H:%M") >= "09:52"
        ):
            return round((outcome["price"] / quote["price"] - 1) * 100, 4)
    return None


def compare(root, history, books):
    if not history:
        return []
    data = history["report"]
    observed = {
        s["signal_day"]: s["day"] for s in data["sessions"] if s.get("source") in ("live", "missing_live")
    }
    if not observed:
        return []
    rows = {
        (e["signal_date"], e["mode"], e["code"], e["name"]): e
        for e in data["events"]
        if e["source"] in ("live", "missing_live")
    }
    groups = defaultdict(list)
    for b in books:
        if b["mode"] == "sample":
            continue
        for row in b["rows"]:
            prior = row["signal_date"]
            d = observed.get(prior)
            if not d or b["date"] != (d if b["mode"] == "morning" else prior):
                continue
            quotes = {}
            if b["mode"] == "morning":
                try:
                    quotes = _later_quotes(root, d, prior)
                except ERRORS:
                    pass
            entries = {r["id"]: r for r in row["items"]}
            for answer in row["opinions"]:
                item = entries[answer["id"]]
                key = (prior, row["kind"], item["code"], item["name"])
                groups[row["kind"], answer["verdict"]].append(
                    _value(b, rows.get(key), quotes.get(item["code"]))
                )
    result = []
    for (kind, opinion), values in sorted(groups.items()):
        valid = [v for v in values if v is not None]
        result.append(
            {
                "kind": kind,
                "opinion": opinion,
                "total": len(values),
                "known": len(valid),
                "positive": sum(v > 0 for v in valid) if valid else None,
                "median": round(median(valid), 4) if valid else None,
            }
        )
    return result
