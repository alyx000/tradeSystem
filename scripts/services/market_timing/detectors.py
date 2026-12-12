"""market-timing 检测器（纯函数，无副作用、不触网络/DB）。

约定：bars 为某指数的日线列表，按 trade_date **升序**（最旧在前、最新在末尾，
closes[-1] = 今日）；每根含 {trade_date, open, high, low, close, vol, ...}。

两组检测：
  ① 时间周期：find_swing_pivot → fib_day_count → fib_turning_point → count_resonance
  ② 日线底分型：is_bottom_fractal（成型）+ is_breakout_confirm（放量中阳确认）

全部返回结构化 dict（含判断依据），方便渲染层标 [判断] 并解释，守红线不出价位/不给方向。
"""
from __future__ import annotations

import math

from . import constants as C


def ma(values: list[float], n: int) -> float | None:
    """最近 n 个值的均值；不足 n 返回 None。可用于 close 或 vol。"""
    if n <= 0 or len(values) < n:
        return None
    return sum(values[-n:]) / n


def is_volume_up(bars: list[dict]) -> bool:
    """当日放量：当日量 ≥ 前 5 日均量 × FRACTAL_VOLUME_RATIO。

    底分型确认（is_breakout_confirm）与周/月均线事件（ma_state）共用此口径——
    单点定义，避免倍数/窗口调整时漏改其中一处。
    """
    if len(bars) < 6:
        return False
    try:
        vols = [float(b.get("vol")) for b in bars[-6:]]
    except (TypeError, ValueError):
        return False
    # 指数交易日成交量应为正数；缺失/NaN/0 不得按 0 参与均值，否则会压低基线并
    # 把普通量能误判为「放量确认」。数据不完整时宁可不给 qualifier。
    if any(not math.isfinite(v) or v <= 0 for v in vols):
        return False
    prev_avg = ma(vols[:-1], 5)
    return bool(prev_avg and vols[-1] >= prev_avg * C.FRACTAL_VOLUME_RATIO)


def _body_pct(bar: dict) -> float | None:
    """K 线实体涨幅 (close - open) / open。"""
    o = bar.get("open")
    c = bar.get("close")
    if not o:
        return None
    return (c - o) / o


# ── ① 时间周期 ──

def find_swing_pivot(
    bars: list[dict], *, window: int = C.SWING_WINDOW, min_reversal: float = C.SWING_MIN_REVERSAL_PCT
) -> dict | None:
    """最近一个有效 swing 拐点（高点或低点，双向）。无则 None。

    拐点须满足：① 是 [i-window, i+window] 内的最高(高点)/最低(低点)；
    ② 其后反向运行幅度 ≥ min_reversal（过滤毛刺）。
    从最新往回扫，返回最近(index 最大)的合格拐点。
    返回 {index, date, price, type}，type ∈ {'high', 'low'}。
    """
    n = len(bars)
    if n < 2 * window + 1:
        return None
    highs = [b["high"] for b in bars]
    lows = [b["low"] for b in bars]
    for i in range(n - 1 - window, window - 1, -1):
        # swing high：窗口内最高 + 其后回落 ≥ min_reversal
        if highs[i] == max(highs[i - window:i + window + 1]):
            min_after = min(lows[i + 1:])
            if highs[i] > 0 and (highs[i] - min_after) / highs[i] >= min_reversal:
                return {"index": i, "date": bars[i]["trade_date"], "price": highs[i], "type": "high"}
        # swing low：窗口内最低 + 其后反弹 ≥ min_reversal
        if lows[i] == min(lows[i - window:i + window + 1]):
            max_after = max(highs[i + 1:])
            if lows[i] > 0 and (max_after - lows[i]) / lows[i] >= min_reversal:
                return {"index": i, "date": bars[i]["trade_date"], "price": lows[i], "type": "low"}
    return None


def fib_day_count(bars: list[dict], pivot_date: str) -> int | None:
    """pivot_date 到最后一根的交易日数（pivot 当日 = 0）。pivot 不在 bars 返回 None。"""
    for i, b in enumerate(bars):
        if b["trade_date"] == pivot_date:
            return (len(bars) - 1) - i
    return None


