"""跨资产方向、交易日对齐与不同量纲的背离门槛。"""
from __future__ import annotations

import pytest

from services.trade_dashboard import cross as agg
from services.trade_dashboard.cross import ASSET_BY_KEY, SYNC_ASSETS


# ---------------------------------------------------------------------------
# 方向语义
# ---------------------------------------------------------------------------

class TestBullishDirection:
    @pytest.mark.parametrize("key,expected", [
        ("xin9", 1),
        ("hsi", 1),
        ("hktech", 1),
        ("usdcnh", -1),   # 数字上行=人民币贬值=利空（课件「贬值无牛市」）
        ("cn10y", -1),    # 收益率上行=资金留在债市=利空（股债跷跷板）
        ("cn30y", -1),
    ])
    def test_direction_locked(self, key, expected):
        assert ASSET_BY_KEY[key]["bullish_dir"] == expected, (
            f"{key} 方向写反会让整个共振结论反号，且不会报错"
        )

    def test_all_directions_are_unit_signs(self):
        assert all(a["bullish_dir"] in (1, -1) for a in SYNC_ASSETS)

    def test_currency_depreciation_counts_as_bearish(self):
        """端到端确认翻向真的生效：汇率上行（贬值）必须算利空，不是利多。"""
        r = agg.resonance({"usdcnh": +0.5}, target_date="2026-07-24")
        assert r["details"]["usdcnh"]["stance"] == "利空"

    def test_yield_down_counts_as_bullish(self):
        """收益率下行 → 资金流向股市 → 利多。"""
        r = agg.resonance({"cn10y": -0.3}, target_date="2026-07-24")
        assert r["details"]["cn10y"]["stance"] == "利多"


# ---------------------------------------------------------------------------
# 脊柱对齐的日变动
# ---------------------------------------------------------------------------

SPINE = ["2026-07-20", "2026-07-21", "2026-07-22", "2026-07-23", "2026-07-24"]


class TestDailyChangeOnSpine:
    def test_normal_series(self):
        series = [
            {"trade_date": "2026-07-20", "close": 100.0},
            {"trade_date": "2026-07-21", "close": 101.0},
        ]
        out = agg.daily_change(series, spine=SPINE)
        assert out["2026-07-20"] is None, "脊柱首日无前值"
        assert out["2026-07-21"] == pytest.approx(1.0)

    def test_gap_not_bridged(self):
        """跨缺口不得当成日变动。

        资产缺 07-22/07-23，若用「序列内前一有效值」会把 07-21→07-24 的三日
        累计伪装成 07-24 的日变动。实测 USDCNH 就比其他源少一天。
        """
        series = [
            {"trade_date": "2026-07-21", "close": 100.0},
            {"trade_date": "2026-07-24", "close": 103.0},
        ]
        out = agg.daily_change(series, spine=SPINE)
        assert out["2026-07-24"] is None, "跨 3 天缺口不得算成 +3% 日变动"
        assert out["2026-07-22"] is None
        assert out["2026-07-23"] is None

    def test_missing_asset_day_is_none(self):
        series = [{"trade_date": "2026-07-20", "close": 100.0}]
        out = agg.daily_change(series, spine=SPINE)
        assert all(out[d] is None for d in SPINE[1:])

    def test_zero_prev_does_not_divide(self):
        series = [
            {"trade_date": "2026-07-20", "close": 0.0},
            {"trade_date": "2026-07-21", "close": 1.0},
        ]
        out = agg.daily_change(series, spine=SPINE)
        assert out["2026-07-21"] is None


# ---------------------------------------------------------------------------
# 共振计分
# ---------------------------------------------------------------------------

class TestResonance:
    def test_missing_not_in_denominator_and_listed(self):
        """缺失资产不进分母，且必须显式列出——否则 5/5 和 5/7 在报告里长得一样。"""
        r = agg.resonance({"xin9": 1.0, "hsi": 0.5}, target_date="2026-07-24")
        assert r["evaluated"] == 2
        assert r["total"] == 6
        assert set(r["missing"]) == {"hktech", "usdcnh", "cn10y", "cn30y"}

    def test_full_bullish_resonance(self):
        """课件的「四杀共振」：全部指向利多。注意汇率与收益率要给负值才是利多。"""
        r = agg.resonance(
            {"xin9": 1.2, "hsi": 0.8, "hktech": 1.5,
             "usdcnh": -0.3, "cn10y": -0.5, "cn30y": -0.4},
            target_date="2026-07-24",
        )
        assert r["bullish_count"] == 6
        assert r["bearish_count"] == 0
        assert r["missing"] == []

    def test_flat_is_separate_from_missing(self):
        """持平（真有数据且为 0）与无数据必须分开计。"""
        r = agg.resonance({"xin9": 0.0}, target_date="2026-07-24")
        assert r["flat_count"] == 1
        assert "xin9" not in r["missing"]

    def test_no_directional_verdict_emitted(self):
        """不得输出方向结论/仓位——那已经是买卖建议，撞红线。"""
        r = agg.resonance({"xin9": 1.0}, target_date="2026-07-24")
        blob = str(r)
        for banned in ["看多", "看空", "建议", "仓位", "买入", "卖出", "加仓", "减仓"]:
            assert banned not in blob


