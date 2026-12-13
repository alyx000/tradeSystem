"""通达信口径 KD / RSI / SAR 纯函数测试。

对照方式沿用 `test_board_break_indicators.py` 的做法：测试内用**独立写法**重跑递推
作为 oracle（与实现的循环结构不同），再叠加若干可手工验算的定值场景
（全涨 RSI=100 / 全跌 RSI=0 / 横盘 RSI=50 等）。
"""

import pytest

from utils.tdx_indicators import kd_state, rsi_state, sar_state


def _bars(rows):
    """rows = [(high, low, close), ...] → bar dict 列表（升序，最后一根最新）。"""
    return [
        {
            "trade_date": f"2026-01-{i + 1:02d}",
            "high": float(h),
            "low": float(low),
            "close": float(c),
        }
        for i, (h, low, c) in enumerate(rows)
    ]


def _flat_bars(closes):
    return _bars([(c, c, c) for c in closes])


# ---------------------------------------------------------------- KD


def _oracle_kd(bars, n=9, m1=2, m2=2):
    """独立实现：先整段算 RSV，再分两次做 SMA 递推（实现里是单趟循环）。"""
    highs = [b["high"] for b in bars]
    lows = [b["low"] for b in bars]
    closes = [b["close"] for b in bars]
    rsvs = []
    prev_rsv = 50.0
    for i in range(len(bars)):
        if i < n - 1:
            rsvs.append(None)
            continue
        hh = max(highs[i - n + 1 : i + 1])
        ll = min(lows[i - n + 1 : i + 1])
        if hh == ll:
            rsv = prev_rsv
        else:
            rsv = (closes[i] - ll) / (hh - ll) * 100.0
        prev_rsv = rsv
        rsvs.append(rsv)

    def sma(seq, period, weight):
        out = []
        prev = None
        for x in seq:
            if x is None:
                out.append(None)
                continue
            prev = x if prev is None else (weight * x + (period - weight) * prev) / period
            out.append(prev)
        return out

    ks = sma(rsvs, m1, 1)
    ds = sma(ks, m2, 1)
    return ks, ds


def test_kd_matches_independent_recursion():
    rows = [(10 + i % 5, 8 + i % 3, 9 + (i * 7) % 4) for i in range(40)]
    bars = _bars(rows)
    ks, ds = _oracle_kd(bars)
    state = kd_state(bars)
    assert state["k"] == pytest.approx(ks[-1], rel=1e-9)
    assert state["d"] == pytest.approx(ds[-1], rel=1e-9)
    assert state["prev_k"] == pytest.approx(ks[-2], rel=1e-9)
    assert state["prev_d"] == pytest.approx(ds[-2], rel=1e-9)


def test_kd_monotonic_rise_saturates_high_and_is_bullish():
    state = kd_state(_flat_bars(list(range(1, 41))))
    assert state["k"] == pytest.approx(100.0, abs=1e-6)
    assert state["d"] == pytest.approx(100.0, abs=1e-6)
    assert state["golden_cross"] is False  # 早已在上方，不是本根发生的交叉


def test_kd_monotonic_fall_saturates_low():
    state = kd_state(_flat_bars(list(range(40, 0, -1))))
    assert state["k"] == pytest.approx(0.0, abs=1e-6)
    assert state["d"] == pytest.approx(0.0, abs=1e-6)


def test_kd_golden_cross_below_threshold():
    """长跌把 K/D 砸到 0 附近，再来一根 RSV=10 的小阳 → 金叉且 K<10。"""
    rows = [(c, c, c) for c in range(40, 0, -1)]
    hh = max(r[0] for r in rows[-9:])
    ll = min(r[1] for r in rows[-9:])
    rows.append((hh, ll, ll + 0.10 * (hh - ll)))
    state = kd_state(_bars(rows))
    assert state["golden_cross"] is True
    assert state["k"] < 10.0
    assert state["cross_below_threshold"] is True


