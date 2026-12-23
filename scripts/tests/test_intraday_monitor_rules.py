from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from services.intraday_monitor.guards import (
    is_close_finalization_window,
    is_intraday_session,
)
from services.intraday_monitor.rules import (
    SIX_OPEN_DECEMBER,
    BABI_TOUCH_MA250_20261208_14,
    GRINM_MATERIALS_NEAR_MA30_20261208_10,
    STAR50_DESCENDING_CLOSE_20261209_11,
    ANJING_TOUCH_WEEKLY_MA5_20261214_20270313,
    ANJING_TOUCH_MONTHLY_MA5_20261214_20270313,
    LIGAO_TOUCH_MA120_20261215_17,
    LIGAO_TOUCH_MA10_20261217_23,
    NORTHERN_RARE_BELOW_MA10_20261223,
    YANDONG_TOUCH_MA10_20261217_23,
    JUNTING_TOUCH_MA5_20261215_21,
    STAR50_BELOW_MA60_20261130,
    NANJIGUANG_BELOW_MA5_20261130_1204,
    BANK_BELOW_DAILY_MA20_20261130_1202,
    GRINM_MATERIALS_BELOW_MA5,
    SHANGHAI_BREADTH_DIVERGENCE,
    CHANGCHUN_GAS_NEAR_MA20_20260914_22,
    CHANGCHUN_GAS_RECLAIM_MA5_20260914_22,
    DAJIN_HEAVY_BREAKOUT_35_95_20260912_18,
    DAJIN_HEAVY_BREAKOUT_41_96_20260917_28,
    DEFAULT_RULES,
    FULONGMA_BREAKOUT_14_36_20260916_24,
    SHUANGXING_MATERIALS_BREAKOUT_12_98_20260917_1016,
    SUNWODA_BREAKOUT_19_94_20260917_28,
    FEILONG_BREAKOUT_57_16_20260917_1008,
    FEILONG_RECLAIM_MA5_20260921_23,
    KEXIANG_BELOW_108_30_20260922_1008,
    YOUYAN_SILICON_BREAKOUT_57_96_20260922_1008,
    NANHUA_BIO_BOARD_BREAK_20260923,
    ZHONGCAI_TECH_BELOW_59_00_20260924_29,
    ROCKCHIP_BELOW_203_90_20260929_1008,
    ROCKCHIP_ABOVE_219_02_20260929_1008,
    XIANDAO_BREAKOUT_49_72_20260929_1008,
    SGMICRO_BREAKOUT_103_41_20261009_22,
    SSE_COMPOSITE_BREAKOUT_3870_20261012_20,
    SSE_COMPOSITE_BREAKOUT_3930_20261012_20,
    CHINEXT_BREAKOUT_3140_20261012_20,
    STAR200_BREAKOUT_1400_20261012_20,
    CSI1000_BREAKOUT_7340_20261012_20,
    FANGSHENG_REACH_11_11_20261013_21,
    YILI_BELOW_27_31_20261013_26,
    XUANJI_BREAKOUT_3_76_20261014_16,
    GRINM_MATERIALS_BELOW_42_40_20261014_16,
    GRINM_MATERIALS_NEAR_MA20_20261125_1201,
    XIANGYANG_BEARING_BREAKOUT_11_97_20261014_22,
    YILI_BELOW_27_31_20261027_1109,
    FANGSHENG_REACH_11_11_20261026_1106,
    YUNHAN_BELOW_105_49_20261026_30,
    STAR50_BELOW_1257_20261027_1109,
    CSI2000_BELOW_2585_35_20261030_1109,
    AVG_PRICE_NEAR_26_20261102_27,
    AVG_PRICE_BELOW_20_40_20261125_26,
    ICBC_BELOW_8_88_20261125_1201,
    ANTU_BIO_NEAR_WEEKLY_MA5_20261103_30,
    ANTU_BIO_NEAR_MONTHLY_MA5_20261123_1218,
    BANK_BELOW_WEEKLY_MA5_20261103_16,
    GOODIX_BREAKOUT_60_90_20261104_17,
    JUNDA_BREAKOUT_42_15_20261105_18,
    ANTU_BIO_BREAKOUT_39_44_20261105_1202,
    CHUNLI_MEDICAL_BREAKOUT_14_04_20261105_18,
    ROCKCHIP_BELOW_209_47_20261109_13,
    SHUNHAO_BREAKOUT_10_41_20261109_13,
    STAR50_BELOW_MA5_20261110_1207,
    STAR50_BELOW_MA20_20261112_1209,
    CSI1000_BELOW_MA20_20261223_29,
    STAR50_GAP_FILL_1246_39_20261127,
    CHINEXT_BELOW_MA5_20261110_16,
    DENGKANG_TOUCH_MA20_20261111_24,
    BESTECHNIC_TOUCH_MA20_20261113_16,
    JOINN_BELOW_MA5_20261111_17,
    RICHU_BOARD_BREAK_20261111_12,
    SHUNNA_BOARD_BREAK_20261117,
    FANGSHENG_REACH_11_11_20260903_16,
    FANGSHENG_REACH_11_11_20260921_1012,
    GUOCI_MATERIALS_BELOW_67_22_20260831,
    HAOXIANGNI_BREAKOUT_11_24_20260909_22,
    KAILAIYING_BREAKOUT_172_26_20260821_24,
    LIANGPIN_STORE_BREAKOUT_10_17_20260909_22,
    LITONG_ELECTRONICS_BELOW_123_92_20260811,
    MEDICILON_BELOW_87_65_20260907_1006,
    PINWO_FOODS_BREAKOUT_25_89_20260909_22,
    SSE_COMPOSITE_RECLAIM_3955,
    STAR50_BREAKOUT_1700_20260821_24,
    ZHONGKE_FEICE_BELOW_PREVIOUS_MA5_20260831_0902,
    THS_ALL_A_HUSHEN_DAILY_DROP_OVER_4PCT,
    MonitorRule,
    should_emit,
)


