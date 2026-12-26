"""固定信号日及名单，按正式十分钟采样回执重读，早盘仅读当时已知事实。"""

import hashlib
import itertools
import json
from collections import defaultdict
from datetime import datetime, timedelta

from services import course_0408 as scan
from services import course_0408_auction as auction
from services import course_intraday_universe as universe
from services.course_0408 import ERRORS, MIN_ROWS, require
from services.course_0408_monitor import DIRECTORY, VERSION
from services.course_0408_observe import _clock, _selection
from services.intraday_events.evidence import calendar, digest, limit_rows, number
from services.intraday_events.limit_down_book import _read

# 只处理原十分钟回执；09:32 为首个对照时点。
SLOTS = tuple(
    f"{hour:02}:{minute:02}"
    for hour in (9, 10, 11, 13, 14)
    for minute in range(2, 60, 10)
    if (hour != 9 or minute >= 32) and (hour != 11 or minute <= 22)
)


def snapshot(root, day, slot, cutoff):
    docs = []
    start = datetime.fromisoformat(f"{day}T{slot}:00+08:00")
    require(slot in SLOTS, "未知盘中时点")
    for path in (root / "intraday-events" / day).glob("*/receipt.json"):
        try:
            receipt = json.loads(path.read_bytes())
            if receipt["scheduled_at"] != start.isoformat():
                continue
            captured = _clock(day, receipt["captured_at"])
            require(
                start <= _clock(day, receipt["started_at"]) <= captured <= cutoff
                and captured < start + timedelta(minutes=3),
                "盘中采样时间不符",
            )
            blob = path.with_name("report.json").read_bytes()
            require(
                receipt["trade_date"] == day
                and receipt["batch"] == path.parent.name
                and receipt["sha256"] == hashlib.sha256(blob).hexdigest(),
                "原行情摘要不符",
            )
            report = json.loads(blob)
            snap = report["snapshot"]
            require(
                all(
                    receipt[k] == report[k]
                    for k in ("trade_date", "scheduled_at", "started_at", "captured_at", "input_by")
                )
                and report["input_by"] == "launchd"
                and report["status"] in {"partial", "complete"}
                and snap["trade_date"] == day
                and snap["captured_at"] == receipt["captured_at"]
                and snap["interval_minutes"] == 10
                and snap["valid"] == len(snap["stocks"]) >= MIN_ROWS
                and snap["raw_sha256"] == digest(snap["raw_rows"]),
                "盘中来源身份、口径或样本不符",
            )
            raw = {r["code"]: r for r in snap["raw_rows"]}
            require(len(raw) == len(snap["raw_rows"]), "行情证券重复")
            verified = {}
            for code, stock in snap["stocks"].items():
                try:
                    row = raw[code]
                    stamp = _clock(day, stock["quote_at"])
                    fields = {k: number(row[k], positive=True) for k in ("price", "pre_close", "open")}
                    if (
                        row["quote_date"] == day
                        and row["quote_time"] == stamp.strftime("%H:%M:%S")
                        and start <= stamp <= captured
                        and fields["price"] == number(stock["price"], positive=True)
                        and row["name"] == stock["name"]
                    ):
                        verified[code] = dict(fields, quote_at=stock["quote_at"])
                except ERRORS:
                    continue
            docs.append(
                (
                    verified,
                    {
                        "status": report["status"] if len(verified) == snap["valid"] else "partial",
                        "source_status": report["status"],
                        "slot": slot,
                        "day": day,
                        "source": snap.get("source"),
                        "valid": len(verified),
                        "original": snap["valid"],
                        "captured_at": receipt["captured_at"],
                        "sha256": receipt["sha256"],
                        "batch": receipt["batch"],
                    },
                )
            )
        except ERRORS:
            continue
    if len(docs) != 1:
        return {}, {
            "status": "missing_data" if not docs else "source_failed",
            "slot": slot,
            "day": day,
            "valid": None,
            "reason": "没有唯一合格的同日回执",
        }
    return docs[0]


