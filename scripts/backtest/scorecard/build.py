"""把既有策略回放投影为同口径的逐日台账，原始记录只投影公开信号字段。"""

from __future__ import annotations

from collections import Counter, defaultdict

from ..data.calendar import stamp
from ..data.sources import INVALID
from ..registry import strategy, validate_scorecard_strategies
from ..reports.formatting import SLOT
from ..strategies.post_sources import verified_limit_count
from .context import BUCKETS, environment
from .metrics import HORIZONS, SCOPES, aggregate, daily, feedback, slice_stats

SCHEMA = "strategy-scorecard-v1"
WINDOWS = (5, 10, 20)
REBUILT = {
    "limit-contraction-close",
    "weekly-dip",
    "course-amp-close",
    "course-yin-close",
    "course-yin-pool",
}
REASONS = {
    "missing_data": "当日选股数据不全",
    "unarchived": "没有同日正式批次",
    "skipped": "当日未运行",
    "other_version": "当日属于另一规则",
    "source_failed": "原始归档或数据源未通过校验",
    "unverified": "名单、原始时间或整批计数未核全",
    "ambiguous": "同一时槽存在多个正式批次",
}


def scope_title(name, stage):
    if name == "board-break":
        return "断板反包 · " + SLOT[stage]
    if strategy(name).replay is None:
        return strategy(name).title + (
            " · " + SLOT[stage] if len(strategy(name).stages) > 1 else ""
        )
    if name in ("daily-leaders", "trend-leader", "emotion-leader"):
        return strategy(name).title
    return SLOT[stage] if stage in SLOT else strategy(name).title


def _benchmark(m, d, h, asof):
    end = m.shift(d, h)
    if end:
        view = m.asof(asof)
        a = (view.market(d) or {}).get("index")
        b = (view.market(end) or {}).get("index")
        if a and b:
            return b / a - 1
    return None


def _empty(d, state, reason=None):
    return {
        "day": d,
        "state": state,
        "n": None,
        "reason": reason or REASONS[state],
        "horizons": {},
    }


def _pick(batches, signals, day, asof):
    live = [b for b in batches if b["status"] != "skipped"]
    if not live:
        return _empty(day, "skipped" if batches else "unarchived"), [], None
    if len(live) > 1:
        return _empty(day, "ambiguous"), [], None
    b = live[0]
    if not b["verified"] or b["status"] not in ("complete", "partial"):
        state = (
            b["status"]
            if b["status"] in ("source_failed", "missing_data")
            else "unverified"
        )
        reason = b.get("reason", "")
        if not isinstance(reason, str) or any(
            c in reason for c in ("/", "\\", "\n", "@")
        ):
            reason = None
        return _empty(day, state, (reason or "")[:92]), [], None
    made = stamp(b["available_at"])
    rows = signals.get(b["batch"], [])
    if (
        made > asof
        or made.date().isoformat() != day
        or b["candidates"] != len(rows)
        or len({s.code for s in rows}) != len(rows)
        or len({s.version for s in rows}) > 1
        or any(
            s.day != day or s.available_at != made or s.status != b["status"]
            for s in rows
        )
    ):
        return _empty(day, "unverified"), [], None
    meta = {
        "day": day,
        "state": b["status"],
        "n": len(rows),
        "batch": b["batch"],
        "source_at": b.get("source_at") or b.get("cutoff"),
        "available_at": b["available_at"],
        "evaluated": b.get("evaluated"),
        "universe": b.get("universe"),
        "reason": None
        if b["status"] == "complete"
        else "部分覆盖，仅列已核信号"
        if rows
        else "部分覆盖，未发现可核信号",
    }
    if b.get("source_gaps") and b["strategy"] in REBUILT:
        meta["reason"] = "，".join(b["source_gaps"])
    return meta, rows, b


def _identity(meta, signals, batch, name, stage):
    if batch is None:
        return None
    if name == "board-break":
        return batch["rules"] + (
            "/" + (batch.get("opening_price_rule") or "legacy-open")
            if stage != "tail"
            else "/tail"
        )
    return signals[0].version if signals else batch.get("rules")


def _sample(m, s, asof):
    return dict(
        signal_id=s.key,
        strategy=s.strategy,
        stage=s.stage,
        batch=s.batch,
        cutoff=s.cutoff.isoformat(),
        available_at=s.available_at.isoformat(),
        coverage=s.status,
        code=s.code,
        name=s.name,
        day=s.day,
        price=s.price,
        reason=s.reason,
        origin=s.origin,
        rank=s.rank,
        evidence=s.evidence,
        version=s.version,
        **feedback(m, s, asof),
    )


