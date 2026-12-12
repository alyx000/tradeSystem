"""匿名日线盲审。只接受封闭理由和可在本机重算的证据。"""

from __future__ import annotations

import itertools
import json

from utils import openai_responses as api

MODEL = api.ASTRA_MODEL
VERSION = "shape-pilot-v1"
OUTPUT_CAP = 2048
MONTHLY_MICRO_USD = 40_000_000
REASONS = {
    "wave": {
        "成立": ["调整充分且形成独立再启动段", "重心修复后量价同步转强"],
        "存疑": ["调整时间短，可能仍是一波延续", "修复过程尚不完整", "量价证据冲突"],
        "不成立": ["更接近深跌后反抽", "仍在第一波内波动", "低点持续下移"],
    },
    "range": {
        "成立": ["上下沿清晰且有多轮独立修复", "多次回到区间内部且下沿稳定"],
        "存疑": ["上下沿尚不清晰", "最近一次回落未充分修复", "量价证据冲突"],
        "不成立": ["更接近单边趋势", "下沿持续下移", "主要是单次急跌急拉"],
    },
    "A": {
        "成立": ["量能持续抬升且价格重心跟随", "多日活跃且回落收敛"],
        "存疑": ["增量集中在最后一日", "价格重心与放量不同步", "量价证据冲突"],
        "不成立": ["更接近孤立放量", "高位放量且重心明显回落"],
    },
    "B": {
        "成立": ["回调量能收敛且结构保持", "回调重心稳定且缩量连续"],
        "存疑": ["回调观察过短", "量能反复", "接近结构低点"],
        "不成立": ["明显放量下挫", "价格连续走弱且回调加深"],
    },
}


def prepare(row):
    kind = row["kind"]
    bars = row["_bars"]
    offsets = {b["trade_date"]: b["offset"] for b in bars}
    anchor = offsets[row["anchor"]]
    base = bars[-1]["close"]
    volume = sum(b["vol"] for b in bars[-21:-1]) / 20
    if (
        len(offsets) != len(bars)
        or any(type(b["offset"]) is not int for b in bars)
        or list(offsets.values()) != sorted(set(offsets.values()))
        or bars[-1]["offset"] != 0
    ):
        raise ValueError("无效相对日序")
    if kind == "wave":
        task = (
            f"自{offsets[row['launch']]}日启动，前高为{anchor}日。判断截至末日是否已呈现独立二波启动结构，"
            "区分短分歧和深跌反抽。无需已收复前高，不能预判后市。"
            "witness填前高日之后至末日最低收盘所在的相对日序。"
        )
        window, key, sign = [b for b in bars if b["offset"] > anchor], "close", -1
    elif kind == "range":
        task = (
            f"堆量起点代理为{anchor}日。判断近20根的宽幅震荡是否形成可辨识的稳定箱体，"
            "留意多次独立回落和修复，不能把持续下跌直接解释为横盘。"
            "witness填末日之前15根中盘中最高价所在的相对日序，排除末日。"
        )
        window, key, sign = bars[-16:-1], "high", 1
    elif kind == "A":
        task = (
            f"自{anchor}日起的三根堆量，结合此前走势判断持续性，第三根阴线允许高低点同时上移。"
            "witness填堆量起点前20根中成交量最大所在的相对日序，排除末三根。"
        )
        window, key, sign = bars[-23:-3], "vol", 1
    elif kind == "B":
        limit = offsets[row["limit"]]
        task = (
            f"堆量从{anchor}日开始，{limit}日收盘涨停。判断涨停后回调是否缩量、原结构是否稳定。"
            "witness填涨停后至末日盘中最低价所在的相对日序，排除涨停日。"
        )
        window, key, sign = [b for b in bars if b["offset"] > limit], "low", -1
    else:
        raise ValueError("未知形态")
    # 量价缩放后可能把原本不等的两个点舍入为并列。以真实序列为准，必要时提高精度。
    witness = max(window, key=lambda b: (sign * b[key], b["offset"]))["offset"]
    divisor = volume if key == "vol" else base
    for factor in (1, 100, 10000, 1000000):
        scale = (1000 if key == "vol" else 10000) * factor
        relative = max(window, key=lambda b: (sign * round(b[key] / divisor * scale), b["offset"]))
        if relative["offset"] == witness:
            break
    else:
        raise ValueError("相对数值无法准确表达证据日")
    price_scale = 10000 if key == "vol" else scale
    volume_scale = scale if key == "vol" else 1000
    series = [
        [
            b["offset"],
            *[round(b[k] / base * price_scale) for k in ("open", "high", "low", "close")],
            round(b["vol"] / volume * volume_scale),
        ]
        for b in bars
    ]
    prompt = (
        "独立复核匿名股票形态。只看给定日线，不预测，不提供交易建议。每行依次为相对开放日、"
        f"前复权开高低收（末日收盘{price_scale}）、成交量（末日前20根均量{volume_scale}）。末日为0，跳号为已核实全天停牌。"
        + task
        + "证据并列取最近一根。只输出一个JSON对象，恰含verdict、reason、witness。"
        "witness为整数。verdict和reason分别取下列字典的键和该键对应的一条原文，无法确定选存疑。"
        + json.dumps(REASONS[kind], ensure_ascii=False)
        + "\n"
        + json.dumps(series, separators=(",", ":"))
    )
    return prompt, witness


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("重复字段")
    return result


