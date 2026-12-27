"""独立形态观察的原版回归。"""
import pytest

from services.trade_dashboard import patterns as C
from services.trade_dashboard.patterns import (
    is_bullish_ma_alignment, is_volume_above_ma5, has_min_turnover,
    passes_entry_filter, is_string_yang_breakout, is_double_bottom_breakout, _find_pit,
)


def _bars(closes, vols=None, opens=None, pcts=None, amounts=None) -> list[dict]:
    """从序列造升序 bar。vols/opens/pcts/amounts 不给则用默认（open=close、vol=1000、pct=0、amount=close*vol）。"""
    n = len(closes)
    vols = vols or [1000.0] * n
    opens = opens or list(closes)
    pcts = pcts or [0.0] * n
    out = []
    for i in range(n):
        c = closes[i]
        out.append({
            "trade_date": f"2026-06-{i + 1:02d}",
            "open": opens[i], "high": max(opens[i], c), "low": min(opens[i], c),
            "close": c, "pre_close": closes[i - 1] if i > 0 else c,
            "vol": vols[i],
            "amount": amounts[i] if amounts else (c or 0) * vols[i],
            "pct_chg": pcts[i],
        })
    return out


_BULL_CLOSES = [round(10.0 + i * 0.1, 4) for i in range(20)]


def _bull_bars(vols=None, amounts=None):
    return _bars(_BULL_CLOSES, vols=vols, amounts=amounts)


def test_bullish_alignment_true_when_rising():
    matched, detail = is_bullish_ma_alignment(_bull_bars())
    assert matched is True
    assert detail["ma5"] > detail["ma10"] > detail["ma20"]


def test_bullish_alignment_false_when_flat():
    # 全平 → MA5==MA10==MA20，非严格多头排列
    matched, _ = is_bullish_ma_alignment(_bars([10.0] * 20))
    assert matched is False


def test_bullish_alignment_false_when_declining():
    matched, _ = is_bullish_ma_alignment(_bars([round(12.0 - i * 0.1, 4) for i in range(20)]))
    assert matched is False


def test_bullish_alignment_insufficient_below_20():
    matched, detail = is_bullish_ma_alignment(_bars([10.0] * 19))
    assert matched is False and detail["insufficient_history"] is True


def test_volume_above_ma5_true():
    bars = _bars([10.0] * 5, vols=[1000, 1000, 1000, 1000, 2000])  # ma5_vol=1200, today 2000
    matched, detail = is_volume_above_ma5(bars)
    assert matched is True
    assert detail["vol"] == 2000 and detail["ma5_vol"] == pytest.approx(1200)


def test_volume_above_ma5_false_when_at_or_below():
    bars = _bars([10.0] * 5, vols=[1000, 1000, 1000, 1000, 1000])  # today==ma5_vol
    matched, _ = is_volume_above_ma5(bars)
    assert matched is False


def test_volume_above_ma5_insufficient():
    matched, detail = is_volume_above_ma5(_bars([10.0] * 4))
    assert matched is False and detail["insufficient_history"] is True


def test_has_min_turnover_true_above_5yi():
    matched, detail = has_min_turnover(_bars([10.0], amounts=[600_000.0]))  # 6 亿
    assert matched is True and detail["amount_yi"] == pytest.approx(6.0)


def test_has_min_turnover_boundary_exactly_5yi():
    matched, _ = has_min_turnover(_bars([10.0], amounts=[500_000.0]))  # 恰 5 亿
    assert matched is True  # 5.0 >= 5.0 边界纳入


def test_has_min_turnover_false_below_5yi():
    matched, detail = has_min_turnover(_bars([10.0], amounts=[300_000.0]))  # 3 亿
    assert matched is False and detail["amount_yi"] == pytest.approx(3.0)


def test_has_min_turnover_insufficient_when_amount_none():
    bars = _bars([10.0])
    bars[-1]["amount"] = None
    matched, detail = has_min_turnover(bars)
    assert matched is False and detail["insufficient_history"] is True


