"""C 组独立观察。逐日使用已核验底稿，按当时可见的最近一次收盘涨停定位。"""

import itertools
import math
from collections import Counter, defaultdict
from decimal import Decimal

import pandas as pd
from tools.volume_buildup_recent import read, sha

VERSION = "post-limit-contraction-2026-12-13"
UNKNOWN = {"missing_data", "missing_limit"}
FIELDS = ("open", "high", "low", "close", "adj_factor", "vol")


def positive(value):
    return (
        isinstance(value, (float, int))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value > 0
    )


def dec(value):
    return Decimal(str(value))


def classify(days, rows, up, floor):
    """只在最新涨停后第 5 至 8 个开放日判定。缺日不前移。"""
    today = rows.get(days[-1], {}).get("close")
    if not positive(today):
        return "missing_data", None
    if not positive(floor) or today < floor:
        return "missing_limit", None
    if today == floor:
        return "limit_down", None
    for offset, day in enumerate(reversed(days[-9:])):
        close = rows.get(day, {}).get("close")
        if not positive(close):
            return "missing_data", None
        if not positive(up.get(day)) or close > up[day]:
            return "missing_limit", None
        if close == up[day]:
            break
    else:
        return ("no_limit" if len(days) >= 9 else "missing_data"), None
    if offset < 5:
        return "latest_limit_too_recent", None
    window = days[-(21 + offset) :]
    if len(window) != 21 + offset or any(
        not positive(rows.get(d, {}).get("vol")) for d in window
    ):
        return "missing_data", None
    event = [rows[d] for d in window[20:]]
    for r in event:
        if (
            not all(positive(r.get(k)) for k in FIELDS)
            or r["high"] < max(r["open"], r["close"])
            or r["low"] > min(r["open"], r["close"])
        ):
            return "missing_data", None

    def price(r, key):
        return dec(r[key]) * dec(r["adj_factor"])

    anchor = price(event[0], "low")
    if any(price(r, "low") < anchor for r in event[1:]):
        return "broken", None
    base = sum(dec(rows[d]["vol"]) for d in window[:20]) / 20
    volumes = [dec(r["vol"]) for r in event[1:]]
    high = volumes[:3]
    total = sum(high)
    if (
        min(high) < base
        or total < 6 * base
        or any(b * 5 < a * 4 for a, b in itertools.pairwise(high))
    ):
        return "high_volume_failed", None
    if (
        any(b >= a for a, b in itertools.pairwise(volumes[2:]))
        or volumes[-1] * 30 > total * 7
        or price(event[-1], "close") >= max(price(r, "close") for r in event[1:4])
    ):
        return "contraction_failed", None
    return "matched", {
        "date": days[-1],
        "limit_date": day,
        "high_dates": window[21:24],
        "close": today,
        "down_limit": floor,
        "pullback_bars": offset - 3,
        "baseline": float(base),
        "volumes": list(map(float, volumes)),
        "volume_ratio": float(total / (3 * base)),
        "today_ratio": float(3 * volumes[-1] / total),
        "anchor_low_qfq": float(anchor / dec(event[-1]["adj_factor"])),
    }


def scan_day(days, daily, states, limits):
    day = days[-1]
    quotes = defaultdict(dict)
    frame = daily.loc[
        daily.trade_date.isin(days[-29:]), ["ts_code", "trade_date", *FIELDS]
    ]
    if (
        daily.trade_date.max() != day
        or frame.duplicated(["ts_code", "trade_date"]).any()
    ):
        raise ValueError("C 组日线错日或重复")
    for code, d, *values in frame.itertuples(index=False, name=None):
        quotes[code][d] = dict(zip(FIELDS, values))
    ups, floors = defaultdict(dict), {}
    for d, entries in limits.items():
        for r in entries:
            code = r["ts_code"]
            if r["trade_date"].replace("-", "") != d.replace("-", "") or d in ups[code]:
                raise ValueError("C 组涨跌停价错日或重复")
            ups[code][d] = r.get("up_limit")
            if d == day:
                floors[code] = r.get("down_limit")
    results, hits = {}, {}
    for stock in states:
        code = stock["code"]
        if not code.endswith((".SH", ".SZ")):
            continue
        if code in results:
            raise ValueError("C 组身份重复")
        state, event = classify(days, quotes[code], ups[code], floors.get(code))
        results[code] = state
        if event:
            hits[code] = dict(event, code=code, name=stock["name"])
    if not results:
        raise ValueError("C 组缺少沪深身份范围")
    return results, hits


def build(run, days, recent, sources):
    """以 recent-shapes 绑定的逐日来源为准，禁止用最新成员倒填历史。"""

    def bound(path):
        digest = recent["sources"].get(str(path))
        if not digest or sha(path) != digest:
            raise ValueError("C 组底稿未绑定或摘要变化 " + str(path))
        sources[str(path)] = digest
        return path

    if recent["days"] != days[-5:] or days[-1] != run.name or len(days) < 33:
        raise ValueError("C 组开放日窗口不完整")
    scans = {}
    for day in days[-5:]:
        if day not in recent["verified_dates"]:
            continue
        folder = run.parent / day
        window = days[: days.index(day) + 1][-29:]
        states = read(bound(folder / "enhanced-v2/v2-screen.json"))
        daily = pd.read_pickle(bound(folder / "cache/daily.pkl"))
        limits = {
            d: pd.read_pickle(bound(folder / f"limits-{d}.pkl")) for d in window[-9:]
        }
        scans[day] = scan_day(window, daily, states, limits)
    return summarize(days[-5:], scans)


