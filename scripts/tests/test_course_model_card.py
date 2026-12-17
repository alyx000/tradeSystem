"""离线核对涨停形态卡片，无网络或真实推送。"""

import pytest
from services.course_model_card import combinations, render, render_replay, render_non_tail

DAY = "2026-12-11"
PREV = "2026-12-10"
STOCK = {
    "ts_code": "300859.SZ",
    "name": "测试",
    "tight_close": True,
    "price": 10,
    "pct_chg": 2,
    "amplitude_pct": 10,
    "pre_close": 9.8,
    "low": 9.5,
    "high": 10.48,
}


def amp():
    return {
        "model": "amp-20cm",
        "prev_trade_date": PREV,
        "status": "complete",
        "hits": [STOCK],
        "params": {},
        "summary": {"evaluated_count": 1, "candidate_count": 1},
    }


def test_combinations():
    reports = {"amp-20cm": amp()}
    parent = {"trade_date": PREV, "hits": [STOCK], "status": "complete"}
    assert combinations(reports, parent)["①"] == [STOCK]
    assert not combinations(reports, None)
    assert not combinations(reports, dict(parent, trade_date=DAY))
    reports["amp-20cm"]["hits"] = [dict(STOCK, tight_close=False)]
    assert combinations(reports, parent)["①"] == []
    row = dict(
        STOCK,
        passed=True,
        pulled_back=True,
        breakout_is_shrink=True,
        breakout_is_lu=True,
    )
    for key in ("passed", "pulled_back", "breakout_is_shrink", "breakout_is_lu"):
        yin = {
            "mode": "post",
            "status": "complete",
            "pullback_dojis": [row, dict(row, **{key: None})],
        }
        assert combinations({"yin-break": yin}, None)["②"] == [row]
        assert not combinations({"yin-break": dict(yin, mode="live")}, None)


def test_no_raw_errors_or_false_zero():
    failed = {"status": "source_failed", "error": "private token"}
    card = render(DAY, "1450", {"amp-20cm": failed})[1]
    assert "未核实" in card and "private" not in card and "0 只" not in card
    card = render(DAY, "1450", {"amp-20cm": dict(amp(), hits=[], status="partial")})[1]
    assert "未核全" in card and "未计算" in card


@pytest.mark.parametrize(
    ("mode", "label"),
    [("live", "盘中突破大阴线最高价（待收盘确认）"), ("post", "收盘首次突破大阴线最高价")],
)
def test_first_breakout_card_distinguishes_pending_from_closed(mode, label):
    report = {
        "mode": mode,
        "params": {"first_close_only": True},
        "status": "complete",
        "breakouts": [STOCK],
        "variants": [],
        "new_entries": [],
        "pullback_dojis": [],
    }
    slot = "0935" if mode == "live" else "2015"
    card = render(DAY, slot, {"yin-break": report})[1]
    assert label in card
    assert "涨停次日放量大阴线突破" in card
    assert "大阴线日期待核｜实体跌幅待核｜相隔交易日数待核" in card
    assert "复权最高价待核｜放量倍数待核" in card
    if mode == "post":
        assert "量能待核｜涨停状态待核" in card
        assert "突破日收盘价待核｜相对大阴线日的量能倍数待核" in card
        assert "突破日成交额待核｜总市值待核" in card
    else:
        assert "突破日收盘价" not in card
    assert "模式三" not in card and "课程三模式" not in card
    report["params"]["min_break_pct"] = 5.0
    report["breakouts"] = [dict(STOCK, pct_chg=5.0, pct_chg_raw=5.003)]
    assert "+5.003%" in render(DAY, slot, {"yin-break": report})[1]
    report.pop("params")
    assert "首次" not in render(DAY, slot, {"yin-break": report})[1]


