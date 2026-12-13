"""按当日可知时间拼接连续 SSE 历史。未上市、停牌、复权缺口不作填充。"""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd
from services.board_break_intraday.data import digest
from services.dated_market_archive import read_source
from utils.course_models import is_st_or_delisting

from ..execution.rules import lot
from . import rollup
from .calendar import local, sql_stamp
from .daily import UNIVERSE
from .rollup import FIELDS
from .sources import cached


def open_days(m, day, n):
    end = date.fromisoformat(day)
    rows = list(
        m.db.execute(
            "SELECT date,is_open FROM trade_calendar WHERE exchange='SSE' AND date<=? ORDER BY date DESC LIMIT ?",
            (day, n * 2 + 31),
        )
    )
    result = []
    consumed = []
    for i, (d, opened) in enumerate(rows):
        if d != (end - timedelta(i)).isoformat() or opened not in (0, 1):
            raise ValueError("历史 SSE 日历有断档")
        consumed.append((d, opened))
        if opened:
            result.append(d)
            if len(result) == n and result[0] == day:
                m.track(
                    f"sqlite:history:SSE:{day}:{n}",
                    digest(consumed),
                    rows=len(consumed),
                )
                return result[::-1]
    raise ValueError(f"缺连续 {n} 个 SSE 开放日")


def week_closed(m, day):
    d = date.fromisoformat(day)
    sunday = (d + timedelta(6 - d.weekday())).isoformat()
    rows = [
        tuple(r)
        for r in m.db.execute(
            "SELECT date,is_open FROM trade_calendar WHERE exchange='SSE' AND date>? AND date<=? ORDER BY date",
            (day, sunday),
        )
    ]
    m.track("sqlite:week:SSE:" + day, digest(rows), rows=len(rows))
    if any(x == 1 for _, x in rows):
        return False
    if rows != [((d + timedelta(i)).isoformat(), 0) for i in range(1, 7 - d.weekday())]:
        return None
    return True


@cached
def _certified(m, day):
    count, certified = m.db.execute(
        "SELECT usable_count,certified_at FROM weekly_dip_bar_manifests WHERE trade_date=? AND status='certified'",
        (day,),
    ).fetchone()
    rows = [
        tuple(r)
        for r in m.db.execute(
            """SELECT ts_code,open,high,low,close,vol,amount,adj_factor,updated_at
           FROM weekly_dip_daily_bars WHERE trade_date=? ORDER BY ts_code""",
            (day,),
        )
    ]
    if not rows or len(rows) != count:
        raise ValueError("历史认证行数异常")
    frame = pd.DataFrame.from_records(
        rows, columns=["ts_code", *FIELDS, "at"]
    ).set_index("ts_code", verify_integrity=True)
    known = max(
        sql_stamp(certified),
        max(map(sql_stamp, frame.pop("at").unique())),
        local(day, "15:00"),
    )
    m.track("sqlite:bar_window:" + day, digest(rows), known, count)
    return known, frame.astype("float64")


@cached
def _direct(m, day):
    quotes = m._packet(day, "daily")
    factors = m._packet(day, "adj_factor")
    if not quotes or not factors or min(quotes[0], factors[0]) < local(day, "15:00"):
        raise ValueError("当日日线或因子缺失")
    frame = pd.DataFrame.from_dict(quotes[1], orient="index", columns=list(FIELDS[:-1]))
    frame["adj_factor"] = pd.Series(factors[1])
    return max(quotes[0], factors[0]), frame.astype("float64").sort_index()


@cached
def _bridge(m):
    first = _certified(m, rollup.PREVIOUS)
    last = _direct(m, rollup.DAY)
    if not first or not last:
        raise ValueError("缺少接续日证据")
    ds = open_days(m, rollup.DAY, 60)
    ds = ds[ds.index(rollup.PREVIOUS) :]
    at, frames = rollup.verified_bridge(m, first[1], last[1], ds)
    return max(at, first[0], last[0]), frames


def _frame(m, d, day):
    if (m.base / "volume-buildup/runs" / d / "cache/market.pkl").exists():
        result = _direct(m, d)
    elif rollup.PREVIOUS < d < rollup.DAY and day >= rollup.DAY:
        pair = _bridge(m)
        result = (pair[0], pair[1][d]) if pair else None
    else:
        result = _certified(m, d)
    if not result or result[0].date().isoformat() > day:
        raise ValueError(f"{d} 日线或因子在信号日未核全")
    return result


@cached
def _universe_names(m, day):
    listed = m._packet(day, UNIVERSE)
    st = m._stock_st(day)
    if not listed or not st or st[0].date().isoformat() != day:
        raise ValueError("当日上市或 ST 证据不齐")
    folder = m.base / "volume-buildup/runs" / day
    rows, receipt = read_source(
        folder,
        m._manifest(day),
        day,
        "universe.pkl",
        "get_stock_universe_as_of",
        "tushare:" + UNIVERSE,
    )
    m.track(
        m.relative(folder / "universe.pkl"), receipt["sha256"], listed[0], len(rows)
    )
    names = {}
    for row in sorted(rows, key=lambda r: r["ts_code"]):
        code = row["ts_code"]
        if not listed[1][code] or code in st[1] or is_st_or_delisting(row["name"]):
            continue
        try:
            lot(code)
        except ValueError:
            continue
        if not row["name"].strip():
            raise ValueError("证券简称缺失")
        names[code] = row["name"]
    if not names:
        raise ValueError("无有效当日股票池")
    return max(st[0], listed[0]), names


def window(m, day, n):
    ds = open_days(m, day, n)
    identity = _universe_names(m, day)
    if not identity:
        raise ValueError("当日股票池不可验证")
    at, names = identity
    ix = pd.Index(list(names))
    values = np.empty((n, len(ix), len(FIELDS)), dtype="float64")
    for i, d in enumerate(ds):
        known, df = _frame(m, d, day)
        at = max(at, known)
        loc = df.index.get_indexer(ix)
        values[i] = df.to_numpy(copy=False)[loc]
        values[i, loc < 0] = np.nan
    return at, ds, names, values


@cached
def identity_gaps(m, day):
    """单独披露在当日可交易行情出现、却未列入当日身份清单的证券。"""
    listed = m._packet(day, UNIVERSE)
    quotes = m._packet(day, "daily")
    if not listed or not quotes:
        raise ValueError("股票池或日线不可用")
    count = 0
    for code in quotes[1].keys() - listed[1].keys():
        try:
            lot(code)
        except ValueError:
            continue
        count += 1
    return count
