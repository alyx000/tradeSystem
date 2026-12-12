"""单票周线抄底条件判定（纯函数，喂前复权日线，出结构化结论）。

出处：鞠磊技术课程「周线抄底」。分两层——

**周线选股层（硬门，缺一不可）**
1. KD(9,2,2) 金叉且 K < 10；
2. RSI(7) < 20。

**周成交金额 AMO(4,7) 突破不是硬门，只作标注。** 课程两个案例在这一点上不一致：
立高食品信号周（2023-07-21）是阴线、尚未放量，放量突破发生在次周；浪潮信息信号周
（2022-10-14）当周即已放量。把它设成硬门会直接漏掉老师亲自演示的那个买点，
故降级为 `weekly_volume_breakout` 标注列，由人看。

**日线确认层**（课程原话「翻到日线上去找买点」）：SAR 翻红 + 日 MACD 近期金叉 +
当日成交额同时站上 5/13 日均额线。三者皆成立才算 `daily_confirmed`。

信号窗口：KD 金叉允许发生在最近 `SIGNAL_WEEKS` 根周线内（老师在信号周当周或次周
动手），但 RSI 低位要求以**最新一根周线**为准——RSI 已经反弹上去就不再是超跌了。

红线：本模块只输出信号状态，不产生价位、不产生买卖动作。
"""
from __future__ import annotations

from utils.pattern import macd_state
from utils.tdx_indicators import kd_state, rsi_state, sar_state

from .weekly import aggregate_weekly

# 周线信号回看窗口（根）。2 = 本周 + 上周，对应课程「信号周当周或次周低吸」。
SIGNAL_WEEKS = 2
# 有效样本门槛（周线根数）。KD 的 0.5 权重 12 根就收敛（0.5^12≈2e-4），但
# **RSI(7) 的 6/7 权重不行**：12 根还剩 15.6% 初值权重，实测 40 周残差仍有 0.23、
# 50 周才降到 6e-3。阈值是 RSI<20，差几个点足以让不该进的票进来。
# 取 48 根：既高于收敛需求，又留出假期缩水余量（260 交易日窗口约 52～53 周）。
MIN_WEEKLY_BARS = 48
# 回看上一周重算 KD 时的最小根数。**不能沿用 MIN_WEEKLY_BARS**——那道门是为 RSI
# 收敛设的，而 KD 的 0.5 权重 12 根即收敛。若回看也卡 48，恰好只有 48 周历史的票
# 会被 silently 退化成只看 1 根周线，白白漏掉上一周的合法金叉。
MIN_KD_BARS = 12
# 周成交金额均线（课程指定 4 / 7）
WEEKLY_AMOUNT_MA = (4, 7)
# 日成交金额均线（课程指定 5 / 13）
DAILY_AMOUNT_MA = (5, 13)
# 日线 MACD 金叉回看窗口（交易日）。课程案例里金叉发生在 SAR 翻红的前一天，
# 放宽到 3 天是因为要求两者严格同日会让信号极其稀疏、且无课程依据。
MACD_LOOKBACK_DAYS = 3

__all__ = [
    "evaluate_stock",
    "SIGNAL_WEEKS",
    "MIN_WEEKLY_BARS",
    "MIN_KD_BARS",
    "WEEKLY_AMOUNT_MA",
    "DAILY_AMOUNT_MA",
    "MACD_LOOKBACK_DAYS",
]


def _ma(values: list[float], n: int) -> float | None:
    if len(values) < n or n < 1:
        return None
    return sum(values[-n:]) / n


def _above_amount_mas(series: list[float], windows) -> bool | None:
    """当日值是否**同时**站上给定各周期均线；样本不足返回 None 不硬算。"""
    if not series:
        return None
    latest = series[-1]
    results = []
    for n in windows:
        ma = _ma(series, n)
        if ma is None:
            return None
        results.append(latest > ma)
    return all(results)


def _macd_golden_within(bars: list[dict], lookback: int) -> bool | None:
    """近 `lookback` 个交易日内是否出现 DIF 上穿 DEA。样本不足 → None。"""
    if len(bars) < 2:
        return None
    closes = [b["close"] for b in bars]
    for back in range(lookback):
        end = len(closes) - back
        if end < 2:
            break
        today = macd_state(closes[:end])
        yesterday = macd_state(closes[: end - 1])
        if today.get("dif") is None or yesterday.get("dif") is None:
            return None
        if yesterday["dif"] <= yesterday["dea"] and today["dif"] > today["dea"]:
            return True
    return False


