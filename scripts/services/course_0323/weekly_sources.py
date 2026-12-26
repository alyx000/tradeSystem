"""周线输入的严格日历、带摘要本地日线与已认证历史事实。"""

import hashlib
import io
import math
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta

from services.course_model_scanner import _canonical_json_sha256
from utils.qfq import OHLC_PRICE_KEYS, apply_qfq
from utils.realtime_quote import SHANGHAI_TZ

from . import sources
from .weekly_rules import LENGTH

FIELDS = ("open", "high", "low", "close", "vol", "amount", "adj_factor")
BAD_INPUT = (*sources.BAD_SOURCE, sqlite3.Error, ImportError)


def calendar(conn, day, count):
    """按自然周逐日核实 SSE，整周休市跳过。观察日以后只检查是否还有开放日。"""
    target = date.fromisoformat(day)
    cursor = target + timedelta(days=6 - target.weekday())
    weeks, week = [], []
    end = None
    sql = (
        "SELECT date,is_open FROM trade_calendar WHERE exchange='SSE' AND date<=? ORDER BY date DESC LIMIT ?"
    )
    for stamp, flag in conn.execute(sql, (cursor.isoformat(), (LENGTH + count + 8) * 7)):
        if stamp != cursor.isoformat() or flag not in (0, 1):
            raise ValueError("上交所交易日历不连续，无法核实周末")
        if stamp == day and not flag:
            return [], None
        if flag:
            if end is None:
                end = stamp
            if stamp <= day:
                week.append(stamp)
        if cursor.weekday() == 0 and week:
            weeks.append(week[::-1])
            week = []
            if len(weeks) == LENGTH + count - 1:
                return weeks[::-1], end
        cursor -= timedelta(days=1)
    raise ValueError("历史交易日历不足")


def _frame(root, dates, codes):
    """只接受本机固定文件、固定事实日。大表读取前核对字节摘要。"""
    import pandas as pd

    day = dates[-1]
    folder, manifest = sources._manifest(root, day)
    path = folder / "cache/daily.pkl"
    if not path.resolve().is_relative_to(root.resolve()) or path.stat().st_size > 300_000_000:
        raise ValueError("历史日线文件路径或大小异常")
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    if manifest["source_sha256"][str(path.resolve())] != sha or manifest["status"] not in (
        "complete",
        "partial",
    ):
        raise ValueError("历史日线归档校验失败")
    coverage = manifest["coverage"]
    frame = pd.read_pickle(io.BytesIO(raw))
    observed = sorted(frame.trade_date.unique())
    if (
        coverage["end"] != day
        or len(frame) != coverage["total_rows"]
        or observed[0] != coverage["start"]
        or len(observed) != coverage["open_days"]
        or observed[-1] != day
        or int(frame.trade_date.eq(day).sum()) != coverage["target_rows"]
        or [d for d in observed if d >= dates[0]] != [d for d in dates if d >= observed[0]]
    ):
        raise ValueError("日线日期、开放日或行数不符")
    sub = frame.loc[
        frame.ts_code.isin(codes) & (frame.trade_date >= dates[0]), ["ts_code", "trade_date", *FIELDS]
    ]
    groups = {k: g.to_dict("records") for k, g in sub.groupby("ts_code")}
    return groups, {"path": str(path), "start": observed[0], "end": day, "sha256": sha}


def _local(stamp):
    # 两张周线历史表都使用 SQLite datetime('now','localtime')。
    value = datetime.fromisoformat(stamp)
    return value.replace(tzinfo=SHANGHAI_TZ) if value.tzinfo is None else value.astimezone(SHANGHAI_TZ)