def fib_turning_point(day_count: int | None, *, tolerance: int = C.FIB_NEAR_TOLERANCE) -> dict:
    """day_count 是否命中/临近斐波那契变盘点。

    返回 {day_count, hit, near, distance}：
      - hit：精确命中的斐波那契数（否则 None）
      - near：在 ±tolerance 内临近的斐波那契数（精确命中时为 None）
      - distance：到最近斐波那契数的距离
    """
    if day_count is None or day_count <= 0:
        return {"day_count": day_count, "hit": None, "near": None, "distance": None}
    nearest = min(C.FIB_SEQUENCE, key=lambda f: abs(f - day_count))
    dist = abs(nearest - day_count)
    if dist == 0:
        return {"day_count": day_count, "hit": nearest, "near": None, "distance": 0}
    if dist <= tolerance:
        return {"day_count": day_count, "hit": None, "near": nearest, "distance": dist}
    return {"day_count": day_count, "hit": None, "near": None, "distance": dist}


def count_resonance(turning_points: list[dict]) -> int:
    """共振 = 同日多指数**精确命中**变盘点的指数数。"""
    return sum(1 for tp in turning_points if tp and tp.get("hit") is not None)


# ── ② 底分型 + 放量中阳确认 ──

def is_bottom_fractal(bars: list[dict]) -> tuple[bool, dict]:
    """底分型成型：最近三根 K 中间一根(bars[-2])的低点严格最低（缠论底分型口径）。

    返回 (bool, {low_date, low_price, left_high, right_high})；
    left_high/right_high 供确认层做「突破前高」判断。
    """
    if len(bars) < 3:
        return False, {"reason": "insufficient_history"}
    left, mid, right = bars[-3], bars[-2], bars[-1]
    ok = mid["low"] < left["low"] and mid["low"] < right["low"]
    return ok, {
        "low_date": mid["trade_date"],
        "low_price": mid["low"],
        "left_high": left["high"],
        "right_high": right["high"],
        "right_date": right["trade_date"],   # 底分型右沿日：确认不得早于此日（右沿自身可确认）
    }


def find_recent_bottom_fractal(bars: list[dict], *, lookback: int = C.FRACTAL_LOOKBACK) -> dict | None:
    """从最新往回找最近一个底分型（中间低点严格最小）；需左右各一根 → 中间 index ∈ [1, n-2]。

    返回 {low_date, low_price, left_high, right_high, right_date, right_index} 或 None。
    （is_bottom_fractal 是其 i=n-2 的特例；本函数支持更早成型的底分型，供无状态生命周期判定。）
    """
    n = len(bars)
    if n < 3:
        return None
    lo = max(1, n - 1 - lookback)
    for i in range(n - 2, lo - 1, -1):
        if bars[i]["low"] < bars[i - 1]["low"] and bars[i]["low"] < bars[i + 1]["low"]:
            return {
                "low_date": bars[i]["trade_date"], "low_price": bars[i]["low"],
                "left_high": bars[i - 1]["high"], "right_high": bars[i + 1]["high"],
                "right_date": bars[i + 1]["trade_date"], "right_index": i + 1,
            }
    return None


def evaluate_fractal_status(bars: list[dict]) -> dict:
    """从 bars **无状态**推导最近底分型的当前状态（none/forming/confirmed/invalid）。

    不依赖历史落库行 → 对漏跑/跳过/dry_run/重跑均健壮（同一 bars 必得同一状态，
    数据缺口不会把一次确认永久漏记）。从底分型右沿起按时间顺序推进：
      - 右沿 K 线自身满足确认条件时，可在三 K 结构完成当日确认
      - 先跌破结构低点 → invalid（终态）
      - 否则首次满足放量中阳突破前高 → confirmed
      - 都没有 → forming
    返回 {status, low_date, low_price, confirm_date, left_high, right_high, right_date}。
    """
    f = find_recent_bottom_fractal(bars)
    if not f:
        return {"status": "none", "low_date": None, "low_price": None, "confirm_date": None,
                "left_high": None, "right_high": None, "right_date": None}
    status, confirm_date = "forming", None
    for j in range(f["right_index"], len(bars)):
        if bars[j]["close"] < f["low_price"]:
            status = "invalid"
            break
        if status == "forming":
            ok, _ = is_fractal_confirmed(bars[:j + 1], f)
            if ok:
                status, confirm_date = "confirmed", bars[j]["trade_date"]
    return {"status": status, "low_date": f["low_date"], "low_price": f["low_price"],
            "confirm_date": confirm_date, "left_high": f["left_high"],
            "right_high": f["right_high"], "right_date": f["right_date"]}


