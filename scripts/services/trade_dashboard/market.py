"""盘面、独立历史窗口与风格。仅在候选日期锁定之后读取前瞻结果。"""
from __future__ import annotations

import json
import math
from collections import Counter
from statistics import median

from services.board_break_intraday.data import limit_rows
from services.market_timing.limit_down import archive_fact
from utils import is_st_stock
from utils.limit_identity import verified_streak
from .sources import SOURCE_ERRORS, TZ, compact, number, positive, stamp, usable
from . import cross

# 固定的距离尺度，不用未来表现挑参数，也不拟合完整样本的均值或方差。
FEATURES = ("sh", "sz", "flow", "breadth", "up", "height")
SCALES = (1, 1.5, 15, 20, 40, 2)


def _index(raw, key, code, day, timing):
    if not usable(raw.get("indices"), day):
        return {}
    row = (raw.get("indices") or {}).get(key) or {}
    if not usable(row, day):
        return {}
    dated = compact(row.get("trade_date", "")) == compact(day)
    if "trade_date" not in row and (day, code) in timing:
        # 老版指数行无日期，只接受另一张同日落盘的四指数表逐项对得上的记录。
        baseline = timing[day, code]
        dated = all(number(row.get(k)) is not None and row[k] == baseline[k] for k in ("close", "change_pct"))
    if (row.get("code") == code and dated
            and row.get("_source") == "tushare:index_daily" and positive(row.get("close"))):
        return row
    return {}


def _summary(raw, day, timely, timing):
    sh = _index(raw, "shanghai", "000001.SH", day, timing)
    sz = _index(raw, "shenzhen", "399001.SZ", day, timing)
    flow = raw.get("total_volume") or {}
    amount = positive(flow.get("total_billion"))
    parts = [positive(flow.get(k)) for k in ("shanghai_billion", "shenzhen_billion")]
    if (not usable(flow, day) or flow.get("_source") != "tushare:index_daily" or not amount or not all(parts)
            or abs(amount - sum(parts)) > .03 or not sh or not sz
            or parts[1] <= (positive(sz.get("amount_billion")) or math.inf)):
        amount = None
    width = raw.get("breadth") or {}
    values = [number(width.get(k)) for k in ("advance", "decline", "flat", "total")]
    valid = (usable(width, day) and all(n is not None and n >= 0 and n.is_integer() for n in values) and values[-1] >= 4000
             and sum(values[:3]) == values[3] and width.get("_source") == "tushare:daily")
    lu = raw.get("limit_up") or {}
    if not usable(lu, day):
        lu = {}
    up = height = None
    ladder = []
    try:
        if not lu:
            raise ValueError("涨停来源缺失")
        rows = [s for s in limit_rows(raw, day) if not is_st_stock(s["name"])]
        if len(rows) == lu.get("count_ex_st"):
            up = len(rows)
            for s in rows:
                n = verified_streak(s, lu.get("_source"))[0]
                ladder.append(dict(code=s["code"], name=s["name"], height=n))
            buckets = lu.get("board_ladder_ex_st") or {}
            high = lu.get("highest_board_ex_st")
            # 旧表可能没有可确证的首板字段。最高梯队另与实际逐股名单及分层原表对账。
            if (high and max((i["height"] or 0 for i in ladder), default=0) == high
                    and max(map(int, buckets), default=0) == high
                    and sorted(buckets.get(str(high), [])) == sorted(i["name"] for i in ladder if i["height"] == high)):
                height = lu["highest_board_ex_st"]
    except SOURCE_ERRORS:
        ladder = []
    return dict(day=day, timely=timely, close=positive(sh.get("close")), sh=number(sh.get("change_pct")),
                sz=number(sz.get("change_pct")), amount=amount, flow=None,
                advance=int(values[0]) if valid else None, decline=int(values[1]) if valid else None,
                total=int(values[3]) if valid else None, breadth=values[0]/values[3]*100 if valid else None,
                up=up, down=None, height=height, ladder=ladder)