# ---------------------------------------------------------------------------
# 背离检测
# ---------------------------------------------------------------------------

def _flat_changes(value: float | None) -> dict[str, float | None]:
    return {d: value for d in SPINE}


class TestDivergence:
    def test_gap_marked_not_evaluated(self):
        """资产在窗内缺任一日 → 「日期缺口」，不得当成「无背离」。"""
        base = _flat_changes(1.0)
        asset = dict(_flat_changes(1.0))
        asset["2026-07-23"] = None
        out = agg.detect_divergence(
            base, {"xin9": asset}, spine=SPINE, windows=(3,), min_move_pct=0.5, min_move_bps=0.5
        )
        w = out["xin9"]["windows"][3]
        assert w["type"] == "日期缺口"
        assert w["diverged"] is False
        assert w["asset_cum"] is None

    def test_insufficient_sample(self):
        base = _flat_changes(1.0)
        out = agg.detect_divergence(
            base, {"xin9": _flat_changes(1.0)}, spine=SPINE, windows=(20,), min_move_pct=0.5, min_move_bps=0.5
        )
        assert out["xin9"]["windows"][20]["type"] == "样本不足"

    def test_opposite_direction_triggers(self):
        """上证涨、A50 跌 → 背离。"""
        base = _flat_changes(1.0)
        asset = _flat_changes(-1.0)
        out = agg.detect_divergence(
            base, {"xin9": asset}, spine=SPINE, windows=(3,), min_move_pct=0.5, min_move_bps=0.5
        )
        assert out["xin9"]["windows"][3]["diverged"] is True

    def test_currency_orientation_applied_in_divergence(self):
        """汇率必须先翻向再比：上证涨 + 人民币升值（USDCNH 下行）= 一致，非背离。

        不翻向的话这里会误报成背离——这正是方向语义写错时的表现。
        """
        base = _flat_changes(1.0)
        usdcnh = _flat_changes(-1.0)  # 数字下行 = 升值 = 利多
        out = agg.detect_divergence(
            base, {"usdcnh": usdcnh}, spine=SPINE, windows=(3,), min_move_pct=0.5, min_move_bps=0.5
        )
        assert out["usdcnh"]["windows"][3]["diverged"] is False

    def test_below_threshold_is_noise(self):
        base = _flat_changes(0.1)
        asset = _flat_changes(-0.1)
        out = agg.detect_divergence(
            base, {"xin9": asset}, spine=SPINE, windows=(3,), min_move_pct=5.0, min_move_bps=5.0
        )
        assert out["xin9"]["windows"][3]["diverged"] is False
        assert out["xin9"]["windows"][3]["type"] == "无背离"


class TestSummarize:
    def test_unevaluated_not_counted_as_no_divergence(self):
        base = _flat_changes(1.0)
        asset = dict(_flat_changes(1.0))
        asset["2026-07-23"] = None
        div = agg.detect_divergence(
            base, {"xin9": asset}, spine=SPINE, windows=(3,), min_move_pct=0.5, min_move_bps=0.5
        )
        res = agg.resonance({"xin9": 1.0}, target_date="2026-07-24")
        s = agg.summarize(res, div)
        assert s["diverged"] == []
        assert any(u["reason"] == "日期缺口" for u in s["unevaluated"])

    def test_resonance_line_shows_denominator(self):
        res = agg.resonance({"xin9": 1.0, "hsi": -1.0}, target_date="2026-07-24")
        s = agg.summarize(res, {})
        assert "已评估 2/6" in s["resonance_line"]


# ---------------------------------------------------------------------------
# 量纲：收益率必须走 bp，不能与指数的 % 混比
# ---------------------------------------------------------------------------