BOARD_BREAK_RULE = MonitorRule(
    "test-board-break",
    "测试股票",
    "600127.SH",
    None,
    direction="below",
    inclusive=False,
    emit_on_initial_match=True,
    action_label="低于",
    valid_from=date(2026, 8, 19),
    valid_until=date(2026, 8, 20),
    value_label="价格",
    value_unit="元",
    threshold_mode="daily_up_limit",
    threshold_label="当日涨停价",
)


def test_below_is_strict_and_equality_does_not_trigger():
    rule = MonitorRule("r", "指数", "000001.SH", 1572.0)
    assert rule.is_active(1571.99) is True
    assert rule.is_active(1572.0) is False
    assert rule.is_active(1572.01) is False


def test_reclaim_is_inclusive_and_does_not_emit_on_initial_match():
    rule = MonitorRule(
        "reclaim",
        "指数",
        "000001.SH",
        1582.0,
        direction="above",
        inclusive=True,
        emit_on_initial_match=False,
        action_label="收复",
    )

    assert rule.is_active(1581.99) is False
    assert rule.is_active(1582.0) is True
    assert rule.is_active(1582.01) is True
    assert rule.action_text == "收复"
    assert should_emit(
        previous_active=None,
        current_active=True,
        emit_on_initial_match=rule.emit_on_initial_match,
    ) is False
    assert should_emit(
        previous_active=False,
        current_active=True,
        emit_on_initial_match=rule.emit_on_initial_match,
    ) is True


