"""只从已核全名单的逐日统计生成短卡，不引入回测外的名单或个股信息。"""

from __future__ import annotations

import math
from datetime import date
from itertools import pairwise

from .build import scope_title
from .context import BUCKETS
from .metrics import (
    MIN_DAYS,
    MIN_SIGNALS,
    SCOPES,
    recent_trend,
)

MIN_DISPLAY = 5
DAILY_ENDS = 2
SHORT_NAMES = {
    "tail": "断板反包尾盘",
    "open-review-5m": "断板反包 09:35",
    "open-review": "断板反包 09:40",
    "post-emotion": "二板股次日表现",
    "volume-buildup": "持续堆量",
    "ma-breakout": "4日均线拐头",
    "limit-shrink": "涨停后缩量",
    "no-new-low": "七天横盘",
    "tgb-wide-range": "宽幅震荡",
}


def _check(ok):
    if not ok:
        raise ValueError("日报日期、计数或标签不一致")


def _slots(rows, index, day):
    """跳过前三名副本与其它版本，同一天同一模型时槽最多一份有效名单。"""
    seen = {}
    for row in rows:
        if row["cohort"] != "all":
            continue
        item = row["daily"][index]
        _check(item["day"] == day)
        state = item["state"]
        if state == "other_version":
            _check(item["n"] is None)
            continue
        key = row["strategy"], row["stage"]
        _check(row["origin"] in ("archive", "recomputed"))
        if state in SCOPES["observed"]:
            _check(key not in seen and type(item["n"]) is int and item["n"] >= 0)
        else:
            _check(
                state
                in ("skipped", "unarchived", "source_failed", "unverified", "ambiguous")
                and item["n"] is None
            )
            if key in seen:
                _check(seen[key] == (row["origin"], state))
                continue
        seen[key] = row["origin"], state
        yield row, item


def _number(value):
    return type(value) in (float, int) and math.isfinite(value)


def _checked_history(doc):
    """只看已经收盘的次日。对比按原开放日顺序切片，缺证不挪日期。"""
    days = doc["days"]
    prior = []
    for row in doc["rows"]:
        if row["cohort"] == "all":
            _check(len(row["daily"]) == len(days))
    for i, (day, end) in enumerate(pairwise(days)):
        _check(date.fromisoformat(day).isoformat() == day and day < end)
        prior = list(_slots(doc["rows"], i, day))
        for _, entry in prior:
            n = entry["n"]
            if n is None:
                continue
            part = entry["horizons"]["1"]
            _check(part["end"] == end and type(part["n"]) is int and part["n"] == n)
            if n == 0:
                _check(part["state"] == "empty")
            elif part["state"] != "missing_data":
                _check(
                    part["state"] == "ok"
                    and type(part["wins"]) is int
                    and 0 <= part["wins"] <= n
                    and _number(part["avg"])
                )
    return [(r, item) for r, item in prior if r["origin"] == "archive"]


def _result(pairs, prev):
    valid = []
    incomplete = False
    failed = known = False
    for row, item in pairs:
        state = item["state"]
        if state == "skipped":
            continue
        failed |= state == "source_failed"
        incomplete |= state != "complete"
        if item["n"] is None:
            continue
        known = True
        part = item["horizons"]["1"]
        if part["state"] == "ok":
            valid.append((row, part))
        elif part["state"] == "missing_data":
            incomplete = True

    label = f"{prev.month}月{prev.day}日选股"
    if not valid:
        if known and not incomplete:
            text = f"{label}，没有选出股票。"
        else:
            why = "来源失败" if failed else "名单或行情不足"
            text = f"{label}，{why}，次日表现未计算。"
        return text, [], incomplete

    count = sum(part["n"] for _, part in valid)
    wins = sum(part["wins"] for _, part in valid)
    avg = math.fsum(p["n"] * p["avg"] for _, p in valid) / count
    text = (
        f"**{label}，次日平均 {avg:+.2%}**  \n"
        f"按入选次数，{wins}/{count} 涨（{wins / count:.1%}）。"
    )
    eligible = sorted(
        ((row, p) for row, p in valid if p["n"] >= MIN_DISPLAY),
        key=lambda pair: pair[1]["avg"],
        reverse=True,
    )
    return text, eligible, incomplete


def _name(row):
    stage = row["stage"]
    return SHORT_NAMES.get(stage) or scope_title(row["strategy"], stage)