def _certified(conn, dates, codes):
    """历史表与当前档重叠的部分一并取出，逐股比对。"""
    receipts = {}
    for d, status, at in conn.execute(
        "SELECT trade_date,status,certified_at FROM weekly_dip_bar_manifests WHERE trade_date BETWEEN ? AND ? ORDER BY trade_date",
        (dates[0], dates[-1]),
    ):
        if status != "certified":
            continue
        when = _local(at)
        if d <= when.date().isoformat() <= dates[-1] and when <= sources.shanghai_now():
            receipts[d] = when.isoformat()
    query = (
        "SELECT ts_code,trade_date,open,high,low,close,vol,amount,adj_factor,updated_at FROM weekly_dip_daily_bars "
        "WHERE trade_date BETWEEN ? AND ? AND ts_code IN ("
        + ",".join("?" for _ in codes)
        + ") ORDER BY ts_code,trade_date"
    )
    groups = defaultdict(list)
    for raw in conn.execute(query, (dates[0], dates[-1], *codes)):
        d = raw["trade_date"]
        if d in receipts and sources.stamp(d, "0000") <= _local(raw["updated_at"]) <= _local(receipts[d]):
            groups[raw["ts_code"]].append(dict(raw))
    return groups, {
        "source": "weekly_dip_daily_bars",
        "start": min(receipts, default=None),
        "end": max(receipts, default=None),
        "days": len(receipts),
        "sha256": _canonical_json_sha256({"certified": receipts, "data": groups}),
    }


def history(conn, root, dates, codes):
    recent, r = _frame(root, dates, codes)
    split = r["start"]
    if split <= dates[0]:
        return (recent, {}, split), {"recent": r, "older": None}
    # 已认证存量结束后，改用另一份当时已可见、且与近期重叠的本地滚动档。
    try:
        last = conn.execute(
            "SELECT max(trade_date) FROM weekly_dip_bar_manifests WHERE trade_date<=?", (dates[-1],)
        ).fetchone()[0]
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        last = None
    if last and last >= split:
        older, o = _certified(conn, dates, codes)
    else:
        i = dates.index(split)
        anchor = next(
            (
                j
                for j in range(i + 9, i - 1, -1)
                if j < len(dates) and (root / "volume-buildup" / "runs" / dates[j] / "report.json").is_file()
            ),
            None,
        )
        if anchor is None:
            raise ValueError("缺少能与近期日线衔接的早期行情")
        older, o = _frame(root, dates[: anchor + 1], codes)
    return (recent, older, split), {"recent": r, "older": o}


def join_rows(dates, code, data, prices=None, thu=None):
    recent, older, split = data
    parts = []
    for group in (older, recent):
        seq = group.get(code, [])
        by_day = {row["trade_date"]: row for row in seq}
        if len(seq) != len(by_day) or by_day.keys() - set(dates):
            raise ValueError("日线重复或日期不属于观察窗口")
        parts.append(by_day)
    left, right = parts
    missing = [d for d in dates if d not in (left if d < split else right)]
    if missing:
        raise ValueError(f"缺 {len(missing)} 个开放日，首缺 {missing[0]}")
    common = left.keys() & right.keys()
    if not common and dates[0] < split:
        raise ValueError("两份日线缺重叠样本")
    for d in sorted(common):
        if any(not math.isclose(left[d][k], right[d][k], rel_tol=1e-9, abs_tol=1e-7) for k in FIELDS):
            raise ValueError(f"{d} 两来源量价或复权因子冲突")
    rows = [(left if d < split else right)[d] for d in dates]
    if any(
        r["ts_code"] != code
        or any(type(r[k]) not in (int, float) or not math.isfinite(r[k]) or r[k] <= 0 for k in FIELDS)
        for r in rows
    ):
        raise ValueError("代码、量价或复权因子无效")
    # 本周每一天各自需要到该日为止的 14 根日线，周初用到的最早一根也要核对。
    for row in rows:
        d = row["trade_date"]
        raw = prices.get(d, {}).get(code) if prices is not None else None
        if raw and any(
            not math.isclose(row[k], raw[k], rel_tol=1e-9, abs_tol=1e-7) for k in ("amount", "vol", "close")
        ):
            raise ValueError(f"{d} 日线与周线来源量价冲突")
    adjusted = apply_qfq(rows, rows, keys=OHLC_PRICE_KEYS)
    if not adjusted:
        raise ValueError("复权失败")
    # 两次观察的复权锚点不同，使用同一截止日的原始量价检查历史是否变更。
    fingerprint = None
    if thu:
        fingerprint = _canonical_json_sha256(
            {
                "through": thu,
                "bars": [
                    [r["trade_date"], *[float(r[k]) for k in FIELDS]] for r in rows if r["trade_date"] <= thu
                ],
            }
        )
    return adjusted, len(common), fingerprint