def test_fixed_and_ma_temporary_rules_are_registered():
    assert DEFAULT_RULES == (
        SSE_COMPOSITE_RECLAIM_3955,
        LITONG_ELECTRONICS_BELOW_123_92_20260811,
        STAR50_BREAKOUT_1700_20260821_24,
        KAILAIYING_BREAKOUT_172_26_20260821_24,
        GUOCI_MATERIALS_BELOW_67_22_20260831,
        ZHONGKE_FEICE_BELOW_PREVIOUS_MA5_20260831_0902,
        THS_ALL_A_HUSHEN_DAILY_DROP_OVER_4PCT,
        FANGSHENG_REACH_11_11_20260921_1012,
        MEDICILON_BELOW_87_65_20260907_1006,
        HAOXIANGNI_BREAKOUT_11_24_20260909_22,
        PINWO_FOODS_BREAKOUT_25_89_20260909_22,
        LIANGPIN_STORE_BREAKOUT_10_17_20260909_22,
        DAJIN_HEAVY_BREAKOUT_41_96_20260917_28,
        CHANGCHUN_GAS_NEAR_MA20_20260914_22,
        CHANGCHUN_GAS_RECLAIM_MA5_20260914_22,
        FULONGMA_BREAKOUT_14_36_20260916_24,
        SHUANGXING_MATERIALS_BREAKOUT_12_98_20260917_1016,
        SUNWODA_BREAKOUT_19_94_20260917_28,
        FEILONG_BREAKOUT_57_16_20260917_1008,
        FEILONG_RECLAIM_MA5_20260921_23,
        YOUYAN_SILICON_BREAKOUT_57_96_20260922_1008,
        NANHUA_BIO_BOARD_BREAK_20260923,
        ZHONGCAI_TECH_BELOW_59_00_20260924_29,
        ROCKCHIP_BELOW_203_90_20260929_1008,
        ROCKCHIP_ABOVE_219_02_20260929_1008,
        XIANDAO_BREAKOUT_49_72_20260929_1008,
        SGMICRO_BREAKOUT_103_41_20261009_22,
        SSE_COMPOSITE_BREAKOUT_3870_20261012_20,
        SSE_COMPOSITE_BREAKOUT_3930_20261012_20,
        CHINEXT_BREAKOUT_3140_20261012_20,
        STAR200_BREAKOUT_1400_20261012_20,
        CSI1000_BREAKOUT_7340_20261012_20,
        FANGSHENG_REACH_11_11_20261013_21,
        YILI_BELOW_27_31_20261013_26,
        XUANJI_BREAKOUT_3_76_20261014_16,
        GRINM_MATERIALS_BELOW_42_40_20261014_16,
        XIANGYANG_BEARING_BREAKOUT_11_97_20261014_22,
        YILI_BELOW_27_31_20261027_1109,
        FANGSHENG_REACH_11_11_20261026_1106,
        YUNHAN_BELOW_105_49_20261026_30,
        STAR50_BELOW_1257_20261027_1109,
        CSI2000_BELOW_2585_35_20261030_1109,
        AVG_PRICE_NEAR_26_20261102_27,
        ANTU_BIO_NEAR_WEEKLY_MA5_20261103_30,
        BANK_BELOW_WEEKLY_MA5_20261103_16,
        ANTU_BIO_BREAKOUT_39_44_20261105_1202,
        CHUNLI_MEDICAL_BREAKOUT_14_04_20261105_18,
        SHUNHAO_BREAKOUT_10_41_20261109_13,
        STAR50_BELOW_MA5_20261110_1207,
        CHINEXT_BELOW_MA5_20261110_16,
        DENGKANG_TOUCH_MA20_20261111_24,
        RICHU_BOARD_BREAK_20261111_12,
        STAR50_BELOW_MA20_20261112_1209,
        CSI1000_BELOW_MA20_20261223_29,
        BESTECHNIC_TOUCH_MA20_20261113_16,
        SHUNNA_BOARD_BREAK_20261117,
        ANTU_BIO_NEAR_MONTHLY_MA5_20261123_1218,
        GRINM_MATERIALS_NEAR_MA20_20261125_1201,
        AVG_PRICE_BELOW_20_40_20261125_26,
        ICBC_BELOW_8_88_20261125_1201,
        STAR50_GAP_FILL_1246_39_20261127,
        SHANGHAI_BREADTH_DIVERGENCE,
        GRINM_MATERIALS_BELOW_MA5,
        BANK_BELOW_DAILY_MA20_20261130_1202,
        NANJIGUANG_BELOW_MA5_20261130_1204,
        STAR50_BELOW_MA60_20261130,
        SIX_OPEN_DECEMBER,
        BABI_TOUCH_MA250_20261208_14,
        GRINM_MATERIALS_NEAR_MA30_20261208_10,
        STAR50_DESCENDING_CLOSE_20261209_11,
        ANJING_TOUCH_WEEKLY_MA5_20261214_20270313,
        ANJING_TOUCH_MONTHLY_MA5_20261214_20270313,
        LIGAO_TOUCH_MA120_20261215_17,
        LIGAO_TOUCH_MA10_20261217_23,
        NORTHERN_RARE_BELOW_MA10_20261223,
        YANDONG_TOUCH_MA10_20261217_23,
        JUNTING_TOUCH_MA5_20261215_21,
    )
    assert ROCKCHIP_BELOW_209_47_20261109_13 not in DEFAULT_RULES
    assert all(rule not in DEFAULT_RULES for rule in (
        GOODIX_BREAKOUT_60_90_20261104_17,
        JUNDA_BREAKOUT_42_15_20261105_18,
        JOINN_BELOW_MA5_20261111_17,
    ))
    assert KEXIANG_BELOW_108_30_20260922_1008 not in DEFAULT_RULES
    assert SSE_COMPOSITE_RECLAIM_3955.rule_id == "sse-composite-reclaim-3955"
    assert SSE_COMPOSITE_RECLAIM_3955.instrument_name == "上证指数"
    assert SSE_COMPOSITE_RECLAIM_3955.code == "000001.SH"
    assert SSE_COMPOSITE_RECLAIM_3955.threshold == 3955.0
    assert SSE_COMPOSITE_RECLAIM_3955.direction == "above"
    assert SSE_COMPOSITE_RECLAIM_3955.inclusive is True
    assert SSE_COMPOSITE_RECLAIM_3955.emit_on_initial_match is False
    assert SSE_COMPOSITE_RECLAIM_3955.action_text == "站上"
    assert SSE_COMPOSITE_RECLAIM_3955.is_active(3954.99) is False
    assert SSE_COMPOSITE_RECLAIM_3955.is_active(3955.0) is True

    litong = LITONG_ELECTRONICS_BELOW_123_92_20260811
    assert litong.rule_id == "litong-electronics-below-123-92-20260811"
    assert litong.instrument_name == "利通电子"
    assert litong.code == "603629.SH"
    assert litong.threshold == 123.92
    assert litong.inclusive is False
    assert litong.emit_on_initial_match is True
    assert litong.value_label == "价格"
    assert litong.value_unit == "元"
    assert litong.is_active(123.91) is True
    assert litong.is_active(123.92) is False
    assert litong.is_effective_on(date(2026, 8, 10)) is False
    assert litong.is_effective_on(date(2026, 8, 11)) is True
    assert litong.is_effective_on(date(2026, 8, 12)) is False

    star50 = STAR50_BREAKOUT_1700_20260821_24
    assert star50.rule_id == "star50-breakout-1700-20260821-24"
    assert star50.instrument_name == "科创50"
    assert star50.code == "000688.SH"
    assert star50.threshold == 1700.0
    assert star50.direction == "above"
    assert star50.inclusive is False
    assert star50.emit_on_initial_match is True
    assert star50.action_text == "突破"
    assert star50.is_active(1700.0) is False
    assert star50.is_active(1700.01) is True
    assert star50.is_effective_on(date(2026, 8, 20)) is False
    assert star50.is_effective_on(date(2026, 8, 21)) is True
    assert star50.is_effective_on(date(2026, 8, 24)) is True
    assert star50.is_effective_on(date(2026, 8, 25)) is False

    kailaiying = KAILAIYING_BREAKOUT_172_26_20260821_24
    assert kailaiying.rule_id == "kailaiying-breakout-172-26-20260821-24"
    assert kailaiying.instrument_name == "凯莱英"
    assert kailaiying.code == "002821.SZ"
    assert kailaiying.threshold == 172.26
    assert kailaiying.direction == "above"
    assert kailaiying.inclusive is False
    assert kailaiying.emit_on_initial_match is True
    assert kailaiying.action_text == "突破"
    assert kailaiying.value_label == "价格"
    assert kailaiying.value_unit == "元"
    assert kailaiying.is_active(172.26) is False
    assert kailaiying.is_active(172.27) is True
    assert kailaiying.is_effective_on(date(2026, 8, 20)) is False
    assert kailaiying.is_effective_on(date(2026, 8, 21)) is True
    assert kailaiying.is_effective_on(date(2026, 8, 24)) is True
    assert kailaiying.is_effective_on(date(2026, 8, 25)) is False

    guoci = GUOCI_MATERIALS_BELOW_67_22_20260831
    assert guoci.rule_id == "guoci-materials-below-67-22-20260831"
    assert guoci.instrument_name == "国瓷材料"
    assert guoci.code == "300285.SZ"
    assert guoci.threshold == 67.22
    assert guoci.is_active(67.21) is True
    assert guoci.is_active(67.22) is False
    assert guoci.is_effective_on(date(2026, 8, 30)) is False
    assert guoci.is_effective_on(date(2026, 8, 31)) is True
    assert guoci.is_effective_on(date(2026, 9, 1)) is False

    zhongke = ZHONGKE_FEICE_BELOW_PREVIOUS_MA5_20260831_0902
    assert zhongke.rule_id == "zhongke-feice-below-previous-ma5-20260831-0902"
    assert zhongke.instrument_name == "中科飞测"
    assert zhongke.code == "688361.SH"
    assert zhongke.threshold is None
    assert zhongke.threshold_mode == "previous_close_ma"
    assert zhongke.threshold_window == 5
    assert zhongke.threshold_provider == "tushare"
    assert zhongke.resolve_threshold(
        {}, historical_closes=[100, 101, 102, 103, 104]
    ) == 102.0
    assert zhongke.is_active(101.99, threshold=102.0) is True
    assert zhongke.is_active(102.0, threshold=102.0) is False
    assert zhongke.is_effective_on(date(2026, 8, 30)) is False
    assert zhongke.is_effective_on(date(2026, 8, 31)) is True
    assert zhongke.is_effective_on(date(2026, 9, 2)) is True
    assert zhongke.is_effective_on(date(2026, 9, 3)) is False

    ths_all_a = THS_ALL_A_HUSHEN_DAILY_DROP_OVER_4PCT
    assert ths_all_a.code == "883421.THS"
    assert ths_all_a.provider == "tonghuashun"
    assert ths_all_a.threshold == -4.0
    assert ths_all_a.value_mode == "daily_pct_change"
    assert ths_all_a.resolve_value({"price": 96, "pre_close": 100}) == -4.0
    assert ths_all_a.is_active(-4.0) is False
    assert ths_all_a.is_active(-4.0001) is True


