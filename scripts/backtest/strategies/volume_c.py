"""C 组正式名单与时点复算。两种证据各自注册，互不填补缺档。"""

import json
import re

from tools.volume_buildup import stage_c

from ..data.calendar import local, stamp
from ..data.history import FIELDS, identity_gaps, open_days, window
from .post_sources import Archive, Item
from .scanners import recorded, require

FOLDER = "volume-buildup/runs"


def entries():
    for name, title, reader in (
        ("limit-contraction", "板后高量再缩量 · 最终 C", archived),
        ("limit-contraction-close", "板后高量再缩量 · C 复算", recompute),
    ):
        yield name, title, FOLDER, (name,), reader


def item(e):
    reason = (
        f"{e['limit_date']}涨停，板后3日均量{e['volume_ratio']:.2f}倍，"
        f"连续缩量{e['pullback_bars']}日，末日量为高量期的{e['today_ratio']:.1%}"
    )
    return Item(e["code"], e["name"], reason, "C/" + e["code"])


def archived(m, day, stage):
    folder = m.base / FOLDER / day
    receipt = folder / "enhanced-v2/run-receipt.json"
    if not receipt.is_file():
        return None
    raw, sealed = recorded(m, receipt, day)
    proof = json.loads(raw)
    if "stage_c" not in proof:
        require(day < "2026-12-14", "当日合并回执缺少 C 组")
        return None
    require(proof["date"] == day and proof["validation"] == "passed")
    when = stamp(proof["completed_at"])
    require(local(day, "15:00") <= when <= sealed)
    hashes = proof["sha256"]
    keys = [
        k
        for k in hashes
        if re.fullmatch(r"enhanced-v2/final-comparison/[0-9a-f]{64}\.json", k)
    ]
    require(len(keys) == 1, "C 组正式名单未唯一绑定")
    path = folder / keys[0]
    validation = path.with_suffix(".validation.json")
    raw, wrote = recorded(m, path, day, expected=hashes[keys[0]])
    check, checked = recorded(
        m, validation, day, expected=hashes[str(validation.relative_to(folder))]
    )
    doc, meta = json.loads(raw), json.loads(check)
    group = doc["stage_c"]
    counts = group["counts"]
    require(
        doc["date"] == meta["date"] == group["date"] == day
        and meta["status"] == "passed"
        and meta["evidence_sha256"] == path.stem == hashes[keys[0]]
        and meta["stage_c"] == counts == proof["stage_c"]
        and max(wrote, checked) <= sealed
    )
    coverage = group["coverage"][day]
    require(
        coverage["status"] in ("partial", "complete")
        and counts["total"] > counts["unknown"] >= 0
        and sum(coverage["reasons"].get(k, 0) for k in stage_c.UNKNOWN)
        == counts["unknown"]
        and coverage["total"] == counts["total"] == sum(coverage["reasons"].values())
        and coverage["reasons"].get("matched", 0) == counts["current"]
        and len(coverage["unknown"]) == counts["unknown"]
        and (coverage["status"] == "partial") == bool(counts["unknown"])
    )
    times = [sealed]
    items = []
    for code, e in stage_c.current(group, archived=True).items():
        n = e["pullback_bars"]
        require(type(n) is int and 2 <= n <= 5)
        days = open_days(m, day, n + 4)
        if day >= stage_c.MA5_FROM:
            require([r["date"] for r in e["ma5_checks"]] == list(days[-2:]))
        quote, limits = m.daily(day, code), m._packet(day, "stk_limit")
        require(
            code.endswith((".SH", ".SZ"))
            and code not in coverage["unknown"]
            and quote
            and limits
            and quote.close == e["close"] > e["down_limit"] > 0
            and float(limits[1][code][1]) == e["down_limit"]
            and days[0] == e["limit_date"]
            and days[1:4] == e["high_dates"]
            and e["volume_ratio"] >= 2
            and 0 < e["today_ratio"] <= 0.7
        )
        times.append(limits[0])
        items.append(item(e))
    return path, Archive(
        "archived_final",
        group["version"],
        coverage["status"],
        max(times),
        items,
        {
            "universe": counts["total"],
            "unknown_count": counts["unknown"],
            "evaluated": counts["total"] - counts["unknown"],
            "source_at": when.isoformat(),
        },
    )


def recompute(m, day, stage):
    at, days, names, prices = window(m, day, 29)
    packets = {}
    for d in days[-9:]:
        packet = m._packet(d, "stk_limit")
        require(packet and packet[0].date().isoformat() == d, "涨跌停价或同日时点缺失")
        at = max(at, packet[0])
        packets[d] = packet[1]
    items = []
    total = unknown = 0
    for i, (code, name) in enumerate(names.items()):
        if not code.endswith((".SH", ".SZ")):
            continue
        total += 1
        up = {d: table.get(code, (None, None))[0] for d, table in packets.items()}
        floor = packets[day].get(code, (None, None))[1]
        rows = {
            d: dict(zip(FIELDS, bar)) for d, bar in zip(days, prices[:, i, :].tolist())
        }
        state, event = stage_c.classify(days, rows, up, floor)
        unknown += state in stage_c.UNKNOWN
        if event:
            items.append(item(dict(event, name=name, code=code)))
    require(total > unknown, "无可核 C 组日线")
    gaps = [f"{unknown} 只量价或限价待核"] if unknown else []
    if identity_gaps(m, day) != 0:
        gaps.append("上市身份未核全")
    return f"{FOLDER}/{day}/report.json", Archive(
        "recomputed",
        stage_c.VERSION,
        "partial" if gaps else "complete",
        at,
        items,
        {
            "universe": total,
            "unknown_count": unknown,
            "evaluated": total - unknown,
            "source_gaps": gaps,
            "lookback_start": days[0],
            "source_at": at.isoformat(),
        },
    )
