"""鞠磊 20250506 线下课第一期（模式一 MACD+CYQ / 模式二 20cm 高振幅）分层单元测试。"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from providers.base import DataResult
from services.course_model_scanner import (
    DEFAULT_MACD_PARAMS,
    archive_course_model_report,
    backtest_20cm_amplitude,
    load_archived_course_model_report,
    render_20cm_amplitude_markdown,
    render_macd_cyq_intraday_markdown,
    render_macd_cyq_markdown,
    resolve_prev_trade_date,
    scan_20cm_amplitude,
    scan_macd_cyq_intraday,
    scan_macd_cyq_limit_up,
)
from tools import course_models as cli
from utils.course_models import (
    FIRST_WAVE_PARAMS,
    evaluate_20cm_amplitude,
    evaluate_cyq_structure,
    evaluate_first_wave,
    evaluate_macd_cyq_intraday,
    is_20cm_code,
    is_early_seal_time,
    is_one_word_limit_up,
    macd_dif_breakout,
)

SH = ZoneInfo("Asia/Shanghai")


# ---------------------------------------------------------------------------
# Helpers: 构造完整年 SSE 日历与 mock provider
# ---------------------------------------------------------------------------


def _build_full_year_calendar(year: int, closed_dates: set[str] | None = None) -> list[dict[str, Any]]:
    closed = closed_dates or set()
    rows: list[dict[str, Any]] = []
    cur = date(year, 1, 1)
    end = date(year, 12, 31)
    while cur <= end:
        iso = cur.isoformat()
        is_open = 0 if (cur.weekday() >= 5 or iso in closed) else 1
        rows.append({"cal_date": iso.replace("-", ""), "is_open": is_open})
        cur += timedelta(days=1)
    return rows


def _make_rising_series(end_date: str, n: int = 160, *, break_end: bool = True) -> tuple[list[dict], list[dict], pd.DataFrame]:
    """生成前复权单调抬升后末日大涨突破的日线/因子/换手率序列，保证 MACD DIF 新高 + 多头 + CYQ>95%。"""
    end_d = date.fromisoformat(end_date)
    dates: list[str] = []
    cur = end_d
    while len(dates) < n:
        if cur.weekday() < 5:
            dates.append(cur.isoformat())
        cur -= timedelta(days=1)
    dates.reverse()

    daily_rows: list[dict[str, Any]] = []
    factor_rows: list[dict[str, Any]] = []
    basic_rows: list[dict[str, Any]] = []

    price = 10.0
    for i, d_iso in enumerate(dates):
        d_ymd = d_iso.replace("-", "")
        if i < n - 25:
            price = 10.0 + 0.02 * i + (0.15 if i % 4 == 0 else -0.05)
        elif i < n - 1:
            # 平台蓄势略微上行
            price = 13.0 + 0.08 * (i - (n - 25))
        else:
            # 末日涨停突破（或不突破）
            price = price * (1.10 if break_end else 0.92)
        low = round(price * 0.985, 4)
        high = round(price * 1.005, 4)
        open_ = round(price * 0.992, 4)
        close = round(price, 4)
        daily_rows.append({
            "trade_date": d_ymd,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
        })
        factor_rows.append({"trade_date": d_ymd, "adj_factor": 1.0})
        basic_rows.append({
            "ts_code": "000001.SZ",
            "trade_date": d_ymd,
            "turnover_rate": 3.5,
            "turnover_rate_f": 4.0,
        })
    return daily_rows, factor_rows, pd.DataFrame(basic_rows)


class _FakePro:
    def __init__(self, basic_map: dict[str, pd.DataFrame]):
        self._basic_map = basic_map

    def daily_basic(self, ts_code: str, start_date: str, end_date: str, fields: str = "") -> pd.DataFrame:
        return self._basic_map.get(ts_code, pd.DataFrame())


class _FakeTushareProvider:
    def __init__(
        self,
        *,
        limit_up_by_date: dict[str, DataResult] | None = None,
        daily_quotes_by_date: dict[str, DataResult] | None = None,
        daily_range_by_code: dict[str, DataResult] | None = None,
        adj_range_by_code: dict[str, DataResult] | None = None,
        basic_by_code: dict[str, pd.DataFrame] | None = None,
        calendar_by_year: dict[int, DataResult] | None = None,
    ):
        self._limit_up = limit_up_by_date or {}
        self._daily_quotes = daily_quotes_by_date or {}
        self._daily_range = daily_range_by_code or {}
        self._adj_range = adj_range_by_code or {}
        self._calendar = calendar_by_year or {
            2025: DataResult(data=_build_full_year_calendar(2025), source="mock:trade_cal"),
            2026: DataResult(data=_build_full_year_calendar(2026), source="mock:trade_cal"),
        }
        self.pro = _FakePro(basic_by_code or {})

    def get_trade_calendar(self, day: str) -> DataResult:
        yr = date.fromisoformat(day).year
        return self._calendar.get(yr, DataResult(data=None, source="mock", error="no calendar"))

    def get_limit_up_list(self, day: str) -> DataResult:
        return self._limit_up.get(day, DataResult(data=None, source="mock", error=f"no limit_up {day}"))

    def get_market_daily_quotes(self, day: str) -> DataResult:
        res = self._daily_quotes.get(day, DataResult(data=None, source="mock", error=f"no daily {day}"))
        if not res.success:
            return res
        return DataResult(data=[{"trade_date": day, **row} for row in res.data], source=res.source)

    def get_stock_limit_prices(self, day: str) -> DataResult:
        if day not in self._daily_quotes:
            return DataResult([dict(trade_date=day, ts_code="600100.SH", up_limit=11.00)], "mock:stk_limit")
        return DataResult(data=[{"trade_date": day, "ts_code": row["ts_code"], "up_limit": 14.40}
                                for row in self._daily_quotes[day].data], source="mock:stk_limit")

    def get_stock_daily_range(self, ts_code: str, start_ymd: str, end_ymd: str) -> DataResult:
        return self._daily_range.get(ts_code, DataResult(data=None, source="mock", error="no range"))

    def get_stock_adj_factor_range(self, ts_code: str, start_ymd: str, end_ymd: str) -> DataResult:
        return self._adj_range.get(ts_code, DataResult(data=None, source="mock", error="no adj"))


class _FakeSinaProvider:
    def __init__(self, result: DataResult):
        self._result = result

    def get_realtime_quotes(self, codes: list[str]) -> DataResult:
        return self._result


# ---------------------------------------------------------------------------
# 1. 纯函数层测试
# ---------------------------------------------------------------------------


def test_code_and_seal_time_helpers():
    assert is_20cm_code("300750.SZ") is True
    assert is_20cm_code("301234.SZ") is True
    assert is_20cm_code("688608.SH") is True
    assert is_20cm_code("600519.SH") is False
    assert is_20cm_code("000001.SZ") is False
    assert is_20cm_code("430047.BJ") is False

    assert is_early_seal_time("093512") is True
    assert is_early_seal_time("94703") is True
    assert is_early_seal_time("10:00:00") is True
    assert is_early_seal_time("10:00:01") is False
    assert is_early_seal_time("") is None


def test_macd_dif_breakout_edges():
    # 样本不足 -> insufficient，不得退化成 False
    short = macd_dif_breakout([10.0] * 80, lookback=60)
    assert short["state"] == "insufficient"
    assert short["dif_new_high"] is None

    # 单调上升末日大涨 -> 零上且创 60 日新高
    closes = [10.0 + 0.02 * i for i in range(140)] + [15.0]
    ok = macd_dif_breakout(closes, lookback=60)
    assert ok["state"] == "ok"
    assert ok["dif_above_zero"] is True
    assert ok["dif_new_high"] is True

    # 全平盘 -> DIF=0，严格大于前高且零上均不成立
    flat = macd_dif_breakout([10.0] * 140, lookback=60)
    assert flat["state"] == "ok"
    assert flat["dif_above_zero"] is False
    assert flat["dif_new_high"] is False

    # 持续下跌后小幅反弹（仍在零轴下方）-> 不得判定新高突破
    down = [50.0 - 0.25 * i for i in range(139)] + [16.5]
    below_zero = macd_dif_breakout(down, lookback=60)
    assert below_zero["state"] == "ok"
    assert below_zero["dif_above_zero"] is False
    assert below_zero["dif_new_high"] is False


def _wave_bars():
    days = [str(d) for d in pd.bdate_range(end="2026-12-11", periods=160).date]
    bars = [{"trade_date": d, "close": 10.0, "high": 10.2} for d in days]
    bars[-1].update(close=11.0, high=11.0)
    return bars, days[-141:]


@pytest.mark.parametrize("offset", [1, 2, 20, 21])
def test_wave_uses_each_days_own_prior_dif_window(offset):
    bars, days = _wave_bars()
    bars[-1-offset].update(close=10.1)  # 仅 DIF 突破，收盘仍在平台内
    result = evaluate_first_wave(bars, days)
    assert result["dif_new_high"] and result["price_breakout"]
    assert result["prior_price_breakouts"] == []
    assert result["first_wave"] is (offset > 20)
    if offset <= 20:
        assert bars[-1-offset]["trade_date"] in result["prior_dif_breakouts"]


def test_wave_rejects_price_only_prior_break_and_equal_high():
    bars, days = _wave_bars()
    # 先前 DIF 高点还在窗口内，股价单独越过当时的前高也要排除。
    bars[-42].update(close=10.6, high=10.6)
    bars[-4].update(close=10.61, high=10.61)
    bars[-1].update(close=12, high=12)
    result = evaluate_first_wave(bars, days)
    assert result["dif_new_high"] and not result["prior_dif_breakouts"]
    assert result["prior_price_breakouts"] == [days[-4]]
    assert not result["first_wave"]
    bars, days = _wave_bars()
    bars[-3]["high"] = 11.0  # 上影触及不算收盘突破，今日平高也不算
    result = evaluate_first_wave(bars, days)
    assert not result["prior_price_breakouts"] and not result["price_breakout"]
    assert not result["first_wave"]


def test_wave_requires_history_and_strict_dates():
    bars, days = _wave_bars()
    assert evaluate_first_wave(bars[-141:], days)["first_wave"] is True
    for bad in (bars[-140:], bars[:-2] + bars[-1:], bars[:-61] + bars[-60:], bars[:-111] + bars[-110:]):
        result = evaluate_first_wave(bad, days)
        assert result["state"] == "insufficient" and result["first_wave"] is None


def test_first_wave_custom_dif_does_not_shorten_price_lookback():
    bars, days = _wave_bars()
    bars[-58]["high"] = 12
    result = evaluate_first_wave(bars, days[-140:], lookback=10)
    assert result["dif_new_high"] and result["previous_high"] == 12
    assert not result["price_breakout"] and not result["first_wave"]


def test_wave_records_rolling_price_and_dif_evidence_without_future_data():
    bars, days = _wave_bars()
    bars[-6]["high"] = 10.8
    m = evaluate_first_wave(bars, days)
    assert m["previous_high_date"] == days[-6]
    assert m["previous_dif_high_date"] == days[-2]  # 同值取最近
    assert m["price_break_pct"] == pytest.approx(100 * (11 / 10.8 - 1), abs=1e-4)
    path = m["breakout_path"]
    assert [r[0] for r in path] == list(range(-20, 1))
    assert path[-1][1] > path[-1][2] and path[-1][3] > max(0, path[-1][4])
    assert path[-6][2] < path[-5][2] == 100  # 当天最高价不能成为自己的门槛
    assert m["dif_margin_bp"] == pytest.approx(path[-1][3] - path[-1][4], abs=1e-4)
    assert m["hist_new_high"]


def test_wave_extends_calendar_only_to_needed_history():
    day = "2026-12-11"
    tp = _FakeTushareProvider(
        limit_up_by_date={day: DataResult({"count": 1, "stocks": [{"code": "600100.SH", "name": "测试"}]}, "mock")},
    )
    closed = {d.isoformat() for d in pd.bdate_range("2026-08-03", periods=15).date}
    tp._calendar[2026].data = _build_full_year_calendar(2026, closed)
    opened = [d for d in pd.bdate_range(end=day, periods=200).date if d.isoformat() not in closed]
    result = scan_macd_cyq_limit_up(tp, day)
    assert result["summary"]["fetch_calendar_days"] == (opened[-1] - opened[-141]).days > 210


def test_wave_unverified_day_is_not_zero_hits(monkeypatch):
    from services import course_model_scanner as scanner

    monkeypatch.setattr(scanner, "scan_macd_cyq_limit_up", lambda *_a, **_kw: {
        "status": "partial", "summary": {"hit_count": None}, "hits": [],
    })
    result = scanner.backtest_macd_cyq_limit_up(_FakeTushareProvider(), end_date="2026-12-11", days=1)
    assert result["days"][0]["hit_count"] is None
    assert result["summary"]["total_hits"] is None


@pytest.mark.parametrize("omit", ["first_wave", "dif_lookback", "max_limit_times"])
def test_wave_rejects_old_or_incomplete_parent(tmp_path, omit):
    parent = {
        "schema": "course-model-macd-cyq-v1", "model": "macd-cyq",
        "trade_date": "2026-12-10", "status": "empty", "hits": [],
        "params": {k: v for k, v in DEFAULT_MACD_PARAMS.items() if k != omit},
    }
    archive_course_model_report(parent, "test", input_by="pytest", archive_root=tmp_path)
    result = scan_macd_cyq_intraday(
        _FakeTushareProvider(), "2026-12-11", slot="0935", mode="post",
        auto_scan_prev=False, archive_root=tmp_path,
    )
    assert result["status"] == "source_failed" and "双突破" in result["error"]


def test_evaluate_cyq_structure_boundaries():
    good = evaluate_cyq_structure({
        "price": 15.0,
        "profit_ratio_pct": 95.0,
        "locked_ratio_pct": 5.0,
        "peak_price": 14.2,
        "peak_diff_pct": 5.63,
        "concentration_70_pct": 14.5,
        "concentration_90_pct": 22.0,
        "histogram": [
            {"mid": 14.0, "weight_pct": 60.0, "is_profit": True},
            {"mid": 14.8, "weight_pct": 35.0, "is_profit": True},
            {"mid": 15.5, "weight_pct": 5.0, "is_profit": False},
        ],
    })
    assert good["state"] == "ok"
    assert good["passed"] is True
    assert good["single_peak_dense"] is True
    assert good["upper_weight_pct"] == 5.0

    # 获利比例 94.99% -> 不通过
    low_profit = evaluate_cyq_structure({
        "price": 15.0,
        "profit_ratio_pct": 94.99,
        "peak_price": 14.0,
        "concentration_70_pct": 12.0,
    })
    assert low_profit["passed"] is False

    # 主峰位于现价上方 -> 不通过
    peak_above = evaluate_cyq_structure({
        "price": 15.0,
        "profit_ratio_pct": 96.0,
        "peak_price": 15.3,
        "concentration_70_pct": 12.0,
    })
    assert peak_above["peak_below_price"] is False
    assert peak_above["passed"] is False


def test_is_one_word_and_20cm_amplitude_strict_boundaries():
    assert is_one_word_limit_up({"open": 12.0, "high": 12.0, "low": 12.0, "close": 12.0}) is True
    assert is_one_word_limit_up({"open": 11.8, "high": 12.0, "low": 11.7, "close": 12.0}) is False
    assert is_one_word_limit_up({"open": 12.0, "high": None, "low": 12.0, "close": 12.0}) is None

    # 严格边界：振幅恰等于 8.00% -> False；8.01% -> True
    eq_amp = evaluate_20cm_amplitude({"pre_close": 10.0, "high": 10.4, "low": 9.6, "price": 9.9})
    assert eq_amp["amp_ok"] is False
    assert eq_amp["passed"] is False

    # 严格边界：跌幅恰等于 -5.00% -> False；-4.99% -> True
    eq_drop = evaluate_20cm_amplitude({"pre_close": 10.0, "high": 10.5, "low": 9.4, "price": 9.5})
    assert eq_drop["amp_ok"] is True
    assert eq_drop["drop_ok"] is False
    assert eq_drop["passed"] is False

    # 正常命中（黄金小幅区 -3%~+3%）
    hit = evaluate_20cm_amplitude({"pre_close": 10.0, "high": 10.6, "low": 9.5, "price": 9.8})
    assert hit["passed"] is True
    assert hit["tight_close"] is True
    assert hit["amplitude_pct"] == 11.0
    assert hit["pct_chg"] == -2.0
    assert hit["ref_prices"] == {"up_3pct": 10.09, "down_3pct": 9.51, "down_5pct": 9.31}

    # 默认排除已封 20cm 连板
    lu = evaluate_20cm_amplitude({"pre_close": 10.0, "high": 12.0, "low": 10.8, "price": 12.0})
    assert lu["hit_limit_up"] is True
    assert lu["passed"] is False

    # 可选涨幅上限 max_gain 过滤大幅追高票
    high_gain = evaluate_20cm_amplitude(
        {"pre_close": 10.0, "high": 11.5, "low": 10.2, "price": 11.2}, max_gain=3.0
    )
    assert high_gain["amp_ok"] is True
    assert high_gain["drop_ok"] is True
    assert high_gain["gain_ok"] is False
    assert high_gain["passed"] is False


# ---------------------------------------------------------------------------
# 2. 服务层集成测试（全 mock，无外网）
# ---------------------------------------------------------------------------


def test_scan_macd_cyq_limit_up_hits_and_error_isolation(tmp_path: Path):
    day = "2026-12-11"
    d_rows, f_rows, b_df = _make_rising_series(day, n=160, break_end=True)
    for row in d_rows[:-1]:
        row.update(open=15, high=15.1, low=14.9, close=15)
    d_rows[-1].update(open=15.5, high=16.5, low=15.4, close=16.5)
    # 股票 B 缺复权因子 -> 应进入 errors 隔离，使状态为 partial，不影响股票 A 命中
    b_df_a = b_df.copy()
    b_df_a["ts_code"] = "600100.SH"

    tp = _FakeTushareProvider(
        limit_up_by_date={
            day: DataResult(
                data={
                    "count": 4,
                    "stocks": [
                        {
                            "code": "600100.SH",
                            "name": "测试龙头",
                            "close": d_rows[-1]["close"],
                            "pct_chg": 10.0,
                            "amount_billion": 8.5,
                            "turnover_rate": 4.0,
                            "first_time": "094500",
                            "limit_times": 3,
                            "industry": "军工",
                        },
                        {
                            "code": "000200.SZ",
                            "name": "缺因子股",
                            "close": 12.0,
                            "pct_chg": 10.0,
                            "amount_billion": 3.0,
                            "turnover_rate": 5.0,
                            "first_time": "103000",
                            "limit_times": 1,
                        },
                        {"code": "000300.SZ", "name": "*ST测试", "close": 5.0, "pct_chg": 5.0, "limit_times": 1},
                        {"code": "430047.BJ", "name": "北交测试", "close": 15.0, "pct_chg": 30.0, "limit_times": 1},
                    ],
                },
                source="mock:limit_list_d",
            )
        },
        daily_quotes_by_date={
            day: DataResult(
                data=[
                    {
                        "ts_code": "600100.SH",
                        "open": d_rows[-1]["open"],
                        "high": d_rows[-1]["high"],
                        "low": d_rows[-1]["low"],
                        "close": d_rows[-1]["close"],
                        "amount": 850000,  # 千元 -> 8.50 亿
                    },
                    dict(ts_code="000200.SZ", open=11,high=12,low=11,close=12)
                ],
                source="mock:daily",
            )
        },
        daily_range_by_code={
            "600100.SH": DataResult(data=d_rows, source="mock:daily"),
            "000200.SZ": DataResult(data=d_rows, source="mock:daily"),
        },
        adj_range_by_code={
            "600100.SH": DataResult(data=f_rows, source="mock:adj"),
            "000200.SZ": DataResult(data=None, source="mock:adj", error="missing adj_factor"),
        },
        basic_by_code={"600100.SH": b_df_a},
    )

    rep = scan_macd_cyq_limit_up(tp, day)
    assert rep["status"] == "partial"
    assert rep["summary"]["excluded_st_or_bj"] == 2
    assert rep["summary"]["hit_count"] == 1
    assert rep["summary"]["error_count"] == 1
    assert rep["hits"][0]["ts_code"] == "600100.SH"
    assert rep["hits"][0]["limit_times"] == 3
    assert rep["hits"][0]["macd"]["first_wave"] is True
    assert rep["params"]["first_wave"] == FIRST_WAVE_PARAMS
    assert rep["hits"][0]["early_seal"] is True
    assert rep["hits"][0]["amount_billion"] == 8.5
    assert rep["hits"][0]["cyq"]["profit_ratio_pct"] >= 95.0

    # 原子归档与 SHA-256 验签读取
    md = render_macd_cyq_markdown(rep)
    assert "测试龙头" in md
    receipt = archive_course_model_report(rep, md, input_by="pytest", archive_root=tmp_path)
    loaded = load_archived_course_model_report("macd-cyq", day, archive_root=tmp_path)
    assert loaded["content_sha256"] == receipt["content_sha256"]
    assert loaded["report"]["hits"][0]["ts_code"] == "600100.SH"
    d_rows[-3].update(close=15.05)
    repeat = scan_macd_cyq_limit_up(tp, day)
    assert not repeat["hits"] and repeat["near_misses"][0]["macd"]["prior_dif_breakouts"]
    gap = datetime.strptime(d_rows.pop(-7)["trade_date"], "%Y%m%d").date().isoformat()
    incomplete = scan_macd_cyq_limit_up(tp, day)
    missing, = incomplete["insufficient"]
    assert missing["missing_open_dates"] == [gap] and missing["required_bars"] == 141
    assert not incomplete["hits"] and "窗口内 140/141 根" in render_macd_cyq_markdown(incomplete)
    assert gap in render_macd_cyq_markdown(incomplete)
    tp._calendar[2026].data.pop()
    assert scan_macd_cyq_limit_up(tp, day)["status"] == "source_failed"


def test_scan_macd_cyq_source_failed_when_limit_list_fails():
    tp = _FakeTushareProvider()
    rep = scan_macd_cyq_limit_up(tp, "2026-12-11")
    assert rep["status"] == "source_failed"
    assert rep["hits"] == []


def test_scan_20cm_amplitude_post_and_live_freshness_guard():
    prev_day = "2026-12-10"
    day = "2026-12-11"
    tp = _FakeTushareProvider(
        limit_up_by_date={
            prev_day: DataResult(
                data={
                    "count": 4,
                    "stocks": [
                        {"code": "300100.SZ", "name": "换手20cm甲", "close": 12, "limit_times": 1, "industry": "芯片"},
                        {"code": "688200.SH", "name": "一字20cm乙", "close": 20, "limit_times": 1, "industry": "机器人"},
                        {"code": "300300.SZ", "name": "大跌20cm丙", "close": 12, "limit_times": 1, "industry": "AI"},
                        {"code": "600001.SH", "name": "主板10cm丁", "limit_times": 1, "industry": "银行"},
                    ],
                },
                source="mock:limit_list_d",
            )
        },
        daily_quotes_by_date={
            prev_day: DataResult(
                data=[
                    {"ts_code": "300100.SZ", "open": 10.5, "high": 12.0, "low": 10.4, "close": 12.0},
                    {"ts_code": "688200.SH", "open": 20.0, "high": 20.0, "low": 20.0, "close": 20.0},  # 一字板
                    {"ts_code": "300300.SZ", "open": 10.2, "high": 12.0, "low": 10.1, "close": 12.0},
                ],
                source="mock:daily",
            ),
            day: DataResult(
                data=[
                    {"ts_code": "300100.SZ", "open": 12.2, "high": 13.0, "low": 11.7, "close": 11.9, "pre_close": 12.0, "amount": 500000},
                    {"ts_code": "300300.SZ", "open": 11.8, "high": 12.1, "low": 10.9, "close": 11.0, "pre_close": 12.0, "amount": 400000},
                ],
                source="mock:daily",
            ),
        },
    )

    # 验证严格上一开放日自动解析
    resolved_prev, _ = resolve_prev_trade_date(tp, day)
    assert resolved_prev == prev_day

    # post 模式
    rep_post = scan_20cm_amplitude(tp, day, mode="post")
    assert rep_post["status"] == "complete"
    assert rep_post["summary"]["excluded_one_word_count"] == 1
    assert rep_post["summary"]["hit_count"] == 1
    assert rep_post["hits"][0]["ts_code"] == "300100.SZ"
    assert rep_post["hits"][0]["tight_close"] is True
    assert rep_post["hits"][0]["amount_billion"] == 5.0
    assert "换手20cm甲" in render_20cm_amplitude_markdown(rep_post)

    # live 模式：一条新鲜命中，一条陈旧 30 分钟被隔离 -> partial，不得伪报未命中
    now = datetime(2026, 12, 11, 14, 52, 0, tzinfo=SH)
    sina = _FakeSinaProvider(
        DataResult(
            data=[
                {
                    "code": "300100.SZ",
                    "name": "换手20cm甲",
                    "open": 12.2,
                    "high": 13.0,
                    "low": 11.7,
                    "price": 11.9,
                    "pre_close": 12.0,
                    "amount": 500_000_000,
                    "quote_date": "2026-12-11",
                    "quote_time": "14:51:30",
                },
                {
                    "code": "300300.SZ",
                    "name": "大跌20cm丙",
                    "open": 11.8,
                    "high": 12.1,
                    "low": 10.9,
                    "price": 11.8,
                    "pre_close": 12.0,
                    "amount": 400_000_000,
                    "quote_date": "2026-12-11",
                    "quote_time": "14:15:00",  # 陈旧 > 10 分钟
                },
            ],
            source="sina",
        )
    )
    rep_live = scan_20cm_amplitude(tp, day, mode="live", sina_provider=sina, now=now)
    assert rep_live["status"] == "partial"
    assert rep_live["summary"]["hit_count"] == 1
    assert rep_live["summary"]["stale_or_missing_count"] == 1
    assert rep_live["stale_or_missing"][0]["ts_code"] == "300300.SZ"


def test_backtest_20cm_amplitude_computes_next_day_outcomes():
    d0, d1, d2 = "2026-12-09", "2026-12-10", "2026-12-11"
    tp = _FakeTushareProvider(
        limit_up_by_date={
            d0: DataResult(
                data={"count": 1, "stocks": [{"code": "300100.SZ", "name": "回测甲", "close": 12, "limit_times": 1}]},
                source="mock:limit_list_d",
            )
        },
        daily_quotes_by_date={
            d0: DataResult(
                data=[{"ts_code": "300100.SZ", "open": 10.5, "high": 12.0, "low": 10.5, "close": 12.0}],
                source="mock:daily",
            ),
            d1: DataResult(
                data=[{"ts_code": "300100.SZ", "open": 12.1, "high": 13.0, "low": 11.8, "close": 12.0, "pre_close": 12.0}],
                source="mock:daily",
            ),
            d2: DataResult(
                data=[{"ts_code": "300100.SZ", "pre_close": 12.0, "open": 12.12, "high": 12.72, "low": 11.88, "close": 12.36}],
                source="mock:daily",
            ),
        },
    )
    bt = backtest_20cm_amplitude(tp, end_date=d2, days=1)
    assert bt["summary"]["total_hits"] == 1
    assert bt["summary"]["hit_up_3pct_rate"] == 100.0
    assert bt["summary"]["positive_close_rate"] == 100.0
    assert bt["summary"]["tight_close_subgroup"]["outcome_available"] == 1
    assert bt["summary"]["tight_close_subgroup"]["hit_up_3pct_rate"] == 100.0
    assert bt["samples"][0]["outcome"]["high_pct"] == 6.0
    assert bt["samples"][0]["outcome"]["close_pct"] == 3.0
    # 保留拆分前的整份输出，覆盖指标精度、列顺序、标签和换行。
    expected = Path(__file__).parent / "fixtures" / "course_model_amp_backtest.md"
    assert cli.render_backtest_markdown(bt) + "\n" == expected.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 3. CLI 边界与参数守卫测试
# ---------------------------------------------------------------------------


def test_cli_save_requires_input_by(capsys: pytest.CaptureFixture[str]):
    parser = cli.build_parser()
    args1 = parser.parse_args(["macd-cyq", "--date", "2026-12-11", "--save", "--json"])
    assert cli.run_macd_cyq(args1, tushare_provider=_FakeTushareProvider()) == 2
    out1 = json.loads(capsys.readouterr().out)
    assert out1["status"] == "error"

    args2 = parser.parse_args(["amp-20cm", "--date", "2026-12-11", "--save", "--json"])
    assert cli.run_amp_20cm(args2, tushare_provider=_FakeTushareProvider()) == 2
    out2 = json.loads(capsys.readouterr().out)
    assert out2["status"] == "error"


def _amp_fixture():
    code = "300100.SZ"
    prev, day, end = "2026-12-09", "2026-12-10", "2026-12-11"
    stock = dict(code=code, name="测试甲", close=12, limit_times=1)
    rows = {
        prev: dict(open=10.7, high=12, low=10.6, close=12),
        day: dict(open=12, high=13, low=11, close=12, pre_close=12),
        end: dict(open=12, high=12.36, low=11.9, close=12, pre_close=12),
    }
    return _FakeTushareProvider(
        limit_up_by_date={prev:DataResult({"count":1, "stocks":[stock]}, "mock")},
        daily_quotes_by_date={d:DataResult([dict(ts_code=code, **r)], "mock") for d,r in rows.items()},
    )


@pytest.mark.parametrize("case", ["duplicate", "future", "bad_price", "wrong_code"])
def test_wrong_or_duplicate_daily_cannot_enter_sample(case):
    tp = _amp_fixture()
    day = "2026-12-10"
    rows = tp._daily_quotes[day].data
    if case == "duplicate":
        rows.append(rows[0].copy())
    elif case == "future":
        rows[0]["trade_date"] = "20261211"
    elif case == "bad_price":
        rows[0]["close"] = 14
    else:
        rows[0]["code"] = "300101.SZ"
    r = scan_20cm_amplitude(tp, day)
    assert not r["hits"] and r["status"] == "source_failed"


def test_manual_previous_day_cannot_override_calendar():
    tp = _amp_fixture()
    r = scan_20cm_amplitude(tp, "2026-12-10", prev_trade_date="2026-12-08")
    assert "不一致" in r["error"]
    rows = tp._calendar[2026].data
    rows.append(dict(rows[0], is_open=0))
    assert "重复" in scan_20cm_amplitude(tp, "2026-12-10")["error"]


def test_price_limit_uses_actual_ceiling_and_rejects_invalid_quotes():
    values = dict(pre_close=10, high=12, low=10, price=11.96)
    assert evaluate_20cm_amplitude(values)["passed"]
    assert evaluate_20cm_amplitude(dict(values, up_limit=12, price=12))["hit_limit_up"]
    assert evaluate_20cm_amplitude(dict(values, up_limit=None))["passed"] is None
    assert evaluate_20cm_amplitude(dict(values, price=12.01))["passed"] is None
    assert is_one_word_limit_up(dict(open=11,high=10,low=10,close=11)) is None


@pytest.mark.parametrize("corruption", ["missing", "ex_date", "future"])
def test_backtest_gaps_not_zero_returns(corruption):
    tp = _amp_fixture()
    end = "2026-12-11"
    row = tp._daily_quotes[end].data[0]
    if corruption == "missing":
        del tp._daily_quotes[end]
    elif corruption == "future":
        row["trade_date"] = "20261214"
    else:
        row["pre_close"] = 10
    bt = backtest_20cm_amplitude(tp,end_date=end,days=1)
    assert bt["status"] == "partial" and bt["missing_outcomes"] == 1
    assert bt["summary"]["total_hits"] == 1 and bt["summary"]["positive_close_rate"] is None


@pytest.mark.parametrize("model", ["macd-cyq","amp-20cm"])
def test_backtest_failed_days_are_explicit(model,capsys):
    args = cli.build_parser().parse_args(["backtest", model, "--days","1","--end-date","2026-12-11","--json"])
    assert cli.run_backtest(args,tushare_provider=_FakeTushareProvider()) == 1
    r = json.loads(capsys.readouterr().out)
    assert r["status"] == "source_failed" and r["days"][0]["hit_count"] is None
    assert "无法统计" in cli.render_backtest_markdown(r)


def test_archive_identity_and_preservation(tmp_path):
    day = "2026-12-10"
    r = scan_20cm_amplitude(_amp_fixture(),day)
    def save(item):
        return archive_course_model_report(item,render_20cm_amplitude_markdown(item),input_by="pytest",archive_root=tmp_path)
    first = save(r)
    for newer in (dict(r,mode="live"), dict(r,status="source_failed"), dict(r,params={})):
        assert save(newer)["json_path"] != first["json_path"]
    assert load_archived_course_model_report("amp-20cm", day,archive_root=tmp_path)["report"] == r
    path = Path(first["json_path"])
    path.with_name("2026-12-11.json").write_bytes(path.read_bytes())
    with pytest.raises(ValueError, match="日期"):
        load_archived_course_model_report("amp-20cm", "2026-12-11",archive_root=tmp_path)


@pytest.mark.parametrize("command", [[], ["macd-cyq-intraday"], ["macd-cyq"], ["amp-20cm"], ["show"], ["backtest"]])
def test_help_available(command):
    with pytest.raises(SystemExit) as exc:
        cli.main(command+["--help"])
    assert exc.value.code == 0


@pytest.mark.parametrize("cmd", [["macd-cyq", "--max-conc-70","inf"],["amp-20cm","--max-gain","nan"],
                                  ["backtest","amp-20cm","--max-drop","nan"]])
def test_cli_non_finite_rejected(cmd):
    assert cli.main(cmd+["--json"]) == 2


def test_intraday_save_requires_input_by(capsys):
    parser = cli.build_parser()
    args3 = parser.parse_args(["macd-cyq-intraday", "--slot", "0935", "--date", "2026-12-11", "--save", "--json"])
    assert cli.run_macd_cyq_intraday(args3, tushare_provider=_FakeTushareProvider(), sina_provider=_FakeSinaProvider(DataResult(data=[], source="sina"))) == 2
    out3 = json.loads(capsys.readouterr().out)
    assert out3["status"] == "error"


def test_evaluate_macd_cyq_intraday_all_buckets_and_3pct_boundary():
    # 0935: 稳于开盘价之上
    r1 = evaluate_macd_cyq_intraday(
        {"open": 10.0, "high": 10.4, "low": 10.0, "price": 10.3, "pre_close": 9.8},
        slot="0935",
        prev_limit_up_close=9.8,
    )
    assert r1["bucket"] == "above_open"
    assert r1["open_stop_price"] == 9.7
    assert r1["broke_minus_3pct"] is False

    # 0935: 恰等于开盘价 -3.00% (9.70) 未破，且收复开盘价 -> reclaimed_open
    r2 = evaluate_macd_cyq_intraday(
        {"open": 10.0, "high": 10.1, "low": 9.7, "price": 10.05, "pre_close": 9.8},
        slot="0935",
    )
    assert r2["broke_minus_3pct"] is False
    assert r2["bucket"] == "reclaimed_open"

    # 0935: 低于开盘价但未破 -3% -> below_open_ok
    r3 = evaluate_macd_cyq_intraday(
        {"open": 10.0, "high": 10.0, "low": 9.75, "price": 9.85, "pre_close": 9.8},
        slot="0935",
    )
    assert r3["bucket"] == "below_open_ok"

    # 0935: 跌破 9.70 -> broken_3pct
    r4 = evaluate_macd_cyq_intraday(
        {"open": 10.0, "high": 10.0, "low": 9.69, "price": 9.80, "pre_close": 9.8},
        slot="0935",
    )
    assert r4["broke_minus_3pct"] is True
    assert r4["bucket"] == "broken_3pct"

    # 0935: 已封 10cm 涨停 -> sealed_limit_up
    r5 = evaluate_macd_cyq_intraday(
        {"open": 11.0, "high": 11.0, "low": 11.0, "price": 11.0, "pre_close": 10.0},
        slot="0935",
    )
    assert r5["bucket"] == "sealed_limit_up"

    # 1400: 全天未破 -3% -> intact_afternoon
    a1 = evaluate_macd_cyq_intraday(
        {"open": 10.0, "high": 10.5, "low": 9.75, "price": 9.95, "pre_close": 9.8},
        slot="1400",
    )
    assert a1["bucket"] == "intact_afternoon"

    # 1400: 上午曾破 -3%，下午收回 9.70 之上 -> recovered_from_dip
    a2 = evaluate_macd_cyq_intraday(
        {"open": 10.0, "high": 10.2, "low": 9.55, "price": 9.80, "pre_close": 9.8},
        slot="1400",
    )
    assert a2["bucket"] == "recovered_from_dip"

    # 1400: 仍在 -3% 下方 -> still_broken
    a3 = evaluate_macd_cyq_intraday(
        {"open": 10.0, "high": 10.1, "low": 9.50, "price": 9.60, "pre_close": 9.8},
        slot="1400",
    )
    assert a3["bucket"] == "still_broken"


def test_scan_macd_cyq_intraday_reuses_archive_and_guards_freshness(tmp_path: Path):
    prev_day = "2026-12-10"
    day = "2026-12-11"
    prev_report = {
        "schema": "course-model-macd-cyq-v1",
        "model": "macd-cyq",
        "trade_date": prev_day,
        "params": DEFAULT_MACD_PARAMS,
        "status": "complete",
        "hits": [
            {
                "ts_code": "600100.SH",
                "name": "早封龙头",
                "board": "10cm",
                "industry": "军工",
                "close": 10.0,
                "limit_times": 1,
                "early_seal": True,
                "is_one_word": False,
                "cyq": {"profit_ratio_pct": 99.5},
            },
            {
                "ts_code": "000200.SZ",
                "name": "陈旧样本",
                "board": "10cm",
                "industry": "电子",
                "close": 20.0,
                "limit_times": 1,
                "early_seal": False,
                "is_one_word": False,
                "cyq": {"profit_ratio_pct": 97.0},
            },
        ],
    }
    archive_course_model_report(prev_report, "# prev", input_by="pytest", archive_root=tmp_path)

    # Tushare 不配置 limit_up_by_date，验证完全复用了前日归档而未重算
    tp = _FakeTushareProvider()
    now = datetime(2026, 12, 11, 9, 36, 0, tzinfo=SH)
    sina = _FakeSinaProvider(
        DataResult(
            data=[
                {
                    "code": "600100.SH",
                    "name": "早封龙头",
                    "open": 10.2,
                    "high": 10.5,
                    "low": 10.2,
                    "price": 10.45,
                    "pre_close": 10.0,
                    "quote_date": "2026-12-11",
                    "quote_time": "09:35:30",
                },
                {
                    "code": "000200.SZ",
                    "name": "陈旧样本",
                    "open": 20.0,
                    "high": 20.5,
                    "low": 20.0,
                    "price": 20.4,
                    "pre_close": 20.0,
                    "quote_date": "2026-12-10",  # 昨日陈旧行情
                    "quote_time": "15:00:00",
                },
            ],
            source="sina",
        )
    )

    rep = scan_macd_cyq_intraday(
        tp,
        day,
        slot="0935",
        mode="live",
        sina_provider=sina,
        archive_root=tmp_path,
        now=now,
    )
    assert rep["status"] == "partial"
    assert rep["prev_pool_source"] == f"archived:{prev_day}"
    assert rep["summary"]["evaluated_count"] == 1
    assert rep["summary"]["stale_or_missing_count"] == 1
    assert rep["items"][0]["bucket"] == "above_open"
    assert "早封龙头" in render_macd_cyq_intraday_markdown(rep)

    # 原子归档与按 slot 读取验签
    md = render_macd_cyq_intraday_markdown(rep)
    receipt = archive_course_model_report(rep, md, input_by="pytest", archive_root=tmp_path)
    loaded = load_archived_course_model_report("macd-cyq-intraday", day, slot="0935", archive_root=tmp_path)
    assert loaded["content_sha256"] == receipt["content_sha256"]
    assert loaded["slot"] == "0935"

    sina._result.data[0]["pre_close"] = 9.5
    changed = scan_macd_cyq_intraday(tp, day, slot="0935", sina_provider=sina, archive_root=tmp_path, now=now)
    assert changed["items"][0]["pct_vs_prev_limit_up"] is None
    assert changed["items"][0]["comparison_gap"] and changed["items"][0]["pct_vs_open"] is not None
    sina._result.data[0]["pre_close"] = 10
    ahead = scan_macd_cyq_intraday(tp, day, slot="0935", sina_provider=sina, archive_root=tmp_path,
                                  now=now.replace(minute=35, second=29))
    assert ahead["status"] == "source_failed"
    # 同一时刻仍然新鲜的报价也不得用作另一个分钟的证据。
    sina._result.data[0]["quote_time"] = "09:34:59"
    wrong = scan_macd_cyq_intraday(tp,day,slot="0935",sina_provider=sina,archive_root=tmp_path,now=now)
    assert wrong["status"] == "source_failed" and not wrong["items"]
    assert not archive_course_model_report(wrong,"failed",input_by="pytest",archive_root=tmp_path)["canonical"]
    assert load_archived_course_model_report("macd-cyq-intraday",day,slot="0935",archive_root=tmp_path)["report"] == rep
    path = Path(receipt["json_path"])
    path.with_name(day+"-1400.json").write_bytes(path.read_bytes())
    with pytest.raises(ValueError):
        load_archived_course_model_report("macd-cyq-intraday",day,slot="1400",archive_root=tmp_path)


def test_cyq_peak_equal_to_price_is_not_below():
    assert not evaluate_cyq_structure(dict(price=10, peak_price=10,profit_ratio_pct=98))["passed"]


def test_failed_backtest_does_not_claim_zero_candidates():
    assert backtest_20cm_amplitude(_FakeTushareProvider(), end_date="2026-12-11", days=1)["summary"]["total_hits"] is None

def test_post_only_supersedes_same_parameter_live_report(tmp_path):
    post = scan_20cm_amplitude(_amp_fixture(), "2026-12-10")
    live = dict(post, mode="live", params=dict(post["params"], mode="live"))
    def save(report):
        return archive_course_model_report(report, render_20cm_amplitude_markdown(report),
                                          input_by="pytest", archive_root=tmp_path)
    assert save(live)["canonical"]
    assert not save(dict(post, params=dict(post["params"], max_drop=2)))["canonical"]
    assert save(post)["canonical"]
    assert load_archived_course_model_report("amp-20cm", "2026-12-10", archive_root=tmp_path)["report"] == post


def test_live_time_is_checked_after_receiving_quotes(monkeypatch):
    from services import course_model_scanner as scanner
    now = datetime(2026, 12, 10, 14, 50, tzinfo=SH)
    clock = [now]
    quote = dict(code="300100.SZ", quote_date="2026-12-10", quote_time="14:50:01",
                 price=12, high=13, low=11, open=12, pre_close=12)
    class Source:
        def get_realtime_quotes(self, codes):
            clock[0] = now + timedelta(seconds=2)
            return DataResult([quote], "sina")
    monkeypatch.setattr(scanner, "shanghai_now", lambda _: clock[0])
    def run():
        return scan_20cm_amplitude(_amp_fixture(), "2026-12-10", mode="live", sina_provider=Source())
    assert run()["status"] == "complete"
    quote["quote_time"] = "14:50:03"
    assert run()["status"] == "source_failed"


def test_recheck_never_replaces_original(tmp_path):
    original = dict(model="macd-cyq", schema="course-model-macd-cyq-v1", status="partial",
                    trade_date="2026-12-11", hits=[])
    kwargs = dict(archive_root=tmp_path, input_by="pytest")
    archive_course_model_report(original, "# original", **kwargs)
    revised = dict(original, status="complete", factor_verifications=[{"ts_code": "600123.SH"}])
    receipt = archive_course_model_report(revised, "# recheck", **kwargs)
    assert not receipt["canonical"]
    saved = load_archived_course_model_report("macd-cyq", "2026-12-11", archive_root=tmp_path)
    assert saved["report"] == original


@pytest.mark.parametrize("case, status", [
    ("missing", "source_failed"), ("conflict", "source_failed"), ("one_word", "empty"), ("risk", "empty"),
])
def test_amp_no_candidates_stops_before_today_quotes(case, status, monkeypatch):
    from services import course_model_scanner as scanner

    tp = _amp_fixture()
    prev, day = "2026-12-09", "2026-12-10"
    if case == "missing":
        del tp._daily_quotes[prev]
    elif case == "conflict":
        tp._daily_quotes[prev].data[0]["close"] = 11
    elif case == "one_word":
        tp._daily_quotes[prev].data[0].update(open=12, high=12, low=12)
    else:
        monkeypatch.setattr(scanner.SelectionRisk, "keep", lambda self, rows: [])
    calls = []
    daily = tp.get_market_daily_quotes
    def fetch(date):
        calls.append(date)
        return daily(date)
    monkeypatch.setattr(tp, "get_market_daily_quotes", fetch)
    monkeypatch.setattr(tp, "get_stock_limit_prices", lambda _: pytest.fail("不应请求当日限价"))
    result = scan_20cm_amplitude(tp, day)
    assert calls == [prev]
    assert result["status"] == status and result["hits"] == []
    assert bool(result["excluded_one_word"]) is (case == "one_word")
    if case == "conflict":
        assert result["summary"]["error_count"] == 1


@pytest.mark.parametrize("case, expected", [
    ("absent", "missing"), ("broken", "corrupted"), ("failed", "archived:2026-12-09"),
    ("recompute", "recomputed:2026-12-09"),
])
def test_intraday_parent_recovery_distinguishes_corruption_and_absence(case, expected, monkeypatch, tmp_path):
    from services import course_model_scanner as scanner

    calls = []
    def load(*args, **kwargs):
        if case == "broken":
            raise ValueError("SHA-256")
        if case == "failed":
            return {"report": {"status": "source_failed", "error": "行情失败"}}
        raise FileNotFoundError
    def recompute(provider, day):
        calls.append(day)
        return {"status": "empty", "hits": []}
    monkeypatch.setattr(scanner, "load_archived_course_model_report", load)
    monkeypatch.setattr(scanner, "scan_macd_cyq_limit_up", recompute)
    r = scan_macd_cyq_intraday(_amp_fixture(), "2026-12-10", archive_root=tmp_path, auto_scan_prev=case != "absent")
    assert r["prev_pool_source"] == expected
    assert r["status"] == ("empty" if case == "recompute" else "source_failed")
    assert calls == (["2026-12-09"] if case == "recompute" else [])


@pytest.mark.parametrize("close, bucket", [(14.40, "excluded_limit_up"), (12.00, "non_hits")])
def test_amp_excluded_ceiling_and_narrow_range_are_not_missing(close, bucket):
    tp = _amp_fixture()
    tp._daily_quotes["2026-12-10"].data[0].update(high=close, low=11.9, close=close)
    r = scan_20cm_amplitude(tp, "2026-12-10")
    assert r["status"] == "empty" and r["summary"]["evaluated_count"] == 1
    assert r[bucket][0]["ts_code"] == "300100.SZ" and not r["stale_or_missing"]


@pytest.mark.parametrize("case, status", [
    ("short", "partial"), ("missing", "source_failed"), ("skipped", "partial"),
    ("bad_cyq", "source_failed"), ("near", "empty"),
])
def test_macd_candidate_evidence_and_failure_categories(case, status, monkeypatch):
    from services import course_model_scanner as scanner

    tp = _amp_fixture()
    day = "2026-12-09"
    bars = [{"trade_date": day, "close": 12}]
    meta = {"missing_turnover_days": case == "missing", "factor_verification": {"source": "mock"}}
    monkeypatch.setattr(scanner, "fetch_stock_cyq_bars", lambda *args, **kwargs: (bars, meta))
    monkeypatch.setattr(scanner, "resolve_open_dates_ending_at", lambda *a: ([day], {}))
    monkeypatch.setattr(scanner, "evaluate_first_wave", lambda *a, **kw: dict(
        state="short" if case == "short" else "ok", first_wave=True))
    monkeypatch.setattr(scanner, "ma_alignment", lambda *a, **kw: dict(state="ok", aligned=True))

    def compute(*args, **kwargs):
        if case == "bad_cyq":
            raise ValueError("mock")
        return dict(valid_days=1, cumulative_turnover_pct=2, skipped_days=case == "skipped")

    monkeypatch.setattr(scanner, "compute_cyq", compute)
    monkeypatch.setattr(scanner, "evaluate_cyq_structure", lambda *a, **kw: dict(
        state="ok", passed=False, profit_ratio_pct=80))
    r = scan_macd_cyq_limit_up(tp, day)
    assert r["status"] == status and not r["hits"]
    assert r["summary"]["hit_count"] == (0 if case == "near" else None)
    assert r["summary"]["insufficient_count"] == int(status == "partial")
    assert r["summary"]["error_count"] == int(status == "source_failed")
    if case == "near":
        assert r["near_misses"][0]["missing_condition"] == "cyq_passed"
        assert r["factor_verifications"][0]["hit"] is False