def test_historical_fangsheng_rule_is_retired_with_original_dates():
    rule = FANGSHENG_REACH_11_11_20260903_16
    assert rule not in DEFAULT_RULES
    assert rule.code == "603998.SH"
    assert rule.instrument_name == "方盛制药"
    assert rule.provider == "sina"
    assert rule.value_unit == "元"
    assert rule.threshold == 11.11
    assert rule.direction == "above"
    assert rule.inclusive is True
    assert rule.emit_on_initial_match is True
    assert rule.is_active(11.10) is False
    assert rule.is_active(11.11) is True
    assert rule.is_active(11.12) is True
    assert rule.is_effective_on(date(2026, 9, 2)) is False
    assert rule.is_effective_on(date(2026, 9, 3)) is True
    assert rule.is_effective_on(date(2026, 9, 16)) is True
    assert rule.is_effective_on(date(2026, 9, 17)) is False
    assert (rule.valid_until - rule.valid_from).days + 1 == 14


def test_medicilon_below_rule_is_strict_and_valid_for_one_calendar_month():
    rule = MEDICILON_BELOW_87_65_20260907_1006
    assert rule in DEFAULT_RULES
    assert rule.code == "688202.SH"
    assert rule.instrument_name == "美迪西"
    assert rule.provider == "sina"
    assert rule.value_label == "价格"
    assert rule.value_unit == "元"
    assert rule.threshold == 87.65
    assert rule.direction == "below"
    assert rule.inclusive is False
    assert rule.emit_on_initial_match is True
    assert rule.is_active(87.64) is True
    assert rule.is_active(87.65) is False
    assert rule.is_active(87.66) is False
    assert rule.is_effective_on(date(2026, 9, 6)) is False
    assert rule.is_effective_on(date(2026, 9, 7)) is True
    assert rule.is_effective_on(date(2026, 10, 6)) is True
    assert rule.is_effective_on(date(2026, 10, 7)) is False
    assert (rule.valid_until - rule.valid_from).days + 1 == 30


