"""utils.ma_position 单测：5/144/233 三线位置标注（纯函数）。"""
import pytest

from utils.ma_position import FIB_MA_WINDOWS, ma_position, ma_position_label


def test_default_windows_are_fibonacci():
    assert FIB_MA_WINDOWS == (5, 144, 233)


def test_insufficient_history_all_none():
    pos = ma_position([10.0] * 4)  # 连 ma5 都不足
    assert pos["ma5"] == {"value": None, "above": None}
    assert pos["ma144"]["above"] is None
    assert pos["ma233"]["above"] is None
    assert ma_position_label(pos) == "—"


def test_partial_windows_mixed_label():
    closes = [10.0] * 150  # 够 5/144，不够 233
    closes[-1] = 12.0      # 末值抬高 → 高于两条均线
    pos = ma_position(closes)
    assert pos["ma5"]["above"] is True
    assert pos["ma144"]["above"] is True
    assert pos["ma233"]["above"] is None
    assert ma_position_label(pos) == "5↑ 144↑ 233·"


def test_below_all():
    closes = [10.0] * 240
    closes[-1] = 8.0
    pos = ma_position(closes)
    assert pos["ma5"]["above"] is False
    assert pos["ma144"]["above"] is False
    assert pos["ma233"]["above"] is False
    assert ma_position_label(pos) == "5↓ 144↓ 233↓"


def test_live_price_overrides_eod_close():
    closes = [10.0] * 240
    pos = ma_position(closes, price=11.0)  # 盘中价高于所有均线
    assert all(pos[f"ma{n}"]["above"] is True for n in (5, 144, 233))
    pos_low = ma_position(closes, price=9.0)
    assert all(pos_low[f"ma{n}"]["above"] is False for n in (5, 144, 233))


def test_ma_value_math():
    closes = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
    pos = ma_position(closes)
    assert pos["ma5"]["value"] == pytest.approx(4.0)  # (2+3+4+5+6)/5
    assert pos["ma5"]["above"] is True  # 6 > 4


def test_none_closes_filtered():
    closes = [10.0, None, 10.0, None] + [10.0] * 4
    pos = ma_position(closes)
    assert pos["ma5"]["value"] == pytest.approx(10.0)


def test_empty_input():
    pos = ma_position([])
    assert ma_position_label(pos) == "—"


def test_lookback_windows_cover_longest_ma():
    """取数窗口必须覆盖**最长**均线窗口——阈值从 FIB_MA_WINDOWS 真源反推。

    锁死的是「改小窗口 / 加长均线 → MAxxx 恒样本不足但无人察觉」的静默降级
    （报告里只是多一个 `233·`，不报错、不变红）。硬编码 233 会让「加了 377 窗口」
    这一半的风险漏网，故这里必须用 max(FIB_MA_WINDOWS)。
    2026-07-23 真实校准：交易日/自然日 ≈0.66（340 自然日只得 224 根）。
    """
    from services.board_break import constants as bb
    from services.tail_scan import constants as ts
    from services.trend_leader import constants as tl
    from utils.ma_position import MIN_LOOKBACK_NATURAL_DAYS, TRADING_DAY_RATIO

    longest = max(FIB_MA_WINDOWS)
    for days in (MIN_LOOKBACK_NATURAL_DAYS, ts.MA_POSITION_LOOKBACK_DAYS,
                 tl.MA_POSITION_LOOKBACK_DAYS, bb.LOOKBACK_NATURAL_DAYS):
        assert days * TRADING_DAY_RATIO >= longest, f"{days} 自然日不足以覆盖 MA{longest}"


def test_market_timing_window_covers_20month_ma():
    """market-timing 月线窗口须够 21 个月聚合（20月均线 + 方向判定需要上一期）。"""
    from services.market_timing import constants as mt
    assert mt.MA_STATE_LOOKBACK_DAYS / 30.4 >= 21