def test_has_min_turnover_threshold_default_matches_constant():
    # 默认门槛即 constants.ENTRY_MIN_TURNOVER_YI；千元口径下 5 亿 = 5*1e5 千元
    amt_qianyuan = C.ENTRY_MIN_TURNOVER_YI * 1e5
    matched, _ = has_min_turnover(_bars([10.0], amounts=[amt_qianyuan - 1]))
    assert matched is False


def test_entry_filter_true_canonical_bull():
    bars = _bull_bars(vols=[1000] * 19 + [2000], amounts=[1e8] * 19 + [600_000.0])
    matched, detail = passes_entry_filter(bars)
    assert matched is True
    assert detail["above_ma5"] is True
    assert detail["not_overheat"] is True
    assert detail["bullish_alignment"] is True
    assert detail["volume_above_ma5"] is True
    assert detail["turnover_ok"] is True


def test_entry_filter_false_when_alignment_breaks():
    bars = _bars([round(12.0 - i * 0.1, 4) for i in range(20)],
                 vols=[1000] * 19 + [2000], amounts=[1e8] * 19 + [600_000.0])
    matched, detail = passes_entry_filter(bars)
    assert matched is False and detail["bullish_alignment"] is False


def test_entry_filter_false_when_volume_below_ma5():
    bars = _bull_bars(vols=[1000] * 20, amounts=[1e8] * 19 + [600_000.0])  # today vol==ma5
    matched, detail = passes_entry_filter(bars)
    assert matched is False and detail["volume_above_ma5"] is False


def test_entry_filter_false_when_turnover_below_5yi():
    bars = _bull_bars(vols=[1000] * 19 + [2000], amounts=[1e8] * 19 + [300_000.0])
    matched, detail = passes_entry_filter(bars)
    assert matched is False and detail["turnover_ok"] is False


def test_entry_filter_false_when_overheat():
    # 今日大幅拉升远离 MA5（乖离≥8%）→ 追尖头被拦
    closes = _BULL_CLOSES[:-1] + [round(_BULL_CLOSES[-2] * 1.15, 4)]
    bars = _bars(closes, vols=[1000] * 19 + [2000], amounts=[1e8] * 19 + [600_000.0])
    matched, detail = passes_entry_filter(bars)
    assert matched is False and detail["not_overheat"] is False


def test_entry_filter_insufficient_below_20():
    matched, detail = passes_entry_filter(_bars([10.0] * 19))
    assert matched is False and detail["insufficient_history"] is True


def test_entry_filter_ma5_zero_returns_insufficient_not_crash():
    """脏数据 ma5==0（_ma5_deviation 返回 None）→ 安全降级 insufficient，不得抛 TypeError。
    构造：前 15 根 -10，末 5 根 [-2,-1,0,1,2]→ma5=0 且 0>MA10(-5)>MA20(-7.5) 多头成立。"""
    closes = [-10.0] * 15 + [-2.0, -1.0, 0.0, 1.0, 2.0]
    matched, detail = passes_entry_filter(_bars(closes))
    assert matched is False and detail["insufficient_history"] is True


def _string_yang_bars(run=(9.9, 10.1, 10.3, 10.5), run_pcts=(2.06, 2.02, 1.98, 1.94),
                      pit=True, uptrend=True):
    """造 64 根 bar 供串阳出坑测试（需 ≥STRING_YANG_TREND_MA=60 根算 MA60 趋势门）。
    44 根趋势前缀决定 close vs MA60：uptrend=升(5→10.85)、否则降(16→11.15)；
    之后 16 根平台→坑（pit=False 时整段低位无坑）+ 4 根小阳串(run)。串阳起点 idx60。
    R3 坑窗口=末 STRING_YANG_PIT_LOOKBACK(20) 根=idx44-63（恰好平台+串阳，趋势前缀不入窗）；
    坑沿=平台高 11.0(idx44-51)、坑底=9.4(idx59)，坑深 14.5%（> MIN_PIT_DEPTH 12%）。"""
    if uptrend:
        prefix = [round(5.0 + i * (10.85 - 5.0) / 43, 4) for i in range(44)]
    else:
        prefix = [round(16.0 - i * (16.0 - 11.15) / 43, 4) for i in range(44)]
    plat = ([11.0] * 8 + [10.8, 10.6, 10.4, 10.2, 10.0, 9.8, 9.6, 9.4]) if pit else [9.9] * 16
    closes = prefix + plat + list(run)        # 64 根
    opens = list(closes)
    pcts = [0.0] * len(closes)
    base = len(prefix) + len(plat)            # =60，串阳起点
    for k, p in enumerate(run_pcts):
        j = base + k
        opens[j] = closes[j] - 0.15
        pcts[j] = p
    return _bars(closes, opens=opens, pcts=pcts)