def consistent(row, reason):
    """仅排除与可观察量价直接矛盾的理由，不替模型判形态。"""
    bars = row["_bars"]
    if row["kind"] == "A" and reason == "增量集中在最后一日":
        first, second, third = (b["vol"] for b in bars[-3:])
        return third - second > second - first
    if row["kind"] == "wave":
        segment = [b for b in bars if b["trade_date"] >= row["anchor"]]
        if reason == "低点持续下移":
            return any(a["low"] > b["low"] > c["low"] for a, b, c in zip(segment, segment[1:], segment[2:]))
        if reason == "重心修复后量价同步转强":
            return any(
                b["close"] > a["close"] and b["vol"] > a["vol"] for a, b in itertools.pairwise(segment)
            )
    if row["kind"] == "B":
        segment = [b for b in bars if b["trade_date"] >= row["limit"]]
        pairs = list(itertools.pairwise(segment))
        if reason == "明显放量下挫":
            return any(b["vol"] > a["vol"] and b["close"] < a["close"] for a, b in pairs)
        if reason == "回调重心稳定且缩量连续":
            return len(pairs) >= 2 and all(b["vol"] < a["vol"] for a, b in pairs)
        if reason == "价格连续走弱且回调加深":
            return any(
                a["close"] > b["close"] > c["close"] for a, b, c in zip(segment, segment[1:], segment[2:])
            )
    return True


def parse(row, text, expected):
    answer = json.loads(text, object_pairs_hook=_unique)
    if (
        not isinstance(answer, dict)
        or set(answer) != {"verdict", "reason", "witness"}
        or not isinstance(answer["verdict"], str)
        or answer["reason"] not in REASONS[row["kind"]].get(answer["verdict"], ())
        or type(answer["witness"]) is not int
        or answer["witness"] != expected
        or not consistent(row, answer["reason"])
    ):
        raise ValueError("模型回包或日序不符")
    when = next(b["trade_date"] for b in row["_bars"] if b["offset"] == expected)
    return dict(status="complete", witness_date=when, **answer)


def request(prompt, timeout):
    return api.request_payload(
        prompt,
        model=MODEL,
        timeout=timeout,
        output_cap=OUTPUT_CAP,
        service_tier="default",
        reasoning_effort="low",
    )


def reserve(prompt):
    # 单轮纯文本，UTF-8 字节数外加封装余量。输入按全量 30 分钟缓存写入价预占。
    return (len(prompt.encode()) + 1024) * 10 + OUTPUT_CAP * 40


def usage(payload):
    """微美元整数，缓存读取按每百万 $0.40 向上取整，输出已含推理。"""
    u = payload.get("usage")
    if not isinstance(u, dict) or payload.get("service_tier", "default") != "default":
        raise ValueError("无有效用量")
    n, out = u.get("input_tokens"), u.get("output_tokens")
    detail = u.get("input_tokens_details", {})
    if not isinstance(detail, dict):
        raise TypeError("无效用量明细")
    cached = detail.get("cached_tokens", 0)
    writes = detail.get("cache_write_tokens")
    if not all(type(x) is int and x >= 0 for x in (n, out, cached)) or not n or out > OUTPUT_CAP:
        raise ValueError("无效计费数量")
    if writes is None:
        writes = n - cached
    if type(writes) is not int or writes < 0 or writes + cached > n:
        raise ValueError("无效缓存用量")
    cost = (n - writes - cached) * 8 + (cached * 4 + 9) // 10 + writes * 10 + out * 40
    return {
        "input_tokens": n,
        "output_tokens": out,
        "cached_tokens": cached,
        "write_tokens": writes,
        "estimated_writes": detail.get("cache_write_tokens") is None,
        "micro_usd": cost,
    }
