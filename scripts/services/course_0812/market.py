"""四指数与事前题材分开核验。同一事实时点只向前找指定的十分钟快照。"""

from datetime import datetime, timedelta
from statistics import median

from services.board_break_intraday import data
from services.index_volume_monitor.bar_archive import ENDS, load_archive
from services.index_volume_monitor.rules import INDEX_NAMES
from services.intraday_events.limit_down_book import _read
from services.theme_intraday_breadth import SCHEMA as THEME_SCHEMA
from services.theme_intraday_breadth import SLOTS
from utils.realtime_quote import shanghai_now

from . import live_indices, rules
from .stocks import BAD

THEME_TIMES = tuple(f"{m // 60:02}:{m % 60:02}" for m in SLOTS)


def stamp(day, at):
    return datetime.fromisoformat(day + "T" + at).replace(tzinfo=data.TZ)


def observed(day, text):
    t = datetime.fromisoformat(text)
    if not t.tzinfo or t.astimezone(data.TZ).date().isoformat() != day:
        raise ValueError("回执跨日或缺少时区")
    return t.astimezone(data.TZ)


def _timing(day, bars, t):
    arrived = max(b["captured_at"] for s, b in bars.items() if s <= t)
    return {
        "available_at": arrived,
        "timely": observed(day, arrived) <= stamp(day, t) + timedelta(minutes=5),
    }


def restore_timing(day, item, first_seen):
    """同一根指数线被再次查询时保留首次可见时刻，不倒填当时未观测的行情。"""
    bars = item["bars"]
    for t in bars.keys() & first_seen.keys():
        bars[t]["captured_at"] = min(bars[t]["captured_at"], first_seen[t])
    if hour := item["first_hour"]:
        hour.update(_timing(day, bars, "10:30"))
    if hit := item["recovery"]:
        hit.update(_timing(day, bars, hit["at"]))


def index_window(item, code, day, cutoff, prior, as_of):
    if (
        item["name"] != INDEX_NAMES[code]
        or not isinstance(item["bars"], dict)
        or not isinstance(item["conflicts"], dict)
    ):
        raise ValueError("指数身份不符")
    bars, missing = {}, []
    for t in ENDS:
        if t > cutoff:
            break
        try:
            row = item["bars"][t]
            captured = observed(day, row["captured_at"])
            if t in item["conflicts"] or captured < stamp(day, t) or (as_of and captured > as_of):
                raise ValueError
            b = {k: data.number(row[k], positive=True) for k in ("open", "high", "low", "close", "amount")}
            if not b["low"] <= min(b["open"], b["close"]) <= max(b["open"], b["close"]) <= b["high"]:
                raise ValueError
            bars[t] = dict(b, captured_at=captured.isoformat())
        except BAD:
            missing.append(t)

    opening = None
    if set(ENDS[:12]) <= bars.keys():
        low_at = min(ENDS[:12], key=lambda t: bars[t]["low"])
        low = bars[low_at]["low"]
        lower = None
        for t in ENDS[12:24]:
            if t not in bars:
                break
            if bars[t]["low"] < low:
                lower = t
                break
        opening = dict(
            low_at=low_at,
            low=low,
            new_low=low_at == "10:30",
            next_lower_at=lower,
            next_complete=set(ENDS[12:24]) <= bars.keys(),
            **_timing(day, bars, "10:30"),
        )
    # 先有负收盘，再有正收盘。缺中间时点不推断首次修复。
    negative = None
    recovery = None
    for t in ENDS:
        if t not in bars:
            break
        if bars[t]["close"] < prior:
            negative = t
        elif negative and bars[t]["close"] > prior:
            recovery = dict(
                at=t,
                below_at=negative,
                change_pct=rules.pct(bars[t]["close"], prior),
                **_timing(day, bars, t),
            )
            break
    return {
        "name": item["name"],
        "pre_close": prior,
        "missing": missing,
        "first_hour": opening,
        "recovery": recovery,
        "observed": len(bars),
        **({"bars": bars} if as_of is not None else {}),
        "expected": sum(t <= cutoff for t in ENDS),
        "change_pct": rules.pct(bars[cutoff]["close"], prior) if cutoff in bars else None,
    }


