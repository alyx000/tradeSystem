"""相对截止价的研究标签与可用后分钟窗。严格有界，缺失不插值。"""

from __future__ import annotations

from collections import defaultdict
from statistics import mean

import numpy as np

from ..engines.vectorbt_engine import simultaneous
from ..registry import shortlist

MINUTES = (1, 5, 15, 30, 60)
HORIZONS = (1, 2, 3, 5, 10)
METRICS = {
    "m1": "下一分钟",
    "m5": "5 分钟",
    "m15": "15 分钟",
    "m30": "30 分钟",
    "m60": "60 分钟",
    "close": "当日收盘",
    "t1": "T+1",
    "t2": "T+2",
    "t3": "T+3",
    "t5": "T+5",
    "t10": "T+10",
    "next_high_open": "次日高开",
    "next_limit": "次日收盘涨停",
    "mfe5": "五日 MFE",
    "mae5": "五日 MAE",
}


def label(market, signals):
    results = []
    pairs = []
    targets = []

    def add(record, key, start, end):
        pairs.append((start, end))
        targets.append((record, key))

    for signal in signals:
        code, day = signal.code, signal.day
        row = {
            "signal_id": signal.key,
            "day": day,
            "code": code,
            "batch": signal.batch,
            "minute_source": None,
            "minute_end": None,
            "minute_start_price": None,
            **dict.fromkeys(METRICS),
            **{f"t{n}_end": None for n in (*HORIZONS, 4)},
            "t4": None,
        }
        results.append(row)
        series = market.after(day, code, signal.available_at)
        if series:
            ref, bars = series
            if market.first_minute(day, code, signal.available_at):
                initial = bars[0]["open"]
                row.update(
                    minute_source=ref,
                    minute_end=bars[0]["time"],
                    minute_start_price=initial,
                )
                for n in MINUTES:
                    part = bars[:n]
                    if len(part) == n and all(
                        x["vol"] > 0 and x["amount"] > 0 for x in part
                    ):
                        add(row, "m" + str(n), initial, part[-1]["close"])
        current = market.daily(day, code)
        if not current:
            continue
        if (
            signal.available_at.date().isoformat() == day
            and signal.available_at.strftime("%H:%M:%S") < "15:00:00"
        ):
            add(row, "close", signal.price, current.close)
        if not current.factor:
            continue
        high, low = [], []
        for n in range(1, max(HORIZONS) + 1):
            target = market.shift(day, n)
            bar = market.daily(target, code)
            if not bar or not bar.factor:
                break
            ratio = bar.factor / current.factor
            if n == 1:
                if bar.pre_close:
                    row["next_high_open"] = int(bar.open > bar.pre_close)
                state = market.status(target, code)
                if state and state.up is not None:
                    row["next_limit"] = int(abs(bar.close - state.up) < 0.005)
            if n in HORIZONS or n == 4:
                row[f"t{n}_end"] = target
                add(row, f"t{n}", signal.price, bar.close * ratio)
            high.append(bar.high * ratio)
            low.append(bar.low * ratio)
            if n == 5:
                add(row, "mfe5", signal.price, max(high))
                add(row, "mae5", signal.price, min(low))
    for (record, key), value in zip(targets, simultaneous(pairs), strict=True):
        record[key] = value
    return results


def estimate(pairs, seed):
    """先日内等权，后日间等权。按日整簇重采样，至少五个日期。"""
    by_day = defaultdict(list)
    for day, value in pairs:
        if value is not None and np.isfinite(value):
            by_day[day].append(float(value))
    values = np.array([mean(by_day[d]) for d in sorted(by_day)])
    interval = None
    if len(values) >= 5:
        rng = np.random.default_rng(seed)
        distribution = rng.choice(values, size=(1000, len(values))).mean(axis=1)
        interval = np.quantile(distribution, [0.025, 0.975]).tolist()
    return {
        "n": sum(len(v) for v in by_day.values()),
        "days": len(values),
        "mean": float(values.mean()) if len(values) else None,
        "ci": interval,
    }


def _stats(signals, by_key, seed):
    return {
        k: estimate(((s.day, by_key[s.key][k]) for s in signals), seed) for k in METRICS
    }


def _rank_ic(signals, by_key, seed):
    from pandas import Series

    batches = defaultdict(list)
    for s in signals:
        batches[s.batch].append(s)
    result = {}
    for metric in METRICS:
        values = []
        for group in batches.values():
            if len(group) < 3 or any(s.rank is None for s in group):
                continue
            y = [by_key[s.key][metric] for s in group]
            x = [-s.rank for s in group]
            if None in y or len(set(x)) < 2 or len(set(y)) < 2:
                continue
            rank_x = Series(x).rank(method="average").to_numpy()
            rank_y = Series(y).rank(method="average").to_numpy()
            values.append((group[0].day, float(np.corrcoef(rank_x, rank_y)[0, 1])))
        result[metric] = estimate(values, seed)
    return result


def _paired_days(signals, by_key, seed):
    pairs = {}
    for left, right, name in (
        ("open-review-5m", "open-review", "0935-0940"),
        ("open-review-5m", "tail", "0935-tail"),
        ("open-review", "tail", "0940-tail"),
    ):
        a = {(s.day, s.code): s for s in signals if s.stage == left}
        b = {(s.day, s.code): s for s in signals if s.stage == right}
        matched = [
            (a[k], b[k])
            for k in sorted(a.keys() & b.keys())
            if right == "tail" or a[k].parent == b[k].parent
        ]
        pairs[name] = {}
        for key in METRICS:
            points = []
            for one, two in matched:
                x, y = by_key[one.key][key], by_key[two.key][key]
                if x is not None and y is not None:
                    points.append((one.day, x - y))
            pairs[name][key] = estimate(points, seed)
    return pairs


