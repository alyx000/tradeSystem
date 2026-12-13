"""通达信口径的 KD / RSI / SAR 纯函数（周线抄底扫描用）。

出处：鞠磊技术课程「周线抄底」——周线看 KD(9,2,2) 十以下金叉 + RSI(7) 20 以下，
日线看 SAR 翻红确认。参数即课程指定值，改参数等于改口径。

**为什么不用通用公式**：通达信的 KDJ / RSI 都走 `SMA(X, N, M)` 加权递推
（`Y = (M*X + (N-M)*Y_prev) / N`），不是简单均线；用简单均线算出来的值与看盘软件
对不上，用户拿报告去软件核对就会怀疑系统。RSI 的 `SMA(X, N, 1)` 恰好等价于
Wilder 平滑，KD 的 `SMA(X, 2, 1)` 则是 0.5 权重的快速递推。

**warmup**：三个指标都是路径依赖的递推，首值靠自然初始化（首个有效值），
与软件「从上市首日算起」有初值差。KD 每根衰减 0.5，60 根后差异 < 1e-18；
RSI(7) 每根衰减 6/7，60 根后 < 1e-4；SAR 靠翻转重置，实测 100 根内足够收敛。
调用方须自行保证喂够窗口——本模块只保证「样本不足时返回 None 而不硬算」。
"""

MA_KD_N = 9
MA_KD_M1 = 2
MA_KD_M2 = 2
KD_CROSS_THRESHOLD = 10.0

RSI_N = 7
RSI_THRESHOLD = 20.0

SAR_INIT_BARS = 10
SAR_STEP = 0.02
SAR_MAX_AF = 0.2

_NEUTRAL_RSV = 50.0

__all__ = [
    "kd_state",
    "rsi_state",
    "sar_state",
    "MA_KD_N",
    "MA_KD_M1",
    "MA_KD_M2",
    "KD_CROSS_THRESHOLD",
    "RSI_N",
    "RSI_THRESHOLD",
    "SAR_INIT_BARS",
    "SAR_STEP",
    "SAR_MAX_AF",
]


def _finite(value):
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num != num or num in (float("inf"), float("-inf")):
        return None
    return num


def _series(bars, keys):
    """抽取指定字段列；任一根任一字段非有限 → 返回 None（整段判为不可用）。"""
    out = {key: [] for key in keys}
    for bar in bars or []:
        for key in keys:
            value = _finite(bar.get(key) if isinstance(bar, dict) else getattr(bar, key, None))
            if value is None:
                return None
            out[key].append(value)
    return out


def _tdx_sma(value, prev, period, weight):
    """通达信 SMA(X, N, M) = (M*X + (N-M)*Y_prev) / N；首值取 X 本身。"""
    if prev is None:
        return value
    return (weight * value + (period - weight) * prev) / period


# ------------------------------------------------------------------ KD


def kd_state(bars, n=MA_KD_N, m1=MA_KD_M1, m2=MA_KD_M2, threshold=KD_CROSS_THRESHOLD):
    """慢速 KD(9,2,2) 当前状态。

    bars 需含 `high` / `low` / `close`，按 trade_date **升序**，最后一根=最新。

    - `golden_cross`：**本根**发生的金叉（前一根 K<=D 且本根 K>D）。K 恰等于 D 不算，
      与 `pattern.ma_alignment`「恰等于不算排列」同口径——否则横盘序列会天天报金叉。
    - `cross_below_threshold`：金叉且 K < `threshold`（课程要求「十以下金叉」）。
    - `degraded`：窗口内 HHV==LLV（横盘/停牌/一字板）导致 RSV 分母为 0，此时沿用
      前一根 RSV（首根用中性 50）。不取 0 是因为一字涨停板的分母也为 0，判成
      「超卖」会把最强的票标成最弱。
    """
    insufficient = {
        "state": "insufficient",
        "k": None,
        "d": None,
        "prev_k": None,
        "prev_d": None,
        "golden_cross": None,
        "cross_below_threshold": None,
        "degraded": None,
    }
    if n < 1 or m1 < 1 or m2 < 1:
        raise ValueError("kd_state: n / m1 / m2 必须为正整数")

    series = _series(bars, ("high", "low", "close"))
    # 需要 n 根出首个 RSV，再多 1 根才有 prev_k/prev_d 可判「本根金叉」
    if series is None or len(series["close"]) < n + 1:
        return insufficient

    highs, lows, closes = series["high"], series["low"], series["close"]
    prev_rsv = _NEUTRAL_RSV
    degraded = False
    k = d = None
    prev_k = prev_d = None

    for i in range(n - 1, len(closes)):
        window_high = max(highs[i - n + 1 : i + 1])
        window_low = min(lows[i - n + 1 : i + 1])
        if window_high == window_low:
            rsv = prev_rsv
            degraded = True
        else:
            rsv = (closes[i] - window_low) / (window_high - window_low) * 100.0
        prev_rsv = rsv
        prev_k, prev_d = k, d
        k = _tdx_sma(rsv, k, m1, 1)
        d = _tdx_sma(k, d, m2, 1)

    golden_cross = bool(prev_k is not None and prev_k <= prev_d and k > d)
    return {
        "state": "ok",
        "k": k,
        "d": d,
        "prev_k": prev_k,
        "prev_d": prev_d,
        "golden_cross": golden_cross,
        "cross_below_threshold": bool(golden_cross and k < threshold),
        "degraded": degraded,
    }


