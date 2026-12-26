"""0323 只读来源。回放只消费带日期的本地事实，盘中另验成交单位与快照时窗。"""

import hashlib
import io
import json
import pickle
from datetime import datetime, timedelta

from services.board_break_intraday.data import number
from services.course_core_minutes import _PrimitiveUnpickler
from services.dated_market_archive import read_source
from services.index_volume_monitor.bar_archive import ENDS, INDEX_NAMES, load_archive
from services.intraday_summary.archive import parse_report
from utils.realtime_quote import SHANGHAI_TZ, quote_datetime, shanghai_now

from . import rules

BAD_SOURCE = (
    OSError,
    ValueError,
    KeyError,
    TypeError,
    IndexError,
    AttributeError,
    OverflowError,
    EOFError,
    pickle.UnpicklingError,
)


def stamp(day, hhmm):
    return datetime.fromisoformat(f"{day}T{hhmm[:2]}:{hhmm[2:]}").replace(tzinfo=SHANGHAI_TZ)


def _manifest(root, day):
    folder = root / "volume-buildup" / "runs" / day
    m = json.loads((folder / "report.json").read_bytes())
    if m["date"] != day or m["run_date"] != day:
        raise ValueError("归档事实日或采集日不符")
    return folder, m


def daily(root, day):
    folder, m = _manifest(root, day)
    rows, receipt = read_source(folder, m, day, "cache/market.pkl", "get_market_daily_quotes", "tushare:daily")
    when = datetime.fromisoformat(receipt["captured_at"]).astimezone(SHANGHAI_TZ)
    if len(rows) != m["coverage"]["target_rows"] or when.date().isoformat() != day or when > shanghai_now():
        raise ValueError("日线原始行数或取数日期不符")
    return rules.market_rows(rows, day), receipt


def industries(root, day):
    """行业是同日采集的现行成分快照，禁止将今天的成分套到过去。"""
    folder, m = _manifest(root, day)
    path = folder / "industries.pkl"
    receipts = [
        r
        for r in m["source_receipts"]
        if r["capability"] == "get_stock_sw_industry_map"
        and r.get("source") == "tushare:index_member_all"
        and r.get("success") is True
        and not r.get("error")
        and r.get("args") == []
        and not r.get("cache_reused_from")
    ]
    if len(receipts) != 1 or path.stat().st_size > 16_000_000:
        raise ValueError("行业来源回执或大小异常")
    when = datetime.fromisoformat(receipts[0]["fetched_at"])
    if when.tzinfo is None or when.astimezone(SHANGHAI_TZ).date().isoformat() != day or when > shanghai_now():
        raise ValueError("行业取数日期不符")
    data = path.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    if m["source_sha256"][str(path.resolve())] != sha:
        raise ValueError("行业摘要不符")
    rows = _PrimitiveUnpickler(io.BytesIO(data)).load()
    if not isinstance(rows, dict):
        raise TypeError("行业结构异常")
    return rows, {
        "path": str(path),
        "sha256": sha,
        "source": receipts[0]["source"],
        "captured_at": when.isoformat(),
    }


