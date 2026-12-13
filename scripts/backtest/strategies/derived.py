"""仅复算有完整公式和可见输入的收盘模型。与原始盘中、盘后名单分开。"""

from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace

import numpy as np
from services.board_break_intraday.data import digest, limit_rows
from services.course_model_scanner import _matches_close, _quotes_by_code, _valid_list
from services.trend_leader.observations import PARAMETERS, analyze
from services.weekly_dip.conditions import evaluate_stock
from utils.course_models import (
    evaluate_20cm_amplitude,
    is_20cm_code,
    is_one_word_limit_up,
    is_st_or_delisting,
)
from utils.qfq import OHLC_PRICE_KEYS, apply_qfq
from utils.tdx_indicators import RSI_N, RSI_THRESHOLD

from ..data.calendar import local
from ..data.history import FIELDS, identity_gaps, week_closed, window
from ..data.point_in_time import completed_source
from .post_sources import Archive, Item
from .scanners import require

FOLDER = "volume-buildup/runs"


def low_rsi(ds, prices):
    """按原始首差值初始化的 RSI 预筛。命中仍须原版逐票判定。"""
    ends = {}
    for i, d in enumerate(ds):
        ends[date.fromisoformat(d).isocalendar()[:2]] = i
    closes = prices[list(ends.values()), :, 3] * (
        prices[list(ends.values()), :, 6] / prices[-1, :, 6]
    )
    diff = np.diff(closes, axis=0)
    up = np.maximum(diff[0], 0)
    movement = np.abs(diff[0])
    for row in diff[1:]:
        up = (np.maximum(row, 0) + (RSI_N - 1) * up) / RSI_N
        movement = (np.abs(row) + (RSI_N - 1) * movement) / RSI_N
    return (
        np.divide(up, movement, out=np.full_like(up, 0.5), where=movement != 0) * 100
        < RSI_THRESHOLD
    )


def _shortlist(ds, prices, weekly):
    if weekly:
        return low_rsi(ds, prices)
    tail = prices[-6:]
    high = tail[:-1, :, 1] * (tail[:-1, :, 6] / tail[-1, :, 6])
    return (
        (tail[-1, :, 3] > tail[-1, :, 0])
        & (tail[-1, :, 3] >= high.max(axis=0) - 1e-9)
        & (
            tail[-1, :, 4] / tail[:-1, :, 4].mean(axis=0)
            >= PARAMETERS["launch_volume_ratio"] - 1e-9
        )
    )


def _complete(cube):
    o, h, l, c = (cube[:, :, i] for i in range(4))
    return (
        np.isfinite(cube).all(axis=(0, 2))
        & (cube > 0).all(axis=(0, 2))
        & ((l <= np.minimum(o, c)) & (h >= np.maximum(o, c))).all(axis=0)
    )


def _scan(m, day, weekly):
    need = 260 if weekly else 30
    at, ds, names, prices = window(m, day, need)
    complete = _complete(prices)
    evaluated = int(complete.sum())
    require(evaluated > 0, "无完整历史窗口")
    closed = week_closed(m, day) if weekly else None
    results = {"weekly-closed": [], "weekly-forming": [], "trend-breakout": []}
    with np.errstate(invalid="ignore", divide="ignore"):
        chosen = np.flatnonzero(complete & _shortlist(ds, prices, weekly))
    codes = list(names)
    for i in chosen:
        code = codes[i]
        rows = [
            dict(zip(FIELDS, row, strict=True), trade_date=d)
            for d, row in zip(ds, prices[:, i].tolist(), strict=True)
        ]
        bars = apply_qfq(rows, rows, keys=OHLC_PRICE_KEYS)
        require(bars, "复权失败")
        if weekly:
            result = evaluate_stock(bars, day, current_week_closed=closed)
            require(result["state"] == "ok", "周线窗口不够")
            if not result["weekly_hit"]:
                continue
            group = "weekly-closed" if result["week_complete"] else "weekly-forming"
            daily = "日线确认" if result["daily_confirmed"] else "日线未确认"
            reason = (
                f"{result['signal_week']} 金叉 K {result['kd']['k']:.2f}，"
                f"当前 RSI7 {result['rsi']['value']:.2f}，{daily}"
            )
        else:
            result = analyze(bars, day, {"supported": None})
            require(result["state"] != "missing_data", "趋势启动判定失败")
            if result["state"] != "launched" or result["launch_date"] != day:
                continue
            group = "trend-breakout"
            reason = f"阳线突破前五高，成交量为前五日均量的 {result['launch_volume_ratio']:.2f} 倍"
        results[group].append(Item(code, names[code], reason, code))
    gaps = []
    absent = identity_gaps(m, day)
    if absent is None:
        gaps.append("行情与身份清单未核全")
    elif absent:
        gaps.append(f"{absent} 只有当日行情但缺上市身份")
    if evaluated != len(names):
        gaps.append(
            f"{len(names) - evaluated} 只缺连续 {need} 日日线或因子，含新股及停牌"
        )
    if weekly and closed is None:
        gaps.append("本周剩余交易日历未核全，当周金叉视为未收周")
    extra = {
        "source_gaps": gaps,
        "evaluated": evaluated,
        "universe": len(names),
        "lookback_start": ds[0],
        "source_at": at.isoformat(),
    }
    version = "weekly-89ea0444-260" if weekly else "trend-30-launch-1"
    return {
        stage: Archive(
            "recomputed", version, "partial" if gaps else "complete", at, picks, extra
        )
        for stage, picks in results.items()
    }