def test_kd_equal_values_do_not_count_as_cross():
    """K 恰等于 D 不算金叉——与 ma_alignment「恰等于不算排列」同口径。"""
    state = kd_state(_flat_bars([10.0] * 40))
    assert state["k"] == pytest.approx(state["d"])
    assert state["golden_cross"] is False


def test_kd_flat_window_carries_previous_rsv_and_flags_degraded():
    state = kd_state(_flat_bars([10.0] * 40))
    assert state["k"] == pytest.approx(50.0)  # 首根中性 50 一路沿用
    assert state["degraded"] is True


def test_kd_insufficient_sample_returns_none_not_guess():
    state = kd_state(_flat_bars([1, 2, 3, 4, 5]))
    assert state["state"] == "insufficient"
    assert state["k"] is None and state["d"] is None
    assert state["golden_cross"] is None


# ---------------------------------------------------------------- RSI


def _oracle_rsi(closes, n=7):
    gains, losses = [], []
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0.0))
        losses.append(abs(diff))
    if not gains:
        return None
    up = gains[0]
    down = losses[0]
    for i in range(1, len(gains)):
        up = (gains[i] + (n - 1) * up) / n
        down = (losses[i] + (n - 1) * down) / n
    return 50.0 if down == 0 else up / down * 100.0


def test_rsi_matches_independent_recursion():
    closes = [10 + (i * 13) % 7 - (i % 3) for i in range(40)]
    state = rsi_state(_flat_bars(closes))
    assert state["rsi"] == pytest.approx(_oracle_rsi(closes), rel=1e-9)


def test_rsi_all_up_is_100():
    state = rsi_state(_flat_bars(list(range(1, 41))))
    assert state["rsi"] == pytest.approx(100.0)


def test_rsi_all_down_is_zero():
    state = rsi_state(_flat_bars(list(range(40, 0, -1))))
    assert state["rsi"] == pytest.approx(0.0)


def test_rsi_flat_is_neutral_50():
    state = rsi_state(_flat_bars([10.0] * 40))
    assert state["rsi"] == pytest.approx(50.0)
    assert state["degraded"] is True


def test_rsi_below_threshold_flag():
    state = rsi_state(_flat_bars(list(range(40, 0, -1))), threshold=20.0)
    assert state["below_threshold"] is True


def test_rsi_insufficient_sample_returns_none():
    state = rsi_state(_flat_bars([1, 2, 3]))
    assert state["state"] == "insufficient"
    assert state["rsi"] is None
    assert state["below_threshold"] is None


# ---------------------------------------------------------------- SAR


def test_sar_uptrend_stays_long_and_below_price():
    bars = _bars([(100 + i * 2, 98 + i * 2, 99 + i * 2) for i in range(60)])
    state = sar_state(bars)
    assert state["trend"] == "long"
    assert state["sar"] < bars[-1]["low"]
    assert state["flip_to_long"] is False  # 早就是多头，不是本根翻的


def test_sar_flips_to_short_after_trend_break():
    rows = [(100 + i * 2, 98 + i * 2, 99 + i * 2) for i in range(40)]
    rows += [(178 - i * 6, 176 - i * 6, 177 - i * 6) for i in range(12)]
    state = sar_state(_bars(rows))
    assert state["trend"] == "short"
    assert state["sar"] > _bars(rows)[-1]["high"]


def test_sar_flip_to_long_is_detected_on_the_turn_bar():
    rows = [(200 - i * 4, 198 - i * 4, 199 - i * 4) for i in range(40)]
    rows += [(60 + i * 5, 58 + i * 5, 59 + i * 5) for i in range(6)]
    bars = _bars(rows)
    flips = [
        i
        for i in range(41, len(bars) + 1)
        if sar_state(bars[:i])["flip_to_long"] is True
    ]
    assert len(flips) == 1, "翻多只应在拐点那一根报一次，不能连报"


def test_sar_insufficient_sample_returns_none():
    state = sar_state(_bars([(10, 9, 9.5)] * 5))
    assert state["state"] == "insufficient"
    assert state["sar"] is None
    assert state["flip_to_long"] is None