def _promoted_to_three(m, day, end, selected, asof):
    """只追踪原名单。涨幅和核心标签都不能证明收盘三板。"""
    try:
        codes = {s["code"] for s in selected}
        if verified_limit_count(m, day, codes, 2, asof) != len(selected):
            raise ValueError("二板原名单与收盘涨停榜不一致")
        return verified_limit_count(m, end, codes, 3, asof)
    except INVALID as exc:
        m.missing(f"two_to_three:{end}", exc)
        return None


def _score_day(m, meta, selected, asof):
    if meta["n"] is None:
        return meta
    d = meta["day"]
    horizons = {}
    for h in HORIZONS:
        pending = m.shift(d, h) is None
        k = str(h)
        horizons[k] = daily(
            [s["returns"][k] for s in selected],
            pending,
            _benchmark(m, d, h, asof) if selected else None,
        )
        horizons[k]["end"] = m.shift(d, h)
    next_day = horizons["1"]["end"]
    if (
        next_day
        and selected
        and selected[0]["strategy"] == "emotion-leader"
        and selected[0]["stage"] == "post-emotion"
    ):
        horizons["1"]["promoted_to_three"] = _promoted_to_three(
            m, d, next_day, selected, asof
        )
    return {**meta, "n": len(selected), "horizons": horizons}


def _cohorts(original, pk):
    """同一候选规则只计一次全候选，原榜前三另按排名策略版本分组。"""
    yield "all", original, None, None, ""
    if not pk:
        return
    keys = [
        (d["policy"], d["rank_version"]) if d.get("rank_version") else None for d in pk
    ]
    versions = list(dict.fromkeys(k for k in reversed(keys) if k)) or [(None, None)]
    for i, pair in enumerate(versions):
        items = [
            d if not key or key == pair else _empty(d["day"], "other_version")
            for d, key in zip(pk, keys, strict=True)
        ]
        yield "pk3", items, *pair, f"/{i}" if len(versions) > 1 else ""


def picked_days(m, name, stage, book, asof):
    batches = defaultdict(list)
    by_batch = defaultdict(list)
    for b in book.batches:
        if (
            b["strategy"] == name
            and b["stage"] == stage
            and not b.get("outside_session")
        ):
            batches[b["day"]].append(b)
    for s in book.signals:
        if s.strategy == name and s.stage == stage:
            by_batch[s.batch].append(s)
    for d in m.days:
        meta, signals, b = _pick(batches[d], by_batch, d, asof)
        key = _identity(meta, signals, b, name, stage)
        yield meta, signals, b, key


def series(m, name, stage, book, asof, samples):
    events = list(picked_days(m, name, stage, book, asof))
    rules = {key: meta["day"] for meta, _, _, key in events if key}
    result = []
    variants = sorted(rules, key=rules.get, reverse=True) or [None]
    for i, version in enumerate(variants):
        id_ = f"{name}/{stage}/{i}"
        original = []
        pk = []
        for meta, signals, b, key in events:
            day = meta["day"]
            if key and key != version:
                meta = _empty(day, "other_version")
                signals = []
            picks = [dict(row_id=id_, **_sample(m, s, asof)) for s in signals]
            samples.extend(picks)
            original.append(_score_day(m, meta, picks, asof))
            if name != "board-break":
                continue
            if meta["n"] is None:
                pk.append(meta)
                continue
            if (
                b.get("rank_status") != ("complete" if signals else "not_needed")
                or not b.get("policy")
                or not b.get("rank_version")
                or b.get("ranks") != len(signals)
                or any(s.rank is None for s in signals)
            ):
                pk.append(_empty(day, "unverified", "原榜排名未完成"))
            else:
                rank_day = _score_day(
                    m, meta, [s for s in picks if s["rank"] <= 3], asof
                )
                rank_day.update(policy=b["policy"], rank_version=b["rank_version"])
                pk.append(rank_day)
        for cohort, items, policy, rank_version, suffix in _cohorts(original, pk):
            title = scope_title(name, stage)
            if len(variants) > 1:
                rule = (version or "").split("/")[-1]
                title += " · " + {
                    "selection-risk-v1": "已接入风险过滤",
                    "legacy-open": "旧版开盘",
                    "exclude_cutoff_limit_up_or_down": "剔除涨跌停",
                }.get(rule, version[:6])
                if sum(v.endswith("/" + rule) for v in variants) > 1 and rule != "tail":
                    title += f" {version[:6]}"
            if name == "board-break":
                title += " · " + ("原榜前三" if cohort == "pk3" else "全候选")
            if suffix:
                title += f" · 排名版 {int(suffix[1:]) + 1} ({rank_version[:6]})"
            result.append(
                {
                    "id": id_ + "/" + cohort + suffix,
                    "policy": policy,
                    "rank_version": rank_version,
                    "sample_key": id_,
                    "strategy": name,
                    "title": title,
                    "stage": stage,
                    "rule": version,
                    "cohort": cohort,
                    "origin": "recomputed" if name in REBUILT else "archive",
                    "daily": items,
                    "states": dict(Counter(r["state"] for r in items)),
                }
            )
    return result