def theme_slot(at):
    # :02/:12 等快照通常在该分钟第几秒收到，不能用于恰好 :02:00 结束的分钟。
    return max(t for t in THEME_TIMES if t < at and (t < "12:00") == (at < "12:00"))


def group_row(group, point, codes):
    prices = point["pct_chg_by_code"]
    width = point["board_width"]
    valid = len(prices)
    halted = set(point["verified_full_day_halts"])
    if (
        not valid
        or point["price_valid"] != valid
        or prices.keys() - group["members"].keys()
        or halted - group["members"].keys()
        or halted & prices.keys()
        or not 0 <= point["up"] <= valid
        or (point["expected"] != len(group["members"]))
    ):
        raise ValueError("题材样本覆盖冲突")
    change = data.number(point["median_pct"])
    if abs(median(data.number(v) for v in prices.values()) - change) > 0.00011:
        raise ValueError("中位数与样本不符")
    covered = (
        point["price_status"] == "complete"
        and not point["conflicting_halt"]
        and valid + len(halted) == point["expected"]
    )
    memberships = []
    for code in sorted(codes & prices.keys()):
        memberships.append(
            {
                "code": code,
                "change_pct": prices[code],
                "rank": 1 + sum(v > prices[code] for v in prices.values()) if covered else None,
            }
        )
    amounts = point["amount_delta_by_code_yuan"]
    amount = point["observed_amount_delta_yuan"]
    if (
        amounts.keys() - prices.keys()
        or len(amounts) != point["amount_valid"]
        or amounts
        and (
            not point["adjacent_same_session"]
            or any(data.number(x) < 0 for x in amounts.values())
            or abs(data.number(amount) - sum(amounts.values())) > 0.01 * len(amounts)
        )
    ):
        raise ValueError("题材成交额覆盖冲突")
    boards = {}
    for size in ("10", "20"):
        band = width.get(size, {})
        if "at_limit" in band and band.get("verified", 0) > 0:
            hit = band["at_limit"]
            if (
                not set(hit) <= prices.keys()
                or len(set(hit)) != len(hit)
                or not len(hit) <= band["verified"] <= band["expected"] <= len(group["members"])
            ):
                raise ValueError("板型证据不符")
            boards[size] = {
                "count": len(hit),
                "at_limit": hit,
                "verified": band["verified"],
                "expected": band["expected"],
            }
    return {
        "name": group["name"],
        "kind": group["kind"],
        "change_pct": change,
        "scope": data.digest(sorted(prices)),
        "valid": valid,
        "expected": point["expected"],
        "up": point["up"],
        "amount_yi": round(amount / 1e8, 3) if amounts else None,
        "amount_yuan": amount if amounts else None,
        "amount_valid": len(amounts),
        "boards": boards,
        "memberships": memberships,
        "prices_complete": covered,
        "complete": covered and point["board_width_status"] == "complete",
    }


def snapshot(base, day, prior, at, codes):
    folder = base / "theme-intraday-breadth"
    slot = theme_slot(at)
    roster = _read(folder / "rosters" / (day + ".json"), day)
    doc = _read(folder / "live" / day / (slot.replace(":", "") + ".json"), day)
    if (
        not roster
        or not doc
        or doc["roster_sha256"] != data.digest(roster)
        or any(x["schema"] != THEME_SCHEMA or x["previous_date"] != prior for x in (doc, roster))
        or observed(day, roster["prepared_at"]) >= stamp(day, "09:30")
        or not roster["groups"]
        or roster["groups"].keys() != doc["groups"].keys()
    ):
        raise ValueError("题材事前名单或快照缺失")
    (batch,) = doc["batches"]
    received = observed(day, batch["captured_at"])
    if batch["slot"] != slot or received.strftime("%H:%M") != slot or received > stamp(day, at):
        raise ValueError("题材批次错位")
    rows, unknown = [], []
    for key, g in roster["groups"].items():
        try:
            block = doc["groups"][key]
            (point,) = block["series"]
            if (
                block["members"] != g["members"]
                or block["name"] != g["name"]
                or block["kind"] != g["kind"]
                or point["captured_at"] != batch["captured_at"]
                or point["batch"] != batch["batch"]
            ):
                raise ValueError
            rows.append(dict(group_row(g, point, codes), key=key))
        except BAD:
            unknown.append(key)
    if not rows:
        raise ValueError("题材分组均无法核验")
    complete = doc["status"] == "complete" and not unknown and all(x["complete"] for x in rows)
    comparable = [v for v in rows if v["prices_complete"]]
    return {
        "slot": slot,
        "source": batch.get("source"),
        "captured_at": received.isoformat(),
        "sha256": data.digest(doc),
        "roster_sha256": doc["roster_sha256"],
        "status": "complete" if complete else "partial",
        "expected": len(roster["groups"]),
        "rows": rows,
        "unknown": unknown,
        "ranked_groups": len(comparable),
        "leaders": rules.leaders(comparable) if comparable else None,
    }