@pytest.mark.parametrize("slot", ["0935", "1400", "2015"])
def test_breakout_card_uses_yin_day_facts_and_trading_day_gap(slot):
    row = dict(
        STOCK, yin_date="2026-11-06", yin_high_adj=11.58,
        yin_body_pct=5.76, days_since_yin=28,
        yin_vol_ratio=3.815568, yin_volume_metric="turnover_rate_f",
        close=11.95, vol_vs_yin=0.81, volume_metric="turnover_rate_f", pct_chg=10.04,
        total_mv_billion=56.49, breakout_amount_yi=1.50657005, breakout_total_mv_yi=64.47263737,
        is_shrink_vol=True, is_expand_vol=False, is_limit_up=True,
        prior_high_cross_count=0, breakout_margin_pct=3.195164,
    )
    report = dict(
        status="complete", mode="post" if slot == "2015" else "live",
        breakouts=[row], variants=[], new_entries=[], pullback_dojis=[],
    )
    card = render("2026-12-16", slot, {"yin-break": report})[1]
    assert "大阴线 2026-11-06｜实体跌幅 5.76%｜相隔 28 个交易日" in card
    assert "复权最高价 11.58 元｜放量 3.82 倍（自由流通换手率对比涨停日）" in card
    if slot == "2015":
        assert "+10.04%｜缩量突破｜收盘涨停" in card
        assert "突破日成交额 1.51 亿元｜总市值 64.47 亿元" in card
        assert "56.49" not in card
        assert "突破日收盘价 11.95 元｜自由流通换手率为大阴线日的 0.81 倍" in card
    else:
        assert "缩量突破" not in card and "收盘涨停" not in card
        assert "突破日成交额" not in card and "总市值" not in card
        assert "突破日收盘价" not in card and "0.81 倍" not in card
    assert "+10.04%" in card and "超阴线最高 3.20%" in card
    row.update(yin_volume_metric=None, yin_high_adj=11.95)
    card = render("2026-12-16", slot, {"yin-break": report})[1]
    assert "放量 3.82 倍（口径待核）" in card
    assert "按未舍入值判定" in card


@pytest.mark.parametrize("shrink, expand, limit_up, expected", [
    (True, False, False, "缩量突破｜收盘未涨停"),
    (False, True, True, "放量突破｜收盘涨停"),
    (False, False, None, "平量突破｜涨停状态待核"),
    (None, None, True, "量能待核｜收盘涨停"),
    (True, True, False, "量能待核｜收盘未涨停"),
])
def test_breakout_labels_use_scan_flags_not_rounded_ratio_or_gain(shrink, expand, limit_up, expected):
    row = dict(STOCK, vol_vs_yin=1.0, volume_metric="vol", is_shrink_vol=shrink,
               is_expand_vol=expand, is_limit_up=limit_up)
    report = dict(mode="post", status="complete", breakouts=[row],
                  variants=[], new_entries=[], pullback_dojis=[])
    card = render(DAY, "2015", {"yin-break": report})[1]
    assert f"+2.00%｜{expected}" in card


@pytest.mark.parametrize("metric, expected", [
    ("vol", "成交量为大阴线日的 1.12 倍"),
    ("intraday_cumulative_uncomparable", "相对大阴线日的量能倍数待核"),
    ("unknown_cross_ex_date", "相对大阴线日的量能倍数待核"),
])
def test_breakout_close_card_requires_comparable_volume(metric, expected):
    row = dict(STOCK, close=12, vol_vs_yin=1.12, volume_metric=metric)
    report = dict(mode="post", status="complete", breakouts=[row],
                  variants=[], new_entries=[], pullback_dojis=[])
    card = render(DAY, "2015", {"yin-break": report})[1]
    assert f"突破日收盘价 12.00 元｜{expected}" in card
    if metric != "vol":
        assert "1.12 倍" not in card


def test_replay_cards_only_show_daily_metrics_after_close():
    item = dict(STOCK, comparison_gap=None, bucket_label="已核验")
    check = dict(amp(), mode="replay", trade_date=DAY, items=[item])
    hit = dict(STOCK, macd={"dif": 0.8}, cyq={"profit_ratio_pct": 98})
    parent = dict(amp(), trade_date=PREV, hits=[hit])
    row = dict(STOCK, close=13, yin_date=PREV, yin_high_adj=12,
               yin_body_pct=4.1, days_since_yin=1, is_limit_up=False,
               is_shrink_vol=False, is_expand_vol=True, vol_vs_yin=1.23,
               volume_metric="turnover_rate", yin_vol_ratio=2.456, yin_volume_metric="vol",
               breakout_amount_yi=2.37, breakout_total_mv_yi=88.33)
    yin = dict(status="complete", trade_date=DAY, new_entries=[], pullback_dojis=[],
               variants=[], breakouts=[row], params={"first_close_only": True})
    reports = {"macd-cyq": dict(parent, trade_date=DAY), "amp-20cm": dict(amp(), trade_date=DAY),
               "yin-break": dict(yin, mode="post")}
    for slot in ("0935", "1400"):
        reports[slot] = dict(check, slot=slot)
        reports["yin-" + slot] = dict(yin, mode="replay", observed_slot=slot)
    for renderer in (render_replay, render_non_tail):
        _, card = renderer(DAY, reports, parent)
        assert card.count("放量突破｜收盘未涨停") == 1
        assert card.count("突破日成交额 2.37 亿元｜总市值 88.33 亿元") == 1
        assert card.count("突破日收盘价 13.00 元｜总换手率为大阴线日的 1.23 倍") == 1
    reports["yin-break"]["mode"] = "live"
    with pytest.raises(ValueError, match="盘后时点必须使用收盘结果"):
        render_replay(DAY, reports, parent)
