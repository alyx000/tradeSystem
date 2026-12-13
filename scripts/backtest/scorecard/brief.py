"""只从已核全名单的逐日统计生成短卡，不引入回测外的名单或个股信息。"""

from __future__ import annotations

import math
from datetime import date

from ..reports.formatting import STATUS
from .build import scope_title
from .context import BUCKETS
from .metrics import SCOPES

MIN_DISPLAY = 5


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


def _feedback(pairs, end, origin, label):
    valid = []
    known = excluded = missing = 0
    partial = False
    for row, item in pairs:
        if row["origin"] != origin:
            continue
        if item["state"] not in SCOPES["observed"]:
            missing += item["state"] != "skipped"
            continue
        part = item["horizons"]["1"]
        n = item["n"]
        _check(part["end"] == end and part["n"] == n)
        partial |= item["state"] == "partial"
        known += 1
        if n == 0:
            _check(part["state"] == "empty")
            continue
        if part["state"] == "missing_data":
            excluded += n
            continue
        _check(
            part["state"] == "ok"
            and type(part["wins"]) is int
            and 0 <= part["wins"] <= n
            and type(part["avg"]) in (int, float)
            and math.isfinite(part["avg"])
        )
        valid.append((row, part))

    count = sum(part["n"] for _, part in valid)
    if count:
        wins = sum(part["wins"] for _, part in valid)
        mean = math.fsum(p["n"] * p["avg"] for _, p in valid) / count
        text = f"{label}上涨 {wins}/{count}（{wins / count:.1%}），均值 {mean:+.2%}"
    else:
        text = label + (
            "无入选" if known and not (partial or missing or excluded) else "未计算"
        )
    if partial:
        text += " · 含部分名单"
    if missing:
        text += f" · {missing} 个时槽未核"
    if excluded:
        text += f" · 组内缺数据，{excluded} 次未计分"
    return text, valid


def _highlights(valid):
    large = [(row, p) for row, p in valid if p["n"] >= MIN_DISPLAY]
    if not large:
        return
    large.sort(key=lambda pair: pair[1]["avg"])
    for tag, (row, part), sign in (("较强", large[-1], 1), ("较弱", large[0], -1)):
        if sign * part["avg"] <= 0:
            continue
        title = scope_title(row["strategy"], row["stage"])
        detail = f"{title} {part['avg']:+.2%}（{part['wins']}/{part['n']} 上涨）"
        loss = (
            row.get("scopes", {})
            .get("observed", {})
            .get("horizons", {})
            .get("1", {})
            .get("loss_run")
        )
        if sign < 0 and type(loss) is int and loss >= 3:
            detail += f"，连负 {loss} 日"
        yield f"- {tag} · {detail}"


def render_brief(doc):
    day = doc["date"]
    prev, end = doc["days"][-2:]
    _check(end == day and prev < end)
    for d in (prev, day):
        _check(date.fromisoformat(d).isoformat() == d)
    prior = list(_slots(doc["rows"], -2, prev))
    current = list(_slots(doc["rows"], -1, day))
    counts = [item["n"] for _, item in current if item["n"] is not None]
    count = sum(counts) if counts else None
    _check(count == doc["today_signals"])
    total = "未核全" if count is None else f"已核 {count} 次"
    original, valid = _feedback(prior, day, "archive", "原名单")
    replay, _ = _feedback(prior, day, "recomputed", "复算")
    context = doc["context"][day]
    tags = []
    for axis, missing in (
        ("volume", "量能未核"),
        ("emotion", "情绪未核"),
        ("lead", "主线未核"),
    ):
        value = context[axis]
        _check(value is None or value in BUCKETS[axis])
        tags.append(value or missing)
    return "\n\n".join(
        [
            f"### 策略日报 · {day}",
            f"**{prev[5:]} 信号 → 今日收盘 T+1**",
            original,
            *_highlights(valid),
            replay,
            f"**今日新信号** {total} · {STATUS[doc['today_status']]}",
            "今日盘前环境 · " + " / ".join(tags),
            f"> 单项至少 {MIN_DISPLAY} 次信号。收盘反馈不代表实盘收益。详情见桌面「回测看板」。",
        ]
    )