def collect(conn, window):
    """按事实日核对盘后信封，逐日降级，缺档不向前填充。"""
    days = window.history
    series = {day: {"day": day, "status": "missing_data"} for day in days}
    assets = {}
    timing = {}
    try:
        for r in conn.execute(
            "SELECT trade_date,index_code,close,change_pct,created_at FROM market_timing_signal "
            "WHERE trade_date BETWEEN ? AND ? AND index_code IN ('000001.SH','399001.SZ')",
            (days[0], days[-1]),
        ):
            if stamp(r["created_at"]).date().isoformat() == r["trade_date"]:
                timing[r["trade_date"], r["index_code"]] = r
    except SOURCE_ERRORS:
        timing = {}
    for day, created, content in conn.execute(
        "SELECT date,created_at,raw_data FROM daily_market WHERE date BETWEEN ? AND ? ORDER BY date",
        (days[0], days[-1]),
    ):
        if day not in series:
            continue
        try:
            doc = json.loads(content)
            raw = doc["raw_data"]
            if (doc["date"] != day or raw["date"] != day or not usable(doc, day) or not usable(raw, day)):
                raise ValueError("盘后归档日期或状态异常")
            issued = [stamp(doc["generated_at"], TZ)]
            if "generated_at" in raw:
                issued.append(stamp(raw["generated_at"], TZ))
            if any(x.date().isoformat() != day or x.hour < 15 for x in issued):
                raise ValueError("归档时刻不是同日盘后")
            recorded = stamp(created)
            timely = recorded.date().isoformat() == day and recorded.hour >= 15
            row = _summary(raw, day, timely, timing)
            if day >= window.base:
                down = archive_fact(conn, day)
                row["down"] = down["count"] if down["status"] == "verified" else None
            if day in days[-21:]:
                assets[day] = cross.prices(raw, day)
            fields = ("close", "sh", "sz", "amount", "breadth", "up", "down")
            row["status"] = "complete" if all(row.get(k) is not None for k in fields) else "partial"
            series[day] = row
        except SOURCE_ERRORS:
            series[day]["status"] = "source_failed"
    if not series[window.fact].get("close"):
        raise ValueError("同日盘后归档或上证收盘未就绪")
    for prev, day in zip(days, days[1:]):
        if series[day].get("amount") and series[prev].get("amount"):
            series[day]["flow"] = (series[day]["amount"] / series[prev]["amount"] - 1) * 100
    return series, cross.observe(days[-21:], series, assets)


def analogues(days, series):
    """基准日与未来区间共同隔离，入样时决不读结果涨幅或按结果补位。"""
    target = series[days[-1]]
    reasons = Counter()

    def eligible(i):
        row = series.get(days[i], {})
        prior = series.get(days[i-1], {})
        return (row.get("timely") and prior.get("timely") and row.get("close")
                and all(number(row.get(k)) is not None for k in FEATURES))

    result = dict(total=max(len(days)-8, 0), valid=0, selected=[], stats=[], discarded={})
    if len(days) < 9 or not eligible(len(days)-1):
        result["reason"] = "本期或严格前日的同日盘后时间、成交额或情绪字段不足"
        return result
    pool = []
    # 候选使用 [i-1, i]，反馈截至 i+5，须早于目标日的前一开放日。
    for i in range(1, len(days)-7):
        if not eligible(i):
            reasons["缺盘后依据或记录晚于当日"] += 1
            continue
        deltas = [(series[days[i]][k]-target[k])/s for k, s in zip(FEATURES, SCALES)]
        distance = math.sqrt(sum(v*v for v in deltas)/len(deltas))
        pool.append((distance, i, deltas))
    result["valid"] = len(pool)
    chosen, used = [], set()
    for distance, i, deltas in sorted(pool):
        block = set(range(i-1, i+6))
        if distance > 1:
            reasons["距离超过 1"] += 1
        elif used & block:
            reasons["窗口重叠"] += 1
        elif len(chosen) == 6:
            reasons["超出六个最近样本"] += 1
        else:
            used |= block
            chosen.append((distance, i, deltas))
    result["discarded"] = dict(reasons)
    for distance, i, deltas in chosen:
        row = series[days[i]]
        segment = [series.get(t, {}) for t in days[i:i+6]]
        prices = [positive(v.get("close")) or positive(v.get("feedbackClose")) for v in segment]
        path = [round((v/prices[0]-1)*100, 5) if v else None for v in prices]
        order = sorted(range(len(deltas)), key=lambda j: abs(deltas[j]))
        result["selected"].append(dict(day=days[i], end=days[i+5], dates=days[i:i+6], path=path,
                                       distance=round(distance, 4), near=[FEATURES[j] for j in order[:2]],
                                       fallback=[v["day"] for v in segment if v.get("feedbackClose")],
                                       far=FEATURES[order[-1]], weakest=min(path[1:]) if all(prices) else None,
                                       **{k: row[k] for k in FEATURES}))
    for horizon in (1, 3, 5):
        values = [v["path"][horizon] for v in result["selected"] if v["path"][horizon] is not None]
        result["stats"].append(dict(h=horizon, n=len(values), pos=sum(v>0 for v in values),
                                    median=median(values) if values else None, worst=min(values) if values else None))
    return result
