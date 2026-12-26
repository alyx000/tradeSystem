"""0323 周线试算。每次观察重读当日成交榜，不用周末名单替代周四。"""

from collections import Counter
from contextlib import closing
from datetime import date

from db.connection import get_readonly_connection
from services.selection_risk import SelectionRisk
from services.volume_record.service import run_lock
from utils.realtime_quote import shanghai_now

from . import rules, service, sources
from . import weekly_rules as wr
from . import weekly_sources as ws


class _BoardGap(ValueError):
    """具体的榜单缺口只使用经解析的日期和固定描述。"""


def _retention(folder, day, part):
    """固定名单需和确切的 14:50 交接；盘后新增不能计入尾盘保留。"""
    orig = part.get("original") or {}
    close = part["changes"]["amount_above"]["hits"] if part.get("changes") else None
    out = {
        "date": day,
        "scope": part.get("scope"),
        "status": part["status"],
        "close_hits": close,
        "hits": close if part.get("scope") == "legacy" else None,
        "gaps": list(part["gaps"]),
        "original_sha256": orig.get("sha256"),
        "parents": part.get("parents", []),
    }
    if out["scope"] != "frozen" or close is None:
        return out
    try:
        expected = {p["slot"]: p["sha256"] for p in out["parents"]}["1450"]
        actor = "launchd" if folder.parent.name == "scheduled" else "USER"
        report, sha = service._read(folder / "1450", day, "1450", True, actor=actor)
        at = report["days"][0]["wave"]
        if sha != expected or not at["items"].keys() & part["items"].keys():
            raise ValueError("没有可配对的 14:50 报价")
        out["hits"] = sorted(c for c in close if at["items"].get(c, {}).get("amount_above"))
        if at["status"] != "complete":
            out["status"] = "partial"
            out["gaps"].append("14:50 固定名单报价未核全")
    except sources.BAD_SOURCE:
        out["status"] = "partial"
        out["gaps"].append("缺同一名单的有效 14:50 快照，收盘命中单列")
    return out


def _inputs(root, dates, this):
    """周内原二波按实际档案核验。前百另做一次同日 MA4 条件普查。"""
    prices = {}
    receipts = {"daily": {}, "industry": {}}
    for d in dates[-13 - len(this) :]:
        try:
            prices[d], receipts["daily"][d] = sources.daily(root, d)
        except sources.BAD_SOURCE:
            prices[d] = {}
    day = dates[-1]
    prev = prices[dates[-2]]
    for stamp in dates[-2:][::-1]:
        if not prices[stamp]:
            raise _BoardGap(f"{stamp} 日线原档缺失或校验失败，无法核实成交额前百")
    if not rules.exchange_coverage(prev, prices[dates[-3]]) or not rules.exchange_coverage(prices[day], prev):
        raise _BoardGap("当日或上一开放日分交易所行情覆盖不足")
    day_sw = {}
    for d in this:
        try:
            sw, receipts["industry"][d] = sources.industries(root, d)
        except sources.BAD_SOURCE:
            sw = {}
        if d == day:
            day_sw = sw
        for code, bar in prices[d].items():
            meta = sw.get(code)
            if isinstance(meta, dict) and isinstance(meta.get("name"), str):
                bar["name"] = meta["name"].strip()
    ranked = rules.leaderboard(prices[day], day_sw)
    wave = []
    for i, d in enumerate(this, len(dates) - len(this)):
        past = dates[i - 13 : i + 1]
        history_sha = {k: receipts["daily"].get(k, {}).get("sha256") for k in past[:-1]}
        folder = service.live_folder(root, d)
        part = service._run_wave(root, folder, None, past, prices, history_sha, "close", False, None)
        wave.append(_retention(folder, d, part))
    return ranked, prices, wave, receipts


def _daily_check(code, name, prices, days):
    bars = [prices[d].get(code) for d in days]
    if not name or not all(bars):
        return None
    x = rules.wave_signal(code, name, bars, days)
    return {k: x[k] for k in (*rules.SIGNALS, "turn", "limit", "reference_breaks", "ma", "vol", "amount")}