def _hour(root, day):
    halves = []
    for hhmm in ("1000", "1030"):
        raw = (root / "intraday-summary" / day / f"{hhmm}.md").read_bytes()
        slot = hhmm[:2] + ":" + hhmm[2:]
        r = parse_report(raw.decode(), day=day, slot=slot)
        x = r["interval"]
        quoted = datetime.fromisoformat(day + "T" + r["quote_time"]).replace(tzinfo=SHANGHAI_TZ)
        start = stamp(day, hhmm)
        b = r["current_breadth"]
        common = x["up"] + x["down"] + x["flat"]
        denominator = max(r["scanned"], halves[0]["scanned"] if halves else 0)
        if (
            r["status"] != "complete"
            or r["scanned"] < 4000
            or x["amount_coverage_pct"] != 100
            or not denominator * 0.99 <= common <= r["scanned"]
            or halves
            and common > halves[0]["scanned"]
            or not start <= quoted <= start + timedelta(minutes=5)
            or quoted > shanghai_now()
            or b["up"] + b["down"] + b["flat"] != r["scanned"]
        ):
            raise ValueError("快照时间、状态或成交额覆盖不完整")
        halves.append(
            {
                "slot": slot,
                "quote": r["quote_time"],
                "scanned": r["scanned"],
                "common": common,
                "up": b["up"],
                "amount_yi": number(x["amount_yi"], positive=True),
                "reported_amount_coverage_pct": x["amount_coverage_pct"],
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
        )
    end = halves[1]
    return {
        "day": day,
        "halves": halves,
        "sample_status": "partial"
        if any(h["common"] < h["scanned"] for h in halves) or halves[0]["scanned"] != end["scanned"]
        else "same_counts",
        "amount_yi": round(sum(x["amount_yi"] for x in halves), 1),
        "up": end["up"],
        "scanned": end["scanned"],
        "up_pct": end["up"] * 100 / end["scanned"],
    }


def _index_quality(root, day):
    """指数只作到数诊断，不叠加重叠指数成交额，不用迟到数据充当当时可见值。"""
    a = load_archive(root / "index-volume-monitor" / "ohlcv-5m" / f"{day}.json", day)
    if not a:
        return None
    if a["amount_unit"] != "CNY":
        raise ValueError("指数成交额单位异常")
    results = {}
    for code in INDEX_NAMES:
        block = a["indices"][code]
        stamps = []
        for t in ENDS[:12]:
            if t in block["conflicts"] or t not in block["bars"]:
                continue
            bar = block["bars"][t]
            moment = datetime.fromisoformat(bar["captured_at"])
            if moment.tzinfo is None or not stamp(day, t.replace(":", "")) <= moment <= shanghai_now():
                raise ValueError("指数采集时点异常")
            number(bar["amount"], positive=True)
            stamps.append(moment.astimezone(SHANGHAI_TZ))
        results[code] = {
            "valid": len(stamps),
            "timely": sum(t <= stamp(day, "1035") for t in stamps),
            "last": max(stamps).isoformat() if stamps else None,
        }
    return results


def first_hour(root, previous, day):
    parts, gaps = {}, []
    for k, d in (("today", day), ("previous", previous)):
        try:
            parts[k] = _hour(root, d)
        except BAD_SOURCE:
            parts[k] = None
            gaps.append(f"{d} 两段半小时报告不完整或时点、覆盖校验失败")
    try:
        parts["indices"] = _index_quality(root, day)
        parts["index_status"] = "checked" if parts["indices"] else "missing_data"
    except BAD_SOURCE:
        parts.update(indices=None, index_status="source_failed")
    now, prior = parts["today"], parts["previous"]
    return dict(
        **parts,
        gaps=gaps,
        status="source_failed" if not now else "partial" if not prior else "complete",
        change_pct=(now["amount_yi"] / prior["amount_yi"] - 1) * 100 if now and prior else None,
        up_change_pp=now["up_pct"] - prior["up_pct"] if now and prior else None,
    )


def legacy_snapshot(root, day):
    """旧任务只保留命中股。禁止用今天的 leader_tracking 回填历史未命中股。"""
    blob = (root / "ma-breakout" / f"{day}.json").read_bytes()
    snap = json.loads(blob)
    at = datetime.fromisoformat(snap["snapshot_at"])
    start = stamp(day, "1450")
    count = snap["scanned_count"]
    if (
        snap["date"] != day
        or snap["windows"] != list(rules.WINDOWS)
        or snap["leader_lookback_days"] != 60
        or snap["status"] != "ok"
        or snap["data_scope"] != "intraday_snapshot"
        or snap["truncated"] is not False
        or snap["source_errors"]
        or snap["leader_unresolved_count"]
        or snap["insufficient_count"]
        or at.tzinfo is None
        or not start <= at < start + timedelta(minutes=2)
        or not count
        == snap["leader_universe_count"]
        == snap["realtime_valid_count"]
        == snap["realtime_requested_count"]
        or not count >= snap["matched_count"] == len(snap["candidates"])
    ):
        raise ValueError("原扫描日期、时点、均线或名单覆盖不符")
    hits = {}
    for item in snap["candidates"]:
        code = item["ts_code"]
        quote = datetime.fromisoformat(day + "T" + item["quote_time"]).replace(tzinfo=SHANGHAI_TZ)
        if (
            not rules.CODE.fullmatch(code)
            or item["code"] != code[:6]
            or code in hits
            or not start <= quote < start + timedelta(minutes=2)
            or not isinstance(item["name"], str)
            or not item["name"].strip()
        ):
            raise ValueError("原命中名单冲突")
        hits[code] = {
            "name": item["name"],
            "quote_time": item["quote_time"],
            "ma4_today": number(item["ma4_today"], positive=True),
            "ma4_prev": number(item["ma4_prev"], positive=True),
            "pct_chg": number(item["pct_chg"]),
            "amount": number(item["today_amount"], positive=True),
            "lines": {str(n): number(item["amount_mas"][str(n)], positive=True) for n in rules.WINDOWS},
        }
    return {
        "scanned": count,
        "hits": hits,
        "snapshot_at": at.isoformat(),
        "sha256": hashlib.sha256(blob).hexdigest(),
    }


def live_quotes(response, codes, start, now):
    """新浪累计成交额元转千元，成交量股转手。只接收本槽两分钟内的报价。"""
    if (
        not response.success
        or response.source != "sina"
        or not isinstance(response.data, list)
        or not start <= now < start + timedelta(minutes=2)
    ):
        raise ValueError("实时行情来源或采集窗口异常")
    result, seen = {}, set()
    for row in response.data:
        if not isinstance(row, dict) or not isinstance(row.get("code"), str):
            continue
        code = row["code"]
        if code not in codes:
            continue
        if code in seen:
            result.pop(code, None)
            continue
        seen.add(code)
        try:
            quoted = quote_datetime(row)
            if not quoted or not start <= quoted <= now or row.get("ts_code", code) != code:
                continue
            result[code] = {
                "trade_date": start.date().isoformat(),
                "name": row["name"].strip() if isinstance(row.get("name"), str) else "",
                "quote_time": quoted.strftime("%H:%M:%S"),
                "amount": number(row["amount"], positive=True) / 1000,
                "vol": number(row["volume"], positive=True) / 100,
                "pct_chg": number(row["pct_chg"]),
                "close": number(row["price"], positive=True),
                "pre_close": number(row["pre_close"], positive=True),
            }
        except BAD_SOURCE:
            continue
    return result
