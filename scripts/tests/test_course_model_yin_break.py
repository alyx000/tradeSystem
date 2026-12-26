"""鞠磊 20250506 线下课第二期（涨停次日放量大阴线突破 + 次日反包变体）单元测试。"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import json
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from providers.base import DataResult
from services.course_model_scanner import (
    archive_course_model_report,
    load_archived_course_model_report,
)
from services.course_model_yin_break import (
    backtest_yin_break,
    render_yin_break_backtest_markdown,
    render_yin_break_markdown,
    scan_yin_break,
)
from tools import course_models as cli
from utils.course_models import (
    evaluate_yin_bar_entry,
    evaluate_yin_breakout,
    evaluate_yin_pullback_doji,
    evaluate_yin_variant_next_day,
)

SH = ZoneInfo("Asia/Shanghai")


def _build_full_year_calendar(year: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    cur = date(year, 1, 1)
    end = date(year, 12, 31)
    while cur <= end:
        rows.append({"cal_date": cur.isoformat().replace("-", ""), "is_open": 0 if cur.weekday() >= 5 else 1})
        cur += timedelta(days=1)
    return rows


class _MockYinProvider:
    def __init__(
        self,
        *,
        limit_up: dict[str, list[dict[str, Any]]],
        daily: dict[str, list[dict[str, Any]]],
        mv: dict[str, list[dict[str, Any]]],
        adj: dict[str, list[dict[str, Any]]],
    ):
        self._limit_up = limit_up
        self._daily = daily
        self._mv = mv
        self._adj = adj
        self._cal = {2026: DataResult(data=_build_full_year_calendar(2026), source="mock:cal")}

    def get_trade_calendar(self, day: str) -> DataResult:
        return self._cal[date.fromisoformat(day).year]

    def get_limit_up_list(self, day: str) -> DataResult:
        stocks = self._limit_up.get(day, [{"code": "000001.SZ", "name": "ST样本", "close": 10.1}])
        return DataResult(data={"count": len(stocks), "stocks": stocks}, source="mock:lu")

    def get_market_daily_quotes(self, day):
        rows = [*self._daily.get(day, []),
                {"ts_code": "000001.SZ", "open": 10, "high": 10.2, "low": 9.9,
                 "close": 10.1, "pre_close": 10, "vol": 1000}]
        return DataResult(data=[{"trade_date": day, **r} for r in rows], source="mock:daily")

    def get_daily_basic(self, day):
        rows = self._mv.get(day, [{"ts_code": "000001.SZ", "total_mv": 500000}])
        return DataResult(data=[{"trade_date": day, **r} for r in rows], source="mock:basic")

    def get_adj_factor(self, day):
        rows = self._adj.get(day, [{"ts_code": "000001.SZ", "adj_factor": 1.0}])
        return DataResult(data=[{"trade_date": day, **r} for r in rows], source="mock:adj")


class _MockSina:
    def __init__(self, quotes: list[dict[str, Any]]):
        self._quotes = quotes

    def get_realtime_quotes(self, codes: list[str]) -> DataResult:
        return DataResult(data=self._quotes, source="sina")


# ---------------------------------------------------------------------------
# 1. 纯函数层边界测试
# ---------------------------------------------------------------------------


def test_evaluate_yin_bar_entry_rules():
    prev_one_word = {"open": 11.0, "high": 11.0, "low": 11.0, "close": 11.0, "vol": 10000}
    yin_good = {"open": 11.5, "high": 11.55, "low": 10.6, "close": 10.8, "pre_close": 11.0, "vol": 35000}

    ok = evaluate_yin_bar_entry(prev_one_word, yin_good, prev_limit_times=2, total_mv_billion=85.0)
    assert ok["state"] == "ok"
    assert ok["passed"] is True
    assert ok["prev_was_one_word"] is True
    assert ok["is_bald_head"] is True
    assert ok["vol_ratio"] == 3.5

    # 连板 4 板 -> 淘汰
    too_high = evaluate_yin_bar_entry(prev_one_word, yin_good, prev_limit_times=4, total_mv_billion=85.0)
    assert too_high["passed"] is False
    assert too_high["board_ok"] is False

    # 市值 > 200 亿 -> 淘汰
    too_big = evaluate_yin_bar_entry(prev_one_word, yin_good, prev_limit_times=2, total_mv_billion=250.0)
    assert too_big["passed"] is False
    assert too_big["mv_ok"] is False

    # 假阴真阳 (close >= open) -> 淘汰
    fake_yin = {"open": 10.5, "high": 11.0, "low": 10.4, "close": 10.6, "pre_close": 11.0, "vol": 35000}
    assert evaluate_yin_bar_entry(prev_one_word, fake_yin, prev_limit_times=1, total_mv_billion=50.0)["passed"] is False

    # 未达倍量 (1.9x < 2.0x) -> 淘汰
    low_vol = {**yin_good, "vol": 19000}
    assert evaluate_yin_bar_entry(prev_one_word, low_vol, prev_limit_times=1, total_mv_billion=50.0)["passed"] is False


def test_evaluate_yin_breakout_and_ex_dividend_alignment():
    # 假设大阴线高点 12.0，之后 10 送 10 除权（adj_ratio = 0.5），除权后高点等价于 6.0
    bar = {"open": 5.8, "close": 6.2, "pre_close": 5.7, "vol": 20000}
    # 跨除权缺同口径换手率时，价格突破仍可判，但量能缩量必须 fail-closed 返回 None
    ev = evaluate_yin_breakout(bar, yin_high=12.0, yin_vol=35000, adj_ratio=0.5, is_limit_up=False)
    assert ev["state"] == "ok"
    assert ev["passed"] is True
    assert ev["yin_high_adj"] == 6.0
    assert ev["is_shrink_vol"] is None
    # 提供同口径换手率后，正确判为缩量突破
    ev_tr = evaluate_yin_breakout(
        bar, yin_high=12.0, yin_vol=35000, adj_ratio=0.5, is_limit_up=False,
        yin_turnover=8.0, cur_turnover=5.0,
    )
    assert ev_tr["is_shrink_vol"] is True and ev_tr["volume_metric"] == "turnover_rate_f"

    # 涨幅恰等于 5.0% -> 严格 > 5% 不通过
    bar_eq5 = {"open": 10.0, "close": 10.5, "pre_close": 10.0, "vol": 20000}
    assert evaluate_yin_breakout(bar_eq5, yin_high=10.2, yin_vol=35000)["passed"] is False
    marginal = evaluate_yin_breakout(dict(bar_eq5, pre_close=199.99, open=201., high=211.,
                                          low=200., close=209.99), yin_high=205., yin_vol=35000)
    assert marginal["passed"] and marginal["pct_chg"] == 5 and marginal["pct_chg_raw"] > 5


def test_evaluate_yin_pullback_doji_and_variant_next_day():
    doji = {"open": 12.2, "high": 12.4, "low": 12.0, "close": 12.15, "vol": 12000}
    ev_d = evaluate_yin_pullback_doji(doji, yin_high=12.0, yin_close=11.0, breakout_vol=25000, breakout_close=12.2)
    assert ev_d["passed"] is True
    # B1 修复：require_pullback=True 时缺 breakout_close 必须返回 invalid
    assert evaluate_yin_pullback_doji(doji, yin_high=12.0, yin_close=11.0, breakout_vol=25000)["state"] == "invalid"

    # 变体：一字板大阴线次日高开、开盘即最低、突破最高价 11.55
    q_var = {"open": 11.1, "high": 11.8, "low": 11.08, "price": 11.7, "pre_close": 10.8}
    ev_v = evaluate_yin_variant_next_day(q_var, yin_high=11.55, prev_was_one_word=True, mode="live")
    assert ev_v["passed"] is True
    assert ev_v["reference_price"] == 11.55

    # 非一字板前置 -> 变体不通过
    ev_v_non_ow = evaluate_yin_variant_next_day(q_var, yin_high=11.55, prev_was_one_word=False, mode="live")
    assert ev_v_non_ow["passed"] is False

    # 大幅低开 -4% -> 变体不通过
    q_low_open = {"open": 10.35, "high": 11.8, "low": 10.35, "price": 11.7, "pre_close": 10.8}
    assert evaluate_yin_variant_next_day(q_low_open, yin_high=11.55, prev_was_one_word=True, mode="live")["passed"] is False


# ---------------------------------------------------------------------------
# 2. 服务状态机全链路集成测试（入池 → 变体/标准突破 → 缩量十字星 → 归档 & 回测）
# ---------------------------------------------------------------------------


def test_scan_and_backtest_yin_break_end_to_end(tmp_path: Path):
    # 使用 2026-06 连续开放日：06-08(T0一字) -> 06-09(T1大阴) -> 06-10(T2反包变体+标准突破) -> 06-11(T3缩量十字星)
    d_t0, d_t1, d_t2, d_t3 = "2026-06-08", "2026-06-09", "2026-06-10", "2026-06-11"
    # 另一只股票 B：06-08(T0换手板) -> 06-09(T1大阴) -> 06-12(T4缩量涨停突破)
    d_t4 = "2026-06-12"

    limit_up = {
        d_t0: [
            {"code": "600111.SH", "name": "一字反包甲", "close": 11, "limit_times": 2, "industry": "军工"},
            {"code": "000222.SZ", "name": "突破标的乙", "close": 11, "limit_times": 1, "industry": "机器人"},
        ],
        d_t4: [
            {"code": "000222.SZ", "name": "突破标的乙", "close": 11.99, "limit_times": 1, "industry": "机器人"},
        ],
    }
    daily = {
        d_t0: [
            {"ts_code": "600111.SH", "open": 11.0, "high": 11.0, "low": 11.0, "close": 11.0, "pre_close": 10.0, "vol": 10000},
            {"ts_code": "000222.SZ", "open": 10.2, "high": 11.0, "low": 10.1, "close": 11.0, "pre_close": 10.0, "vol": 20000},
        ],
        d_t1: [
            {"ts_code": "600111.SH", "open": 11.5, "high": 11.55, "low": 10.5, "close": 10.7, "pre_close": 11.0, "vol": 35000},
            {"ts_code": "000222.SZ", "open": 11.4, "high": 11.5, "low": 10.4, "close": 10.6, "pre_close": 11.0, "vol": 50000},
        ],
        d_t2: [
            {"ts_code": "600111.SH", "open": 10.9, "high": 11.77, "low": 10.88, "close": 11.77, "pre_close": 10.7, "vol": 30000},
            {"ts_code": "000222.SZ", "open": 10.5, "high": 10.8, "low": 10.3, "close": 10.7, "pre_close": 10.6, "vol": 22000},
        ],
        d_t3: [
            {"ts_code": "600111.SH", "open": 11.7, "high": 11.9, "low": 11.5, "close": 11.75, "pre_close": 11.77, "vol": 15000},
            {"ts_code": "000222.SZ", "open": 10.7, "high": 11.0, "low": 10.6, "close": 10.9, "pre_close": 10.7, "vol": 18000},
        ],
        d_t4: [
            {"ts_code": "600111.SH", "open": 11.8, "high": 12.5, "low": 11.7, "close": 12.3, "pre_close": 11.75, "vol": 25000},
            {"ts_code": "000222.SZ", "open": 11.0, "high": 11.99, "low": 10.95, "close": 11.99, "pre_close": 10.9, "vol": 30000, "amount": 34600},
        ],
    }
    mv = {
        d: [
            {"ts_code": "600111.SH", "total_mv": 800000},   # 80 亿
            {"ts_code": "000222.SZ", "total_mv": 1200000},  # 120 亿
        ]
        for d in (d_t0, d_t1, d_t2, d_t3, d_t4)
    }
    adj = {
        d: [
            {"ts_code": "600111.SH", "adj_factor": 1.0},
            {"ts_code": "000222.SZ", "adj_factor": 1.0},
        ]
        for d in (d_t0, d_t1, d_t2, d_t3, d_t4)
    }
    for day in ("2026-06-15", "2026-06-16", "2026-06-17", "2026-06-18"):
        daily[day] = daily[d_t4]
        mv[day] = mv[d_t4]
        adj[day] = adj[d_t4]
    mv[d_t4][1]["total_mv"] = 2100123
    tp = _MockYinProvider(limit_up=limit_up, daily=daily, mv=mv, adj=adj)

    # T2: 600111 命中变体 + 标准突破
    rep_t2 = scan_yin_break(tp, d_t2, mode="post", watch_days=5)
    assert rep_t2["status"] == "complete"
    assert rep_t2["summary"]["variant_hit_count"] == 1
    assert rep_t2["variants"][0]["ts_code"] == "600111.SH"
    assert rep_t2["summary"]["breakout_count"] == 1
    assert rep_t2["breakouts"][0]["breakout_amount_yi"] is None
    text = render_yin_break_markdown(rep_t2)
    assert "一字反包甲" in text
    assert text.startswith("# 涨停次日放量大阴线突破")
    assert "收盘首次突破大阴线最高价" in text
    assert "收盘价尚未突破大阴线最高价" in text and "模式三" not in text

    # T3: 600111 命中突破后缩量十字星
    rep_t3 = scan_yin_break(tp, d_t3, mode="post", watch_days=5)
    assert rep_t3["summary"]["pullback_doji_count"] == 1
    assert rep_t3["pullback_dojis"][0]["ts_code"] == "600111.SH"
    assert rep_t3["pullback_dojis"][0]["breakout_is_shrink"] is True
    assert rep_t3["pullback_dojis"][0]["breakout_is_lu"] is False

    # T4: 000222 缩量涨停突破大阴线高点
    rep_t4 = scan_yin_break(tp, d_t4, mode="post", watch_days=5)
    assert rep_t4["summary"]["breakout_count"] == 1
    assert rep_t4["breakouts"][0]["ts_code"] == "000222.SZ"
    assert rep_t4["breakouts"][0]["is_shrink_vol"] is True
    assert rep_t4["breakouts"][0]["is_limit_up"] is True
    signal = rep_t4["breakouts"][0]
    assert signal["total_mv_billion"] == 120  # 大阴线日，仍按该日筛选
    assert signal["breakout_amount_yi"] == pytest.approx(0.346)
    assert signal["breakout_total_mv_yi"] == pytest.approx(210.0123)
    assert signal["breakout_margin_pct"] == pytest.approx((11.99 / 11.5 - 1) * 100, abs=1e-4)
    assert signal["prior_high_cross_count"] == 0
    assert [r[0] for r in signal["breakout_path"]] == [-3, -2, -1, 0]
    assert signal["breakout_path"][0][2] == 100
    assert signal["breakout_path"][-1][-1] > 100

    # 原子归档与 SHA-256 验签
    md = render_yin_break_markdown(rep_t4)
    assert "大阴线日总市值(亿) | 突破日成交额(亿) | 突破日总市值(亿)" in md
    assert "| 120.00 | 0.35 | 210.01 |" in md
    assert "阴线成交量为前涨停日" in md
    marginal = dict(signal, pct_chg_raw=5.003, pct_chg=5.)
    assert "5.003%" in render_yin_break_markdown(dict(rep_t4, breakouts=[marginal]))
    receipt = archive_course_model_report(rep_t4, md, input_by="pytest", archive_root=tmp_path)
    loaded = load_archived_course_model_report("yin-break", d_t4, archive_root=tmp_path)
    assert loaded["content_sha256"] == receipt["content_sha256"]

    # live 模式新鲜度守卫
    now = datetime(2026, 6, 10, 9, 45, 0, tzinfo=SH)
    sina = _MockSina([
        {
            "code": "600111.SH",
            "open": 10.9,
            "high": 11.7,
            "low": 10.88,
            "price": 11.65,
            "pre_close": 10.7,
            "volume": 2_000_000,
            "quote_date": "2026-06-10",
            "quote_time": "09:44:30",
        },
        {
            "code": "000222.SZ",
            "open": 10.5,
            "high": 10.8,
            "low": 10.4,
            "price": 10.6,
            "pre_close": 10.6,
            "volume": 1_000_000,
            "quote_date": "2026-06-09",  # 陈旧跨日
            "quote_time": "15:00:00",
        },
    ])
    rep_live = scan_yin_break(tp, d_t2, mode="live", sina_provider=sina, watch_days=5, now=now)
    assert rep_live["status"] == "partial"
    assert rep_live["variants"][0]["closed_above"] is None
    assert rep_live["breakouts"][0]["close"] is None
    assert rep_live["breakouts"][0].get("breakout_total_mv_yi") is None
    assert rep_live["breakouts"][0].get("breakout_amount_yi") is None
    assert rep_live["breakouts"][0]["price"] == 11.65
    assert rep_live["breakouts"][0]["breakout_path"][-1][-1] == pytest.approx(11.65 / 11.55 * 100)
    live_text = render_yin_break_markdown(rep_live)
    assert "实时价" in live_text
    assert "突破日成交额" not in live_text
    assert "盘中突破大阴线最高价（待收盘确认）" in live_text
    assert "收盘首次突破大阴线最高价" not in live_text
    assert rep_live["summary"]["variant_hit_count"] == 1
    assert rep_live["summary"]["stale_or_missing_count"] == 1

    # 盘中 09:45 累计量能不得冒充全天缩量十字星（M6 修复），同时核验除权日实时拉取与缺行情隔离
    ts = datetime(2026, 6, 11, 9, 45, tzinfo=SH)
    adj[d_t3][0]["adj_factor"] = 2.0
    quote = dict(code="600111.SH", open=5.85, high=5.95, low=5.75, price=5.875, pre_close=5.885,
                 volume=1_500_000, quote_date=d_t3, quote_time="09:44:30")
    live = scan_yin_break(tp, d_t3, mode="live", sina_provider=_MockSina([quote]), watch_days=5, now=ts)
    assert live["pullback_dojis"] == []
    assert live["summary"]["stale_or_missing_count"] == 1
    adj[d_t3][0]["adj_factor"] = 1.0

    for day in ("2026-06-19", "2026-06-22"):
        daily[day] = daily[d_t4]
        mv[day] = mv[d_t4]
        adj[day] = adj[d_t4]
    # 回测冒烟
    bt = backtest_yin_break(tp, end_date="2026-06-22", days=5, watch_days=5)
    assert bt["status"] == "complete"
    assert bt["summary"]["breakout_all"]["count"] >= 1
    assert "tradable" in bt["summary"]["breakout_all"]
    assert "标准突破·全样本" in render_yin_break_backtest_markdown(bt)


def test_cli_yin_break_save_requires_input_by(capsys: pytest.CaptureFixture[str]):
    parser = cli.build_parser()
    assert "涨停次日放量大阴线突破" in parser.format_help()
    args = parser.parse_args(["yin-break", "--date", "2026-06-10", "--save", "--json"])
    tp = _MockYinProvider(limit_up={}, daily={}, mv={}, adj={})
    assert cli.run_yin_break(args, tushare_provider=tp) == 2
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "error"


@pytest.mark.parametrize("option,value", [
    ("--max-mv", "-1"), ("--max-mv", "nan"), ("--max-mv", "inf"),
    ("--watch-days", "4"), ("--watch-days", "121"), ("--min-vol-ratio", "nan"),
    ("--min-vol-ratio", "0"),
])
def test_invalid_settings_are_rejected_before_fetch(option, value, monkeypatch):
    monkeypatch.setattr(cli, "_init_tushare_provider", lambda: pytest.fail("不应取数"))
    for prefix in (["yin-break"], ["backtest", "yin-break"]):
        assert cli.main([*prefix, option, value]) == 2


def test_partial_forward_windows_never_supply_extremes():
    from services.course_model_yin_break import _MarketDayCache, _forward_qfq_outcomes
    days = ["2026-06-08", "2026-06-09", "2026-06-10", "2026-06-11", "2026-06-12"]
    tp = _MockYinProvider(limit_up={}, daily={}, mv={}, adj={})
    for missing in [False, True]:
        if missing:
            tp._adj[days[2]] = []
        cache = _MarketDayCache(tp)
        result = _forward_qfq_outcomes(cache, days, "000001.SZ", 0, 10, 1)
        assert result["max_high_5d_pct"] is None
        assert (result["max_high_3d_pct"] is None) == missing
        assert (result["min_low_3d_pct"] is None) == missing
        assert bool(cache.source_errors) == missing


@pytest.mark.parametrize("problem", ["duplicate", "wrong_day", "missing", "wrong_close", "streak", "suspended"])
def test_candidate_data_integrity(problem):
    code = "600111.SH"
    first, second = "2026-06-08", "2026-06-09"
    item = dict(code=code, name="甲", close=11, limit_times=1)
    prev = dict(ts_code=code, open=11, high=11, low=11, close=11, pre_close=10, vol=10)
    yin = dict(ts_code=code, open=11.5, high=11.6, low=10, close=10.5, pre_close=11, vol=30)
    factor = dict(ts_code=code, adj_factor=1)
    tp = _MockYinProvider(limit_up={first:[item]}, daily={first:[prev], second:[yin]},
                          mv={second:[dict(ts_code=code, total_mv=10000)]}, adj={first:[factor], second:[factor]})
    assert scan_yin_break(tp, second, watch_days=5)["summary"]["new_entry_count"] == 1
    if problem == "duplicate":
        tp._adj[second].append(dict(factor, adj_factor=2))
    elif problem == "wrong_day":
        tp._mv[second][0]["trade_date"] = first
    elif problem == "streak":
        item["limit_times_verified"] = False
    elif problem == "wrong_close":
        item["close"] = 10.8
    else:
        tp._daily[second] = []
        if problem == "suspended":
            tp.get_suspend_list = lambda d: DataResult(data=[dict(ts_code=code, trade_date=d,
                suspend_type="S", suspend_timing=None)], source="mock:suspend_d")
    report = scan_yin_break(tp, second, watch_days=5)
    assert not report["new_entries"]
    assert report["status"] == ("empty" if problem == "suspended" else "partial")
    assert bool(report["suspended"]) == (problem == "suspended")


@pytest.mark.parametrize("amount", [None, 0, -1, float("nan"), True])
def test_breakout_metrics_reuse_daily_basic_and_keep_gaps(amount, monkeypatch):
    from services.course_model_yin_break import _MarketDayCache, _breakout_day_metrics

    code, day = "600111.SH", "2026-06-10"
    tp = _MockYinProvider(limit_up={}, daily={}, adj={}, mv={
        day: [dict(ts_code=code, total_mv=644726.3737, turnover_rate_f=7.4354)]
    })
    cache = _MarketDayCache(tp)
    cache.get_turnover_pair_map(day)
    monkeypatch.setattr(tp, "get_daily_basic", lambda _: pytest.fail("重复查询每日指标"))
    metrics = _breakout_day_metrics(cache, day, code, {"amount": amount})
    assert metrics["breakout_amount_yi"] is None
    assert metrics["breakout_total_mv_yi"] == pytest.approx(64.47263737)
    missing = _breakout_day_metrics(cache, day, "000222.SZ", {"amount": 150657.005})
    assert missing["breakout_total_mv_yi"] is None
    assert missing["breakout_amount_yi"] == pytest.approx(1.50657005)


def test_breakout_rejects_undated_daily_basic(monkeypatch):
    from services.course_model_yin_break import _MarketDayCache, _breakout_day_metrics

    tp = _MockYinProvider(limit_up={}, daily={}, adj={}, mv={})
    row = dict(ts_code="600111.SH", total_mv=644726.3737, turnover_rate_f=7.4354)
    monkeypatch.setattr(tp, "get_daily_basic", lambda _: DataResult(data=[row], source="mock"))
    cache = _MarketDayCache(tp)
    metrics = _breakout_day_metrics(cache, "2026-12-16", row["ts_code"], {"amount": 150657.005})
    assert metrics["breakout_total_mv_yi"] is None
    assert metrics["breakout_amount_yi"] == pytest.approx(1.50657005)
    assert cache.source_errors


def test_thresholds_do_not_round_up():
    from services.course_model_yin_break import _MarketDayCache, _forward_qfq_outcomes
    bar = dict(open=10, high=10, low=10, close=10, pre_close=9, vol=1000)
    entry = evaluate_yin_bar_entry(bar, dict(bar, close=9, low=9, vol=2996),
                                   prev_limit_times=1, total_mv_billion=15)
    assert entry["vol_ratio"] < 3
    breakout = evaluate_yin_breakout(bar, 9, 1000)
    assert not breakout["is_expand_vol"] and not breakout["is_shrink_vol"]
    days = ["2026-06-08", "2026-06-09"]
    row = dict(bar, ts_code="600111.SH", high=10.2996)
    tp = _MockYinProvider(limit_up={}, daily={days[1]:[row]}, mv={},
                          adj={days[1]:[dict(ts_code="600111.SH", adj_factor=1)]})
    result = _forward_qfq_outcomes(_MarketDayCache(tp), days, "600111.SH", 0, 10, 1)
    assert result["t1"]["high_pct"] == pytest.approx(2.996)


def test_codex_review_regressions_volume_split_doji_macd_and_tradable():
    """针对 Codex 审查 S2/S3/S4/S7/M2/M4/M5/M6/M7 的核心回归单测。"""
    from services.course_model_scanner import _quotes_by_code, _streak
    from services.course_model_yin_break import simulate_tradable_exit, simulate_yin_break_window
    from utils.course_models import evaluate_20cm_amplitude, macd_dif_breakout

    # 1) S4: 10 送 10 除权（原始 vol 翻倍但换手率未变）-> 不得误判放量入池或放量突破
    prev = dict(open=11, high=11, low=11, close=11, pre_close=10, vol=100)
    yin_split = dict(open=5.75, high=5.8, low=5.2, close=5.3, pre_close=5.5, vol=200)
    ev_in_tr = evaluate_yin_bar_entry(
        prev, yin_split, prev_limit_times=1, total_mv_billion=50.0,
        prev_turnover=4.0, yin_turnover=4.0, cross_ex_date=True,
    )
    assert ev_in_tr["state"] == "ok" and ev_in_tr["vol_ok"] is False and ev_in_tr["volume_metric"] == "turnover_rate_f"
    # 跨除权日且缺换手率 -> fail-closed invalid，拒绝拿未复权 vol 硬算
    ev_in_missing = evaluate_yin_bar_entry(
        prev, yin_split, prev_limit_times=1, total_mv_billion=50.0, cross_ex_date=True,
    )
    assert ev_in_missing["state"] == "invalid"

    # 突破日跨 10 送 10：原 vol 从 100 变 150，但同口径换手率从 8% 降到 6% -> 正确判为缩量突破
    brk_split = dict(open=5.6, high=6.2, low=5.5, close=6.2, pre_close=5.5, vol=150)
    ev_brk_tr = evaluate_yin_breakout(
        brk_split, yin_high=11.6, yin_vol=100, adj_ratio=0.5, yin_turnover=8.0, cur_turnover=6.0,
    )
    assert ev_brk_tr["passed"] is True and ev_brk_tr["is_shrink_vol"] is True
    # 突破跨除权且缺换手率 -> is_shrink_vol 为 None（未知不硬判）
    ev_brk_no_tr = evaluate_yin_breakout(brk_split, yin_high=11.6, yin_vol=100, adj_ratio=0.5)
    assert ev_brk_no_tr["is_shrink_vol"] is None

    # 2) M2: 四价相同的一字板不得被判定为缩量回踩十字星；跳空高开无真实回踩亦不得判为回踩
    one_word_up = dict(open=13.0, high=13.0, low=13.0, close=13.0, vol=1000)
    ev_ow_doji = evaluate_yin_pullback_doji(one_word_up, yin_high=12.0, yin_close=11.0, breakout_vol=20000, breakout_close=12.5)
    assert ev_ow_doji["passed"] is False and ev_ow_doji["not_one_word"] is False

    gap_up_no_pullback = dict(open=12.8, high=13.0, low=12.6, close=12.85, vol=8000)
    ev_gap = evaluate_yin_pullback_doji(
        gap_up_no_pullback, yin_high=12.0, yin_close=11.0, breakout_vol=20000, breakout_close=12.5,
    )
    assert ev_gap["passed"] is False and ev_gap["pulled_back"] is False

    # 3) M5: MACD lookback=120 必须预留暖机段，121 根不足必须返回 insufficient
    assert macd_dif_breakout([10.0] * 120 + [11.0], lookback=120)["state"] == "insufficient"
    assert macd_dif_breakout([10.0] * 180 + [11.0], lookback=120)["state"] == "ok"

    # 4) M6: 模式二跌停下限守卫（昨收 10 最低 1 异常价判 invalid）
    assert evaluate_20cm_amplitude({"pre_close": 10.0, "high": 10.3, "low": 1.0, "price": 10.1})["state"] == "invalid"

    # 5) M4: _quotes_by_code 交叉代码冲突同时隔离双方；_streak 拒绝 bool
    qm = _quotes_by_code([
        {"ts_code": "000001.SZ", "code": "000001.SZ", "trade_date": "20260610", "open": 10, "high": 11, "low": 9, "close": 10.5},
        {"ts_code": "000002.SZ", "code": "000001.SZ", "trade_date": "20260610", "open": 10, "high": 11, "low": 9, "close": 10.5},
    ], "2026-06-10")
    assert "000001.SZ" not in qm and "000002.SZ" not in qm
    assert _streak({"limit_times": True}) is None

    # 6) M7: open_days 非严格递增必须报错
    tp = _MockYinProvider(limit_up={}, daily={}, mv={}, adj={})
    from services.course_model_yin_break import _MarketDayCache
    with pytest.raises(ValueError):
        simulate_yin_break_window(_MarketDayCache(tp), ["2026-06-08", "2026-06-08"])

    # 7) S2 & S7: 可成交/可退出状态机（T+1 一字涨停买不到 -> entry_blocked；T+2 一字跌停卖不出 -> 顺延至 T+3）
    fwd_lu = {"t1": {"open_pct": 10.0, "high_pct": 10.0, "low_pct": 10.0, "close_pct": 10.0, "is_one_word_up": True, "is_one_word_down": False}}
    assert simulate_tradable_exit(fwd_lu, entry_mode="t1_open")["status"] == "entry_blocked"

    fwd_ld = {
        "t1": {"open_pct": -3.0, "high_pct": -1.0, "low_pct": -10.0, "close_pct": -10.0, "is_one_word_up": False, "is_one_word_down": False},
        "t2": {"open_pct": -19.0, "high_pct": -19.0, "low_pct": -19.0, "close_pct": -19.0, "is_one_word_up": False, "is_one_word_down": True},
        "t3": {"open_pct": -27.0, "high_pct": -24.0, "low_pct": -27.0, "close_pct": -26.8, "is_one_word_up": False, "is_one_word_down": False},
    }
    sim_ld = simulate_tradable_exit(fwd_ld, entry_mode="t1_open", hold_days=1, cost_pct=0.20)
    assert sim_ld["status"] == "exited_after_block"
    assert sim_ld["exit_blocked"] is True
    assert sim_ld["exit_day"] == "t3"
    assert sim_ld["net_close_pct"] < -24.0


def test_codex_round2_regressions_t4_exit_incomplete_turnover_and_invariants():
    """针对第二轮 Codex 复审 A1/A2/A3/A4/B1/B7/B9/C1/C2/C4 的精准回归单测。"""
    from services.course_model_yin_break import (
        _MarketDayCache,
        _forward_qfq_outcomes,
        simulate_tradable_exit,
        simulate_yin_break_window,
    )

    # A1: 连续跌停 T+2/T+3，T+4 首次开板必须于 t4 退出，绝不跳至 t5
    fwd_t4 = {
        "t1": {"open_pct": 0.0, "high_pct": 2.0, "low_pct": -11.5, "close_pct": -10.0, "is_one_word_up": False, "is_one_word_down": False},
        "t2": {"open_pct": -19.0, "high_pct": -19.0, "low_pct": -19.0, "close_pct": -19.0, "is_one_word_up": False, "is_one_word_down": True},
        "t3": {"open_pct": -27.0, "high_pct": -27.0, "low_pct": -27.0, "close_pct": -27.0, "is_one_word_up": False, "is_one_word_down": True},
        "t4": {"open_pct": -28.0, "high_pct": -22.0, "low_pct": -29.0, "close_pct": -23.0, "is_one_word_up": False, "is_one_word_down": False},
        "t5": {"open_pct": -24.0, "high_pct": -20.0, "low_pct": -31.0, "close_pct": -30.0, "is_one_word_up": False, "is_one_word_down": False},
    }
    sim4 = simulate_tradable_exit(fwd_t4, entry_mode="t1_open", hold_days=1, cost_pct=0.20)
    assert sim4["status"] == "exited_after_block"
    assert sim4["exit_day"] == "t4"
    # A4②: T+2/T+3 锁死日高点(-19%)不得计入可执行最高，exitable_max_high 必须取 T+4 的 -22% 扣费
    assert sim4["exitable_max_high_pct"] < -21.5
    assert sim4["exitable_max_high_pct_raw"] >= sim4["net_close_pct_raw"]
    # A4①: T+1 当日最低 -11.5% 已被纳入全程风控（且整体 worst_low 为 T+4 的 -29%）
    assert sim4["holding_worst_low_pct"] == -29.0

    # A4① 单独验证 T+1 开盘后日内急跌 -11.53%、T+2 反抽收正时 holding_worst_low 仍记录 -11.53%
    fwd_t1_dip = {
        "t1": {"open_pct": 0.0, "high_pct": 1.0, "low_pct": -11.53, "close_pct": 0.5, "is_one_word_up": False, "is_one_word_down": False},
        "t2": {"open_pct": 1.0, "high_pct": 5.0, "low_pct": 0.71, "close_pct": 3.0, "is_one_word_up": False, "is_one_word_down": False},
    }
    sim_dip = simulate_tradable_exit(fwd_t1_dip, entry_mode="t1_open", hold_days=1, cost_pct=0.20)
    assert sim_dip["holding_worst_low_pct"] == -11.53

    # A2: 目标退出日缺失（非停牌）不得静默顺延，必须返回 exit_path_incomplete
    fwd_missing_t3 = {
        "t1": {"open_pct": 0.0, "high_pct": 1.0, "low_pct": -1.0, "close_pct": 0.5, "is_one_word_up": False, "is_one_word_down": False},
        "t2": {"open_pct": 0.5, "high_pct": 1.2, "low_pct": -2.0, "close_pct": -1.0, "is_one_word_up": False, "is_one_word_down": False},
        "t4": {"open_pct": -1.0, "high_pct": 6.0, "low_pct": -2.0, "close_pct": 3.3, "is_one_word_up": False, "is_one_word_down": False},
        "suspended_days": [],
    }
    assert simulate_tradable_exit(fwd_missing_t3, entry_mode="t0_close", hold_days=3)["status"] == "exit_path_incomplete"

    # A2: 若 t3 为已核实全天停牌，则顺延至 t4 且 t4 必须计入 exitable_max_high >= net_close
    fwd_susp_t3 = {**fwd_missing_t3, "suspended_days": [3]}
    sim_susp = simulate_tradable_exit(fwd_susp_t3, entry_mode="t0_close", hold_days=3, cost_pct=0.20)
    assert sim_susp["status"] == "exited_after_block" and sim_susp["exit_day"] == "t4"
    assert sim_susp["exitable_max_high_pct_raw"] >= sim_susp["net_close_pct_raw"]

    # A3: 换手率双日期同口径比较，绝不混用 free(10%) 与 total(4%)；缺前因子禁止回退未复权 vol
    prev = dict(open=11, high=11, low=11, close=11, pre_close=10, vol=100)
    yin = dict(open=11.5, high=11.55, low=10.5, close=10.7, pre_close=11, vol=200)
    ev_same_t = evaluate_yin_bar_entry(
        prev, yin, prev_limit_times=1, total_mv_billion=50.0,
        prev_turnover_f=None, prev_turnover_t=4.0, yin_turnover_f=10.0, yin_turnover_t=5.0,
    )
    assert ev_same_t["volume_metric"] == "turnover_rate"
    assert ev_same_t["vol_ratio"] == pytest.approx(1.25)
    assert ev_same_t["passed"] is False  # 同口径 1.25x < 2.0x，不得被混用误判为 2.5x！

    ev_unknown_af = evaluate_yin_bar_entry(
        prev, yin, prev_limit_times=1, total_mv_billion=50.0,
        factor_known=False,
    )
    assert ev_unknown_af["state"] == "invalid"

    # B9: 非法状态机参数必须 ValueError
    for bad_kw in [
        dict(entry_mode="bad"),
        dict(hold_days=0),
        dict(entry_mode="t1_open", hold_days=5),
        dict(cost_pct=-0.1),
        dict(cost_pct=float("nan")),
    ]:
        with pytest.raises(ValueError):
            simulate_tradable_exit(fwd_t1_dip, **bad_kw)

    # C2: 原始净收益 +0.003% 虽四舍五入为 0.00%，但 net_close_positive 仍为 True
    fwd_tiny = {"t1": {"open_pct": 0.0, "high_pct": 0.5, "low_pct": -0.5, "close_pct": 0.203252, "is_one_word_up": False, "is_one_word_down": False}}
    sim_tiny = simulate_tradable_exit(fwd_tiny, entry_mode="t0_close", hold_days=1, cost_pct=0.20)
    assert sim_tiny["net_close_pct"] == 0.0
    assert sim_tiny["net_close_positive"] is True

    # C4: 非标准混合日期格式重复（2026-06-08 vs 20260608）必须被拒绝
    tp = _MockYinProvider(limit_up={}, daily={}, mv={}, adj={})
    with pytest.raises(ValueError):
        simulate_yin_break_window(_MarketDayCache(tp), ["2026-06-08", "20260608"])

    # B7: suspend_d 含 None 行不得抛 AttributeError
    tp.get_suspend_list = lambda d: DataResult(data=[None], source="mock")
    assert _MarketDayCache(tp).suspended_without_bar("2026-06-08", "600111.SH") is False

    # A1 验证 _forward_qfq_outcomes 默认保存 t4
    days6 = ["2026-06-08", "2026-06-09", "2026-06-10", "2026-06-11", "2026-06-12", "2026-06-15"]
    bar = dict(ts_code="600111.SH", open=10, high=10.5, low=9.8, close=10.2, pre_close=10, vol=1000)
    tp6 = _MockYinProvider(
        limit_up={},
        daily={d: [bar] for d in days6},
        mv={},
        adj={d: [dict(ts_code="600111.SH", adj_factor=1.0)] for d in days6},
    )
    fwd6 = _forward_qfq_outcomes(_MarketDayCache(tp6), days6, "600111.SH", 0, 10.0, 1.0, signal_high=10.5)
    assert all(f"t{h}" in fwd6 for h in (1, 2, 3, 4, 5))


def test_codex_round3_yearly_validation_and_suspended_compact_cache():
    """针对第三轮复审严重 1~4 及精简缓存停牌识别、布尔 breakout_close 的专项单测。"""
    from services.course_model_yearly import _check_tradable_invariants, run_yearly_validation
    from services.course_model_yin_break import _MarketDayCache, _forward_qfq_outcomes

    # 1) B1: breakout_close=True (bool) 必须拒绝
    doji = {"open": 12.2, "high": 12.4, "low": 12.0, "close": 12.15, "vol": 12000}
    assert evaluate_yin_pullback_doji(doji, yin_high=12.0, yin_close=11.0, breakout_vol=25000, breakout_close=True)["state"] == "invalid"

    # 2) 中等3: 精简缓存后当日 daily map 为空字典 {} 时，仍须识别已核实全天停牌
    days4 = ["2026-06-08", "2026-06-09", "2026-06-10", "2026-06-11"]
    bar_ok = dict(ts_code="600111.SH", open=10, high=10.5, low=9.8, close=10.2, pre_close=10, vol=1000)
    tp_s = _MockYinProvider(
        limit_up={},
        daily={days4[0]: [bar_ok], days4[1]: [bar_ok], days4[2]: [bar_ok], days4[3]: [bar_ok]},
        mv={},
        adj={d: [dict(ts_code="600111.SH", adj_factor=1.0)] for d in days4},
    )
    tp_s.get_suspend_list = lambda d: DataResult(
        data=[dict(ts_code="600111.SH", trade_date=d, suspend_type="S", suspend_timing=None)] if d == days4[2] else [],
        source="mock:suspend_d",
    )
    cache_s = _MarketDayCache(tp_s)
    cache_s._daily[days4[2]] = {}  # 模拟 retain_outcomes_only 精简为空字典
    fwd_s = _forward_qfq_outcomes(cache_s, days4, "600111.SH", 0, 10.0, 1.0)
    assert fwd_s["suspended_days"] == [2]
    assert 2 not in fwd_s["missing_days"]

    # 3) 严重4: warmup_macd=0 等非法参数必须直接 ValueError，彻底封死负下标前视
    with pytest.raises(ValueError):
        run_yearly_validation(tp_s, end_date="2026-06-15", days=1, warmup_macd=0)
    with pytest.raises(ValueError):
        run_yearly_validation(tp_s, end_date="2026-06-15", days=1, warmup_macd=60)

    # 4) 严重3: 空来源/空记录/缺少 exitable_max_high / 缺日无标记顺延时，不变量自检必须 False
    assert _check_tradable_invariants([], has_valid_sources=False)["all_passed"] is False
    assert _check_tradable_invariants([], has_valid_sources=True)["all_passed"] is False
    bad_rec = {
        "forward": {"covered_days": [1, 3], "missing_days": [2]},
        "tradable": {"status": "filled_and_exited", "exit_day": "t3", "net_close_pct_raw": 1.0, "exitable_max_high_pct_raw": None},
    }
    inv_bad = _check_tradable_invariants([bad_rec], has_valid_sources=True)
    assert inv_bad["all_passed"] is False
    assert inv_bad["missing_exitable_high_violations"] == 1
    assert inv_bad["unmarked_gap_roll_violations"] == 1

    # 5) 严重3: 全源失败时 run_yearly_validation 返回 status="source_failed" 且 invariants.all_passed=False
    class _EmptyProvider:
        def get_trade_calendar(self, d):
            return DataResult(data=_build_full_year_calendar(date.fromisoformat(d).year), source="mock")
        def get_market_daily_quotes(self, d):
            return DataResult(data=None, source="mock", error="down")
        def get_limit_up_list(self, d):
            return DataResult(data=None, source="mock", error="down")
        def get_daily_basic(self, d):
            return DataResult(data=None, source="mock", error="down")
        def get_adj_factor(self, d):
            return DataResult(data=None, source="mock", error="down")
        def get_stock_limit_prices(self, d):
            return DataResult(data=None, source="mock", error="down")

    fail_res = run_yearly_validation(_EmptyProvider(), end_date="2026-10-15", days=2, warmup_macd=140, watch_days=5)
    assert fail_res["status"] == "source_failed"
    assert fail_res["invariants"]["all_passed"] is False
    assert fail_res["m1_meta"]["hits"] is None
    assert fail_res["m2_meta"]["hits"] is None
    assert fail_res["m2_meta"]["missing_days"] == 2
    assert len(fail_res["open_days"]) == 147
    assert len(fail_res["day_coverage"]) == 147

    # 6) 严重1 & 严重2: 年度模式一绝不压缩历史缺口日；年度模式二严格按真实 down_limit 拒收跌破跌停价的坏行
    cal_rows = _build_full_year_calendar(2026)
    open_list = [f"{r['cal_date'][:4]}-{r['cal_date'][4:6]}-{r['cal_date'][6:]}" for r in cal_rows if r["is_open"]]
    # 取 147 个连续开放日，warmup=140, days=2, tail=5
    seq = open_list[:147]
    sig_day = seq[140]
    prev_day = seq[139]
    gap_day = seq[80]  # 历史窗口中某天缺因子 -> 必须隔离，绝不压缩！

    class _StrictYearlyProvider:
        def get_trade_calendar(self, d):
            return DataResult(data=_build_full_year_calendar(date.fromisoformat(d).year), source="mock")
        def get_market_daily_quotes(self, d):
            rows = [
                # 600111 模拟模式一涨停股
                dict(ts_code="600111.SH", trade_date=d.replace("-", ""), open=10, high=11, low=9.9, close=11 if d == sig_day else 10, pre_close=10, vol=10000),
                # 300100 模拟模式二 20cm 昨日非一字涨停 + 今日最低 11.0 低于真实跌停价 11.50
                dict(ts_code="300100.SZ", trade_date=d.replace("-", ""), open=10.5 if d == prev_day else 12.0,
                     high=12.0 if d == prev_day else 12.6, low=10.4 if d == prev_day else 11.0,
                     close=12.0 if d == prev_day else 12.1, pre_close=10.0 if d == prev_day else 12.0, vol=10000),
            ]
            return DataResult(data=rows, source="mock")
        def get_limit_up_list(self, d):
            if d == prev_day:
                return DataResult(data={"trade_date": d, "count": 1, "stocks": [dict(code="300100.SZ", name="测试20cm", close=12.0, limit_times=1)]}, source="mock")
            if d == sig_day:
                return DataResult(data={"trade_date": d, "count": 1, "stocks": [dict(code="600111.SH", name="测试10cm", close=11.0, limit_times=1)]}, source="mock")
            return DataResult(data={"trade_date": d, "count": 0, "stocks": []}, source="mock")
        def get_daily_basic(self, d):
            rows = [
                dict(ts_code="600111.SH", trade_date=d.replace("-", ""), total_mv=500000, turnover_rate_f=5.0, turnover_rate=4.0),
                dict(ts_code="300100.SZ", trade_date=d.replace("-", ""), total_mv=500000, turnover_rate_f=5.0, turnover_rate=4.0),
            ]
            return DataResult(data=rows, source="mock")
        def get_adj_factor(self, d):
            if d == gap_day:
                return DataResult(data=None, source="mock", error="gap")
            rows = [
                dict(ts_code="600111.SH", trade_date=d.replace("-", ""), adj_factor=1.0),
                dict(ts_code="300100.SZ", trade_date=d.replace("-", ""), adj_factor=1.0),
            ]
            return DataResult(data=rows, source="mock")
        def get_stock_limit_prices(self, d):
            rows = [
                dict(ts_code="300100.SZ", trade_date=d.replace("-", ""), up_limit=14.40, down_limit=11.50),
                dict(ts_code="600111.SH", trade_date=d.replace("-", ""), up_limit=11.00, down_limit=9.00),
            ]
            return DataResult(data=rows, source="mock")

    strict_res = run_yearly_validation(_StrictYearlyProvider(), end_date=seq[-1], days=2, warmup_macd=140, watch_days=5)
    assert strict_res["m1_meta"]["window_incomplete_excluded"] == 1
    assert strict_res["m1_meta"]["hits"] is None  # 全部缺口不能报零命中
    assert strict_res["m2_meta"]["excluded_invalid_quote"] == 1
    assert strict_res["m2_meta"]["hits"] is None  # 严格按真实 down_limit=11.50 拒绝最低价 11.00
    assert strict_res["status"] == "partial"

    class MissingFloor(_StrictYearlyProvider):
        def get_stock_limit_prices(self, d):
            result = super().get_stock_limit_prices(d)
            result.data[0].pop("down_limit")
            return result

    gap = run_yearly_validation(MissingFloor(), end_date=seq[-1], days=2, warmup_macd=140, watch_days=5)
    assert gap["m2_meta"]["hits"] is None and gap["m2_meta"]["excluded_missing_limits"] == 1


@pytest.mark.parametrize(
    ("first_open", "first_close", "factor", "later_hit"),
    [
        (11.30, 11.60, 1, False),  # 先收过高点，涨幅不足 5%
        (11.70, 11.60, 1, False),  # 首次站上当日收阴也耗尽机会
        (11.30, 11.55, 1, True),   # 恰等于，不算突破
        (11.30, 11.45, 1, True),   # 上影线越过不算
        (5.65, 5.80, 2, False),    # 除权后高点为 5.775
        (5.65, 5.77, 2, True),
        (11.30, 11.45, None, False),  # 因子缺失，无法证明首次
    ],
)
def test_first_close_above_yin_high(first_open, first_close, factor, later_hit):
    from services.course_model_yin_break import (
        _MarketDayCache,
        simulate_yin_break_window,
    )

    code = "000409.SZ"
    days = [f"2026-06-{n:02}" for n in (8, 9, 10, 11, 12, 15)]
    scale = factor or 1
    bars = [
        (10.50, 11, 10.40, 11, 10, 100),
        (11.50, 11.55, 10.50, 10.70, 11, 300),
        (11.00, 11.40, 10.90, 11.30, 10.70, 150),
        (first_open, 11.80 / scale, 11.10 / scale, first_close, 11.30 / scale, 150),
        (11.10 / scale, 11.20 / scale, 10.90 / scale, 11 / scale, first_close, 120),
        (11 / scale, 12 / scale, 10.90 / scale, 12 / scale, 11 / scale, 200),
    ]
    keys = ("open", "high", "low", "close", "pre_close", "vol")
    tp = _MockYinProvider(
        limit_up={days[0]: [{"code": code, "name": "样本", "close": 11, "limit_times": 1}]},
        daily={d: [{"ts_code": code, **dict(zip(keys, bar))}] for d, bar in zip(days, bars)},
        mv={d: [{"ts_code": code, "total_mv": 500000}] for d in days},
        adj={d: [{"ts_code": code, "adj_factor": 1 if i < 3 else factor if i == 3 else scale}]
             for i, d in enumerate(days)},
    )
    report = scan_yin_break(tp, days[-1], watch_days=5)
    assert bool(report["breakouts"]) is later_hit
    assert report["status"] == ("partial" if factor is None else "complete" if later_hit else "empty")
    compact = simulate_yin_break_window(_MarketDayCache(tp), days, retain_outcomes_only=True)
    assert [r["signal_date"] for r in compact["all_breakouts"]] == ([days[-1]] if later_hit else [])
    assert not compact["all_pullback_dojis"]
    before = simulate_yin_break_window(_MarketDayCache(tp), days[:-1])
    assert (code in before["next_live_codes"]) is later_hit
    live = simulate_yin_break_window(
        _MarketDayCache(tp), days, live_last_day_quotes={code: tp._daily[days[-1]][0]}
    )
    assert bool(live["last_day"]["breakouts"]) is later_hit
    if later_hit:
        assert report["breakouts"][0]["first_close_confirmed"] is True
        assert live["last_day"]["breakouts"][0]["first_close_confirmed"] is None
        assert report["breakouts"][0]["prior_high_cross_count"] == 1
        assert report["breakouts"][0]["breakout_path"][-3][4] <= 100


def _replay_watch_window(bars, *, limits=(0,), watch_days=5, suspended=()):
    from services.course_model_yin_break import _MarketDayCache, simulate_yin_break_window

    code = "000409.SZ"
    days = [f"2026-06-{n:02}" for n in (8, 9, 10, 11, 12, 15)][:len(bars)]
    keys = ("open", "high", "low", "close", "pre_close", "vol")
    provider = _MockYinProvider(
        limit_up={days[i]: [dict(code=code, name="样本", close=bars[i][3], limit_times=1)] for i in limits},
        daily={day: [dict(ts_code=code, **dict(zip(keys, bar)))] for day, bar in zip(days, bars) if bar},
        mv={day: [dict(ts_code=code, total_mv=500000)] for day in days},
        adj={day: [dict(ts_code=code, adj_factor=1)] for day in days},
    )
    provider.get_suspend_list = lambda day: DataResult(
        [dict(ts_code=code, trade_date=day, suspend_type="S", suspend_timing="")] if day in suspended else [],
        "mock:suspend",
    )
    cache = _MarketDayCache(provider)
    return simulate_yin_break_window(cache, days, watch_days=watch_days), cache


def test_watch_last_day_remains_visible_then_expires_before_breakout():
    bars = [(10.5, 11, 10.4, 11, 10, 100), (11.5, 11.55, 10.5, 10.7, 11, 300),
            (11, 11.4, 10.9, 11.3, 10.7, 150), (11.3, 12, 11.2, 12, 11.3, 100)]
    last, _ = _replay_watch_window(bars[:3], watch_days=1)
    active, = last["last_day"]["active_pool"]
    assert (active["age_days"], active["yin_high_adj"], active["dist_to_high_pct"]) == (1, 11.55, 2.21)
    assert last["next_live_codes"] == []
    expired, _ = _replay_watch_window(bars, watch_days=1)
    assert not expired["last_day"]["active_pool"] and not expired["all_breakouts"]


@pytest.mark.parametrize("halt", [True, False])
def test_missing_bar_only_preserves_watch_with_full_day_halt(halt):
    bars = [(10.5, 11, 10.4, 11, 10, 100), (11.5, 11.55, 10.5, 10.7, 11, 300),
            None, (11, 11.7, 10.9, 11.7, 10.7, 150)]
    sim, cache = _replay_watch_window(bars, suspended=["2026-06-10"] if halt else [])
    assert bool(sim["all_breakouts"]) is halt
    assert bool(cache.exclusions) is halt
    assert any("突破窗口缺行情" in msg for msg in cache.source_errors) is (not halt)


def test_new_breakout_supersedes_only_the_prior_pullback_watch():
    bars = [(10.5, 11, 10.4, 11, 10, 100), (11.5, 11.55, 10.5, 10.7, 11, 300),
            (11, 11.77, 10.9, 11.77, 10.7, 100), (12, 12.05, 11.1, 11.3, 11.77, 350),
            (11.5, 12.2, 11.5, 12.2, 11.3, 180)]
    sim, _ = _replay_watch_window(bars, limits=(0, 2))
    assert len(sim["all_breakouts"]) == 2
    assert sim["superseded_breakouts"] == [
        dict(ts_code="000409.SZ", old_breakout_date="2026-06-10", new_breakout_date="2026-06-12")
    ]
    assert not sim["all_pullback_dojis"]


def test_yearly_validate_requires_requester_before_fetch(tmp_path, monkeypatch, capsys):
    from tools import course_models as cli
    path = tmp_path / "result.json"
    args = ["yearly-validate", "--end-date", "2026-12-25", "--output", str(path), "--json"]
    monkeypatch.setattr(cli, "_init_tushare_provider", lambda: pytest.fail("未核请求者不应取数"))
    assert cli.main(args) != 0 and not path.exists()
    capsys.readouterr()
    monkeypatch.setattr(cli, "_init_tushare_provider", object)
    monkeypatch.setattr(cli, "run_yearly_validation", lambda *a, **kw: dict(
        status="partial", schema="test", window={}, invariants={}, excluded_days_ledger=[],
        m1_meta={}, m2_meta={}, m3_breakouts=[], m3_dojis=[]))
    assert cli.main(args + ["--input-by", "USER"]) == 2
    assert json.loads(path.read_text())["input_by"] == json.loads(capsys.readouterr().out)["input_by"] == "USER"


def test_yearly_validate_reports_original_error(monkeypatch, capsys):
    from tools import course_models as cli
    def unavailable():
        raise ValueError("模拟日历缺口")
    monkeypatch.setattr(cli, "_init_tushare_provider", unavailable)
    assert cli.main(["yearly-validate", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "模拟日历缺口"
