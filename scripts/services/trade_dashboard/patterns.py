"""趋势主升的离线观察。量额沿用原日线口径，不更新观察池。"""
from __future__ import annotations

import math

from services.trend_leader.constants import FAR_FROM_MA5_MIN_DEVIATION
from services.trend_leader.detectors import ma, _ma5_deviation

ENTRY_MIN_TURNOVER_YI = 5.0
ENTRY_MAX_MA5_DEVIATION = FAR_FROM_MA5_MIN_DEVIATION
STRING_YANG_MIN_COUNT = 4
STRING_YANG_MAX_PCT = 5.0
STRING_YANG_PIT_LOOKBACK = 20
STRING_YANG_MIN_PIT_DEPTH = 0.12
STRING_YANG_MIN_FILL = 0.5
STRING_YANG_MAX_OVERSHOOT = 0.05
STRING_YANG_TREND_MA = 60
DOUBLE_BOTTOM_WINDOW = 40
DOUBLE_BOTTOM_TOL = 0.03
DOUBLE_BOTTOM_MIN_SEP = 5
DOUBLE_BOTTOM_VOL_RATIO = 2.0
DOUBLE_BOTTOM_MIN_REBOUND = 0.10


def _finite_pos(v) -> bool:
    """有限正数谓词：拦 None/NaN/inf/≤0（纯函数不假设上游已清洗，fail-closed 用）。"""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0


def is_bullish_ma_alignment(bars: list[dict]) -> tuple[bool, dict]:
    """均线多头排列：MA5 > MA10 > MA20（严格递减；持平不算）。需 ≥20 根。"""
    closes = [b.get("close") for b in (bars or [])]
    ma5, ma10, ma20 = ma(closes, 5), ma(closes, 10), ma(closes, 20)
    if None in (ma5, ma10, ma20):
        return False, {"insufficient_history": True}
    return (ma5 > ma10 > ma20), {
        "ma5": ma5, "ma10": ma10, "ma20": ma20, "insufficient_history": False,
    }


def _ma5_vol(bars: list[dict]) -> float | None:
    """MA5(成交量)：最近 5 根 vol 均值（None/不足返回 None）。多处复用，统一取量口径。"""
    return ma([b.get("vol") for b in (bars or [])], 5)


def is_volume_above_ma5(bars: list[dict]) -> tuple[bool, dict]:
    """量能在 5 日均量线之上：今日 vol > MA5(vol)。需 ≥5 根且量非空。"""
    bars = bars or []
    if len(bars) < 5:
        return False, {"insufficient_history": True}
    v = bars[-1].get("vol")
    ma5_vol = _ma5_vol(bars)
    if v is None or ma5_vol is None:
        return False, {"insufficient_history": True}
    return (v > ma5_vol), {"vol": v, "ma5_vol": ma5_vol, "insufficient_history": False}


def has_min_turnover(bars: list[dict], min_yi: float = ENTRY_MIN_TURNOVER_YI) -> tuple[bool, dict]:
    """成交额门槛：今日 amount ≥ min_yi（亿）。amount 缺失 → insufficient。

    单位换算：Tushare daily `amount` 单位为**千元**（get_stock_daily_range 原样透传），
    千元→亿 = /1e5（与 provider 既有 amount_billion 转换一致，tushare_provider.py:345 等）。
    """
    bars = bars or []
    amount = bars[-1].get("amount") if bars else None
    if amount is None:
        return False, {"insufficient_history": True}
    amount_yi = amount / 1e5  # 千元 → 亿
    return (amount_yi >= min_yi), {"amount_yi": amount_yi, "insufficient_history": False}