def summarize(days, scans):
    states = scans[days[-1]][0]
    coverage, events = {}, defaultdict(list)
    for d in days:
        if d not in scans:
            coverage[d] = {"status": "source_failed"}
            continue
        results, hits = scans[d]
        if set(hits) != {k for k, v in results.items() if v == "matched"}:
            raise ValueError("C 组名单与判定不符")
        unknown = {k: v for k, v in results.items() if v in UNKNOWN}
        coverage[d] = {
            "total": len(results),
            "unknown": unknown,
            "reasons": dict(Counter(results.values())),
            "status": "partial" if unknown else "complete",
        }
        for code, event in hits.items():
            if event["date"] != d or event["code"] != code:
                raise ValueError("C 组事件身份或日期不符")
            events[code].append(event)
    rows, pending, excluded = [], [], []
    for code, history in sorted(events.items()):
        state = states.get(code, "missing_data")
        row = {"code": code, "events": history, "state": state}
        if state in UNKNOWN or code not in states:
            pending.append(row)
        elif state == "limit_down":
            excluded.append(row)
        else:
            rows.append(row)
    counts = {
        "current": len(scans[days[-1]][1]),
        "union": len(rows),
        "pending": len(pending),
        "excluded": len(excluded),
        "verified_days": len(scans),
        "unknown": len(coverage[days[-1]]["unknown"]),
        "total": len(states),
    }
    return {
        "version": VERSION,
        "date": days[-1],
        "counts": counts,
        "coverage": coverage,
        "rows": rows,
        "pending": pending,
        "excluded": excluded,
        "status": "partial"
        if any(x["status"] != "complete" for x in coverage.values())
        else "complete",
    }


def current(group):
    if group["version"] != VERSION or len(group["rows"]) != group["counts"]["union"]:
        raise ValueError("C 组版本或名单不符")
    if len({row["code"] for row in group["rows"]}) != len(group["rows"]):
        raise ValueError("C 组股票重复")
    selected = {}
    for row in group["rows"]:
        events = row["events"]
        dates = [e["date"] for e in events]
        if (
            not dates
            or dates != sorted(set(dates))
            or dates[-1] > group["date"]
            or any(e["code"] != row["code"] for e in events)
        ):
            raise ValueError("C 组事件日期或身份异常")
        e = events[-1]
        if (e["date"] == group["date"]) != (row["state"] == "matched") or e[
            "code"
        ] != row["code"]:
            raise ValueError("C 组历史与当日状态不符")
        if row["state"] == "matched":
            selected[e["code"]] = e
    if len(selected) != group["counts"]["current"]:
        raise ValueError("C 组当日数量不符")
    return selected


def summary(group):
    n = group["counts"]
    count = f"{n['current']}只" if n["total"] > n["unknown"] else "待核"
    text = f"C 板后高量再缩量 **{count}** · 近5日已核{n['union']}只"
    if n["unknown"]:
        text += f" · 今日待核{n['unknown']}只"
    if n["pending"]:
        text += f" · 历史资格待核{n['pending']}只"
    if n["verified_days"] < 5:
        text += f" · 仅核{n['verified_days']}/5日"
    return text


def highlight(group, featured):
    candidates = current(group)
    if len(featured) >= 3 or not candidates:
        return
    e = min(
        candidates.values(),
        key=lambda x: (-x["pullback_bars"], -x["volume_ratio"], x["code"]),
    )
    title = f"**{e['name']}** {e['code'][:6]} · C 组"
    featured.setdefault(e["code"], [title]).append(
        f"{e['limit_date'][5:]}涨停后3日均量为板前20日的{e['volume_ratio']:.2f}倍，"
        f"连续缩量{e['pullback_bars']}日，现为高量期的{e['today_ratio']:.0%}。"
    )


def report(group):
    current(group)
    lines = [
        "## C 组 · 涨停后高量换手与缩量整理",
        "",
        summary(group),
        "",
        (
            "C 组单独统计，与 A/B 可重叠。最近收盘涨停后 3 日均量至少为板前 20 日的 2 倍，"
            "每天至少达到基准，较前一高量日降幅不超过 20%。随后连续缩量 2 至 5 日，"
            "末日量不超过高量期均量的 70%，收盘低于高量期最高收盘，全程守住涨停日低点。"
            "以成交量衡量换手活跃程度，研究阈值未做样本外验证。"
        ),
        "",
        "|状态|股票|命中日期|涨停日|板后3日均量倍数|连续缩量|末日量/高量均量|",
        "|---|---|---|---|---:|---:|---:|",
    ]
    for row in sorted(group["rows"], key=lambda x: x["state"] != "matched"):
        e = row["events"][-1]
        dates = "、".join(x["date"][5:] for x in row["events"])
        label = "当日" if row["state"] == "matched" else "仅历史"
        lines.append(
            f"|{label}|{e['name']} {e['code']}|{dates}|{e['limit_date'][5:]}|"
            f"{e['volume_ratio']:.2f}|{e['pullback_bars']}日|{e['today_ratio']:.1%}|"
        )
    lines.extend(["", "各行指标取最近一次命中日。每日可判定数 / 沪深样本数如下。", ""])
    for day, block in group["coverage"].items():
        if block["status"] == "source_failed":
            lines.append(f"{day[5:]} 来源失败，未计算。  ")
        else:
            total = block["total"]
            lines.append(f"{day[5:]}　{total - len(block['unknown'])}/{total} 只。  ")
    for key, label in [
        ("pending", "历史出现，今日待核"),
        ("excluded", "历史出现，今日收盘跌停排除"),
    ]:
        if group[key]:
            lines.append(label + "　" + "、".join(r["code"] for r in group[key]))
    return "\n".join(lines) + "\n"