def test_string_yang_breakout_true_with_pit():
    matched, d = is_string_yang_breakout(_string_yang_bars())   # 默认 uptrend
    assert matched is True
    assert d["run_len"] >= 4 and d["has_pit"] is True
    assert d["pit_depth"] >= 0.08
    assert d["filled"] is True and d["fill"] >= 0.5   # 小阳已填回坑的过半 → 真出坑（下限）
    assert d["not_chasing"] is True                   # 今收未高出坑沿过多 → 非追高（上限）
    assert d["uptrend"] is True                       # 且整体在 MA60 之上 → 真上升途中


def test_string_yang_breakout_false_when_downtrend_below_ma60():
    """方案 B 趋势门：坑/填坑/串阳全成立，但 close 低于 MA60（下跌途中反弹，苏文/宝泰隆型）→ 拒。"""
    matched, d = is_string_yang_breakout(_string_yang_bars(uptrend=False))
    assert matched is False
    assert d["has_pit"] is True and d["filled"] is True   # 几何都像……
    assert d["uptrend"] is False                          # ……但整体在跌 → 趋势门挡掉


def test_string_yang_breakout_false_when_feeble_bounce_not_filling_pit():
    """多氟多 2026-06-10 型：暴跌后贴底 4 小阳只微升、填坑 <50% → 仍在坑里，非出坑（uptrend 下隔离 fill 维度）。"""
    matched, d = is_string_yang_breakout(
        _string_yang_bars(run=(9.75, 9.85, 9.95, 10.05), run_pcts=(1.0, 1.0, 1.0, 1.0)))
    assert matched is False
    assert d["has_pit"] is True and d["uptrend"] is True   # 坑在、趋势也向上……
    assert d["filled"] is False and d["fill"] < 0.5        # ……但没填回坑 → 拒


def test_string_yang_breakout_insufficient_when_pit_close_missing():
    """坑窗口内 close 缺失 → fail-closed insufficient（防漏掉的恰是平台高点、fill 被虚抬绕过）。"""
    bars = _string_yang_bars()           # 正常会 matched
    bars[46]["close"] = None             # 抹掉坑窗口(idx44-63)内一根坑沿(平台高 11.0)的 close
    matched, d = is_string_yang_breakout(bars)
    assert matched is False and d["insufficient_history"] is True


def test_string_yang_breakout_insufficient_when_pit_close_non_finite():
    """坑窗口内 close 为 NaN/inf/非正同样 fail-closed（NaN 绕过 None/≤0 守卫）。"""
    import math as _m
    for bad in (_m.nan, _m.inf, -_m.inf, 0.0, -1.0):
        bars = _string_yang_bars()
        bars[46]["close"] = bad          # 坑窗口(idx44-63)内坑沿(平台高)位
        matched, d = is_string_yang_breakout(bars)
        assert matched is False and d["insufficient_history"] is True, f"bad={bad}"


def test_string_yang_breakout_run_breaks_on_non_finite_intermediate_candle():
    """串阳中间一根蜡烛 close 非有限(inf) → 计数中断、不混入。"""
    import math as _m
    bars = _string_yang_bars()
    bars[61]["close"] = _m.inf       # 串阳内部蜡烛(idx60-63)close=inf（open 仍有限，旧 None 守卫拦不住）
    matched, d = is_string_yang_breakout(bars)
    assert matched is False and d["run_len"] < 4


def test_string_yang_breakout_false_when_no_pit():
    matched, d = is_string_yang_breakout(_string_yang_bars(pit=False))
    assert matched is False and d["has_pit"] is False