def passes_entry_filter(bars: list[dict]) -> tuple[bool, dict]:
    """趋势 + 量能 + 成交额综合技术状态（advisory 只读，纯客观状态标记，不构成买卖建议）：
    股价在 MA5 上且未过度乖离（<ENTRY_MAX_MA5_DEVIATION）+ 均线多头排列 + 量在 5 日均量线上
    + 成交额≥ENTRY_MIN_TURNOVER_YI 亿。

    """
    align, ad = is_bullish_ma_alignment(bars)
    vol_ok, vd = is_volume_above_ma5(bars)
    turn_ok, td = has_min_turnover(bars)
    # _ma5_deviation 对 ma5 缺失/为 0 都返回 (None, None)；显式守卫，否则 ma5==0（脏数据）会让
    # dev=None 击穿下面的 `dev >= 0`。align 达标通常保证有效，但不依赖该隐式不变量（与既有检测器一致）。
    m, dev = _ma5_deviation(bars)
    if m is None or any(d.get("insufficient_history") for d in (ad, vd, td)):
        return False, {"insufficient_history": True}
    above_ma5 = dev >= 0
    not_overheat = dev < ENTRY_MAX_MA5_DEVIATION
    matched = above_ma5 and not_overheat and align and vol_ok and turn_ok
    return matched, {
        "above_ma5": above_ma5, "not_overheat": not_overheat,
        "bullish_alignment": align, "volume_above_ma5": vol_ok, "turnover_ok": turn_ok,
        "ma5_deviation": dev, "insufficient_history": False,
    }


def _trailing_small_yang_run(bars: list[dict]) -> int:
    """从今日往前数连续「小阳」根数：close>open 且 0 < pct_chg < STRING_YANG_MAX_PCT。"""
    n = 0
    for b in reversed(bars):
        o, c, p = b.get("open"), b.get("close"), b.get("pct_chg")
        # fail-closed：open/close 须有限正数、pct_chg 须有限，否则中断——防 inf/NaN 蜡烛混入串阳计数
        # 。
        if not (_finite_pos(o) and _finite_pos(c) and isinstance(p, (int, float))
                and not isinstance(p, bool) and math.isfinite(p)):
            break
        if c > o and 0 < p < STRING_YANG_MAX_PCT:
            n += 1
        else:
            break
    return n


def _find_pit(closes: list[float]) -> tuple[float, float] | None:
    """在 closes（升序，最后=今日）中找「坑」= 窗口内最深的「峰→谷」回撤（drawdown）：
    坑沿(rim)=回撤起点的峰值 close、坑底(bottom)=其后的谷值 close。返回 (rim, bottom)。

    用最大回撤而非「全窗口最低」找坑底：整体上行的票，全窗口最低常落在窗口最左（只是更早的低价位，
    其前无坑沿），会漏掉中段真回撤（同大股份 2026-04：4/22 峰→4/24 谷被左缘低位掩盖）。峰必出现在谷之前，
    故今日即便创新高也只是更高的峰、不会把今日当坑底；与串阳起点解耦。无回撤(单调升)→ rim==bottom、坑深 0。"""
    if len(closes) < 2:
        return None
    peak = closes[0]
    rim, bottom, best_dd = closes[0], closes[0], 0.0
    for c in closes[1:]:
        if c > peak:
            peak = c
        elif peak > 0:
            dd = (peak - c) / peak
            if dd > best_dd:
                best_dd, rim, bottom = dd, peak, c
    return rim, bottom


