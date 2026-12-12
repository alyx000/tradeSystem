"""匿名日线盲审。只接受封闭理由和可在本机重算的证据。"""

from __future__ import annotations

import itertools
import json

from services.shape_pilot.sources import at_least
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
    "string_yang": {
        "成立": ["首阴回撤有限且串阳重心保持", "放量回落后仍收在串阳区间上半部"],
        "存疑": ["首阴放量但承接尚不清晰", "串阳重心抬升不明显"],
        "不成立": ["首阴收盘跌破串阳起点开盘价", "首阴回吐明显且收盘靠近日低"],
    },
    "board_break": {
        "成立": ["断板回落收敛且收盘仍在当日上半区", "断板后收盘守住昨日实体中点"],
        "存疑": ["断板承接尚不清晰", "冲高回落与量能信号分歧"],
        "不成立": ["放量下挫且收盘靠近日低", "断板收盘跌破昨日最低价"],
    },
    "ma_pullback": {
        "成立": ["触线后收回均线且成交额收敛", "收盘守住均线且短均线仍向上"],
        "存疑": ["回踩承接尚不清晰", "回踩时量价信号分歧"],
        "不成立": ["收盘未能收回均线", "放量跌破突破日低点"],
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
    elif kind == "string_yang":
        task = (
            f"自{anchor}日至昨日连续收阳，末日为成交额超过此前五日最大值的首根阴线。"
            "判断首阴是否仍保持串阳结构，区分有限回撤和大幅回吐。串阳区间用全段最低价至最高价。"
            "witness填串阳段盘中最高价所在的相对日序，排除末日。"
        )
        window, key, sign = [b for b in bars if anchor <= b["offset"] < 0], "high", 1
    elif kind == "board_break":
        path = (
            f"至-3日连续{row['height']}板，-2日断板，昨日首板，末日再次断板。"
            if row["repeat"]
            else f"至昨日连续{row['height']}板，末日断板。"
        )
        task = (
            path + "只判断本次断板当日量价是否仍有承接，不能把承接解释为已经反包或预测反包。"
            "witness填含末日在内最近五根的盘中最高价所在相对日序。"
        )
        window, key, sign = bars[-5:], "high", 1
    elif kind == "ma_pullback":
        task = (
            f"{anchor}日四日收盘均线上拐且成交额超过五日和十三日均额。末日首次触及或下穿四日均线。"
            "判断此次回踩是否有承接，收盘未收回均线时不能判成立。成交额收敛以突破日为基准。"
            "witness填突破日之后至末日盘中最低价所在相对日序，排除突破日。"
        )
        window, key, sign = [b for b in bars if b["offset"] > anchor], "low", -1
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
    extra = ""
    if kind in ("string_yang", "board_break", "ma_pullback"):
        amount = sum(b["amount"] for b in bars[-21:-1]) / 20
        for record, bar in zip(series, bars):
            record.append(round(bar["amount"] / amount * 1000))
        extra = "最后一列为成交额（末日前20根均额1000）。"
    prompt = (
        "独立复核匿名股票形态。只看给定日线，不预测，不提供交易建议。每行依次为相对开放日、"
        f"前复权开高低收（末日收盘{price_scale}）、成交量（末日前20根均量{volume_scale}）。末日为0，跳号为已核实全天停牌。"
        + extra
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
    last, prev = bars[-1], bars[-2]
    close = last["close"]
    if row["kind"] == "string_yang":
        run = [b for b in bars[:-1] if b["trade_date"] >= row["anchor"]]
        if reason == "首阴收盘跌破串阳起点开盘价":
            return close < run[0]["open"]
        if reason == "放量回落后仍收在串阳区间上半部":
            return close >= (min(b["low"] for b in run) + max(b["high"] for b in run)) / 2
        if reason == "首阴回吐明显且收盘靠近日低":
            return close < prev["close"] and close <= (last["low"] + last["high"]) / 2
    if row["kind"] == "board_break":
        if reason == "断板收盘跌破昨日最低价":
            return close < prev["low"]
        if reason == "断板后收盘守住昨日实体中点":
            return close >= (prev["open"] + prev["close"]) / 2
        if reason == "断板回落收敛且收盘仍在当日上半区":
            return close >= (last["low"] + last["high"]) / 2
        if reason == "放量下挫且收盘靠近日低":
            return (
                last["vol"] > prev["vol"]
                and close < prev["close"]
                and close <= (last["low"] + last["high"]) / 2
            )
    if row["kind"] == "ma_pullback":
        anchor = bars[-1 - row["age"]]
        recovered = at_least(close, row["ma4"])
        if reason == "触线后收回均线且成交额收敛":
            return recovered and last["amount"] < anchor["amount"]
        if reason == "收盘守住均线且短均线仍向上":
            return recovered and not at_least(bars[-5]["close"], close)
        if reason == "收盘未能收回均线":
            return not recovered
        if reason == "放量跌破突破日低点":
            return last["vol"] > prev["vol"] and close < anchor["low"]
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