def scan(conn, root, weeks):
    dates = [d for week in weeks for d in week]
    day = dates[-1]
    stocks, prices, wave, receipts = _inputs(root, dates, weeks[-1])
    risk = SelectionRisk(day)
    stocks = risk.keep(stocks)
    receipts["selection_risk"] = risk.audit
    gaps = []
    thu = next((d for d in weeks[-1] if date.fromisoformat(d).weekday() == 3), None)
    try:
        data, receipts["history"] = ws.history(conn, root, dates, [x["code"] for x in stocks])
    except ws.BAD_INPUT as exc:
        gaps.append(f"52 周日线未通过校验（{type(exc).__name__}），成交榜和日线二波单独保留")
        data = None
    for row in stocks:
        code = row["code"]
        row["wave_dates"] = [w["date"] for w in wave if code in (w["hits"] or [])]
        row["ma4"] = _daily_check(code, row["name"], prices, dates[-14:])
        row.update(signal=None, missing=None)
        if data is None:
            row["missing"] = "整批历史不可用"
            continue
        try:
            bars, n, row["through_thursday_sha256"] = ws.join_rows(dates, code, data, prices, thu)
            row["signal"] = wr.signal(bars)
            row["overlap"] = n
        except ws.BAD_INPUT as exc:
            reason = str(exc)
            row["missing"] = (
                reason
                if reason.startswith(("缺 ", "日线重复", "两份日线"))
                or reason.endswith(("日线与周线来源量价冲突", "两来源量价或复权因子冲突"))
                else "量价或复权校验失败"
            )
    wr.compare(stocks)
    missing = sum(not x["signal"] for x in stocks)
    if 0 < missing < len(stocks):
        gaps.append(f"{missing} 只周线资料不全或冲突，未参与同业比较")
    if stocks and all(x["missing"] for x in stocks) and data is not None:
        gaps.append("本期没有可核实的周线样本")
    if any(x["industry"] == "未分类" for x in stocks):
        gaps.append("部分股票缺同日行业，未列入同行业比较")
    if any(x["ma4"] is None for x in stocks):
        gaps.append("部分股票缺名称或连续 14 日日线，MA4 条件留缺")
    if any(x["status"] != "complete" for x in wave):
        gaps.append("周内二波有缺档，交集只列已确认记录")
    return {
        "date": day,
        "status": "partial" if gaps else "complete",
        "gaps": gaps,
        "stocks": stocks,
        "wave": wave,
        "sources": receipts,
        "from": dates[0],
        "open_days": len(dates),
        "week_days": weeks[-1],
    }


def summarize(rows, wave):
    ok = [r for r in rows if r["signal"]]
    doubles = [r for r in ok if r["signal"]["status"] == "double"]
    covered = [x for x in wave if x["hits"] is not None]
    daily = [r for r in rows if r["ma4"]]
    paired = [r for r in doubles if r["ma4"]]
    classified = sum(r["industry"] != "未分类" for r in ok)
    return {
        "total": len(rows),
        "evaluated": len(ok),
        "peers": sum(bool(r["peer"]) for r in ok) if classified else None,
        "classified": classified,
        "peer_groups": len({r["industry"] for r in ok if r["peer"]}),
        "counts": dict(Counter(r["signal"]["status"] for r in ok)),
        "double": [r["code"] for r in doubles],
        "both": [r["code"] for r in ok if r["signal"]["passed_both"]],
        "lost": [r["code"] for r in ok if r["signal"]["status"] == "lost"],
        "wave_days": len(wave),
        "wave_checked": len(covered),
        "wave_complete": sum(w["status"] == "complete" for w in covered),
        "wave_double": [r["code"] for r in doubles if r["wave_dates"]] if covered and ok else None,
        "ma4_double": [r["code"] for r in paired if r["ma4"]["amount_above"]] if paired else None,
        "ma4_double_covered": len(paired),
        "ma4_covered": len(daily),
        "ma4": [r["code"] for r in daily if r["ma4"]["amount_above"]] if daily else None,
        "wave": [r["code"] for r in rows if r["wave_dates"]] if covered else None,
    }