def is_breakout_confirm(bars: list[dict]) -> tuple[bool, dict]:
    """放量中阳突破确认：当日同时满足 中阳 + 放量 + 收盘破 MA5 + MA5 拐头。

    - 中阳：实体涨幅 ≥ MID_YANG_MIN_PCT
    - 放量：当日量 ≥ 前 5 日均量 × FRACTAL_VOLUME_RATIO
    - 破 MA5：收盘 > MA5
    - MA5 拐头：今日 MA5 > 昨日 MA5
    返回 (bool, detail)。
    """
    if len(bars) < C.MIN_BARS_FOR_SIGNAL:
        return False, {"reason": "insufficient_history"}
    today = bars[-1]
    closes = [b["close"] for b in bars]
    ma5_today = ma(closes, 5)
    ma5_prev = ma(closes[:-1], 5)

    body = _body_pct(today)
    is_mid_yang = body is not None and body >= C.MID_YANG_MIN_PCT
    volume_up = is_volume_up(bars)
    above_ma5 = ma5_today is not None and today["close"] > ma5_today
    ma5_turning = ma5_today is not None and ma5_prev is not None and ma5_today > ma5_prev

    ok = bool(is_mid_yang and volume_up and above_ma5 and ma5_turning)
    return ok, {
        "mid_yang": is_mid_yang,
        "body_pct": body,
        "volume_up": volume_up,
        "above_ma5": above_ma5,
        "ma5": ma5_today,
        "ma5_turning": ma5_turning,
    }


def is_fractal_confirmed(bars: list[dict], fractal: dict) -> tuple[bool, dict]:
    """底分型确认：在已成型底分型(fractal)基础上，今日同时满足
      ① 时序：今日(bars[-1])不得早于 fractal 右沿日；右沿 K 线可直接完成确认
      ② 放量中阳突破 MA5 + MA5 拐头（is_breakout_confirm）
      ③ 突破前高：右沿当日突破左侧 K 高点；后续日则突破左右两侧 K 的较高点
      ④ 结构未破：收盘 > 底分型低点（跌破则 invalid 而非确认）
    返回 (bool, detail)。
    """
    today = bars[-1] if bars else {}
    today_date = today.get("trade_date")
    right_date = fractal.get("right_date")
    # 时序门 fail-closed：缺日期字段不放行（畸形/手搓 fractal 不得绕过时序不变量）
    if right_date is None:
        return False, {"reason": "missing_fractal_right_date"}
    if today_date is None:
        return False, {"reason": "missing_today_date"}
    if today_date < right_date:
        return False, {"reason": "confirm_before_fractal_right", "today": today_date, "right_date": right_date}
    ok_breakout, det = is_breakout_confirm(bars)
    close = today.get("close")
    # 右沿 K 自身就是确认候选时，不能拿它自己的 high 当「前高」要求 close 突破；
    # 合法 OHLC 恒有 close<=high，会让同日确认永不可达。若右沿未确认，后续 K 才需
    # 同时越过已经完成的左右两根 K 的较高点。
    high_keys = ("left_high",) if today_date == right_date else ("left_high", "right_high")
    highs = [fractal.get(key) for key in high_keys if fractal.get(key) is not None]
    prior_high = max(highs) if highs else None
    low = fractal.get("low_price")
    broke_prior_high = bool(prior_high is not None and close is not None and close > prior_high)
    structure_held = bool(low is not None and close is not None and close > low)
    ok = bool(ok_breakout and broke_prior_high and structure_held)
    return ok, {
        **det,
        "broke_prior_high": broke_prior_high,
        "prior_high": prior_high,
        "structure_held": structure_held,
    }