@pytest.mark.parametrize(
    ("rule", "code", "name", "threshold"),
    (
        (HAOXIANGNI_BREAKOUT_11_24_20260909_22, "002582.SZ", "好想你", 11.24),
        (PINWO_FOODS_BREAKOUT_25_89_20260909_22, "300892.SZ", "品渥食品", 25.89),
        (LIANGPIN_STORE_BREAKOUT_10_17_20260909_22, "603719.SH", "良品铺子", 10.17),
    ),
)
def test_new_two_week_breakout_rules_are_strict_and_date_bounded(
    rule, code, name, threshold
):
    assert rule in DEFAULT_RULES
    assert rule.code == code
    assert rule.instrument_name == name
    assert rule.provider == "sina"
    assert rule.value_label == "价格"
    assert rule.value_unit == "元"
    assert rule.threshold == threshold
    assert rule.direction == "above"
    assert rule.inclusive is False
    assert rule.emit_on_initial_match is True
    assert rule.action_text == "突破"
    assert rule.is_active(threshold) is False
    assert rule.is_active(threshold + 0.01) is True
    assert rule.is_effective_on(date(2026, 9, 8)) is False
    assert rule.is_effective_on(date(2026, 9, 9)) is True
    assert rule.is_effective_on(date(2026, 9, 22)) is True
    assert rule.is_effective_on(date(2026, 9, 23)) is False
    assert (rule.valid_until - rule.valid_from).days + 1 == 14