def changes(row, old):
    """只比相邻同样本。给出新增和退出涨停价的代码，净家数不变也能看到内部变化。"""
    if not old or not row["prices_complete"] or not old["prices_complete"] or row["scope"] != old["scope"]:
        return {}
    result = {"up_delta": row["up"] - old["up"]}
    if (
        row["valid"] == row["amount_valid"] == old["amount_valid"]
        and old["amount_yuan"]
        and row["amount_yuan"] is not None
    ):
        result["amount_pct"] = round((row["amount_yuan"] / old["amount_yuan"] - 1) * 100, 2)
    for size, current in row["boards"].items():
        previous = old["boards"].get(size)
        if (
            previous
            and current["verified"] == current["expected"] == previous["verified"] == previous["expected"]
        ):
            a, b = set(current["at_limit"]), set(previous["at_limit"])
            result[size] = {"added": sorted(a - b), "removed": sorted(b - a)}
    return result


def compare_snapshot(base, day, prior, snap):
    if snap["slot"] in ("09:32", "13:02"):
        return
    old = snapshot(base, day, prior, snap["slot"], set())
    if not snap["source"] or snap["source"] != old["source"] or snap["roster_sha256"] != old["roster_sha256"]:
        raise ValueError("相邻快照来源或名单变化")
    lookup = {g["key"]: g for g in old["rows"]}
    snap["comparison"] = {"slot": old["slot"], "sha256": old["sha256"]}
    for row in snap["rows"]:
        row["changes"] = changes(row, lookup.get(row["key"]))
        if not row["changes"]:
            snap["status"] = "partial"


def close_rank(block, key, day):
    allowed = {
        "sector_industry": "tushare:sw_daily",
        "sector_concept": "tushare:ths_daily",
    }
    if not data.valid_source(block) or block.get("_source") != allowed[key] or not block.get("data"):
        raise ValueError("盘后涨幅榜缺失")
    for item in [block, *block["data"]]:
        if any(
            str(item[k]).replace("-", "") != day.replace("-", "") for k in ("date", "trade_date") if k in item
        ):
            raise ValueError("盘后涨幅榜日期不符")
    rows = [{"name": r["name"], "change_pct": data.number(r["change_pct"])} for r in block["data"]]
    if any(not isinstance(r["name"], str) or not r["name"].strip() for r in rows) or len(
        {r["name"] for r in rows}
    ) != len(rows):
        raise ValueError("涨幅榜重名或空名")
    return {
        "source": block["_source"],
        "size": len(rows),
        "leaders": rules.leaders(rows),
        "above_three": [r for r in rows if r["change_pct"] > 3],
    }


def event_groups(base, day, prior, items):
    """再破当时最近一档的已知分组。点名组合不能证明个股属于某个概念。"""
    result = {}
    for item in items:
        hit = item.get("path", {}).get("recross")
        if not hit:
            continue
        code = item["code"]
        try:
            snap = snapshot(base, day, prior, hit["at"], {code})
        except BAD:
            result[code] = {"status": "missing_data", "at": hit["at"], "rows": []}
            continue
        observed_groups = [
            {
                "name": g["name"],
                "kind": g["kind"],
                "valid": g["valid"],
                "expected": g["expected"],
                "price_complete": g["prices_complete"],
                **g["memberships"][0],
            }
            for g in snap["rows"]
            if g["memberships"]
        ]
        result[code] = {
            "at": hit["at"],
            "slot": snap["slot"],
            "captured_at": snap["captured_at"],
            "sha256": snap["sha256"],
            "rows": observed_groups,
            "status": snap["status"],
        }
    return result