def is_string_yang_breakout(bars: list[dict]) -> tuple[bool, dict]:
    """串阳出坑（仅供离线研究）：前期挖坑后，连续 ≥STRING_YANG_MIN_COUNT 根
    小阳（单根 <STRING_YANG_MAX_PCT%）回升，且今日落在「出坑买点带」内。

    坑（R3 2026-06-14，与串阳起点解耦）：从今日回看 STRING_YANG_PIT_LOOKBACK 固定窗口，取最深「峰→谷」
    回撤为坑（坑沿=峰、坑底=谷，见 _find_pit），坑深=（坑沿-坑底)/坑沿 ≥ STRING_YANG_MIN_PIT_DEPTH。
    出坑买点带 = 今日 close 在 [坑底+MIN_FILL×坑深, 坑沿×(1+MAX_OVERSHOOT)]：下限挡贴底弱反弹（多氟多型），
    上限挡填平后追高（德方纳米型）。再叠 close>MA(TREND_MA) 趋势门挡下跌途中反弹（苏文/宝泰隆型）。"""
    bars = bars or []
    if len(bars) < max(STRING_YANG_PIT_LOOKBACK, STRING_YANG_TREND_MA):
        return False, {"insufficient_history": True}
    run = _trailing_small_yang_run(bars)
    if run < STRING_YANG_MIN_COUNT:
        return False, {"run_len": run, "has_pit": False, "insufficient_history": False}
    pit_window = bars[-STRING_YANG_PIT_LOOKBACK:]
    pit_closes = [b.get("close") for b in pit_window]
    today_close = bars[-1].get("close")
    # 坑窗口/今日 close 全部 fail-closed：非有限正数(None/NaN/inf/≤0)即 insufficient，不静默过滤——
    # 否则缺失/退化的恰是坑沿/坑底时坑深与 fill 被算歪，弱反弹/追高绕过约束。
    if not (_finite_pos(today_close) and all(_finite_pos(c) for c in pit_closes)):
        return False, {"insufficient_history": True}
    pit = _find_pit(pit_closes)
    if pit is None:
        return False, {"run_len": run, "has_pit": False, "insufficient_history": False}
    rim, bottom = pit
    pit_depth = (rim - bottom) / rim
    has_pit = pit_depth >= STRING_YANG_MIN_PIT_DEPTH
    # 出坑买点带【下限】：今日 close 回补「坑」(坑底→坑沿) 的比例 ≥ MIN_FILL，否则贴底弱反弹仍深在坑里
    # （多氟多 2026-06-10 型：4 小阳仅填坑 16%）。
    denom = rim - bottom
    fill = (today_close - bottom) / denom if denom > 0 else 0.0
    filled = fill >= STRING_YANG_MIN_FILL
    # 出坑买点带【上限】（R3）：今日 close 不得高出坑沿 MAX_OVERSHOOT 以上，否则坑早填平还涨过头=追高非出坑
    # （德方纳米 2026-04：填坑度 174%、坑沿 +11%）。旧实现靠「坑锚在串阳起点」隐式挡，串阳迟到时失效。
    not_chasing = today_close <= rim * (1 + STRING_YANG_MAX_OVERSHOOT)
    # 趋势门（方案 B）：今日 close 须站上 MA(STRING_YANG_TREND_MA)，确认「上升途中回踩出坑」而非
    # 「下跌途中弱反弹」（苏文/宝泰隆型：挖坑+填坑都像，但整体在跌、close 低于 MA60）。不足 MA 根
    # → fail-closed insufficient（无法确认趋势，宁可不报）。趋势门与买点带正交，全过才算出坑。
    trend_ma = ma([b.get("close") for b in bars], STRING_YANG_TREND_MA)
    # fail-closed：趋势窗口较早的 close（pit_closes 之外那段）未单独过有限校验，ma() 只拦 None 不拦
    # NaN/inf——脏值会让 trend_ma 变 NaN/inf、uptrend 比较恒 False，把「无法判趋势」伪装成「趋势向下」。
    # 与上面 pit_closes 的 _finite_pos 守卫保持同一 fail-closed 口径。
    if trend_ma is None or not math.isfinite(trend_ma):
        return False, {"run_len": run, "insufficient_history": True}
    uptrend = today_close > trend_ma
    return (has_pit and filled and not_chasing and uptrend), {
        "run_len": run, "pit_depth": pit_depth, "rim": rim, "pit_bottom": bottom,
        "has_pit": has_pit, "fill": fill, "filled": filled, "not_chasing": not_chasing,
        "uptrend": uptrend, "trend_ma": trend_ma, "insufficient_history": False,
    }