def test_string_yang_breakout_false_when_run_too_short():
    # 末根改成大阳（涨幅>5%）打断「小阳」串 → 连续小阳 < MIN_COUNT
    matched, d = is_string_yang_breakout(_string_yang_bars(run_pcts=(2.0, 2.0, 2.0, 6.0)))
    assert matched is False and d["run_len"] < 4


def test_string_yang_breakout_insufficient_history():
    matched, d = is_string_yang_breakout(_bars([10.0] * 10))
    assert matched is False and d["insufficient_history"] is True


def test_string_yang_breakout_insufficient_when_below_trend_ma_window():
    """不足 STRING_YANG_TREND_MA(60) 根 → 算不出 MA60 → fail-closed insufficient（宁可不报）。"""
    # 40 根(<60)：坑/填坑/串阳都成立，但无法确认趋势
    closes = ([10.4] * 20 + [11.0] * 8 + [10.8, 10.6, 10.4, 10.2, 10.0, 9.9, 9.8, 9.7]
              + [9.9, 10.1, 10.3, 10.5])
    opens = list(closes)
    pcts = [0.0] * len(closes)
    for k, p in enumerate((2.0, 2.0, 2.0, 2.0)):
        j = len(closes) - 4 + k
        opens[j] = closes[j] - 0.15
        pcts[j] = p
    matched, d = is_string_yang_breakout(_bars(closes, opens=opens, pcts=pcts))
    assert matched is False and d["insufficient_history"] is True


def test_string_yang_breakout_false_when_chasing_above_rim():
    """德方纳米 2026-04 型（R3 别追高上限）：坑/填坑/串阳/趋势全成立，但今收已升破坑沿 +5% 以上
    （坑早填平还涨过头）→ not_chasing 拒。4 根小阳从坑底(9.7)爬到 11.65 > 坑沿 11.0×1.05=11.55。"""
    matched, d = is_string_yang_breakout(
        _string_yang_bars(run=(10.16, 10.63, 11.13, 11.65), run_pcts=(4.7, 4.6, 4.7, 4.7)))
    assert matched is False
    assert d["has_pit"] is True and d["filled"] is True and d["uptrend"] is True  # 下限/坑/趋势都过……
    assert d["not_chasing"] is False                                              # ……但已追高 → 拒
    assert d["fill"] > 1.0 and d["rim"] == pytest.approx(11.0)


def test_find_pit_picks_deepest_drawdown():
    """_find_pit 取窗口内最深「峰→谷」回撤：有浅坑+深坑时选深坑（坑沿=深坑前的峰）。"""
    # 10 →12(峰)→11(浅坑8.3%)→13(更高峰)→9(深坑30.8%)→11
    assert _find_pit([10, 12, 11, 13, 9, 11]) == (13, 9)
    # 单调升 → 无回撤 → rim==bottom（坑深 0，调用方按门槛拒）
    rim, bottom = _find_pit([10, 11, 12, 13])
    assert rim == bottom == 10
    # 单调降 → 峰在首根，谷在末根
    assert _find_pit([13, 12, 11, 10]) == (13, 10)


def test_string_yang_breakout_insufficient_when_trend_ma_non_finite():
    """趋势窗口较早的 close（pit_closes 之外）为 NaN/inf → ma() 不拦、trend_ma 变非有限 →
    fail-closed insufficient。"""
    import math as _m
    for bad in (_m.nan, _m.inf, -_m.inf):
        bars = _string_yang_bars()       # 正常会 matched
        bars[10]["close"] = bad          # idx10 在 MA60 窗口内、pit 窗口(idx44-63)外
        matched, d = is_string_yang_breakout(bars)
        assert matched is False and d["insufficient_history"] is True, f"bad={bad}"


