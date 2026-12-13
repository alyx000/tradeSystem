"""信号日 09:15 已知的前两开放日市场事实。标签为研究定义，不替代正式复盘。"""

from __future__ import annotations

import math

from services.review_theme_visuals import _ranking

from ..config import parse_json
from ..data.calendar import local, sql_stamp
from ..data.point_in_time import completed_source
from ..data.sources import cached

BUCKETS = {
    "volume": ("放量", "缩量", "平量"),
    "emotion": ("冰点", "高潮", "退潮", "分化"),
    "lead": ("主线强", "主线弱", "主线分化"),
}
DIMENSIONS = {"volume": "成交额", "emotion": "情绪代理", "lead": "主线代理"}


def sentiment(current, base):
    if current is None:
        return None
    if current <= 0.20:
        return "冰点"
    if current >= 0.80:
        return "高潮"
    if current < 0.50:
        if base is None:
            return None
        if base - current >= 0.15 - 1e-12:
            return "退潮"
    return "分化"


@cached
def _top(m, day):
    """独立查询当日原始题材榜。允许并列但不自选第一名。"""
    records = m.db.execute(
        """SELECT payload_json,payload_hash,inserted_at,row_count,biz_date,
                  interface_name,provider,status,target_date
           FROM raw_interface_payloads WHERE interface_name='limit_cpt_list'
           AND provider='tushare:limit_cpt_list' AND status='success' AND target_date=?""",
        (day,),
    ).fetchmany(2)
    if len(records) != 1:
        raise ValueError("缺少唯一同日成功的题材榜")
    record = dict(records[0])
    at = sql_stamp(record["inserted_at"])
    raw = parse_json(record["payload_json"])
    if at < local(day, "15:00") or not completed_source(raw):
        raise ValueError("题材榜时间或来源状态不符")
    # 复用正式复盘的身份、双层日期、SHA、计数和并列校验。
    ranked = _ranking(record, day)
    if {x["rank"] for x in ranked} != set(range(1, 21)):
        raise ValueError("题材排名未覆盖前二十名")
    prices = {x["ts_code"]: x["pct_chg"] for x in raw["rows"]}
    result = {}
    for r in ranked:
        code = r["code"]
        pct = prices[code]
        if type(pct) not in (float, int) or not math.isfinite(pct):
            raise ValueError("题材涨幅未核全")
        result[code] = {
            "name": r["name"],
            "rank": r["rank"],
            "pct": pct,
            "limit_ups": r["count"],
        }
    m.track("sqlite:theme_top:" + day, record["payload_hash"], at, len(ranked))
    return at, result


def _theme(m, base, prev, cutoff):
    a = _top(m, base) if base else None
    b = _top(m, prev) if prev else None
    if not a or not b or max(a[0], b[0]) > cutoff:
        return None, None
    first = [k for k, v in a[1].items() if v["rank"] == 1]
    if len(first) != 1:
        return None, None
    code = first[0]
    before = a[1][code]
    now = b[1].get(code, {})
    rank = now.get("rank")
    if not rank or rank > 10 or now["pct"] < 0:
        state = "主线弱"
    elif rank <= 3 and now["pct"] > 0:
        state = "主线强"
    else:
        state = "主线分化"
    return state, {
        "code": code,
        "name": before["name"],
        "before": before["limit_ups"],
        "rank": rank,
        "limit_ups": now.get("limit_ups"),
        "pct": now.get("pct"),
        "available_at": max(a[0], b[0]).isoformat(),
    }


def environment(m, day):
    cutoff = local(day, "09:15")
    base, prev = m.shift(day, -2), m.shift(day, -1)
    view = m.asof(cutoff)
    a, b = view.market(base) or {}, view.market(prev) or {}
    amount = b.get("amount_yi")
    change = (amount / a["amount_yi"] - 1) if amount and a.get("amount_yi") else None
    volume = (
        None
        if change is None
        else "放量"
        if change > 0
        else "缩量"
        if change < 0
        else "平量"
    )
    emotion = sentiment(b.get("advance_share"), a.get("advance_share"))
    lead, theme = _theme(m, base, prev, cutoff)
    gaps = []
    if volume is None:
        gaps.append("缺连续两个开放日的已知成交额")
    if emotion is None:
        gaps.append("上涨占比或对照日未核全")
    if lead is None:
        gaps.append("题材榜不完整、过晚或基日榜首不唯一")
    return {
        "previous": prev,
        "base": base,
        "cutoff": cutoff.isoformat(),
        "base_amount_yi": a.get("amount_yi"),
        "amount_yi": amount,
        "change": change,
        "base_advance_share": a.get("advance_share"),
        "advance_share": b.get("advance_share"),
        "theme": theme,
        "volume": volume,
        "emotion": emotion,
        "lead": lead,
        "gaps": gaps,
    }