def _catalog(day, ctx, today, gaps):
    raw = ctx["raw"]
    try:
        limits = {r["code"]: r for r in limit_rows(raw, day)}
    except ERRORS:
        gaps.append("昨日涨停名单缺证")
        limits = {}
    stocks = {}
    for c, q in today.items():
        name = ctx["names"].get(c)
        row = limits.get(c, {})
        cap = (
            q.get("up_limit") and abs(q["up_limit"] - q["close"]) < 0.005 and row and row.get("name") == name
        )
        n = row.get("limit_times")
        height = (n if row.get("limit_times_verified") and type(n) is int and n > 0 else 1) if cap else 0
        stocks[c] = {
            "name": name if isinstance(name, str) else c,
            "amount": q["amount"],
            "height": height,
            "close": q["close"],
            "factor": q["adj_factor"],
            "industry": ctx["industry"].get(c),
        }
    return stocks


def _groups(day, ctx, catalog, gaps):
    parts = defaultdict(set)
    for code, stock in catalog.items():
        name = stock["industry"]
        if name and name not in ("未分类", "其他", "未知", "--"):
            parts["industry:" + name].add(code)
    cutoff = datetime.fromisoformat(day + "T23:59:59.999999+08:00")
    sets = dict(ctx["groups"])
    try:
        tracked, _, issues = universe._tracked_groups(ctx["raw"], day, cutoff, ctx["days"][-2])
        gaps.extend(issues)
        for tag, members in tracked:
            label = tag["name"]
            if label in sets and sets[label] != set(members):
                gaps.append("同名题材成分有冲突 " + label)
                sets.pop(label)
                continue
            sets[label] = set(members)
    except universe.SOURCE_ERRORS:
        gaps.append("前夜跟踪题材缺同日成分")
    for name, members in sets.items():
        kind = "theme" if len(members) <= universe.MAX_THEME_MEMBERS else "broad"
        parts[kind + ":" + name].update(set(catalog) & members)
    return {label: sorted(codes) for label, codes in parts.items() if codes}


def signal(conn, root, day):
    ctx = {}
    s, today = scan.scan_day(conn, root, day, auction_context=True, monitor_context=ctx)
    gaps = list(s["gaps"])
    catalog = _catalog(day, ctx, today, gaps)
    groups = _groups(day, ctx, catalog, gaps)
    models = {k: [dict(h) for h in s[k]["hits"]] for k in ("weak", "volume", "string")}
    models["mainline"] = [dict(t) for t in s["mainline"]["themes"]]
    # 再放量是均量线独立子集。两类同日命中仍只跟踪一次。
    volume = {h["code"]: h for h in models["volume"]}
    unknown = {code for values in s["reexpand"]["unknown"].values() for code in values}
    for code, hit in volume.items():
        hit["reexpand"] = None if code in unknown else False
    for hit in s["reexpand"]["hits"]:
        volume.setdefault(hit["code"], dict(hit))["reexpand"] = True
    models["volume"] = [volume[c] for c in sorted(volume)]
    for k in ("volume", "string"):
        for h in models[k]:
            seq = ctx["history"][h["code"]]
            count = h["length"] + 1 if k == "string" else 16 if h.get("reexpand") else 14
            # 按严格开放日切取，不用未来数据补缺日。
            bars = [seq.get(d) for d in ctx["days"][-count:]]
            h["series"] = (
                [[b[f] for f in ("open", "high", "low", "close", "vol")] for b in bars]
                if (
                    all(b and b["adj_factor"] == h["factor"] for b in bars)
                    and all(abs(a["close"] - b["pre_close"]) < 0.005 for a, b in itertools.pairwise(bars))
                )
                else None
            )
    cov = {
        k: {f: s[k][f] for f in ("expected", "evaluated", "status")}
        for k in ("weak", "volume", "string", "reexpand")
    }
    cov["mainline"] = {
        "status": s["mainline"]["status"],
        "expected": 10,
        "evaluated": len(models["mainline"]),
    }
    weak = auction.candidates(s) if s["weak"]["evaluated"] else None
    plan = {
        "date": day,
        "models": models,
        "catalog": catalog,
        "groups": groups,
        "coverage": cov,
        "top": s["mainline"]["top"],
        "mainline_judgement": s["mainline"]["judgement"],
        "sources": s["sources"],
        "gaps": gaps,
        "status": "partial" if gaps or s["status"] != "complete" else "complete",
        "weak_packet": weak,
    }
    return plan, today


