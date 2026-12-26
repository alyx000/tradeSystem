"""三种已收盘形态的匿名复核。只接受固定理由及本机可验证的相对位置。"""

import json
from datetime import date
from itertools import pairwise
from statistics import fmean

from services.monthly_pattern.indicator_watch import macd_state_series
from services.shape_pilot import review
from services.shape_pilot.sources import require

from . import long_rules as monthly
from . import weekly_rules as weekly

DAYS = 60
LENGTHS = {"weekly": weekly.LENGTH, "monthly": monthly.MONTHS, "wave": DAYS}
REASONS = {
    "weekly": {
        "成立": ["两处压力清晰，周收盘站稳且结构连贯", "多次试探后放量收过两处前高"],
        "存疑": ["远端平台边界不清", "冲高回落，突破质量存疑", "量价配合不足"],
        "不成立": ["更接近深跌后的快速修复", "孤立尖峰难以构成有效平台"],
    },
    "monthly": {
        "成立": ["长期重心抬升，调整后趋势重新展开", "调整收敛，放量恢复上升结构"],
        "存疑": ["再启动持续性尚不清晰", "均线仍纠缠，量价配合不足", "修复主要集中在末月"],
        "不成立": ["前期趋势已经破坏，更接近低位反抽", "重心下移，末月反弹未改变结构"],
    },
    "wave": {
        "成立": ["前波与调整段清晰，出现独立再启动", "量价同步放大，回调后重新走强"],
        "存疑": ["调整和再启动边界不清", "修复尚不充分", "量价配合不足"],
        "不成立": ["仍在第一波内波动", "更接近深跌后反抽", "前波缺少可辨识的上升段"],
    },
}
QUESTIONS = {
    "weekly": (
        "按52个交易周判断是否形成有质量的平台双突破。独立评估平台触及是否分散、整理、收盘站位与量能。"
        "区分真实平台、孤立尖峰、假突破风险和深跌修复。远端为-51至-9，近端为-8至-1。"
        "witness依次填远端、近端最高价所在的两个相对周序，均排除本周。"
    ),
    "monthly": (
        "按48个完整月复核均线和零轴上方MACD死叉再金叉，区分长期上升趋势中的再启动与下跌后的反抽。"
        "观察月收盘重心、调整深度及成交量，不能推断月内高低点。"
        "witness只填末月前最近一次DIF从不低于DEA变为低于DEA的相对月序。"
    ),
    "wave": (
        "按60个开放日判断末日是否已形成独立二波启动。检查前期上涨、回调是否充分且缩量、"
        "四日均线和量额修复，区分第一波延续及深跌反抽。不要求已过前高。"
        "witness只填-10至-1日中最低收盘所在的相对日序，排除末日。"
    ),
}
PROOFS = {"weekly": "远端及近端最高价所在周", "monthly": "前次零上死叉月", "wave": "此前十日最低收盘"}


def _witness(kind, rows):
    if kind == "weekly":
        return [
            max(window, key=lambda x: (x[2], x[0]))[0]
            for window in (rows[: -weekly.NEAR - 1], rows[-weekly.NEAR - 1 : -1])
        ]
    if kind == "monthly":
        return [next(b[0] for a, b in reversed(list(pairwise(rows[:-1]))) if a[3] >= a[4] and b[3] < b[4])]
    return [min(rows[-11:-1], key=lambda x: (x[4], -x[0]))[0]]


def _matrix(kind, bars, dates):
    """元数据、名称、代码和日期均不参与序列编码。"""
    finite = monthly.finite
    volumes = [finite(b["vol" if kind == "wave" else "volume"], positive=True) for b in bars]
    rel_volume = fmean(volumes[-21:-1])
    if kind == "monthly":
        months = [int(d[:4]) * 12 + int(d[5:7]) for d in dates]
        require(all(b == a + 1 for a, b in pairwise(months)))
        prices = monthly._prices(bars, bars[-1]["factor"])
        states = macd_state_series(prices, dates=dates)
        require(monthly.monthly(bars)["hit"])
        return [
            [p / prices[-1], vol / rel_volume, x["dif"] / prices[-1], x["dea"] / prices[-1]]
            for p, vol, x in zip(prices, volumes, states, strict=True)
        ]
    if kind == "weekly":
        require(len({date.fromisoformat(d).isocalendar()[:2] for d in dates}) == weekly.LENGTH)
    amounts = [finite(b["amount"], positive=True) for b in bars]
    rel_amount = fmean(amounts[-21:-1])
    base = finite(bars[-1]["close"], positive=True)
    matrix = []
    for b, vol, amount in zip(bars, volumes, amounts, strict=True):
        o, h, l, c = (finite(b[k], positive=True) / base for k in ("open", "high", "low", "close"))
        require(l <= min(o, c) <= max(o, c) <= h)
        matrix.append([o, h, l, c, vol / rel_volume, amount / rel_amount])
    return matrix


