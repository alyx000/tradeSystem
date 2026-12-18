"""0823 正式盘后逐股复核。只送匿名相对日线，模型选择形态，价格和日期由本地核算。"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from time import monotonic

from utils.astra_client import MODEL, network_settings
from utils.astra_client import request as _request

__all__ = ["MODEL", "approved", "network_settings", "review_candidates"]

VERSION = "0823-shape-v1"
BUDGET = 300
REASONS = {
    "成立": ("长期区间内多轮独立试压且下沿相对稳定",),
    "存疑": ("上沿确认不足", "下沿不清晰", "窗口切换后形态不稳定", "证据不足"),
    "不成立": ("下跌途中截点", "深跌后修复", "急跌急拉", "仅短期震荡", "单纯趋势新高"),
}


def prompt_for(bars, signal):
    level = signal["level"]
    series = [
        [
            i,
            *[round(b[k] / level * 100, 3) for k in ("open", "high", "low", "close")],
            round(b["vol"] / bars[-1]["vol"] * 100, 2),
        ]
        for i, b in enumerate(bars, 1 - len(bars))
    ]
    return (
        "独立复核匿名股票截至最后一天是否首次收盘突破长期横盘大平台。"
        "每行是相对交易日、前复权开高低收（拟议前高归一为100）、相对成交量（当日100）。"
        f"突破日为0，拟议前高日为{-signal['age']}，筛选窗口为前{signal['window']}日。"
        "只判断这个前高对应的平台，不改用别的锚点。综合整段历史和最近走势，区分阶段性前高与长期平台。"
        "成立要求前高自然，整理至少60个交易日，有相对稳定的下沿及多轮独立试压，"
        "同一波连续冲高只算一次。长周期存在更高价本身不否决。"
        "单纯深跌后修复、急V反弹或仅末段短期横盘不能算大平台。证据冲突选存疑。"
        "仅返回一个JSON对象，恰好包含 verdict、reason、touch 三个字段。"
        "verdict和reason必须对应以下字典的一个键及该键下的一个原文理由："
        + json.dumps(REASONS, ensure_ascii=False)
        + "。成立时touch为回撤达到5%之后、距前高至少20日、盘中最高至少95的独立回试日负整数，"
        "不含突破日。其他结论touch必须为null。不预测，不提供交易建议。\n"
        + json.dumps(series, separators=(",", ":"), allow_nan=False)
    )


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _parse(text, bars, signal):
    answer = json.loads(text, object_pairs_hook=_unique)
    if not isinstance(answer, dict) or set(answer) != {"verdict", "reason", "touch"}:
        raise ValueError
    verdict, reason, touch = answer["verdict"], answer["reason"], answer["touch"]
    if reason not in REASONS[verdict]:
        raise ValueError
    if verdict == "成立":
        if type(touch) is not int or not 20 - signal["age"] <= touch < 0:
            raise ValueError
        bar = bars[touch - 1]
        if bar["trade_date"] < signal["retest_date"] or round(bar["high"] / signal["level"], 10) < 0.95:
            raise ValueError
        answer["touch_date"] = bar["trade_date"]
    elif touch is not None:
        raise ValueError
    return answer


def approved(record):
    review = record["review"]
    signal = record["signals"][-1]
    return (
        review["status"] == "complete"
        and review["model"] == MODEL
        and review["version"] == VERSION
        and review["verdict"] == "成立"
        and review["reason"] in REASONS["成立"]
        and review["peak_date"] == signal["peak_date"]
        and review["window"] == signal["window"]
        and re.fullmatch("[a-f0-9]{64}", review["input_sha256"]) is not None
        and type(review["count"]) is int
        and signal["window"] < review["count"] <= max(250, signal["window"]) + 1
        and review["start"] < signal["peak_date"] < signal["retest_date"]
        and type(review["touch"]) is int
        and 20 - signal["age"] <= review["touch"] < 0
        and signal["retest_date"] <= review["touch_date"] < review["end"]
    )


def review_candidates(candidates, gaps, network, *, expires=None):
    deadline = monotonic() + BUDGET
    if expires is not None:
        deadline = min(deadline, expires)
    hits = []
    for stock in candidates:
        bars = stock.pop("_context", None)
        signal = stock["signals"][-1]
        review = stock["review"] = {
            "model": MODEL,
            "version": VERSION,
            "peak_date": signal["peak_date"],
            "window": signal["window"],
        }
        timeout = min(120, int(deadline - monotonic()))
        if network is None:
            review.update(status="not_run", reason="预览未调用模型")
        elif not bars:
            review.update(status="missing_data", reason="长周期日线不完整")
        elif timeout <= 0:
            review.update(status="not_run", reason="复核时间已用完")
        else:
            try:
                prompt = prompt_for(bars, signal)
                review.update(
                    start=bars[0]["trade_date"],
                    end=bars[-1]["trade_date"],
                    count=len(bars),
                    input_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
                )
                timeout = min(timeout, int(deadline - monotonic()))
                if timeout <= 0:
                    review.update(status="not_run", reason="复核时间已用完")
                    gaps.append(stock["code"] + " 形态待核 · " + review["reason"])
                    continue
                text = _request(prompt, timeout, network)
                review.update(status="complete", **_parse(text, bars, signal))
            except subprocess.TimeoutExpired:
                review.update(status="source_failed", reason="模型超时")
            except Exception as exc:  # noqa: BLE001 - 不保存原文、凭据或上游异常详情。
                safe = str(exc) if type(exc) is ValueError else ""
                reason = safe if safe in ("未配置密钥", "模型请求失败") else "模型请求或回包校验失败"
                review.update(status="source_failed", reason=reason)
        if approved(stock):
            hits.append(stock)
        elif review["status"] != "complete" or review["verdict"] == "存疑":
            gaps.append(stock["code"] + " 形态待核 · " + review["reason"])
    return hits