def evaluate_stock(
    bars: list[dict], target_date: str, *, current_week_closed: bool | None = None
) -> dict:
    """判定单票。`bars` 为**前复权**日线升序列表，需含 OHLC + vol + amount。

    `current_week_closed`：目标日是否已是其所属 ISO 周的最后一个开放交易日。
    由调用方查交易日历给出（`None` = 未知，保守当作未收周）。用它判信号周完成度，
    比 `trading_days >= 5` 准——假期缩水周只有 4 天但同样是完成周。

    返回 dict：`state` ∈ {ok, insufficient, missing_target_bar}；`weekly_hit` 为周线
    硬门结论；`daily_confirmed` 为日线三条件结论；两者均为 [判断]。
    """
    def _empty(state: str) -> dict:
        return {
            "state": state,
            "weekly_hit": None,
            "daily_confirmed": None,
            "week_end": None,
            "week_complete": None,
            "kd": None,
            "rsi": None,
            "weekly_volume_breakout": None,
            "daily": None,
            "amount": None,
        }

    bars = [b for b in (bars or []) if b.get("trade_date", "") <= target_date]
    if not bars:
        return _empty("insufficient")
    if bars[-1]["trade_date"] != target_date:
        # 停牌 / 该票当日缺采：末根是旧 bar，拿它算 SAR/MACD/成交额等于把陈旧信号
        # 包装成当日候选。单列一类，不并进 insufficient（缺当日 ≠ 历史不够）。
        return _empty("missing_target_bar")

    weekly = aggregate_weekly(bars, target_date)
    if len(weekly) < MIN_WEEKLY_BARS:
        return _empty("insufficient")

    rsi = rsi_state(weekly)
    if rsi["state"] != "ok":
        return _empty("insufficient")

    # KD 金叉允许落在最近 SIGNAL_WEEKS 根内；逐根重算而非只看最后一根
    kd_latest = kd_state(weekly)
    if kd_latest["state"] != "ok":
        return _empty("insufficient")
    signal_kd = None
    signal_week = None
    signal_rsi = None
    signal_is_latest_week = False
    for back in range(SIGNAL_WEEKS):
        end = len(weekly) - back
        if end < MIN_KD_BARS:
            break
        state = kd_state(weekly[:end])
        if state["state"] == "ok" and state["cross_below_threshold"]:
            signal_kd = state
            signal_week = weekly[end - 1]["trade_date"]
            signal_is_latest_week = back == 0
            # 同时算信号周当周的 RSI：K/D 取自信号周而 RSI 取自最新周，同一行里
            # 两个指标不同期，报告读起来自相矛盾、也无法复核。门槛仍用当前 RSI
            # （见下方说明），但两个值都要给出来。
            week_rsi = rsi_state(weekly[:end])
            signal_rsi = week_rsi["rsi"] if week_rsi["state"] == "ok" else None
            break

    weekly_amounts = [w["amount"] for w in weekly]
    weekly_hit = bool(signal_kd is not None and rsi["below_threshold"])

    daily = {
        "sar_flip_to_long": None,
        "sar_trend": None,
        "macd_golden_recent": None,
        "amount_breakout": None,
    }
    sar = sar_state(bars)
    if sar["state"] == "ok":
        daily["sar_flip_to_long"] = sar["flip_to_long"]
        daily["sar_trend"] = sar["trend"]
    daily["macd_golden_recent"] = _macd_golden_within(bars, MACD_LOOKBACK_DAYS)
    daily["amount_breakout"] = _above_amount_mas(
        [b.get("amount") or 0.0 for b in bars], DAILY_AMOUNT_MA
    )
    daily_confirmed = (
        daily["sar_flip_to_long"] is True
        and daily["macd_golden_recent"] is True
        and daily["amount_breakout"] is True
    )

    # 完成度判**信号周**而非最新周：金叉可能落在上一根已完成周，用最新周的完成度
    # 分桶会把稳定信号错扔进「可能回退」。信号在更早的周 → 那周必然已收；信号在
    # 最新周 → 由交易日历给出的 `current_week_closed` 决定（未知则保守当未收）。
    signal_week_complete = (
        bool(current_week_closed) if signal_is_latest_week else True
    )
    last_week = weekly[-1]
    return {
        "state": "ok",
        "weekly_hit": weekly_hit,
        "daily_confirmed": bool(daily_confirmed),
        "week_end": last_week["trade_date"],
        "week_complete": signal_week_complete,
        "signal_week": signal_week,
        "kd": {
            "k": (signal_kd or kd_latest)["k"],
            "d": (signal_kd or kd_latest)["d"],
            "golden_cross": (signal_kd or kd_latest)["golden_cross"],
            "degraded": (signal_kd or kd_latest)["degraded"],
        },
        # `value` = **当前**（最新周）RSI，也是硬门判据；`signal_value` = 信号周当周 RSI。
        # 门槛坚持用当前 RSI 是有意为之：课程要抓的是「此刻仍在超跌区」的票，
        # 若改用信号周 RSI，上周超跌、本周已大幅反弹的票会继续留在池里，与本意相反。
        # 两个值同时给出，避免同一行里 K/D 与 RSI 不同期而无法复核（门2 第3轮）。
        "rsi": {
            "value": rsi["rsi"],
            "below_threshold": rsi["below_threshold"],
            "signal_value": signal_rsi,
        },
        "weekly_volume_breakout": _above_amount_mas(weekly_amounts, WEEKLY_AMOUNT_MA),
        "daily": daily,
        "amount": bars[-1].get("amount"),
        "close": bars[-1].get("close"),
    }