def read_plan(root, day, prior):
    obj = _read(root / DIRECTORY / "prepared" / day / "selection.json", day)
    require(
        obj.get("version") == VERSION
        and obj["signal"]["date"] == prior
        and obj["signal"]["status"] in {"partial", "complete"},
        "缺有效四模式事前名单",
    )
    stamp = datetime.fromisoformat(obj["prepared_at"])
    require(
        stamp.tzinfo
        and datetime.fromisoformat(prior + "T15:00:00+08:00")
        <= stamp
        < datetime.fromisoformat(day + "T09:15:00+08:00"),
        "名单封存不在事前时窗",
    )
    binding = _read(root / DIRECTORY / "prepared" / day / "auction-link.json", day)
    if binding:
        require(
            binding["version"] == VERSION
            and obj["auction_sha256"] is None
            and binding["selection_sha256"] == digest(obj)
            and stamp
            <= datetime.fromisoformat(binding["linked_at"])
            < datetime.fromisoformat(day + "T09:15:00+08:00"),
            "盘前关联凭证无效",
        )
        obj = dict(obj, auction_sha256=binding["auction_sha256"], link_sha256=digest(binding))
    return obj


def check_auction(plan, packet):
    # 只剥离原竞价准备时额外补取的基准字段。
    src = plan.get("weak_packet")
    return bool(
        src
        and src["previous"] == packet["previous"]
        and src["source_sha256"] == packet["source_sha256"]
        and digest(src["candidates"])
        == digest(
            [
                {k: v for k, v in h.items() if k not in ("benchmark", "benchmark_errors")}
                for h in packet["candidates"]
            ]
        )
    )


def prepare(conn, root, day, actor, save, now, *, prior_plan=None):
    cal = calendar(conn, day)
    prior = cal["previous"]
    start = datetime.fromisoformat(prior + "T15:00:00+08:00")
    end = datetime.fromisoformat(day + "T09:15:00+08:00")
    require(cal["is_open"] and start <= now() < end, "不是有效事前准备时窗")
    path = root / DIRECTORY / "prepared" / day / "selection.json"
    existing = read_plan(root, day, prior) if path.exists() else None
    if existing and existing["auction_sha256"]:
        return existing
    plan = existing["signal"] if existing else prior_plan if prior_plan else signal(conn, root, prior)[0]
    require(plan["date"] == prior and plan["status"] in {"partial", "complete"}, "原信号日不符")
    try:
        packet = auction.read_packet(root, day, prior)
        linked = digest(packet) if check_auction(plan, packet) else None
    except ERRORS:
        linked = None
    stamp = now()
    require(start <= stamp < end, "错过事前时窗")
    if linked and datetime.fromisoformat(packet["prepared_at"]) > stamp:
        linked = None
    if existing:
        if linked and save:
            require(datetime.fromisoformat(existing["prepared_at"]) <= stamp, "原四项名单尚未生成")
            auction.publish(
                path.with_name("auction-link.json"),
                {
                    "trade_date": day,
                    "version": VERSION,
                    "input_by": actor,
                    "selection_sha256": digest(existing),
                    "linked_at": stamp.isoformat(),
                    "auction_sha256": linked,
                },
            )
            return read_plan(root, day, prior)
        return existing
    record = {
        "version": VERSION,
        "trade_date": day,
        "input_by": actor,
        "prepared_at": stamp.isoformat(),
        "auction_sha256": linked,
        "signal": plan,
    }
    return auction.publish(path, record) if save else record


def core_roster(root, day, prior):
    try:
        obj = _read(root / "course-opening-auction/live" / day / "selection.json", day)
        sha, _ = _selection(obj, day, prior)
        return {m["code"] for m in obj["selection"]["members"] if m.get("core") is True}, sha
    except ERRORS:
        return set(), None