def _summaries(items, context, scope):
    # 最近尚未到期的一次发稿（包括缺档或确认空）不修改已到期的连续负反馈。
    metrics = {}
    for h in HORIZONS:
        step = str(h)
        values = aggregate(items, step, scope=scope)
        if h == 1:
            values["loss_run"] = aggregate(items[:-1], step, scope=scope)["loss_run"]
        metrics[step] = values
    windows = {str(k): aggregate(items[:-1][-k:], scope=scope) for k in WINDOWS}
    groups = {
        axis: [
            slice_stats(items, context, axis, val, scope=scope)
            for val in (*labels, None)
        ]
        for axis, labels in BUCKETS.items()
    }
    return {"horizons": metrics, "windows": windows, "groups": groups}


def _status(states):
    effective = [s for s in states if s not in ("skipped", "other_version")]
    if effective and set(effective) == {"complete"}:
        return "complete"
    if "partial" in effective or "complete" in effective:
        return "partial"
    if {"source_failed", "ambiguous", "unverified"}.intersection(effective):
        return "source_failed"
    return "missing_data"


def assemble(m, names, asof, *, books=None):
    if (
        not names
        or len(names) != len(set(names))
        or asof.date().isoformat() != m.end
        or m.days[-1] != m.end
    ):
        raise ValueError("策略或成绩截止日有误")
    validate_scorecard_strategies(names)
    if books is None:
        from ..signals import playback

        books = playback.load(m, names, asof=asof)
    context = {d: environment(m, d) for d in m.days}
    rows = []
    samples = []
    outside = []
    for name in names:
        model = strategy(name)
        book = books[name]
        for b in book.batches:
            if b.get("outside_session"):
                outside.append(
                    {
                        "day": b["day"],
                        "strategy": name,
                        "stage": b["stage"],
                        "reason": b.get("reason", "跨日批次"),
                    }
                )
        for stage in model.stages:
            rows.extend(series(m, name, stage, book, asof, samples))
    if len({s["signal_id"] for s in samples}) != len(samples):
        raise ValueError("跨时槽或版本重复信号")
    for r in rows:
        r["scopes"] = {
            scope: _summaries(r["daily"], context, scope) for scope in SCOPES
        }
    primary = [r for r in rows if r["cohort"] == "all"]
    # 版本行会重复显示同一缺档日。汇总按实际策略、时槽和开放日去重。
    slots = {}
    for row in primary:
        for entry in row["daily"]:
            if entry["state"] == "other_version":
                continue
            key = (row["strategy"], row["stage"], entry["day"])
            if slots.setdefault(key, entry) != entry:
                raise ValueError("同一策略时槽有多个版本命中")
    states = [e["state"] for e in slots.values()]
    today = [e for e in slots.values() if e["day"] == m.end]
    status = _status(states)
    if status == "complete" and (
        any(v["gaps"] for v in context.values())
        or any(s["gap_day"] for s in samples)
        or outside
    ):
        status = "partial"
    summary = {
        "status": status,
        "today_status": _status([r["state"] for r in today]),
        "days": m.days,
        "strategies": list(names),
        "signals": len(samples),
        "today_signals": sum(r["n"] or 0 for r in today)
        if any(r["n"] is not None for r in today)
        else None,
        "today_states": dict(Counter(r["state"] for r in today)),
        "counts": dict(Counter(states)),
        "visible_days": {
            key: sum(v[key] is not None for v in context.values()) for key in BUCKETS
        },
    }
    return dict(
        schema=SCHEMA,
        date=m.end,
        start=m.days[0],
        **summary,
        context=context,
        rows=rows,
        outside=outside,
    ), samples
