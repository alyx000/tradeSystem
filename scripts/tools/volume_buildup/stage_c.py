"""C 组独立观察。逐日使用已核验底稿，按当时可见的最近一次收盘涨停定位。"""

import itertools
import math
from collections import Counter, defaultdict
from decimal import Decimal

import pandas as pd
from tools.volume_buildup_recent import observation_risk, read, sha

LEGACY_VERSION = "post-limit-contraction-2026-12-13"
MA5_FROM = "2026-12-15"
VERSION = "post-limit-contraction-ma5-2026-12-15"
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
    # At least six consecutive open days were validated above, including L.
    # Compare before rounding. A common positive adjustment divisor cancels.
    closes = [price(r, "close") for r in event[-6:]]
    ma5_checks = []
    for i, session in enumerate(days[-2:]):
        total_close = sum(closes[i:i + 5])
        factor = dec(event[i - 2]["adj_factor"])
        ma5_checks.append({
            "date": session,
            "close": event[i - 2]["close"],
            "ma5": float(total_close / (5 * factor)),
            "below": 5 * closes[i + 4] < total_close,
        })
    if all(row["below"] for row in ma5_checks):
        return "below_ma5_twice", None
    return "matched", {
        "date": days[-1],
        "limit_date": day,
        "ma5_checks": ma5_checks,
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
    risk = observation_risk(day)
    results, hits = {}, {}
    for stock in states:
        code = stock["code"]
        if not code.endswith((".SH", ".SZ")):
            continue
        if code in results:
            raise ValueError("C 组身份重复")
        state, event = classify(days, quotes[code], ups[code], floors.get(code))
        if state not in UNKNOWN and state != "limit_down" and risk.excludes(code, stock.get("name")):
            state, event = "selection_risk", None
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
    # 循环末次为事实日，其缓存和九日限价均已验签。
    if run.name not in scans:
        raise ValueError("C 组缺少事实日扫描")
    group = summarize(days[-5:], scans)
    group["history"] = track_history(group, days, daily, limits)
    if group["history"]["pending"]:
        group["status"] = "partial"
    return group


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
        elif state in ("limit_down", "selection_risk"):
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


def current(group, *, archived=False):
    legacy = archived and group["date"] < MA5_FROM and group["version"] == LEGACY_VERSION
    if (group["version"] != VERSION and not legacy) or len(group["rows"]) != group["counts"]["union"]:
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
            if group["date"] >= MA5_FROM:
                checks = e.get("ma5_checks")
                dates = sorted(group.get("coverage", {}))[-2:]
                if (len(dates) != 2 or dates[-1] != group["date"] or not isinstance(checks, list)
                        or len(checks) != 2 or not all(isinstance(r, dict) for r in checks)
                        or [r.get("date") for r in checks] != dates
                        or any(not positive(r.get("ma5")) or not positive(r.get("close"))
                               or type(r.get("below")) is not bool
                               or r["below"] != (r["close"] < r["ma5"]) for r in checks)
                        or checks[-1]["close"] != e.get("close") or all(r["below"] for r in checks)):
                    raise ValueError("C 组最近两个开放日的 MA5 证据不符")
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
            "最近两个开放日若收盘都严格低于各自的 5 日均线则剔除，收盘等于均线不算跌破。"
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
    screened = group["coverage"][group["date"]]
    if screened.get("status") in ("complete", "partial"):
        rejected = screened["reasons"].get("below_ma5_twice", 0)
        lines.extend(["", f"当日通过原量价条件后，连续两日收盘低于 MA5 排除 {rejected} 只。"])
    lines.extend(["", "各行指标取最近一次命中日。每日可判定数 / 沪深样本数如下。", ""])
    for day, block in group["coverage"].items():
        if block["status"] == "source_failed":
            lines.append(f"{day[5:]} 来源失败，未计算。  ")
        else:
            total = block["total"]
            lines.append(f"{day[5:]}　{total - len(block['unknown'])}/{total} 只。  ")
    for key, label in [
        ("pending", "历史出现，今日待核"),

    ]:
        if group[key]:
            lines.append(label + "　" + "、".join(r["code"] for r in group[key]))
    for state, label in [("limit_down", "今日收盘跌停排除"), ("selection_risk", "选股风险排除")]:
        codes = [r["code"] for r in group["excluded"] if r["state"] == state]
        if codes:
            lines.append("历史出现，" + label + "　" + "、".join(codes))
    if "history" in group:
        lines.extend(
            [
                "",
                "### C 组近 5 日历史跟踪",
                "",
                (
                    "仅统计今日已核验不满足的历史命中股，从最近命中后首个开放日跟踪到事实日。"
                    "收盘涨停按原价核实。放量突破要求收盘超过本轮涨停日至前一日的复权最高价，"
                    "且量达前一日 1.5 倍。明显走强指截至事实日较最近命中收盘复权上涨至少 5%。"
                    "标签按此顺序选取，其他只列实际涨跌。"
                ),
                "",
                "|股票|末次命中|后续收盘涨停|放量突破|截至事实日涨跌|状态|",
                "|---|---|---|---|---:|---|",
            ]
        )
        for row in checked_history(group)["rows"]:
            if row["kind"] == "unknown":
                cells = ["待核"] * 3 + [row["reason"]]
            else:
                cells = [
                    "、".join(d[5:] for d in row[k]) or "无"
                    for k in ("limit_days", "breakout_days")
                ]
                cells.extend([f"{row['gain']:+.2%}", HISTORY_LABELS[row["kind"]]])
            lines.append(
                "|"
                + "|".join([row["name"] + " " + row["code"], row["hit"][5:], *cells])
                + "|"
            )
        if not group["history"]["rows"]:
            lines.append(history_summary(group))
    return "\n".join(lines) + "\n"


HISTORY_LABELS = {
    "limit": "再次涨停",
    "breakout": "放量突破",
    "strong": "明显走强",
    "other": "其他",
    "unknown": "待核",
}
HISTORY_VERSION = "after-last-c-2026-12-13"


def _after_hit(event, days, quotes, ups, coverage):
    code, hit = event["code"], event["date"]
    row = {
        "code": code,
        "name": event["name"],
        "hit": hit,
        "volume_ratio": event["volume_ratio"],
        "pullback_bars": event["pullback_bars"],
    }

    def gap(reason):
        return dict(row, kind="unknown", reason=reason)

    if hit not in days[-5:-1] or event["limit_date"] not in days:
        raise ValueError("历史 C 组日期不在可核窗口")
    begin = days.index(event["limit_date"])
    idx = days.index(hit)
    if begin >= idx:
        raise ValueError("C 组涨停日与命中日顺序错误")
    if any(
        coverage.get(d, {}).get("status") not in ("complete", "partial")
        or code in coverage[d]["unknown"]
        for d in days[idx:]
    ):
        return gap("命中或后续日归档待核")
    high = dec(0)
    anchor = previous = None
    limit_days, breakouts, checks = [], [], []
    longest = streak = 0
    for day in days[begin:]:
        bar = quotes.get((code, day))
        if (
            not bar
            or not all(positive(bar[k]) for k in ("close", "high", "vol", "adj_factor"))
            or bar["high"] < bar["close"]
        ):
            return gap(day + " 量价或因子待核")
        adj = dec(bar["adj_factor"])
        close = dec(bar["close"]) * adj
        vol = dec(bar["vol"])
        if day == hit:
            if dec(bar["close"]) != dec(event["close"]):
                return gap("命中收盘价与原档不符")
            anchor = close
        if day > hit:
            up = ups.get((code, day))
            if not positive(up) or dec(bar["close"]) > dec(up):
                return gap(day + " 涨停价待核")
            board = dec(bar["close"]) == dec(up)
            breakout = close > high and 2 * vol >= 3 * previous
            if board:
                limit_days.append(day)
            if breakout:
                breakouts.append(day)
            streak = streak + 1 if board else 0
            longest = max(longest, streak)
            checks.append(
                {
                    "day": day,
                    "close": bar["close"],
                    "up_limit": up,
                    "prior_high": float(high / adj),
                    "vol_ratio": float(vol / previous),
                    "limit_up": board,
                    "breakout": breakout,
                }
            )
        high = max(high, dec(bar["high"]) * adj)
        previous = vol
    kind = (
        "limit"
        if limit_days
        else "breakout"
        if breakouts
        else "strong"
        if close * 100 >= anchor * 105
        else "other"
    )
    return dict(
        row,
        kind=kind,
        limit_days=limit_days,
        breakout_days=breakouts,
        streak=longest,
        gain=float(close / anchor - 1),
        checks=checks,
    )


def _priority(row):
    return (
        list(HISTORY_LABELS).index(row["kind"]),
        -row.get("streak", 0),
        -row.get("gain", 0),
        -int(row["hit"].replace("-", "")),
        row["code"],
    )


def track_history(group, days, daily, limits):
    current(group)
    if days != sorted(set(days)) or days[-1] != group["date"]:
        raise ValueError("C 组历史跟踪日期错位")
    events = [r["events"][-1] for r in group["rows"] if r["state"] != "matched"]
    codes = {e["code"] for e in events}
    frame = daily.loc[
        daily.ts_code.isin(codes) & daily.trade_date.isin(days[-13:]),
        ["ts_code", "trade_date", "close", "high", "adj_factor", "vol"],
    ]
    quotes = frame.set_index(["ts_code", "trade_date"], verify_integrity=True).to_dict(
        "index"
    )
    ups = {}
    for d in days[-4:]:
        for r in limits.get(d, []):
            k = (r["ts_code"], d)
            if k[0] not in codes:
                continue
            if k in ups or r["trade_date"].replace("-", "") != d.replace("-", ""):
                raise ValueError("历史 C 组限价重复或错日")
            ups[k] = r.get("up_limit")
    rows = sorted(
        [_after_hit(e, days, quotes, ups, group["coverage"]) for e in events],
        key=_priority,
    )
    return {
        "version": HISTORY_VERSION,
        "rows": rows,
        "pending": sum(r["kind"] == "unknown" for r in rows),
        "samples": [r["code"] for r in rows if r["kind"] != "unknown"][:3],
    }


def checked_history(group):
    h = group["history"]
    rows = h["rows"]
    expected = {
        r["code"]: r["events"][-1]["date"]
        for r in group["rows"]
        if r["state"] != "matched"
    }
    if (
        h["version"] != HISTORY_VERSION
        or len(rows) != len(expected)
        or {r["code"]: r["hit"] for r in rows} != expected
        or rows != sorted(rows, key=_priority)
        or h["pending"] != sum(r["kind"] == "unknown" for r in rows)
        or h["samples"] != [r["code"] for r in rows if r["kind"] != "unknown"][:3]
    ):
        raise ValueError("C 组历史跟踪与当日资格、排序或选录不符")
    return h


def history_summary(group):
    h = checked_history(group)
    previous = [v for d, v in group["coverage"].items() if d < group["date"]]
    known = sum(v.get("total", 0) > len(v.get("unknown", {})) for v in previous)
    if not known or group["counts"]["total"] == group["counts"]["unknown"]:
        return "**C组近5日历史跟踪 · 待核**"
    partial = known < 4 or any(
        v["status"] != "complete" for v in group["coverage"].values()
    )
    label = "已核" if partial else ""
    title = f"**C组近5日历史跟踪 · {label}{len(h['rows'])}只**"
    if h["pending"]:
        title += f" · 后续待核{h['pending']}只"
    return title


def history_card(group):
    title = history_summary(group)
    h = group["history"]
    lines = [title]
    for r in h["rows"][: len(h["samples"])]:
        if r["kind"] == "limit":
            tag = (
                f"连续{r['streak']}日涨停"
                if r["streak"] >= 2
                else f"{len(r['limit_days'])}次涨停"
                if len(r["limit_days"]) > 1
                else "再次涨停"
            )
            if r["breakout_days"]:
                tag += "、放量突破"
        elif r["kind"] == "breakout":
            tag = r["breakout_days"][0][5:] + "放量突破"
        else:
            tag = "明显走强" if r["kind"] == "strong" else ""
        if tag:
            tag += " · "
        lines.extend(
            [
                f"**{r['name']}** {r['code'][:6]}｜{r['hit'][5:]} 命中",
                f"堆量{r['volume_ratio']:.2f}倍 · 缩量{r['pullback_bars']}日 · {tag}累计{r['gain']:+.2%}",
            ]
        )
    return "  \n".join(lines)