def fresh_events(part, cutoff):
    """只报告本次闭合且及时可见的价格事实，迟到的指数修复只留在回看明细。"""
    events = []
    for code, item in part.get("indices", {}).items():
        hit = item["recovery"]
        if hit and hit["at"] == cutoff and hit["timely"]:
            events.append(
                {
                    "name": item["name"],
                    "code": code,
                    "event": "recovery",
                    "at": cutoff,
                    "theme_slot": hit["theme_slot"],
                    "leaders": hit["leaders"],
                    "coverage": hit["coverage"],
                }
            )
        hour = item["first_hour"]
        if cutoff == "10:30" and hour and hour["timely"] and hour["new_low"]:
            events.append({"name": item["name"], "code": code, "event": "hour_low", "at": cutoff})
    return events


def inspect(base, day, prior, cutoff, previous, current, codes, as_of, clock=shanghai_now):
    gaps, indices, snapshots, rankings = [], {}, {}, {}
    queries = {}
    local_valid = True
    try:
        archive = load_archive(base / "index-volume-monitor" / "ohlcv-5m" / (day + ".json"), day)
        if not archive and as_of is None:
            raise ValueError
        if archive and (archive["amount_unit"] != "CNY" or archive["bar_time"] != "收盘时刻"):
            raise ValueError
    except BAD:
        archive = {}
        local_valid = False
        gaps.append("五分钟指数档缺失或未通过校验")
    refs = {}
    for code, name in INDEX_NAMES.items():
        if not local_valid:
            break
        try:
            (ref,) = [
                v for v in previous["indices"].values() if isinstance(v, dict) and v.get("code") == code
            ]
            if ref["trade_date"] != prior or ref["_source"] != "tushare:index_daily":
                raise ValueError
            refs[code] = data.number(ref["close"], positive=True)
        except BAD:
            gaps.append(name + " 昨收或指数身份无法核验")
    items = archive.get("indices", {})
    if as_of is not None and refs:
        items, queries = live_indices.supplement(items, refs, stamp(day, cutoff), clock)
        as_of = clock()
    for code, reference in refs.items():
        name = INDEX_NAMES[code]
        try:
            r = index_window(
                items[code],
                code,
                day,
                cutoff,
                reference,
                as_of,
            )
            indices[code] = r
            if r["missing"]:
                gaps.append(name + f" 缺 {len(r['missing'])} 根，首缺 " + r["missing"][0])
        except BAD:
            gaps.append(name + " 五分钟行情缺失或指数身份无法核验")
    times = {cutoff}
    if cutoff >= "10:30":
        times.add("10:30")
    times.update(i["recovery"]["at"] for i in indices.values() if i["recovery"])
    for at in sorted(times):
        try:
            snap = snapshot(base, day, prior, at, codes)
            snapshots[at] = snap
            try:
                compare_snapshot(base, day, prior, snap)
            except BAD:
                snap["status"] = "partial"
                gaps.append(at + " 同一交易时段相邻题材快照不可比")
            if snap["status"] != "complete":
                gaps.append(at + " 事前题材或成分仅部分覆盖")
        except BAD:
            gaps.append(at + " 事前题材时点缺失或校验失败")
    for item in indices.values():
        hit = item["recovery"]
        if hit:
            matched = snapshots.get(hit["at"])
            hit["theme_slot"] = matched["slot"] if matched else None
            hit["leaders"] = (
                [r["name"] for r in matched["leaders"]]
                if matched and matched["leaders"] is not None
                else None
            )
            hit["coverage"] = f"{matched['ranked_groups']}/{matched['expected']}" if matched else "待核"
    if as_of is None and cutoff == "15:00":
        for key, label in (("sector_industry", "行业"), ("sector_concept", "概念")):
            try:
                rankings[key] = close_rank(current[key], key, day)
            except BAD:
                gaps.append("盘后" + label + "涨幅榜不可核验")
    status = "complete" if not gaps else ("partial" if indices or snapshots or rankings else "source_failed")
    return {
        "status": status,
        "indices": indices,
        "index_sha256": data.digest(archive) if archive else None,
        **({"live_index_queries": queries} if as_of is not None else {}),
        "snapshots": snapshots,
        "rankings": rankings,
        "gaps": gaps,
    }
