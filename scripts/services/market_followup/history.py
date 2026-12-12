"""只读历史。信号按事实日计算，未来表现只从截止日以内的连续开放日取得。"""

import hashlib
import json
import math
import sqlite3
from collections import Counter
from datetime import datetime

from services.board_break_intraday.data import TZ, archive, limit_rows, number

BAD = (
    ValueError,
    KeyError,
    TypeError,
    IndexError,
    AttributeError,
    ArithmeticError,
    RuntimeError,
    OSError,
    sqlite3.Error,
)


def value(x):
    try:
        return number(x)
    except BAD:
        return None


def forward(changes, horizon):
    if len(changes) < horizon or any(x is None or x <= -100 for x in changes[:horizon]):
        return None
    return round((math.prod(1 + x / 100 for x in changes[:horizon]) - 1) * 100, 3)


def regime(index, up):
    if index is None or up is None:
        return None
    if up >= 60 and index > 0:
        return "普涨"
    if up <= 40 and index < 0:
        return "普跌"
    if index > 0 and up < 45:
        return "指数强、个股弱"
    if index < 0 and up > 55:
        return "指数弱、个股强"
    return "分化"


def raw_rows(conn, interface, start, end):
    """只认带原文摘要、记录数、请求日的有效载荷。同一日冲突不择优。"""
    rows = conn.execute(
        """SELECT biz_date,target_date,payload_json,payload_hash,row_count
        FROM raw_interface_payloads WHERE interface_name=? AND status='success'
        AND biz_date BETWEEN ? AND ? ORDER BY biz_date""",
        (interface, start, end),
    )
    found = {}
    seen = set()
    for day, target, body, sha, count in rows:
        if day in seen:
            found[day] = None
            continue
        seen.add(day)
        try:
            if day != target or hashlib.sha256(body.encode()).hexdigest() != sha:
                continue
            obj = json.loads(body)
            if (
                obj["interface_name"] != interface
                or obj["biz_date"] != day
                or not isinstance(obj["rows"], list)
                or len(obj["rows"]) != count
            ):
                continue
            found[day] = obj["rows"]
        except BAD:
            continue
    return {d: v for d, v in found.items() if v is not None}


def unique(rows, key):
    counts = Counter(r.get(key) for r in rows if isinstance(r, dict))
    return {
        r[key]: r
        for r in rows
        if isinstance(r, dict) and r.get(key) and counts[r[key]] == 1
    }


def slim(raw, day):
    if raw.get("date") != day:
        raise ValueError("错日")

    def block(key):
        b = raw.get(key) or {}
        return (
            b
            if b.get("trade_date") == day
            and b.get("status") in ("partial", "complete", "ok")
            else {}
        )

    strength = block("market_strength")
    prices = unique(strength.get("rows", []), "code")
    pct = {c: value(r.get("pct_chg")) for c, r in prices.items()}
    inc = block("sector_increment")
    amounts = {
        k: value(r.get("amount_yi"))
        for k, r in unique(inc.get("components", []), "ts_code").items()
    }
    industry = {c: r.get("industry") for c, r in prices.items()}
    indices = {
        k: value(v.get("change_pct"))
        for k, v in (raw.get("indices") or {}).items()
        if isinstance(v, dict) and v.get("trade_date") == day
    }
    breadth = raw.get("breadth") or {}
    up = None
    if (
        (value(breadth.get("total")) or 0) >= 4000
        and all(
            value(breadth.get(k)) is not None and breadth[k] >= 0
            for k in ("advance", "decline", "flat")
        )
        and sum(breadth[k] for k in ("advance", "decline", "flat")) == breadth["total"]
    ):
        up = round(100 * breadth["advance"] / breadth["total"], 2)
    try:
        limits = unique(limit_rows(raw, day), "code")
    except BAD:
        limits = None
    source = raw.get("concept_moneyflow_ths") or {}
    rows = (
        source.get("data") or []
        if source.get("status", "ok") in ("ok", "complete", "partial", "success")
        and not source.get("error")
        else []
    )
    flows = {
        c: r
        for c, r in unique(rows, "ts_code").items()
        if r.get("trade_date") == day.replace("-", "")
    }
    launch = block("theme_launch")
    members = launch.get("evidence", {}).get("membership", {})
    groups = {}
    if members.get("date") == day and launch.get("membership_date") == day:
        for t in launch["rows"]:
            code = t["code"]
            group = members["themes"].get(code, {})
            names = {
                r["con_code"]: r["con_name"]
                for r in group.get("rows", [])
                if r["ts_code"] == code
            }
            if (
                group.get("status") == "complete"
                and len(names) == t.get("member_count") == len(group["rows"])
                and names
            ):
                groups[code] = (t["name"], names)
    try:
        generated = datetime.fromisoformat(raw["generated_at"])
        if generated.tzinfo:
            generated = generated.astimezone(TZ)
        same_day = generated.date().isoformat() == day
    except BAD:
        same_day = False
    return {
        "date": day,
        "pct": pct,
        "industry": industry,
        "amount": amounts,
        "indices": indices,
        "up": up,
        "state": regime(indices.get("shanghai"), up),
        "limits": limits,
        "lists": groups,
        "themes": flows,
        "margin": raw.get("margin_data") or {},
        "etf": raw.get("etf_flow") or [],
        "same_day": same_day,
        "price_status": strength.get("status"),
    }


def history(conn, days):
    frames = {}
    for d in days:
        try:
            raw, source = archive(conn, d)
            frame = slim(raw, d)
            frame["sha"] = source["sha256"]
            frames[d] = frame
        except BAD:
            continue
    return frames


def series(frames, days, i, code, horizon):
    return forward(
        [
            frames.get(d, {}).get("pct", {}).get(code)
            for d in days[i + 1 : i + horizon + 1]
        ],
        horizon,
    )


def adjusted(conn, day):
    """收盘价乘当日因子，仅供收益比值。"""
    results = []
    for key, field in (("daily_basic", "close"), ("adj_factor", "adj_factor")):
        rows = raw_rows(conn, key, day, day).get(day, [])
        results.append(
            {
                c: number(r[field], positive=True)
                for c, r in unique(rows, "ts_code").items()
                if r.get("trade_date") == day.replace("-", "")
                and (value(r.get(field)) or 0) > 0
            }
        )
    prices, factors = results
    return {c: p * factors[c] for c, p in prices.items() if c in factors}, factors


def adjustment_factors(conn, days):
    data = raw_rows(conn, "adj_factor", days[0], days[-1])
    return {
        d: {
            c: value(row.get("adj_factor"))
            for c, row in unique(rows, "ts_code").items()
            if row.get("trade_date") == d.replace("-", "")
            and (value(row.get("adj_factor")) or 0) > 0
        }
        for d, rows in data.items()
        if d in days
    }