def prepare(kind, bars):
    require(kind in LENGTHS and len(bars) == LENGTHS[kind])
    key = "date" if kind == "monthly" else "trade_date"
    dates = [date.fromisoformat(b[key]).isoformat() for b in bars]
    require(dates == sorted(set(dates)))
    data = _matrix(kind, bars, dates)
    raw = [[i, *values] for i, values in enumerate(data, 1 - len(data))]
    witness = _witness(kind, raw)
    # 归一化不能改变极值日期、突破先后或死叉位置。并列取最近一根。
    for factor in (1, 100, 10000, 1000000):
        price = 10000 * factor
        scales = [price, 1000, price * 100, price * 100] if kind == "monthly" else [price] * 4 + [1000, 1000]
        series = [[i, *[round(x * s) for x, s in zip(vals, scales, strict=True)]] for i, *vals in raw]
        try:
            if _witness(kind, series) != witness:
                continue
        except StopIteration:
            continue
        if kind == "weekly" and series[-1][4] <= max(b[2] for b in series[:-1]):
            continue
        if kind == "monthly" and not (series[-1][3] > series[-1][4] > 0 and series[-2][3] <= series[-2][4]):
            continue
        break
    else:
        raise ValueError("相对刻度无法保持证据位置")
    spec = (
        f"前复权收盘、成交量、DIF、DEA。DIF与DEA按末月收盘为{price * 100}缩放。成交量"
        if kind == "monthly"
        else "前复权开高低收、成交量、成交额。成交量、成交额各"
    )
    condition = (
        "量价同步放大须末日收盘和成交量均高于前一日。"
        if kind == "wave"
        else "放量须末根成交量严格高于含末根的5根和13根均量。"
    )
    prompt = (
        "独立判断匿名股票的已完成形态。只依据下列序列，不预测，不给交易建议。每行依次为相对序号、"
        f"{spec}以此前20根均值为1000。末根序号0，末收{price}。"
        + condition
        + QUESTIONS[kind]
        + "证据并列取最近一根。仅返回一个JSON对象，恰含verdict、reason、witness。"
        "witness为整数数组，即使只有一个元素也必须用数组。verdict选一个键，reason取对应列表的一条原文。"
        "证据不清选存疑，不能补充其他内容。"
        + json.dumps(REASONS[kind], ensure_ascii=False)
        + "\n"
        + json.dumps(series, separators=(",", ":"))
    )
    v_index = 2 if kind == "monthly" else 5
    expanded = all(raw[-1][v_index] > fmean(b[v_index] for b in raw[-n:]) for n in (5, 13))
    if kind == "wave":
        expanded = raw[-1][4] > raw[-2][4] and raw[-1][5] > raw[-2][5]
    return prompt, {"witness": witness, "dates": [dates[x - 1] for x in witness], "expanded": expanded}


def checked(row, text, expected):
    obj = json.loads(text, object_pairs_hook=review._unique)
    kind = row["kind"]
    require(isinstance(obj, dict) and set(obj) == {"verdict", "reason", "witness"})
    verdict, reason, witness = obj["verdict"], obj["reason"], obj["witness"]
    require(isinstance(verdict, str) and reason in REASONS[kind].get(verdict, ()))
    require(
        isinstance(witness, list) and all(type(x) is int for x in witness) and witness == expected["witness"]
    )
    if reason == REASONS[kind]["成立"][1]:
        require(expected["expanded"])
    return dict(status="complete", witness_dates=expected["dates"], **obj)
