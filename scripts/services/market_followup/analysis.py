"""冻结前夜样本，以实际采样时间核算。封板和扩散先后不推断因果。"""

from datetime import datetime
from statistics import median

from services.board_break_intraday.data import TZ, number

from .sources import events


def pct(x, base):
    return round((number(x, positive=True) / number(base, positive=True) - 1) * 100, 2)


def stamp(day, s):
    t = datetime.fromisoformat(s)
    if t.tzinfo is not None:
        t = t.astimezone(TZ)
    if t.date().isoformat() != day:
        raise ValueError("采样日期不符")
    return t.strftime("%H:%M:%S")


def auction(data, day, previous, gaps):
    a = data.get("course-opening-auction", {})
    m = data.get("course-core-minutes", {})
    if (
        a.get("selection", {}).get("as_of_date") != previous
        or m.get("universe", {}).get("as_of_date") != previous
    ):
        gaps.append("竞价或对照名单日期不符")
        return []
    results = []
    for member in a["selection"]["members"]:
        c = member["code"]
        if c not in m["stocks"]:
            continue
        try:
            q, stock = a["observations"][c], m["stocks"][c]
            ref, daily = stock["reference"], a["independent_daily_reference"][c]
            if (
                stock["status"] != "complete"
                or q["status"] != "matched"
                or any(r["trade_date"] != day for r in (q, stock, ref, daily))
                or c in a.get("auction_source_conflicts", {})
                or c in a.get("reference_conflicts", {})
                or any(r["code"] != c for r in (ref, stock, daily))
                or q["price"] != daily["open"]
                or q["pre_close"] != ref["pre_close"]
                or q["pre_close"] != daily["pre_close"]
            ):
                raise ValueError
            rows = stock["minutes"]["rows"]
            bars = {stamp(day, r["time"]): r["close"] for r in rows}
            if len(bars) != 240 or len(rows) != 240 or bars["15:00:00"] != ref["close"]:
                raise ValueError
            prices = [bars[t] for t in ("09:35:00", "09:45:00", "10:00:00", "15:00:00")]
            results.append(
                [
                    member["name"] + " " + c,
                    "核心" if member["core"] else "同题材对照",
                    pct(q["price"], ref["pre_close"]),
                    *[pct(p, q["price"]) for p in prices],
                ]
            )
        except (KeyError, ValueError, TypeError):
            gaps.append(c + " 竞价或分钟未核验")
    if len(results) < len(a["selection"]["members"]):
        gaps.append(
            f"竞价与完整分钟交集 {len(results)}/{len(a['selection']['members'])}，其余未计算"
        )
    return results


def profile(group, day, previous):
    if group["source"]["date"] != previous or group["kind"] not in (
        "previous_session_full_concept",
        "prior_named_table",
    ):
        raise ValueError("成分口径不符")
    series = group["series"]
    times = [stamp(day, r["captured_at"]) for r in series]
    if len(times) < 2 or times != sorted(set(times)):
        raise ValueError("时点不足或重复")
    members = set(group["members"])
    rows = [r["pct_chg_by_code"] for r in series]
    common = members.intersection(*rows)
    if len(common) < 2:
        raise ValueError("共同样本不足")
    return [(t, {c: number(row[c]) for c in common}) for t, row in zip(times, rows)]


def breadth(seq, exclude=None):
    result = []
    for t, row in seq:
        values = [v for k, v in row.items() if k != exclude]
        result.append((t, sum(v > 0 for v in values), round(median(values), 2)))
    return result


def phase(start, end, n):
    change = (end[1] - start[1]) / n
    if change >= 0.1 and end[2] > start[2]:
        return "扩散"
    if change <= -0.1 and end[2] < start[2]:
        return "收缩"
    return "未同向显著变化"


def minutes(t):
    h, m, s = map(int, t.split(":"))
    return h * 60 + m + s / 60


def response(seq, code, at):
    if code not in seq[0][1]:
        return None
    observed = breadth(seq, code)
    left = [p for p in observed if 0 < minutes(at) - minutes(p[0]) <= 11]
    right = [p for p in observed if 0 < minutes(p[0]) - minutes(at) <= 11]
    if not left or not right:
        return None
    last = [p for p in observed if 25 <= minutes(p[0]) - minutes(at) <= 35]
    return [left[-1], right[0], last[0] if last else None]


def themes(data, day, previous, gaps):
    groups = data.get("theme-intraday-breadth", {})
    board = data.get("course-board-events", {})
    stages, follow = [], []
    if groups.get("previous_date") != previous:
        gaps.append("前夜题材未核验")
        return stages, follow
    for group in groups["groups"].values():
        name = group["name"]
        try:
            seq = profile(group, day, previous)
        except (KeyError, ValueError, TypeError):
            gaps.append(name + " 题材样本未核验")
            continue
        n = len(seq[0][1])
        if n < len(group["members"]) or len(seq) != 24:
            gaps.append(name + " 成员或槽位覆盖不全")
        label = name + (
            "（概念）"
            if group["kind"] == "previous_session_full_concept"
            else "（点名）"
        )
        path = breadth(seq)
        mid = max((p for p in path if p[0] < "11:30"), default=None)
        end = path[-1]
        stages.append(
            [
                label,
                f"{n}/{len(group['members'])}",
                path[0],
                mid,
                end,
                phase(path[0], end, n)
                if len(path) == 24 and path[0][0] < "09:40" and end[0] > "14:50"
                else None,
            ]
        )
        for c, item in events(board):
            if c not in group["members"]:
                continue
            at = item["events"][0]["time"]
            pts = response(seq, c, at)
            if not pts or pts[-1] is None:
                gaps.append(c + " " + name + " 首封前后或半小时采样不足")
            follow.append(
                [
                    item["name"] + " " + c,
                    label,
                    at,
                    n - 1 if pts else None,
                    *(pts or [None] * 3),
                ]
            )
    return stages, sorted(follow, key=lambda row: row[2])


def breakdown(p, path):
    """独立记录首个开板到下一次回封，排除盘后成交及跨午休时长。"""
    rows = [r for r in p["ticks"] if "09:30:00" <= r["time"] < "15:01:00"]
    tail = sum(number(r["amount"]) for r in rows if r["time"] >= "14:30:00")
    total = sum(number(r["amount"]) for r in rows)
    share = round(100 * tail / total, 2) if total > 0 else None
    opened = next((r["time"] for r in path if r["event"] == "开板"), None)
    if not opened:
        return [share, None, None, None, None]
    close = next(
        (r["time"] for r in path if r["event"] == "回封" and r["time"] > opened), None
    )
    window = [r for r in rows if opened <= r["time"] <= (close or "15:00:59")]
    if not window:
        return [share, opened, close, None, None]
    return [
        share,
        opened,
        close,
        round(sum(number(r["amount"]) for r in window) / 10000, 1),
        pct(min(r["price"] for r in window), path[0]["feed_price"]),
    ]