def _double_bottom_bars(today_close=11.5, today_vol=2500.0):
    # 40 根 W 形：leg1↓→底1(10.0,idx10)→中峰(颈线11.3,idx14)→底2(10.05,idx20)→缓升→今日突破。
    # 颈线 11.3 → 反弹(11.3-10.0)/10.0=13% ≥ MIN_REBOUND 10%（留余量）；今量 2500=2.5× ≥ VOL_RATIO 2.0×。
    leg1 = [round(12.0 - i * 0.2, 4) for i in range(11)]          # idx0-10: 12.0→10.0
    mid = [10.2, 10.6, 11.0, 11.3, 11.0]                          # idx11-15: 中峰 11.3(idx14)=颈线
    leg2 = [10.6, 10.4, 10.2, 10.1, 10.05]                        # idx16-20: 底2 10.05
    recov = [round(10.2 + i * 0.04, 4) for i in range(18)]        # idx21-38: 10.2→~10.88, 均 < 颈线
    closes = leg1 + mid + leg2 + recov + [today_close]            # 40 根
    vols = [1000.0] * 39 + [today_vol]
    return _bars(closes, vols=vols)


def test_double_bottom_breakout_true():
    matched, d = is_double_bottom_breakout(_double_bottom_bars())
    assert matched is True
    assert d["similar_bottoms"] is True and d["broke"] is True and d["vol_expand"] is True


def test_double_bottom_breakout_false_when_no_volume():
    matched, d = is_double_bottom_breakout(_double_bottom_bars(today_vol=1000.0))
    assert matched is False and d["vol_expand"] is False


def test_double_bottom_breakout_false_when_no_breakout():
    # 今日收盘仍低于颈线 → 未突破
    matched, d = is_double_bottom_breakout(_double_bottom_bars(today_close=10.5))
    assert matched is False and d["broke"] is False


def test_double_bottom_breakout_only_first_cross_not_repeat():
    """首次上穿去重：若昨日 close 已在颈线上，今日不再命中（防突破后逐日重复刷屏）。"""
    bars = _double_bottom_bars()   # today_close=11.5 破颈线 11.3
    bars[-2]["close"] = 11.4   # 昨日已收在颈线(11.3)之上 → 今日非首次上穿
    matched, d = is_double_bottom_breakout(bars)
    assert matched is False and d["broke"] is False


def test_double_bottom_breakout_false_when_earlier_post_bottom_cross():
    """强化首次上穿：第二底后曾收上颈线、又回落、今日再上穿 → 非首次，不命中。"""
    bars = _double_bottom_bars()   # today_close=11.5 破颈线 11.3
    bars[30]["close"] = 11.4   # 第二底(idx20)之后、早于今日就已收上颈线(11.3)
    matched, d = is_double_bottom_breakout(bars)
    assert matched is False and d["broke"] is False


def test_double_bottom_breakout_vol_baseline_excludes_breakout_day():
    """放量基线剔除突破日：今日量恰为突破日前 5 日均量的 2.0×（收紧后阈值）→ 应达标（不被自身稀释）。"""
    # 突破日前 5 根(idx34-38)量均为 1000 → 基线 1000；今日量恰 2000 = 2.0×
    pass_bars = _double_bottom_bars(today_close=11.5, today_vol=2000.0)
    ok, d = is_double_bottom_breakout(pass_bars)
    assert ok is True and d["vol_expand"] is True
    # 略低于 2.0× → 不达标
    fail_bars = _double_bottom_bars(today_close=11.5, today_vol=1999.0)
    ok2, d2 = is_double_bottom_breakout(fail_bars)
    assert ok2 is False and d2["vol_expand"] is False


def test_double_bottom_breakout_false_for_low_sideways_range():
    """W 形结构约束：低位窄幅横盘（两相近低点 + 区间小高点，反弹不足）
    即便今日略上穿+放量，也不算双底。"""
    # 40 根窄幅震荡 10.0~10.3（颈线较底反弹 < 5%），今日 10.35 略上穿 + 放量
    closes = [10.0, 10.2, 10.05, 10.25, 10.1] * 7 + [10.0, 10.3, 10.05, 10.3, 10.35]
    vols = [1000.0] * 39 + [2000.0]
    matched, d = is_double_bottom_breakout(_bars(closes, vols=vols))
    assert matched is False
    assert d["has_w_shape"] is False and d["rebound"] < 0.05


def test_double_bottom_breakout_insufficient_history():
    matched, d = is_double_bottom_breakout(_bars([10.0] * 30))
    assert matched is False and d["insufficient_history"] is True
