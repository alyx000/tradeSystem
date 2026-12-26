"""0408 早盘证据。虚拟撮合、最终撮合、开盘快照和已闭合分钟分别核对。"""

import hashlib
import itertools
import json
from datetime import datetime

from services.board_break_intraday import store
from services.course_0408 import ERRORS, MIN_ROWS, require
from services.intraday_events.evidence import digest, number
from services.intraday_events.limit_down_book import _read as signed
from utils.realtime_quote import SHANGHAI_TZ

SLOTS = ("09:15", "09:20", "09:21", "09:24")


def _clock(day, value):
    stamp = datetime.fromisoformat(value)
    require(stamp.tzinfo is not None, "缺少时区")
    local = stamp.astimezone(SHANGHAI_TZ)
    require(local.date().isoformat() == day, "凭证跨日")
    return local


def _selection(doc, day, prior):
    sel = doc["selection"]
    unsigned = {k: v for k, v in sel.items() if k != "sha256"}
    require(
        sel["sha256"] == digest(unsigned)
        and sel["trade_date"] == day
        and sel["as_of_date"] == prior
        and _clock(day, sel["cutoff_at"]).strftime("%H:%M:%S") == "09:15:00",
        "竞价名单校验失败",
    )
    codes = {m["code"] for m in sel["members"]}
    require(len(codes) == len(sel["members"]), "竞价名单重复")
    return sel["sha256"], codes


def _slot(pointset, day, slot, as_of):
    received = _clock(day, pointset["received_at"])
    require(received <= as_of and received.strftime("%H:%M") == slot, "回执超时")
    points = pointset["points"]
    times = [p["time"] for p in points]
    require(
        times
        and times == sorted(set(times))
        and all(
            datetime.strptime(t, "%H:%M:%S").strftime("%H:%M") == slot and t <= received.strftime("%H:%M:%S")
            for t in times
        ),
        "竞价时点无效",
    )
    require(
        all(type(p["unmatched_signed_lots"]) is int and type(p["matched_lots"]) is int
            and p["matched_lots"] >= 0 and number(p["virtual_price"], positive=True) > 0 for p in points),
        "竞价价格或手数无效",
    )
    p = points[-1]
    return {
        "time": p["time"],
        "received": pointset["received_at"],
        "price": number(p["virtual_price"], positive=True),
        "matched": p["matched_lots"],
        "unmatched": p["unmatched_signed_lots"],
    }


def _auctions(root, day, prior, as_of, rows, gaps):
    folder = root / "course-opening-auction"
    live = folder / "live" / day
    source = signed(live / "selection.json", day)
    sha, roster = _selection(source, day, prior)
    require(_clock(day, source["selection"]["cutoff_at"]) <= as_of, "未到名单截止时刻")
    for code, row in rows.items():
        row["listed"] = code in roster
    for slot in SLOTS:
        if slot > as_of.strftime("%H:%M") and as_of.date().isoformat() == day:
            continue
        try:
            doc = signed(live / (slot.replace(":", "") + ".json"), day)
            require(
                doc["schema"] == "auction-process-live-v1"
                and doc["selection_sha256"] == sha
                and doc["slot"] == slot
                and doc["status"] in ("complete", "partial")
                and set(doc["observations"]) <= roster,
                "竞价分槽来源不符",
            )
            for code in sorted(rows.keys() & doc["observations"].keys()):
                try:
                    rows[code]["slots"][slot] = _slot(doc["observations"][code], day, slot, as_of)
                except ERRORS:
                    gaps.append(f"{code} {slot} 时点或价格未核验")
        except ERRORS:
            gaps.append(slot + " 竞价槽无有效凭证")
    # 仅用 T+1 实际取得的最终撮合；日档的重建过程不得补入四个实时槽。
    paths = [
        folder / (day + ".json"),
        *sorted((folder / "revisions" / day).glob("*.json")),
    ]
    finals = {}
    for path in paths:
        try:
            doc = signed(path, day)
            if not doc:
                continue
            stamp = _clock(day, doc["captured_at"])
            if stamp > as_of:
                continue
            require(
                doc["schema"] == "course-opening-auction-v1"
                and doc["status"] in ("complete", "partial")
                and _selection(doc, day, prior)[0] == sha,
                "最终撮合名单不符",
            )
            finished = (doc.get("latest_attempt") or {}).get("finished_at")
            received = max(stamp, _clock(day, finished)) if finished else stamp
            if received > as_of:
                continue
            label = (
                "final_am"
                if "09:32" <= received.strftime("%H:%M") <= "09:34"
                else ("final_pm" if received.hour >= 15 else None)
            )
            if not label:
                continue
            for code in sorted(rows.keys() & roster & doc["observations"].keys()):
                try:
                    item = doc["observations"][code]
                    if code in (doc.get("auction_source_conflicts") or {}) or code in (doc.get("reference_conflicts") or {}):
                        gaps.append(f"{code} 最终撮合或参考价冲突")
                        continue
                    if item["status"] != "matched" or item["trade_date"] != day:
                        continue
                    price = number(item["price"], positive=True)
                    number(item["amount_cny"], positive=True)
                    number(item["volume_shares"], positive=True)
                    finals.setdefault((code, label), set()).add(price)
                except ERRORS:
                    gaps.append(f"{code} 最终撮合量价待核")
        except ERRORS:
            gaps.append("一份竞价终值回执不可用")
    for (code, label), values in finals.items():
        if len(values) == 1:
            rows[code][label] = values.pop()
        else:
            gaps.append(f"{code} 最终撮合冲突")