# ----------------------------------------------------------------- RSI


def rsi_state(bars, n=RSI_N, threshold=RSI_THRESHOLD):
    """RSI(7) 当前状态（通达信 `SMA(X, N, 1)`，等价 Wilder 平滑）。

    课程把 RSI 三个参数都设成 7，三条线重合成一条——故只算一条 RSI(7)。

    - `degraded`：窗口内绝对涨跌幅平滑值为 0（完全横盘/长期停牌），此时返回中性 50
      而非 0 或 100——分子分母同为 0 时任何方向性结论都是编的。
    """
    insufficient = {
        "state": "insufficient",
        "rsi": None,
        "below_threshold": None,
        "degraded": None,
    }
    if n < 1:
        raise ValueError("rsi_state: n 必须为正整数")

    series = _series(bars, ("close",))
    if series is None or len(series["close"]) < n + 1:
        return insufficient

    closes = series["close"]
    up = down = None
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        up = _tdx_sma(max(diff, 0.0), up, n, 1)
        down = _tdx_sma(abs(diff), down, n, 1)

    degraded = down == 0
    rsi = 50.0 if degraded else up / down * 100.0
    return {
        "state": "ok",
        "rsi": rsi,
        "below_threshold": rsi < threshold,
        "degraded": degraded,
    }


# ----------------------------------------------------------------- SAR


def sar_state(bars, init_bars=SAR_INIT_BARS, step=SAR_STEP, max_af=SAR_MAX_AF):
    """抛物线 SAR 当前状态（通达信默认 SAR(10, 2, 20)）。

    bars 需含 `high` / `low`，按 trade_date **升序**。

    - 初始方向取前 `init_bars` 根的首尾收盘比较，起始 SAR 取该段的极值。初值口径与
      软件「从上市首日起算」有差，但 SAR 每次翻转都会重置，喂够 100 根即收敛。
    - `flip_to_long`：**本根**由空翻多（即课程说的「SAR 出红点的那一天」）。
      持续多头不算——只在拐点那一根为 True，避免整段上涨天天报「翻红」。
    """
    insufficient = {
        "state": "insufficient",
        "sar": None,
        "trend": None,
        "flip_to_long": None,
        "flip_to_short": None,
    }
    if init_bars < 2 or step <= 0 or max_af <= 0:
        raise ValueError("sar_state: init_bars / step / max_af 参数非法")

    series = _series(bars, ("high", "low", "close"))
    if series is None or len(series["close"]) < init_bars + 1:
        return insufficient

    highs, lows, closes = series["high"], series["low"], series["close"]
    long_trend = closes[init_bars - 1] > closes[0]
    if long_trend:
        sar = min(lows[:init_bars])
        ep = max(highs[:init_bars])
    else:
        sar = max(highs[:init_bars])
        ep = min(lows[:init_bars])
    af = step
    flipped_to_long = False
    flipped_to_short = False

    for i in range(init_bars, len(closes)):
        flipped_to_long = flipped_to_short = False
        next_sar = sar + af * (ep - sar)
        if long_trend:
            # SAR 不得高于前两根的最低价，否则会在正常回踩里被打掉
            next_sar = min(next_sar, lows[i - 1], lows[i - 2])
            if lows[i] < next_sar:
                long_trend = False
                flipped_to_short = True
                sar = ep
                ep = lows[i]
                af = step
            else:
                if highs[i] > ep:
                    ep = highs[i]
                    af = min(af + step, max_af)
                sar = next_sar
        else:
            next_sar = max(next_sar, highs[i - 1], highs[i - 2])
            if highs[i] > next_sar:
                long_trend = True
                flipped_to_long = True
                sar = ep
                ep = highs[i]
                af = step
            else:
                if lows[i] < ep:
                    ep = lows[i]
                    af = min(af + step, max_af)
                sar = next_sar

    return {
        "state": "ok",
        "sar": sar,
        "trend": "long" if long_trend else "short",
        "flip_to_long": flipped_to_long,
        "flip_to_short": flipped_to_short,
    }
