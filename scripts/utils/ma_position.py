"""个股 5/144/233 日均线位置标注（斐波那契均线，144/233 ≈ 半年线/年线代理）。

出处：老师《交易系统》课程第一课「方向判断体系」——同题材优先选站上
五日均线 + 144/233 日均线的票（容错率高）。本模块只输出「价格 vs 均线」
的算术事实（[事实]）；"三线之上容错率高"的解读由渲染层标 [判断]。

纯函数，供 trend-leader / tail-scan / board-break 候选卡复用。
closes 的复权口径跟随各调用方自身序列（board-break 前复权、其余未复权），
调用方自行在报告中注明口径。
"""
from __future__ import annotations

FIB_MA_WINDOWS = (5, 144, 233)

# 覆盖 max(FIB_MA_WINDOWS) 所需的取数自然日窗口——由上面的窗口推导，是三个消费服务
# 共享的**那个数字**（扩窗机制各服务自理，形态不同不强行抽象）。
# 2026-07-23 真实数据校准：340 自然日只取到 224 根 bar（含春节/国庆长假，实测
# 交易日/自然日 ≈0.66），MA233 恒样本不足；400 自然日实测 269 根，足量。
# 加窗口（如 377）时改这里一处，`test_ma_position` 从 FIB_MA_WINDOWS 真源反推校验。
MIN_LOOKBACK_NATURAL_DAYS = 400
TRADING_DAY_RATIO = 0.66


def ma_position(closes: list, price: float | None = None) -> dict:
    """价格相对 FIB_MA_WINDOWS 各均线的位置。

    closes：升序收盘序列（含或不含当日由调用方口径决定）；
    price：比较用价格，缺省取 closes[-1]（EOD 口径），盘中场景传实时价。
    返回 {"ma5": {"value": float|None, "above": bool|None}, "ma144": ..., "ma233": ...}；
    键为字符串（JSON 落库往返稳定）。窗口不足 → value/above 均 None，不硬算。
    """
    vals = [c for c in (closes or []) if c is not None]
    if price is None:
        price = vals[-1] if vals else None
    out: dict[str, dict] = {}
    for n in FIB_MA_WINDOWS:
        value = (sum(vals[-n:]) / n) if len(vals) >= n else None
        # 严格大于是**设计选择**（曾被 review 提为「恰等于时判 ↓」）：课程口径是「站上」，
        # 价格贴在均线上并未站上；停牌补同值、一字板等恰等场景标 ↓ 属保守方向，
        # 与「不把未确认当已确认」的一贯口径一致。
        above = (price > value) if (price is not None and value is not None) else None
        out[f"ma{n}"] = {"value": round(value, 3) if value is not None else None,
                         "above": above}
    return out


def ma_position_label(pos: dict) -> str:
    """"5↑ 144↑ 233↓"；某窗口数据不足标 "n·"；全部不足 → "—"。"""
    parts, any_known = [], False
    for n in FIB_MA_WINDOWS:
        above = (pos or {}).get(f"ma{n}", {}).get("above")
        if above is None:
            parts.append(f"{n}·")
        else:
            any_known = True
            parts.append(f"{n}{'↑' if above else '↓'}")
    return " ".join(parts) if any_known else "—"