def _opening(root, day, as_of):
    docs = []
    for path in (root / "intraday-events" / day).glob("*/receipt.json"):
        try:
            receipt = json.loads(path.read_bytes())
            if receipt["scheduled_at"] != day + "T09:32:00+08:00":
                continue
            clock = _clock(day, receipt["captured_at"])
            if clock > as_of or not "09:32" <= clock.strftime("%H:%M") <= "09:34":
                continue
            buf = (path.parent / "report.json").read_bytes()
            require(
                receipt["trade_date"] == day
                and receipt["batch"] == path.parent.name
                and hashlib.sha256(buf).hexdigest() == receipt["sha256"],
                "开盘快照摘要不符",
            )
            doc = json.loads(buf)
            snap = doc["snapshot"]
            require(
                doc["trade_date"] == snap["trade_date"] == day
                and snap["valid"] >= MIN_ROWS
                and doc["scheduled_at"] == receipt["scheduled_at"]
                and snap["captured_at"] == receipt["captured_at"]
                and len(snap["stocks"]) == snap["valid"],
                "开盘快照错日或数量不符",
            )
            valid = {
                r["code"]: r
                for r in snap["raw_rows"]
                if r["code"] in snap["stocks"]
                and r["quote_date"] == day
                and "09:32:00" <= r["quote_time"] <= clock.strftime("%H:%M:%S")
            }
            require(
                len({r["code"] for r in snap["raw_rows"]}) == len(snap["raw_rows"]),
                "开盘快照重复",
            )
            docs.append((clock, valid))
        except ERRORS:
            continue
    require(len(docs) == 1, "09:32 核验批次不唯一")
    return docs[0]


def _minute(root, day, prior, as_of, stage, slot):
    paths = list((root / "board-break-intraday/live" / day / stage).glob("*/manifest.json"))
    require(len(paths) == 1, "分钟批次缺失或不唯一")
    report, _ = store.load(paths[0])
    cutoff = day + "T" + slot + ":00+08:00"
    require(
        report["mode"] == "live"
        and report["stage"] == stage
        and report["date"] == day
        and report["previous_trade_day"] == prior
        and report["cutoff"] == cutoff
        and _clock(day, cutoff) <= _clock(day, report["finished_at"]) <= as_of
        and report["status"] in ("complete", "partial"),
        "分钟阶段、时点或前日不符",
    )
    rows = {s["code"]: s for s in report["candidates"]}
    require(
        len(rows) == len(report["candidates"]) == report["candidate_count"],
        "分钟重复或缺行",
    )
    return rows