def test_historical_dajin_one_week_rule_is_retired():
    rule = DAJIN_HEAVY_BREAKOUT_35_95_20260912_18
    assert rule not in DEFAULT_RULES
    assert (rule.code, rule.instrument_name, rule.provider) == ("002487.SZ", "大金重工", "sina")
    assert rule.threshold == 35.95
    assert rule.emit_on_initial_match is True
    assert rule.is_active(35.94) is False
    assert rule.is_active(35.95) is False
    assert rule.is_active(35.96) is True
    assert rule.valid_from == date(2026, 9, 12)
    assert rule.valid_until == date(2026, 9, 18)
    assert (rule.valid_until - rule.valid_from).days + 1 == 7
    assert rule.is_effective_on(date(2026, 9, 11)) is False
    assert rule.is_effective_on(date(2026, 9, 12)) is True
    assert rule.is_effective_on(date(2026, 9, 18)) is True
    assert rule.is_effective_on(date(2026, 9, 19)) is False


def test_daily_pct_change_uses_price_and_pre_close_not_provider_pct_field():
    rule = THS_ALL_A_HUSHEN_DAILY_DROP_OVER_4PCT
    assert rule.resolve_value({"price": 95, "pre_close": 100, "pct_chg": 9.9}) == -5.0
    with pytest.raises(ValueError, match="前收盘价"):
        rule.resolve_value({"price": 95, "pre_close": 0})
    with pytest.raises(ValueError, match="前收盘价"):
        rule.resolve_value({"price": 95})


def test_negative_threshold_only_allowed_for_non_price_value_mode():
    with pytest.raises(ValueError, match="价格阈值必须为正数"):
        MonitorRule("negative-price", "指数", "000001.SH", -4.0)


@pytest.mark.parametrize(
    ("threshold_mode", "extra"),
    (
        ("daily_up_limit", {}),
        (
            "previous_close_ma",
            {"threshold_window": 5, "threshold_provider": "tushare"},
        ),
    ),
)
def test_daily_pct_change_rejects_dynamic_price_threshold_modes(threshold_mode, extra):
    with pytest.raises(ValueError, match="仅支持固定百分比阈值"):
        MonitorRule(
            "invalid-pct-dynamic",
            "测试指数",
            "883421.THS",
            None,
            threshold_mode=threshold_mode,
            value_mode="daily_pct_change",
            **extra,
        )



def test_dynamic_board_break_capability_remains_available():
    rule = BOARD_BREAK_RULE
    assert rule.threshold is None
    assert rule.threshold_mode == "daily_up_limit"
    assert rule.threshold_label == "当日涨停价"
    assert rule.resolve_threshold({"pre_close": 7.11, "name": "测试股票"}) == 7.82
    assert rule.is_active(7.82, threshold=7.82) is False
    assert rule.is_active(7.81, threshold=7.82) is True
    assert rule.is_effective_on(date(2026, 8, 18)) is False
    assert rule.is_effective_on(date(2026, 8, 19)) is True
    assert rule.is_effective_on(date(2026, 8, 20)) is True
    assert rule.is_effective_on(date(2026, 8, 21)) is False