class TestChangeUnits:
    def test_bond_uses_bps_not_relative_pct(self):
        """1.7325 → 1.7282 是 -0.43bp，不是 -0.25%。

        相对变化率会把收益率的微小绝对变动放大成看似可与指数涨跌并列的百分数，
        实际两者量级与含义完全不同。
        """
        series = [
            {"trade_date": "2026-07-20", "close": 1.7325},
            {"trade_date": "2026-07-21", "close": 1.7282},
        ]
        out = agg.daily_change(series, spine=SPINE, kind="bps")
        assert out["2026-07-21"] == pytest.approx(-0.43, abs=1e-6)

    def test_index_still_uses_pct(self):
        series = [
            {"trade_date": "2026-07-20", "close": 100.0},
            {"trade_date": "2026-07-21", "close": 101.0},
        ]
        out = agg.daily_change(series, spine=SPINE, kind="pct")
        assert out["2026-07-21"] == pytest.approx(1.0)

    def test_bps_cumulative_is_additive_not_compounded(self):
        """bp 是绝对差，累计应相加；对 bp 做复利没有意义。"""
        changes = {d: 1.0 for d in SPINE}
        out = agg._cumulative(changes, SPINE[-3:], kind="bps")
        assert out == pytest.approx(3.0)

    def test_all_bond_assets_declared_bps(self):
        for key in ("cn10y", "cn30y"):
            assert ASSET_BY_KEY[key]["change_kind"] == "bps"

    def test_all_price_assets_declared_pct(self):
        for key in ("xin9", "hsi", "hktech", "usdcnh"):
            assert ASSET_BY_KEY[key]["change_kind"] == "pct"


class TestBothSidesMustMove:
    def test_asset_barely_moves_is_not_divergence(self):
        """基准大跌而中债几乎不动 → 不是背离，是「中债没表态」。

        旧的 |base - asset| 口径会把这种情况判成背离——差值几乎全部由基准贡献，
        中债那一侧等于没参与判断，「中债背离」退化成「上证跌超阈值」的同义词。
        """
        base = _flat_changes(-1.5)          # 近3日累计约 -4.4%
        cn10y = _flat_changes(0.1)          # 近3日累计 +0.3bp，远低于 5bp 门槛
        out = agg.detect_divergence(
            base, {"cn10y": cn10y}, spine=SPINE, windows=(3,),
            min_move_pct=2.0, min_move_bps=5.0,
        )
        w = out["cn10y"]["windows"][3]
        assert w["diverged"] is False
        assert w["asset_move"] is False
        assert w["base_move"] is True

    def test_both_sides_moving_opposite_is_divergence(self):
        base = _flat_changes(-1.5)          # 约 -4.4%
        cn10y = _flat_changes(-3.0)         # -9bp，翻向后 +9 → 与基准反向
        out = agg.detect_divergence(
            base, {"cn10y": cn10y}, spine=SPINE, windows=(3,),
            min_move_pct=2.0, min_move_bps=5.0,
        )
        w = out["cn10y"]["windows"][3]
        assert w["diverged"] is True
        assert w["change_kind"] == "bps"

    def test_base_barely_moves_is_not_divergence(self):
        """反过来也一样：基准几乎不动时，资产单边异动不构成「背离」。"""
        base = _flat_changes(0.05)
        cn10y = _flat_changes(3.0)
        out = agg.detect_divergence(
            base, {"cn10y": cn10y}, spine=SPINE, windows=(3,),
            min_move_pct=2.0, min_move_bps=5.0,
        )
        assert out["cn10y"]["windows"][3]["diverged"] is False
        assert out["cn10y"]["windows"][3]["base_move"] is False


class TestAssetUniverseContract:
    """锁定资产集合与翻向集合本身。

    docstring 曾写「7 个资产 5 个翻向」而实际是 6/3——最高风险的契约却靠散文描述，
    照文档核对的人会去找两个不存在的资产。这里把契约钉成断言。
    """

    def test_exact_asset_keys(self):
        assert set(ASSET_BY_KEY) == {"xin9", "hsi", "hktech", "usdcnh", "cn10y", "cn30y"}

    def test_exact_inverted_set(self):
        inverted = {k for k, a in ASSET_BY_KEY.items() if a["bullish_dir"] == -1}
        assert inverted == {"usdcnh", "cn10y", "cn30y"}

    def test_every_asset_declares_required_fields(self):
        for key, a in ASSET_BY_KEY.items():
            for field in ("name", "fetch", "code", "change_kind", "bullish_dir"):
                assert field in a, f"{key} 缺 {field}"


class TestWindowScaledThresholds:
    def test_longer_window_has_higher_floor(self):
        """20 日累计 2% 基本是噪声，5 日累计 2% 是显著位移；共用阈值会让长窗误报偏高。"""
        assert agg._floor_for(20, kind="pct") > agg._floor_for(5, kind="pct")
        assert agg._floor_for(20, kind="bps") > agg._floor_for(5, kind="bps")

    def test_unknown_window_scales_by_sqrt(self):
        import math
        assert agg._floor_for(45, kind="pct") == pytest.approx(2.0 * math.sqrt(9.0))

    def test_threshold_boundary_is_inclusive(self):
        """恰好等于门槛应算「有位移」（代码是 >=），语义钉死避免被静默改成 >。"""
        base = _flat_changes(1.0)
        asset = _flat_changes(-1.0)
        out = agg.detect_divergence(
            base, {"xin9": asset}, spine=SPINE, windows=(3,),
            min_move_pct=abs(agg._cumulative(base, SPINE[-3:])), min_move_bps=0.1,
        )
        assert out["xin9"]["windows"][3]["base_move"] is True