def review_weak(root, day, prior, seeds, as_of):
    rows = {
        s["code"]: {
            "code": s["code"],
            "name": s["name"],
            "preferred": s["preferred"],
            "listed": None,
            "slots": {},
            "rising": None,
            "final_am": None,
            "final_pm": None,
            "open": None,
            "open_pct": None,
            "price_0932": None,
            "price_0935": None,
            "price_0940": None,
        }
        for s in seeds
    }
    gaps = []
    if rows:
        try:
            _auctions(root, day, prior, as_of, rows, gaps)
        except ERRORS:
            gaps.append("竞价名单不可核验")
        try:
            clock, quotes = _opening(root, day, as_of)
            for code in sorted(rows.keys() & quotes.keys()):
                quote = quotes[code]
                try:
                    opening, ref, price = [
                        number(quote[k], positive=True) for k in ("open", "pre_close", "price")
                    ]
                    rows[code].update(
                        open=opening,
                        open_pct=round((opening / ref - 1) * 100, 3),
                        price_0932=price,
                        captured_at=clock.isoformat(),
                    )
                except ERRORS:
                    gaps.append(code + " 开盘价或昨收待核")
        except ERRORS:
            gaps.append("缺有效 09:32 开盘快照")
        for stage, slot in (("open-review-5m", "09:35"), ("open-review", "09:40")):
            try:
                batch = _minute(root, day, prior, as_of, stage, slot)
            except ERRORS:
                gaps.append(slot + " 断板批次未核全")
                continue
            for code in sorted(batch.keys() & rows.keys()):
                try:
                    item = batch[code]
                    last = item["minute"]["rows"][-1]
                    price = number(item["price"], positive=True)
                    require(
                        item["reference_day"] == prior
                        and last["time"] == day + " " + slot + ":00"
                        and number(last["close"], positive=True) == price,
                        "分钟错日或价格不符",
                    )
                    rows[code]["price_" + slot.replace(":", "")] = price
                except ERRORS:
                    gaps.append(f"{code} {slot} 分钟未核验")
    for row in rows.values():
        slots = row["slots"]
        if all(key in slots for key in SLOTS[1:]):
            a, b, c = [slots[key]["price"] for key in SLOTS[1:]]
            row["rising"] = a < b < c
        for key in ("final_am", "final_pm"):
            if row[key] and row["open"] and abs(row[key] - row["open"]) >= 0.005:
                row[key] = None
                gaps.append(row["code"] + " 竞价终值与开盘不符")
    fields = ("final_am", "final_pm", "open", "price_0935", "price_0940")
    counts = {key: sum(r[key] is not None for r in rows.values()) for key in fields}
    counts.update(
        expected=len(rows),
        four=sum(len(r["slots"]) == 4 for r in rows.values()),
    )
    for field, denominator in (("listed", "roster_known"), ("rising", "rising_known")):
        evaluated = [r[field] for r in rows.values() if r[field] is not None]
        counts[denominator] = len(evaluated)
        counts[field] = sum(evaluated) if evaluated or not rows else None
    status = "complete"
    if gaps or any(counts[k] < len(rows) for k in ("four", "final_am", "open", "price_0935", "price_0940")):
        status = (
            "partial"
            if any(r["slots"] or any(r[k] for k in fields) for r in rows.values())
            else "source_failed"
        )
    return {
        "date": day,
        "previous": prior,
        "status": status,
        "coverage": counts,
        "gaps": gaps,
        "rows": list(rows.values()),
    }


def follow_price(seed, bar, day):
    if (
        not bar
        or bar["trade_date"] != day
        or seed["factor"] != bar["adj_factor"]
        or abs(seed["close"] - bar["pre_close"]) >= 0.005
    ):
        return None
    return {
        "shrink_yin": bar["close"] < bar["open"] and bar["vol"] < seed["vol"],
        "over_high": bar["close"] > seed["high"],
        "under_low": bar["close"] < seed["low"],
        "close": bar["close"],
        "vol_ratio": round(bar["vol"] / seed["vol"], 4),
    }