def _changes(prior, lookback):
    """趋势按两段样本准入。昨日入选少的模型也可比较，但不挤入单日排名。"""
    moves = {}
    losses = []
    recent_only = []
    sparse = []
    has_daily = False
    for row, item in prior:
        if item["n"] is None or item["horizons"]["1"]["state"] not in ("ok", "empty"):
            continue
        name = _name(row)
        trend = recent_trend(row["daily"])
        period = trend["period"]
        streak = trend["loss_run"]
        ranked = item["n"] >= MIN_DISPLAY
        has_daily |= ranked
        if ranked and streak and streak >= 2:
            losses.append((streak, name))
        old, now = trend["before"], trend["recent"]
        if not old["enough"] or not now["enough"]:
            total = trend["total"]
            if not ranked and now["n"] and total["enough"]:
                sparse.append((total["last"], total["n"], name, total))
            elif now["enough"]:
                recent_only.append(f"{name}近{period}日胜率 {now['rate_pct']:.1f}%")
            continue
        direction = trend["direction"]
        diff = abs(now["mean_pct"] - old["mean_pct"])
        if direction not in moves or diff > moves[direction][0]:
            moves[direction] = (
                diff,
                (
                    f"**{direction} · {name}**　前{period}日→近{period}日  \n"
                    f"胜率 {old['rate_pct']:.1f}%→{now['rate_pct']:.1f}%，"
                    f"平均 {old['mean_pct']:+.2f}%→{now['mean_pct']:+.2f}%"
                ),
            )
    labels = ("走强", "走弱", "分化")
    changes = [moves[k][1] for k in labels if k in moves][:2]
    if not changes and moves:
        changes.append(max(moves.values())[1])
    if not changes and not sparse and (has_daily or recent_only):
        changes.append("，".join([*recent_only[:1], "对比样本不足。"]))
    if losses:
        count, name = max(losses)
        changes.append(f"**{name}** 选股次日平均涨跌连续{count}天为负。")
    if sparse:
        _, n, name, total = max(sparse, key=lambda s: s[:2])
        wins = total["wins"]
        changes.append(
            f"**{name}**　近{lookback}日 {wins}/{n} 涨（{total['rate_pct']:.1f}%），"
            f"平均 {total['mean_pct']:+.2f}%。对比样本不足。"
        )
    return ["**近期变化**", *changes] if changes else []


def _performance_line(row, part):
    n, wins = part["n"], part["wins"]
    avg = f"**{part['avg']:+.2%}**"
    if row["strategy"] != "emotion-leader" or row["stage"] != "post-emotion":
        return f"- {_name(row)}　{avg}　{wins}/{n} 涨"
    count = part.get("promoted_to_three")
    if count is None:
        promotion = "二进三晋级率未核实"
    else:
        _check(type(count) is int and 0 <= count <= n)
        # 与看板一致，按整数千分比四舍五入，1/16 显示 6.3%。
        per_mille = (count * 1000 + n // 2) // n
        promotion = f"二进三晋级率 **{per_mille / 10:.1f}%**（{count}/{n}）"
    return f"- **昨日二板股今日表现**  \n  入选 {n} 只，{wins} 只上涨，平均 {avg}  \n  {promotion}"


def _performance(eligible):
    if not eligible:
        return []
    heading = "**当日表现**"
    shown = eligible
    if len(shown) > 2 * DAILY_ENDS:
        heading += f"　平均涨幅前{DAILY_ENDS}名和后{DAILY_ENDS}名"
        shown = eligible[:DAILY_ENDS] + eligible[-DAILY_ENDS:]
    return [heading, "\n".join(_performance_line(row, part) for row, part in shown)]


def _environment(context, eligible, lookback):
    """只引用同一盘前标签的既有对照，区间跨零不下强弱结论。"""
    labels = {}
    for axis, options in BUCKETS.items():
        tag = context[axis]
        _check(tag is None or tag in options)
        if tag:
            labels[axis] = "情绪" + tag if axis == "emotion" else tag
    if not labels:
        return "今日盘前环境未核实。"

    prefix = "**今日盘前**　" + "、".join(labels.values())
    if not eligible:
        return prefix
    best = None
    enough = False
    for row, _ in eligible:
        groups = row.get("scopes", {}).get("observed", {}).get("groups", {})
        for axis, label in labels.items():
            for group in groups.get(axis, []):
                if group["bucket"] != context[axis] or not group["enough"]:
                    continue
                left, right = group["mean_daily"], group["other_mean"]
                lo, hi = group["interval"]
                _check(
                    all(_number(x) for x in (left, right, lo, hi))
                    and lo <= hi
                    and all(
                        type(group[k]) is int and group[k] >= minimum
                        for k, minimum in (
                            ("days", MIN_DAYS),
                            ("other_days", MIN_DAYS),
                            ("n", MIN_SIGNALS),
                            ("other_n", MIN_SIGNALS),
                        )
                    )
                )
                enough = True
                if not (left > right and lo > 0 or left < right and hi < 0):
                    continue
                gap = abs(left - right)
                if best is None or gap > best[0]:
                    best = gap, label, _name(row), group
    if best is None:
        return prefix + ("。历史表现差异不明显。" if enough else "。历史对比样本不足。")
    _, label, name, group = best
    return (
        f"{prefix}  \n{name}近{lookback}日，盘前{label}的{group['days']}天"
        f"次日平均 {group['mean_daily']:+.2%}，其余可比日 {group['other_mean']:+.2%}。"
    )


def render_brief(doc):
    """复算和详细数据缺口留在看板，推送仅展示当时真实归档的模型。"""
    day = doc["date"]
    days = doc["days"]
    _check(
        len(days) >= 2
        and days[-1] == day
        and date.fromisoformat(day).isoformat() == day
    )
    prior = _checked_history(doc)
    current = list(_slots(doc["rows"], -1, day))
    counts = [item["n"] for _, item in current if item["n"] is not None]
    _check((sum(counts) if counts else None) == doc["today_signals"])
    headline, eligible, partial = _result(prior, date.fromisoformat(days[-2]))
    if not prior and "source_failed" in (doc["status"], doc["today_status"]):
        headline = "数据来源失败，次日表现未计算。"
    note = "部分数据缺失。" if partial or doc["status"] == "partial" else ""
    return "\n\n".join(
        [
            f"### 策略日报 · {day}",
            headline,
            *_changes(prior, len(days)),
            *_performance(eligible),
            _environment(doc["context"][day], eligible, len(days)),
            f"> {note}当日入选满{MIN_DISPLAY}只才排名。非实盘收益。详情见桌面「回测看板」。",
        ]
    )
