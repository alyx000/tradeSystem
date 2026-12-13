"""周线聚合与单票条件判定。"""

import datetime as dt

import pytest

from services.monthly_pattern.indicator_watch import aggregate_weekly_bars_as_of
from services.weekly_dip.conditions import evaluate_stock
from services.weekly_dip.weekly import aggregate_weekly


def _daily(n, start="2024-01-01", close_fn=None, amount_fn=None):
    """生成 n 个自然日中的工作日 bar（周末跳过，模拟真实交易日）。"""
    out = []
    day = dt.date.fromisoformat(start)
    i = 0
    while len(out) < n:
        if day.isoweekday() <= 5:
            close = close_fn(i) if close_fn else 10.0 + i * 0.1
            amount = amount_fn(i) if amount_fn else 1e8
            out.append(
                {
                    "trade_date": day.isoformat(),
                    "open": close,
                    "high": close + 0.2,
                    "low": close - 0.2,
                    "close": close,
                    "vol": 1e4,
                    "amount": amount,
                }
            )
            i += 1
        day += dt.timedelta(days=1)
    return out


# ------------------------------------------------------------ 聚合口径对账


def test_weekly_aggregation_matches_monthly_pattern_implementation():
    """OHLC 必须与 `indicator_watch` 那份逐字段一致——两处口径不允许漂移。"""
    bars = _daily(120, close_fn=lambda i: 10 + (i * 7) % 13 - (i % 5))
    mine = aggregate_weekly(bars, "2024-06-28")
    theirs = aggregate_weekly_bars_as_of(bars, "2024-06-28")
    assert len(mine) == len(theirs)
    for a, b in zip(mine, theirs):
        assert a["trade_date"] == b["trade_date"]
        for key in ("open", "high", "low", "close"):
            assert a[key] == pytest.approx(b[key]), f"{a['trade_date']} {key} 口径漂移"


def test_weekly_aggregation_carries_amount_which_upstream_drops():
    bars = _daily(10, amount_fn=lambda i: 1e8 * (i + 1))
    weekly = aggregate_weekly(bars, bars[-1]["trade_date"])
    assert weekly[0]["amount"] == pytest.approx(sum(b["amount"] for b in bars[:5]))


def test_weekly_aggregation_excludes_bars_after_as_of():
    bars = _daily(20)
    weekly = aggregate_weekly(bars, bars[7]["trade_date"])
    assert weekly[-1]["trade_date"] == bars[7]["trade_date"]


def test_weekly_aggregation_includes_unfinished_current_week():
    """课程明确：不用等周五，周二看到金叉就算数。"""
    bars = _daily(12)  # 第 3 周只有 2 天
    weekly = aggregate_weekly(bars, bars[-1]["trade_date"])
    assert weekly[-1]["trading_days"] == 2


# ------------------------------------------------------------ 条件判定


def test_insufficient_weekly_sample_is_not_a_miss():
    """次新股样本不足必须与「形态不满足」分开——不能报成不命中。"""
    bars = _daily(60)
    result = evaluate_stock(bars, bars[-1]["trade_date"])
    assert result["state"] == "insufficient"
    assert result["weekly_hit"] is None


def test_long_uptrend_does_not_hit():
    bars = _daily(270, close_fn=lambda i: 10 + i * 0.2)
    result = evaluate_stock(bars, bars[-1]["trade_date"])
    assert result["state"] == "ok"
    assert result["weekly_hit"] is False
    assert result["rsi"]["below_threshold"] is False