def _compare(preview, current):
    old = {x["code"]: x for x in preview["stocks"]}
    now = {x["code"]: x for x in current["stocks"]}
    previous = {c for c, r in old.items() if r["signal"] and r["signal"]["status"] == "double"}
    final = set(current["summary"]["double"])
    matched = {c for c in old.keys() & now.keys() if old[c]["signal"] and now[c]["signal"]}
    common = {
        c
        for c in matched
        if old[c].get("through_thursday_sha256")
        and old[c]["through_thursday_sha256"] == now[c].get("through_thursday_sha256")
    }
    return {
        "date": preview["date"],
        "status": "complete" if common and len(common) == len(old.keys() & now.keys()) else "partial",
        "coverage": sum(bool(r["signal"]) for r in old.values()),
        "common": len(common),
        "changed_history": sorted(matched - common),
        "kept": sorted(previous & final & common),
        "lost": sorted((previous - final) & common),
        "new": sorted((final - previous) & common),
        "dropped": sorted(previous - now.keys()),
        "entered": sorted(final - old.keys()),
        "unknown": sorted(((previous | final) & old.keys() & now.keys()) - common),
        "candidates": [
            {"name": r["name"], "code": c, "rank": r["rank"]} for c, r in old.items() if c in previous
        ],
        "source_sha256": service._canonical_json_sha256(preview),
        "receipts": preview["sources"],
    }


def _week(conn, root, weeks, end):
    day = weeks[-1][-1]
    phase = "final" if day == end else "preview"
    base = {"date": day, "phase": phase, "end": end, "comparison": None}
    try:
        result = scan(conn, root, weeks)
    except _BoardGap as exc:
        return {**base, **service._failed(str(exc))}
    except ws.BAD_INPUT as exc:
        return {**base, **service._failed(f"本周榜单或覆盖校验失败（{type(exc).__name__}）")}
    result.update(base, summary=summarize(result["stocks"], result["wave"]))
    thu = next((d for d in weeks[-1][:-1] if date.fromisoformat(d).weekday() == 3), None)
    if phase == "final" and thu:
        try:
            cut = weeks[:-1] + [[d for d in weeks[-1] if d <= thu]]
            before = scan(conn, root, cut)
            if not any(r["signal"] for r in before["stocks"]):
                raise ValueError("周四资料不足")
            result["comparison"] = _compare(before, result)
        except ws.BAD_INPUT:
            result["comparison"] = {"date": thu, "status": "source_failed"}
        if result["comparison"]["status"] != "complete":
            result["status"] = "partial"
            result["gaps"].append("周四对照未核全，退出前百或资料缺失均不算跌回")
    return result


def run(day, *, count=1, live=False, actor=None, root=service.REPORTS, db_path=None):
    now = shanghai_now()
    day_date = date.fromisoformat(day)
    if (
        day_date.isoformat() != day
        or not 1 <= count <= 12
        or actor not in (None, "USER")
        or (live and (day_date != now.date() or count != 1))
        or (not live and day_date >= now.date())
    ):
        raise ValueError("周线请求参数不符")
    if live and now < sources.stamp(day, "1505"):
        return {"status": "outside_window"}
    folder = root / "course-models" / "0323" / ("live" if live else "replay") / day
    with closing(get_readonly_connection(db_path)) as conn:
        conn.execute("BEGIN")
        weeks, end = ws.calendar(conn, day, count)
        if not weeks:
            return {"status": "market_closed"}
        with run_lock(folder, dry_run=not actor):
            days = []
            for i in range(count):
                period = weeks[i : i + wr.LENGTH]
                days.append(_week(conn, root, period, end if i == count - 1 else period[-1][-1]))
            result = {
                "schema": service.SCHEMA,
                "date": day,
                "slot": "weekly",
                "live": live,
                "input_by": actor,
                "status": service._combined(days),
                "days": days,
                "parameters": {"weeks": wr.LENGTH, "near": wr.NEAR, "band": wr.BAND, "min_touches": 2},
            }
            if actor:
                from .weekly_report import render

                result["path"] = service._persist(folder, result, render(result))
            return result