def test_rule_rejects_reversed_validity_window():
    with pytest.raises(ValueError, match="valid_from"):
        MonitorRule(
            "invalid-window",
            "测试标的",
            "600000.SH",
            10.0,
            valid_from=date(2026, 8, 12),
            valid_until=date(2026, 8, 11),
        )


def test_dynamic_limit_rule_rejects_ambiguous_or_missing_threshold_inputs():
    with pytest.raises(ValueError, match="不得同时提供固定"):
        MonitorRule(
            "ambiguous",
            "测试标的",
            "600000.SH",
            11.0,
            threshold_mode="daily_up_limit",
        )
    with pytest.raises(ValueError, match="必须提供"):
        MonitorRule("missing", "测试标的", "600000.SH", None)
    with pytest.raises(ValueError, match="必须先解析"):
        BOARD_BREAK_RULE.is_active(7.81)
    with pytest.raises(ValueError, match="无法根据前收盘价"):
        BOARD_BREAK_RULE.resolve_threshold({"pre_close": None})


def test_previous_close_ma_rule_rejects_ambiguous_or_incomplete_inputs():
    with pytest.raises(ValueError, match="不得同时提供固定"):
        MonitorRule(
            "ambiguous-ma",
            "测试标的",
            "688001.SH",
            10.0,
            threshold_mode="previous_close_ma",
            threshold_window=5,
            threshold_provider="tushare",
        )
    with pytest.raises(ValueError, match="正整数"):
        MonitorRule(
            "missing-window",
            "测试标的",
            "688001.SH",
            None,
            threshold_mode="previous_close_ma",
            threshold_provider="tushare",
        )
    with pytest.raises(ValueError, match="threshold_provider"):
        MonitorRule(
            "missing-provider",
            "测试标的",
            "688001.SH",
            None,
            threshold_mode="previous_close_ma",
            threshold_window=5,
        )
    rule = ZHONGKE_FEICE_BELOW_PREVIOUS_MA5_20260831_0902
    with pytest.raises(ValueError, match="需要 5 个"):
        rule.resolve_threshold({}, historical_closes=[100, 101, 102, 103])
    with pytest.raises(ValueError, match="非有限或非正"):
        rule.resolve_threshold({}, historical_closes=[100, 101, 0, 103, 104])


def test_transition_only_emits_on_entry():
    assert should_emit(previous_active=None, current_active=True) is True
    assert should_emit(previous_active=False, current_active=True) is True
    assert should_emit(previous_active=True, current_active=True) is False
    assert should_emit(previous_active=True, current_active=False) is False


def test_shanghai_session_boundaries_are_explicit():
    tz = ZoneInfo("Asia/Shanghai")
    assert is_intraday_session(datetime(2026, 8, 3, 9, 30, tzinfo=tz)) is True
    assert is_intraday_session(datetime(2026, 8, 3, 11, 30, tzinfo=tz)) is True
    assert is_intraday_session(datetime(2026, 8, 3, 11, 30, 59, tzinfo=tz)) is True
    assert is_intraday_session(datetime(2026, 8, 3, 11, 31, tzinfo=tz)) is False
    assert is_intraday_session(datetime(2026, 8, 3, 13, 0, tzinfo=tz)) is True
    assert is_intraday_session(datetime(2026, 8, 3, 15, 0, tzinfo=tz)) is True
    assert is_intraday_session(datetime(2026, 8, 3, 15, 0, 59, tzinfo=tz)) is True
    assert is_intraday_session(datetime(2026, 8, 3, 15, 1, tzinfo=tz)) is False
    assert is_close_finalization_window(datetime(2026, 8, 3, 15, 0, tzinfo=tz)) is True
    assert is_close_finalization_window(datetime(2026, 8, 3, 15, 5, 59, tzinfo=tz)) is True
    assert is_close_finalization_window(datetime(2026, 8, 3, 15, 6, tzinfo=tz)) is False