def mechanical(m, day, stage):
    weekly = stage.startswith("weekly-")
    key = ("recomputed-screen", day, weekly)
    if key not in m._cache:
        m._cache[key] = _scan(m, day, weekly)
    return f"{FOLDER}/{day}/report.json", m._cache[key][stage]


def amplitude(m, day, stage):
    prev = m.shift(day, -1)
    summary = m.summary(prev)
    require(summary and summary[0] <= local(day, "09:15"), "上一开放日涨停池未及时归档")
    raw = m.db.execute(
        "SELECT raw_data FROM daily_market WHERE date=?", (prev,)
    ).fetchone()[0]
    data = json.loads(raw)["raw_data"]
    limit = limit_rows(data, prev)
    block = data["limit_up"]
    require(
        completed_source(block)
        and _valid_list(SimpleNamespace(success=True, data=block), prev),
        "上一日涨停名单为空、失败或身份不一致",
    )
    key = "sqlite:limit_up:" + prev
    m.track(key, digest(limit), summary[0], len(limit))
    prior = m._packet(prev, "daily")
    today = m._packet(day, "daily")
    ceilings = m._packet(day, "stk_limit")
    require(
        prior
        and today
        and ceilings
        and prior[0] >= local(prev, "15:00")
        and today[0] >= local(day, "15:00"),
        "前日、当日行情或当日限价缺失",
    )
    at = max(today[0], ceilings[0])
    prior_rows = _quotes_by_code(list(prior[1].values()), prev)
    current_rows = _quotes_by_code(list(today[1].values()), day)
    picks = []
    missing = evaluated = 0
    for item in limit:
        code, name = item["code"], item["name"]
        if not is_20cm_code(code) or is_st_or_delisting(name):
            continue
        previous = prior_rows.get(code)
        one = is_one_word_limit_up(previous) if _matches_close(item, previous) else None
        if one:
            continue
        up, down = ceilings[1].get(code, (None, None))
        quote = current_rows.get(code)
        if (
            one is None
            or not up
            or type(up) not in (int, float)
            or type(down) not in (int, float)
            or not 0 < down < up < 99999
            or not quote
            or any(
                type(quote.get(key)) not in (float, int)
                or not 0 < quote[key] < float("inf")
                for key in ("open", "high", "low", "close", "pre_close", "vol")
            )
            or quote["low"] < down - 1e-6
        ):
            missing += 1
            continue
        result = evaluate_20cm_amplitude(
            {**quote, "up_limit": up, "down_limit": down},
            max_gain=3.0,
            exclude_limit_up=True,
        )
        if result["state"] != "ok":
            missing += 1
            continue
        evaluated += 1
        if result["passed"]:
            reason = (
                f"前日非一字 20cm 涨停，当日收盘振幅 {result['amplitude_pct']:.2f}%"
            )
            picks.append(Item(code, name, reason, code))
    require(evaluated or not missing, "20cm 样本均未核实")
    return key, Archive(
        "recomputed",
        "amp-post-8-5-3-v2",
        "partial" if missing else "complete",
        at,
        picks,
        {
            "source_at": at.isoformat(),
            "evaluated": evaluated,
            "previous": prev,
            "source_gaps": [f"{missing} 只缺少行情或限价证据"] if missing else [],
        },
    )


def entries():
    yield (
        "trend-breakout",
        "趋势突破 · 全市场复算",
        FOLDER,
        ("trend-breakout",),
        mechanical,
    )
    yield (
        "weekly-dip",
        "周线回撤 · 复算",
        FOLDER,
        ("weekly-closed", "weekly-forming"),
        mechanical,
    )
    yield (
        "course-amp-close",
        "课程二 · 20cm 收盘复算",
        FOLDER,
        ("course-amp-close",),
        amplitude,
    )