def test_deep_decline_then_small_rebound_hits_weekly_gate():
    """长跌把周 KD/RSI 打到超跌，末周小反弹触发十以下金叉 → 命中周线硬门。"""
    # 反弹斜率 0.30 算出 K=5.60 / D=3.43 / RSI=9.87，与真实立高信号周
    # （K=5.5 / D=4.53）同量级；斜率 0.9 会把 K 顶到 16、RSI 顶到 28，
    # 那是「已经反弹起来」而不是课程要抓的超跌拐点。
    def close_fn(i):
        return 100 - i * 0.35 if i < 265 else 100 - 265 * 0.35 + (i - 264) * 0.30

    bars = _daily(270, close_fn=close_fn)
    result = evaluate_stock(bars, bars[-1]["trade_date"])
    assert result["state"] == "ok"
    assert result["kd"]["golden_cross"] is True
    assert result["kd"]["k"] < 10
    assert result["rsi"]["below_threshold"] is True
    assert result["weekly_hit"] is True


def test_weekly_volume_breakout_is_annotation_not_gate():
    """成交额没突破也必须能命中——立高信号周就是阴线未放量。"""
    bars = _daily(
        270,
        close_fn=lambda i: 100 - i * 0.35 if i < 265 else 100 - 265 * 0.35 + (i - 264) * 0.30,
        amount_fn=lambda i: 1e9 if i < 200 else 1e7,  # 末段持续缩量
    )
    result = evaluate_stock(bars, bars[-1]["trade_date"])
    assert result["weekly_hit"] is True
    assert result["weekly_volume_breakout"] is False


def test_target_date_cutoff_excludes_future_bars():
    bars = _daily(270, close_fn=lambda i: 100 - i * 0.35)
    cutoff = bars[265]["trade_date"]
    result = evaluate_stock(bars, cutoff)
    assert result["week_end"] <= cutoff


def test_daily_layer_reports_each_condition_separately():
    bars = _daily(270, close_fn=lambda i: 100 - i * 0.35)
    result = evaluate_stock(bars, bars[-1]["trade_date"])
    daily = result["daily"]
    assert set(daily) == {
        "sar_flip_to_long",
        "sar_trend",
        "macd_golden_recent",
        "amount_breakout",
    }
    # 单边下跌里 SAR 必然是空头、成交额恒定不可能突破均额线
    assert daily["sar_trend"] == "short"
    assert daily["amount_breakout"] is False
    assert result["daily_confirmed"] is False


def test_daily_confirmed_requires_all_three():
    """三条件同时成立才算确认；缺一即 False。"""
    def close_fn(i):
        return 100 - i * 0.35 if i < 265 else 100 - 265 * 0.35 + (i - 264) * 0.30

    # 只有最后一根放量：恒定放量会让当日值恰等于均额线，`>` 判不通过（恰等于不算）
    bars = _daily(270, close_fn=close_fn, amount_fn=lambda i: 9e8 if i >= 269 else 1e8)
    result = evaluate_stock(bars, bars[-1]["trade_date"])
    daily = result["daily"]
    assert daily["amount_breakout"] is True
    assert result["daily_confirmed"] is (
        daily["sar_flip_to_long"] is True
        and daily["macd_golden_recent"] is True
        and daily["amount_breakout"] is True
    )


def test_empty_bars_is_insufficient_not_crash():
    assert evaluate_stock([], "2026-07-24")["state"] == "insufficient"


def test_lookback_not_crippled_at_the_history_boundary():
    """恰好卡在 48 周门槛的票，回看上一周不得被 RSI 门槛误伤。

    MIN_WEEKLY_BARS(48) 是 RSI 收敛门；KD 12 根即收敛，回看用 MIN_KD_BARS。
    两者混用会让边界历史的票只看得到最新一根周线。
    """
    from services.weekly_dip.conditions import MIN_KD_BARS, MIN_WEEKLY_BARS

    assert MIN_KD_BARS < MIN_WEEKLY_BARS
    # 48 周 ≈ 240 个交易日：恰好过门槛
    bars = _daily(242, close_fn=lambda i: 100 - i * 0.35 if i < 237 else 100 - 237 * 0.35 + (i - 236) * 0.30)
    result = evaluate_stock(bars, bars[-1]["trade_date"])
    assert result["state"] == "ok", "恰好 48 周应判为有效样本"
    assert result["signal_week"] is not None