def _contrasts(signals, by_key, seed):
    batches = defaultdict(list)
    for s in signals:
        batches[s.batch].append(s)
    result = []
    combos = [("pk", k, "all", "Top" + str(k) + " − 同榜全体") for k in (1, 3, 5)]
    combos.extend(
        [
            ("pk", 1, "mechanical", "行业优先 Top1 − 纯量价 Top1"),
            ("observed", 1, "not-observed", "正式观察 − 同榜非观察"),
            ("observed", 1, "rejected", "正式观察 − 明确不纳入"),
            ("observed", 1, "pk", "正式观察 − 同榜 PK Top1"),
            ("observed", 1, "mechanical", "正式观察 − 纯量价 Top1"),
        ]
    )
    for left, k, right, title in combos:
        values = defaultdict(list)
        eligible = 0
        for group in batches.values():
            if (
                left == "pk"
                and right == "mechanical"
                and not all(s.sector_status == "complete" for s in group)
            ):
                continue
            a, b = shortlist(group, left, k), shortlist(group, right, k)
            if not a or not b:
                continue
            eligible += 1
            for metric in METRICS:
                # 全部候选同窗都有标签才能比较。不能剔掉没反馈的输家。
                if any(by_key[s.key][metric] is None for s in group):
                    continue
                spread = mean(by_key[s.key][metric] for s in a) - mean(
                    by_key[s.key][metric] for s in b
                )
                values[metric].append((group[0].day, spread))
        result.append(
            {
                "title": title,
                "batches": eligible,
                "metrics": {k: estimate(values[k], seed) for k in METRICS},
            }
        )
    return result


def summarize(signals, rows, seed, *, selected=None):
    if len(rows) != len(signals) or [s.key for s in signals] != [
        r["signal_id"] for r in rows
    ]:
        raise ValueError("信号和研究标签身份不一致")
    by_key = {r["signal_id"]: r for r in rows}
    if len(by_key) != len(rows):
        raise ValueError("信号重复")
    full = [s for s in signals if s.status == "complete"]
    board = [s for s in full if s.strategy == "board-break"]
    groups = []

    def put(key, title, items):
        groups.append(
            {
                "key": key,
                "title": title,
                "count": len(items),
                "batches": len({s.batch for s in items}),
                "metrics": _stats(items, by_key, seed),
            }
        )

    put("selected", "本次参数入选", full if selected is None else selected)
    focus = groups.pop()
    put("all", "完整批次全体", full)
    put("partial", "部分批次单列", [s for s in signals if s.status == "partial"])
    for name in sorted({s.strategy for s in signals}):
        put(name, "完整 · " + name, [s for s in full if s.strategy == name])
        if name != "board-break":
            put(
                name + "-partial",
                "部分 · " + name,
                [s for s in signals if s.strategy == name and s.status == "partial"],
            )
    if board or any(s.strategy == "board-break" for s in signals):
        for stage, title in (
            ("open-review-5m", "09:35"),
            ("open-review", "09:40"),
            ("tail", "14:50"),
        ):
            part = [s for s in board if s.stage == stage]
            put(stage, title + " 全体", part)
            for k in (1, 3, 5):
                put(f"{stage}-pk{k}", title + f" Top{k}", shortlist(part, "pk", k))
        comparable = [s for s in board if s.rank is not None]
        put("ranked", "有榜全体", comparable)
        for k in (1, 3, 5):
            put("pk" + str(k), f"原榜 Top{k}", shortlist(board, "pk", k))
            put(
                "mechanical" + str(k),
                f"同榜纯量价 Top{k}",
                shortlist(comparable, "mechanical", k),
            )
        put("observed", "AI 正式观察", shortlist(board, "observed", 1))
        put("not-observed", "AI 正式名单外", shortlist(board, "not-observed", 1))
        put("rejected", "AI 明确不纳入", shortlist(board, "rejected", 1))
        put("insufficient", "AI 证据不足", [s for s in board if s.ai == "证据不足"])
        put("ai-assessment", "归档 AI 判断为观察", [s for s in board if s.ai == "观察"])
    for attr, cut, lo, hi in (
        ("height", 3, "基线二板", "基线三板及以上"),
        ("advance_share", 0.5, "昨日上涨不足半数", "昨日上涨至少半数"),
        ("amount_yi", 20000, "昨成交额低于 2 万亿", "昨成交额至少 2 万亿"),
        ("prior_pct", 5, "昨日涨幅低于 5%", "昨日涨幅至少 5%"),
        ("sector_pct", 0, "板块中位数为负", "板块中位数非负"),
        ("above_ma5", 1, "昨日股价低于 MA5", "昨日股价不低于 MA5"),
        ("index_above_ma5", 1, "昨日上证低于 MA5", "昨日上证不低于 MA5"),
    ):
        valid = [
            s
            for s in full
            if getattr(s, attr) is not None
            and (attr != "sector_pct" or s.sector_status == "complete")
        ]
        if valid or board:
            put(attr + "-low", lo, [s for s in valid if getattr(s, attr) < cut])
            put(attr + "-high", hi, [s for s in valid if getattr(s, attr) >= cut])
    return {
        "selected": focus,
        "groups": groups,
        "pairs": _paired_days(board, by_key, seed),
        "contrasts": _contrasts(board, by_key, seed),
        "rank_ic": _rank_ic(board, by_key, seed),
        "metrics": METRICS,
    }