def is_double_bottom_breakout(bars: list[dict]) -> tuple[bool, dict]:
    """双底放量突破（仅供离线研究）：DOUBLE_BOTTOM_WINDOW 窗口内两个相近低点
    （low 相差 ≤ TOL、间隔 ≥ MIN_SEP）+ 今日收盘突破颈线（两底间最高 close）+ 放量
    （今日 vol ≥ VOL_RATIO × MA5(vol)）。"""
    bars = bars or []
    w = DOUBLE_BOTTOM_WINDOW
    if len(bars) < w:
        return False, {"insufficient_history": True}
    window = bars[-w:]
    lows = [b.get("low") for b in window]
    closes = [b.get("close") for b in window]
    vols = [b.get("vol") for b in window]
    if not all(_finite_pos(v) for v in lows + closes + vols[-6:]):
        return False, {"insufficient_history": True}
    i1 = min(range(len(lows)), key=lambda i: lows[i])          # 最低点 = 底1
    cand = [i for i in range(len(lows)) if abs(i - i1) >= DOUBLE_BOTTOM_MIN_SEP]
    if not cand:
        return False, {"similar_bottoms": False, "insufficient_history": False}
    i2 = min(cand, key=lambda i: lows[i])                      # 足够间隔外的次低 = 底2
    lo1, lo2 = lows[i1], lows[i2]
    base = min(lo1, lo2)
    similar = (abs(lo1 - lo2) / base <= DOUBLE_BOTTOM_TOL) if base else False
    a, b_ = sorted((i1, i2))
    neckline = max(closes[a:b_ + 1])                           # 两底之间最高 close = 颈线
    # W 形结构约束：颈线须较底部有有意义反弹，否则低位窄幅横盘
    # （两个相近低点 + 区间小高点）会被误判为双底。
    rebound = (neckline - base) / base if base else 0.0
    has_w_shape = similar and rebound >= DOUBLE_BOTTOM_MIN_REBOUND
    today_close, today_vol = closes[-1], vols[-1]
    # 放量基线剔除突破日自身：否则今日尖峰被算进 5 日均量、稀释自身，恰好 1.5× 的真突破被拒
    # 。基线 = 突破日之前 5 根。
    prior_ma5_vol = _ma5_vol(window[:-1])
    # 「首次上穿」：第二底之后到昨日所有 close ≤ 颈线、今日才上穿。
    # 仅查昨日不够——「突破→回落→再上穿」会被当新形态重复触发；要求该底以来从未收上颈线。
    between = closes[b_ + 1:-1]
    no_prior_cross = all(c <= neckline for c in between)
    broke = no_prior_cross and (today_close > neckline)
    vol_expand = (today_vol is not None and prior_ma5_vol is not None
                  and today_vol >= DOUBLE_BOTTOM_VOL_RATIO * prior_ma5_vol)
    return (has_w_shape and broke and vol_expand), {
        "similar_bottoms": similar, "has_w_shape": has_w_shape, "rebound": rebound,
        "broke": broke, "vol_expand": vol_expand,
        "neckline": neckline, "bottom1": lo1, "bottom2": lo2, "insufficient_history": False,
    }


def evaluate(rows):
    """61 根连续日线用于核验最近 60 根前复权实体和逐日涨幅。"""
    from utils.qfq import apply_qfq, OHLC_PRICE_KEYS

    if len(rows) != 61 or any(
        not all(_finite_pos(r[k]) for k in (*OHLC_PRICE_KEYS, "amount", "vol", "adj_factor"))
        or r["low"] > min(r["open"], r["close"]) or r["high"] < max(r["open"], r["close"])
        for r in rows
    ):
        return None
    adjusted = apply_qfq(rows, rows, keys=OHLC_PRICE_KEYS)
    if not adjusted or not all(_finite_pos(r[k]) for r in adjusted for k in OHLC_PRICE_KEYS):
        return None
    bars = [dict(today, pct_chg=(today["close"]/prev["close"] - 1)*100)
            for prev, today in zip(adjusted, adjusted[1:])]
    checks = {"technical": passes_entry_filter, "string_yang": is_string_yang_breakout,
              "double_bottom": is_double_bottom_breakout}
    signals = {}
    for name, check in checks.items():
        hit, detail = check(bars)
        signals[name] = None if detail["insufficient_history"] else bool(hit)
    return signals


def observe(root, day, codes):
    if not codes:
        return []
    from backtest.data.history import FIELDS, window
    from backtest.data.point_in_time import Market
    from backtest.data.sources import INVALID

    def missing(code, reason):
        return dict(code=code, status="missing_data", signals=None, reason=reason)

    try:
        with Market(root, day, day) as market:
            at, ds, names, cube = window(market, day, 61)
    except INVALID:
        return [missing(code, "61 个连续开放日的日线、因子或身份未核全") for code in codes]
    positions = {code: i for i, code in enumerate(names)}
    result = []
    for code in codes:
        if code not in positions:
            result.append(missing(code, "未进入当日可核验的非 ST 范围"))
            continue
        rows = [dict(zip(FIELDS, values, strict=True), trade_date=d)
                for d, values in zip(ds, cube[:, positions[code]].tolist(), strict=True)]
        signals = evaluate(rows)
        if signals is None:
            result.append(missing(code, "缺连续有效行情或复权因子"))
            continue
        result.append(dict(code=code, name=names[code], signals=signals,
                           status="partial" if None in signals.values() else "complete",
                           start=ds[0], end=ds[-1], available_at=at.isoformat()))
    return result