def _feedback(parent, today, day):
    """前一开放日样本逐项核对，不拿当日新名单替代。"""
    result = {}
    for key in ("volume", "string"):
        group = parent[key]
        if not today or group["status"] == "source_failed":
            result[key] = None
            continue
        rows = []
        for h in group["hits"]:
            info = follow_price(h, today.get(h["code"]), day)
            rows.append(
                {
                    "code": h["code"],
                    "name": h["name"],
                    "mainline": h["mainline"],
                    "result": info,
                }
            )
        result[key] = rows
    result["themes"] = []
    for group in parent["mainline"]["themes"]:
        fixed = group["limits"]
        if not today or not fixed:
            continue
        valid = [today[k] for k in fixed if k in today]
        verified = [q for q in valid if q["up_limit"] is not None]
        repeated = [
            q for q in verified if abs(q["close"] - q["up_limit"]) < 0.005 and q["close"] > q["pre_close"]
        ]
        result["themes"].append(
            {
                "name": group["name"],
                "expected": len(fixed),
                "evaluated": len(valid),
                "positive": sum(q["close"] > q["pre_close"] for q in valid) if valid else None,
                "verified": len(verified),
                "repeated": len(repeated) if verified else None,
                "codes": fixed,
            }
        )
    return result


def replay(conn, root, day, count, morning, now):
    from services import course_0408 as scan

    cal = scan.evidence.calendar(conn, day)
    require(cal["is_open"], "指定日期不是 SSE 开放日")
    require(1 <= count <= 20 and (not morning or count == 1), "回放区间无效")
    dates = cal["history"][-count:] + [day]
    require(len(dates) == count + 1 and dates[-2] == cal["previous"], "回放日历不全")
    cutoff = _clock(day, day + ("T09:44:59+08:00" if morning else "T23:59:59+08:00"))
    as_of = min(now.astimezone(SHANGHAI_TZ), cutoff)
    require(
        as_of.date().isoformat() == day and (morning or as_of.hour >= 15),
        "尚未到达指定时点",
    )

    def read(d):
        try:
            return scan.scan_day(conn, root, d)
        except ERRORS as exc:
            reason = str(exc) if isinstance(exc, scan.Gap) else "缺少有效归档或校验失败"
            return {"date": d, "status": "source_failed", "gaps": [reason]}, {}

    sessions = []
    parent, _ = read(dates[0])
    for prior, d in itertools.pairwise(dates):
        close, today = (None, {}) if morning else read(d)
        available = parent.get("date") == prior and parent.get("status") != "source_failed"
        if close and close.get("previous", prior) != prior:
            raise scan.Gap("相邻开放日不匹配")
        review = {
            "previous": prior,
            "weak": None,
            "parent_status": parent["status"],
            "gaps": parent["gaps"],
        }
        if available:
            if parent["weak"]["status"] != "source_failed":
                r = review_weak(root, d, prior, parent["weak"]["hits"], as_of)
                if parent["weak"]["status"] == "partial" and r["status"] == "complete":
                    r["status"] = "partial"
                review["weak"] = r
            if not morning:
                review.update(_feedback(parent, today, d))
        partial = (
            not review["weak"] or review["weak"]["status"] != "complete" or parent["status"] != "complete"
        )
        if close:
            partial = partial or close["status"] != "complete"
        if morning:
            status = review["weak"]["status"] if review["weak"] else "source_failed"
        elif close and close["status"] == "source_failed":
            status = "source_failed"
        else:
            status = "partial" if partial else "complete"
        sessions.append({"date": d, "close": close, "review": review, "status": status})
        parent = close
    status = (
        "source_failed"
        if sessions[-1]["status"] == "source_failed"
        else "partial"
        if any(x["status"] != "complete" for x in sessions)
        else "complete"
    )
    return {
        "schema": "course-0408-v1",
        "date": day,
        "morning": morning,
        "as_of": as_of.isoformat(),
        "sessions": sessions,
        "status": status,
    }
