"""「中美利率与美元周期」只读宏观参照卡隔离单元测试。"""
from __future__ import annotations

from datetime import date, timedelta
import json
import math
from pathlib import Path
import sqlite3
import sys

import pandas as pd
import pytest

SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from services.macro_cycle_card import (
    SCHEMA_VERSION,
    analyze_macro_cycle_card,
    archive_macro_cycle_card,
    collect_macro_cycle_inputs,
    load_archived_macro_cycle_card,
    load_local_ashare_sector_history,
    parse_akshare_bond_zh_us_rate,
    parse_akshare_cpi,
    parse_akshare_money_supply,
    parse_sina_forex_kline,
    parse_sina_global_futures_kline,
    parse_tushare_cn_cpi,
    parse_tushare_cn_m,
    parse_tushare_cn_ppi,
    parse_tushare_us_tycr,
    parse_yahoo_chart_daily,
    render_macro_cycle_html,
    render_macro_cycle_markdown,
)
from services.macro_cycle_card.analyzer import all_ashare_sector_codes
from services.macro_cycle_card.sources import max_allowed_macro_month, normalize_iso_date, normalize_year_month
from tools import macro_cycle_card as cli


def _gen_weekdays(start: date, count: int) -> list[str]:
    out: list[str] = []
    cur = start
    while len(out) < count:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def _make_full_inputs(as_of: str = "2026-12-25") -> dict:
    # 构造覆盖 2021-11-01 至 as_of 的全部工作日（约 1345 日，覆盖 >5 年分位门槛）
    days = [d for d in _gen_weekdays(date(2021, 11, 1), 1400) if d <= as_of]

    dxy_bars = []
    cn_yields = []
    us_yields = []
    gold_bars = []
    copper_bars = []
    brent_bars = []

    for i, d in enumerate(days):
        dxy_c = round(96.0 + 10.12 * (i / max(len(days) - 1, 1)), 4)
        dxy_bars.append({
            "date": d,
            "open": dxy_c,
            "low": round(dxy_c - 0.2, 4),
            "high": round(dxy_c + 0.2, 4),
            "close": dxy_c,
        })
        # 让最后一天中债 10Y 跳升 0.30% 以验证休市错位时观察句使用共同日 12-24 收益率而非 12-25
        cn10 = round(2.8 - 1.25 * (i / max(len(days) - 1, 1)), 4)
        if d == as_of:
            cn10 = round(cn10 + 0.30, 4)
        cn_yields.append({
            "date": d,
            "y2": round(cn10 - 0.4, 4),
            "y5": round(cn10 - 0.2, 4),
            "y10": cn10,
            "y30": round(cn10 + 0.4, 4),
        })
        if d != as_of:
            us10 = round(1.6 + 3.44 * (i / max(len(days) - 1, 1)), 4)
            us_yields.append({
                "date": d,
                "y2": round(us10 - 0.19, 4),
                "y5": round(us10 - 0.1, 4),
                "y10": us10,
                "y30": round(us10 + 0.39, 4),
            })

        gold_c = round(1800.0 + 1.4 * i, 2)
        gold_bars.append({"date": d, "open": gold_c, "high": gold_c + 10, "low": gold_c - 10, "close": gold_c})
        cop_c = round(3.8 + 0.0012 * i, 4)
        copper_bars.append({"date": d, "open": cop_c, "high": cop_c + 0.05, "low": cop_c - 0.05, "close": cop_c})
        oil_c = round(75.0 + 0.01 * i, 2)
        brent_bars.append({"date": d, "open": oil_c, "high": oil_c + 1, "low": oil_c - 1, "close": oil_c})

    money_supply = []
    cpi_series = []
    ppi_series = []
    y, m = 2021, 12
    for idx in range(60):
        ym = f"{y:04d}-{m:02d}"
        m2_yoy = 8.0 - 0.015 * idx
        m1_yoy = 3.0 + 0.02 * idx
        money_supply.append({
            "month": ym,
            "m1_yi_cny": 1100000.0 + idx * 1200.0,
            "m2_yi_cny": 3000000.0 + idx * 10000.0,
            "m1_yoy": round(m1_yoy, 2),
            "m2_yoy": round(m2_yoy, 2),
            "m0_yoy": 10.0,
        })
        cpi_series.append({"month": ym, "cpi_yoy": 0.6, "cpi_mom": -0.1})
        ppi_series.append({"month": ym, "ppi_yoy": 2.5, "ppi_mom": 0.1, "ppi_mp_yoy": 4.0, "ppi_cg_yoy": -0.4})
        m += 1
        if m > 12:
            y += 1
            m = 1

    a_days = days[-260:]
    codes = all_ashare_sector_codes()
    series_by_code = {}
    for code in codes:
        if code in ("801050.SI", "801950.SI", "801960.SI"):
            slope = 0.25
        elif code in ("801120.SI", "801110.SI", "801200.SI", "801210.SI"):
            slope = 0.02
        elif code in ("801780.SI", "801160.SI"):
            slope = 0.10
        elif code in ("801080.SI", "801770.SI", "801750.SI"):
            slope = -0.05
        else:
            slope = 0.05
        series_by_code[code] = [
            {"date": d, "close": round(1000.0 * (1.0 + slope * (j / 259.0)), 2), "share_pct": 2.5}
            for j, d in enumerate(a_days)
        ]

    return {
        "as_of_date": as_of,
        "fetched_at": "2026-12-26T22:30:00+08:00",
        "lookback_years": 6,
        "macro_cutoff_month": "2026-11",
        "is_live_today": False,
        "ashare_skipped": False,
        "sources": {
            "dxy": "sina:forex:DINIW",
            "cn_yield": "akshare:bond_zh_us_rate",
            "us_yield": "akshare:bond_zh_us_rate",
            "money_supply": "tushare:cn_m",
            "cpi": "tushare:cn_cpi",
            "ppi": "tushare:cn_ppi",
            "commodity_gold": "sina:global_futures:GC",
            "commodity_copper": "sina:global_futures:HG",
            "commodity_brent": "sina:global_futures:OIL",
            "ashare_sectors": "sqlite:sector_crowding_daily(trade.db)",
        },
        "errors": [],
        "dxy_bars": dxy_bars,
        "cn_yields": cn_yields,
        "us_yields": us_yields,
        "money_supply": money_supply,
        "cpi_series": cpi_series,
        "ppi_series": ppi_series,
        "commodities": {
            "gold": {"key": "gold", "name": "COMEX 黄金", "symbol": "GC", "unit": "美元/盎司", "source": "sina:global_futures:GC", "bars": gold_bars},
            "copper": {"key": "copper", "name": "COMEX 铜", "symbol": "HG", "unit": "美元/磅", "source": "sina:global_futures:HG", "bars": copper_bars},
            "brent": {"key": "brent", "name": "布伦特原油", "symbol": "OIL", "unit": "美元/桶", "source": "sina:global_futures:OIL", "bars": brent_bars},
        },
        "ashare_history": {
            "source": "sqlite:sector_crowding_daily(trade.db)",
            "snapshot_count": len(a_days),
            "first_date": a_days[0],
            "latest_date": a_days[-1],
            "names": {},
            "series": series_by_code,
        },
    }


class TestParsers:
    def test_normalize_iso_date_rejects_pandas_nat_and_invalid(self):
        assert normalize_iso_date(pd.NaT) is None
        assert normalize_iso_date("NaT") is None
        assert normalize_iso_date(True) is None
        assert normalize_iso_date("2026-02-30") is None
        assert normalize_iso_date("20261225") == "2026-12-25"
        assert normalize_iso_date(pd.Timestamp("2026-12-25 16:00:00")) == "2026-12-25"

    def test_normalize_year_month_strict_anchoring(self):
        assert normalize_year_month("202611") == "2026-11"
        assert normalize_year_month("2026年11月份") == "2026-11"
        assert normalize_year_month("2026年9月") == "2026-09"
        assert normalize_year_month("2026-11") == "2026-11"
        assert normalize_year_month("2026年123月份") is None
        assert normalize_year_month("2026013") is None
        assert normalize_year_month("20261") is None
        assert normalize_year_month("2026-13") is None

    def test_parse_sina_forex_truncates_future_and_validates(self):
        raw = (
            '/*hdr*/var _x=("2026-12-23,106.1,106.0,106.5,106.3,|'
            '2026-12-24,106.3,105.9,106.4,106.1,|'
            '2026-12-26,106.2,106.0,106.3,106.2");'
        )
        rows = parse_sina_forex_kline(raw, as_of_date="2026-12-24", min_price=50, max_price=200)
        assert [r["date"] for r in rows] == ["2026-12-23", "2026-12-24"]
        assert rows[-1]["close"] == pytest.approx(106.1)

    @pytest.mark.parametrize(
        "bad_body",
        [
            "2026-12-24,106.1,107.0,106.0,106.2",  # low > high
            "2026-12-24,106.1,106.0,106.2,nan",    # close NaN
            "2026-12-24,nan,106.0,106.5,106.2",    # open NaN must fail
            "2026-12-24,106.1,bad,106.5,106.2",    # low non-numeric must fail
            "2026-12-24,10.0,9.0,11.0,10.0",       # below min_price
            "2026-12-24,106.1,106.0,106.5,106.2|2026-12-24,106.1,106.0,106.5,106.4",  # conflict
        ],
    )
    def test_parse_sina_forex_rejects_bad_rows(self, bad_body):
        raw = f'var _x=("{bad_body}");'
        with pytest.raises(ValueError):
            parse_sina_forex_kline(raw, as_of_date="2026-12-25", min_price=50, max_price=200)

    def test_parse_sina_futures_scales_copper_and_rejects_bad_ohlc(self):
        raw = (
            'var _x=(['
            '{"date":"2018-12-25","open":"0","high":"0","low":"0","close":"0"},'
            '{"date":"2025-02-17","open":"468.65","high":"471.8","low":"464.05","close":"464.0"},'
            '{"date":"2026-12-24","open":"550.0","high":"555.0","low":"547.0","close":"551.0"}'
            ']);'
        )
        rows = parse_sina_global_futures_kline(
            raw,
            as_of_date="2026-12-25",
            start_date="2020-01-01",
            scale=0.01,
            min_price=1.0,
            max_price=30.0,
        )
        assert [r["date"] for r in rows] == ["2025-02-17", "2026-12-24"]
        assert rows[-1]["close"] == pytest.approx(5.51)

        bad_band = 'var _x=([{"date":"2026-12-24","open":"550.0","high":"555.0","low":"547.0","close":"500.0"}]);'
        with pytest.raises(ValueError):
            parse_sina_global_futures_kline(bad_band, as_of_date="2026-12-25", scale=0.01, min_price=1.0, max_price=30.0)

        bad_open_nan = 'var _x=([{"date":"2026-12-24","open":"nan","high":"555.0","low":"547.0","close":"551.0"}]);'
        with pytest.raises(ValueError):
            parse_sina_global_futures_kline(bad_open_nan, as_of_date="2026-12-25", scale=0.01, min_price=1.0, max_price=30.0)

    def test_parse_yahoo_validates_symbol_lengths_and_conflicts(self):
        bad_sym = {
            "chart": {"result": [{"meta": {"symbol": "WRONG"}, "timestamp": [1735000000], "indicators": {"quote": [{"close": [106.1]}]}}]}
        }
        with pytest.raises(ValueError, match="symbol"):
            parse_yahoo_chart_daily(bad_sym, expected_symbol="DX-Y.NYB", as_of_date="2026-12-25")

        bad_len = {
            "chart": {"result": [{
                "meta": {"symbol": "DX-Y.NYB"},
                "timestamp": [1798070400, 1798156800],
                "indicators": {"quote": [{"open": [106.0], "close": [106.1, 106.2]}]},
            }]}
        }
        with pytest.raises(ValueError, match="长度"):
            parse_yahoo_chart_daily(bad_len, expected_symbol="DX-Y.NYB", as_of_date="2026-12-25")

        conflict = {
            "chart": {"result": [{
                "meta": {"symbol": "DX-Y.NYB"},
                "timestamp": [1798070400, 1798074000],  # 同一 UTC 日不同价格
                "indicators": {"quote": [{"close": [106.1, 106.8]}]},
            }]}
        }
        with pytest.raises(ValueError, match="同日冲突"):
            parse_yahoo_chart_daily(conflict, expected_symbol="DX-Y.NYB", as_of_date="2026-12-25")

    def test_parse_bond_zh_us_rate_preserves_holiday_asymmetry_and_skips_nat(self):
        records = [
            {
                "日期": pd.NaT,
                "中国国债收益率10年": 1.50,
                "美国国债收益率10年": 5.00,
            },
            {
                "日期": date(2026, 12, 24),
                "中国国债收益率2年": 1.12,
                "中国国债收益率10年": 1.54,
                "美国国债收益率2年": 4.85,
                "美国国债收益率10年": 5.04,
            },
            {
                "日期": date(2026, 12, 25),
                "中国国债收益率2年": 1.13,
                "中国国债收益率10年": 1.55,
                "美国国债收益率2年": math.nan,
                "美国国债收益率10年": math.nan,
            },
        ]
        parsed = parse_akshare_bond_zh_us_rate(records, as_of_date="2026-12-25")
        assert [r["date"] for r in parsed["cn"]] == ["2026-12-24", "2026-12-25"]
        assert [r["date"] for r in parsed["us"]] == ["2026-12-24"]

    def test_monthly_cutoff_guards_early_month_historical_leakage(self):
        # 历史回看 6 月 5 日（<=15日）必须保守截断到 2026-04，防止泄露尚未发布的 5 月宏观数据
        assert max_allowed_macro_month("2026-06-05", is_live_today=False) == "2026-04"
        assert max_allowed_macro_month("2026-06-15", is_live_today=False) == "2026-04"
        assert max_allowed_macro_month("2026-06-16", is_live_today=False) == "2026-05"
        assert max_allowed_macro_month("2026-01-05", is_live_today=False) == "2025-11"
        # 实时当日查询只含已发布数据，允许 M-1
        assert max_allowed_macro_month("2026-06-05", is_live_today=True) == "2026-05"

        cn_m = parse_tushare_cn_m(
            [
                {"month": "202605", "m1_yoy": 5.0, "m2_yoy": 7.5},
                {"month": "202604", "m1_yoy": 4.2, "m2_yoy": 7.1, "m1": 1176742.12, "m2": 3610439.85},
            ],
            as_of_date="2026-06-05",
            is_live_today=False,
        )
        assert [r["month"] for r in cn_m] == ["2026-04"]

    def test_parse_tushare_and_akshare_macro_parsers(self):
        us_rows = parse_tushare_us_tycr(
            [{"date": "20261224", "y2": 4.85, "y10": 5.04}, {"date": "20261228", "y2": 4.9, "y10": 5.1}],
            as_of_date="2026-12-25",
        )
        assert len(us_rows) == 1 and us_rows[0]["y10"] == pytest.approx(5.04)

        ak_m = parse_akshare_money_supply(
            [
                {"月份": "2026年12月份", "货币(M1)-同比增长": 5.0, "货币和准货币(M2)-同比增长": 7.5},
                {"月份": "2026年11月份", "货币(M1)-同比增长": 4.2, "货币和准货币(M2)-同比增长": 7.1},
            ],
            as_of_date="2026-12-26",
        )
        assert [r["month"] for r in ak_m] == ["2026-11"]

        ak_cpi = parse_akshare_cpi(
            [
                {"月份": "2026年12月份", "全国-同比增长": 0.9, "全国-环比增长": 0.1},
                {"月份": "2026年11月份", "全国-同比增长": 0.6, "全国-环比增长": -0.2},
            ],
            as_of_date="2026-12-26",
        )
        assert len(ak_cpi) == 1 and ak_cpi[0]["cpi_yoy"] == pytest.approx(0.6)

        cpi = parse_tushare_cn_cpi([{"month": "202611", "nt_yoy": 0.6, "nt_mom": -0.2}], as_of_date="2026-12-26")
        ppi = parse_tushare_cn_ppi([{"month": "202611", "ppi_yoy": 5.3, "ppi_mp_yoy": 6.8, "ppi_cg_yoy": -0.4}], as_of_date="2026-12-26")
        assert cpi[0]["cpi_yoy"] == pytest.approx(0.6)
        assert ppi[0]["ppi_cg_yoy"] == pytest.approx(-0.4)

    def test_load_local_ashare_sector_history_readonly_and_special_path(self, tmp_path):
        # 路径含 # 与 ? 测试 URI 转义，且坏 JSON 行不得计入 snapshot_count
        special_dir = tmp_path / "dir#1?test"
        special_dir.mkdir()
        db = special_dir / "trade.db"
        conn = sqlite3.connect(db)
        conn.execute("CREATE TABLE sector_crowding_daily (date TEXT PRIMARY KEY, sectors_json TEXT)")
        rows = [
            ("2026-12-23", "{bad-json"),
            ("2026-12-24", json.dumps([
                {"level": "L1", "code": "801050.SI", "name": "有色金属", "close": 5900.0, "share_pct": 4.1},
                {"level": "L2", "code": "801050.SI", "name": "误混L2", "close": 1.0, "share_pct": 99.0},
            ])),
            ("2026-12-25", json.dumps([
                {"level": "L1", "code": "801050.SI", "name": "有色金属", "close": 5956.05, "share_pct": 4.25},
            ])),
            ("2026-12-28", json.dumps([
                {"level": "L1", "code": "801050.SI", "name": "有色金属", "close": 9999.0, "share_pct": 5.0},
            ])),
        ]
        conn.executemany("INSERT INTO sector_crowding_daily VALUES (?, ?)", rows)
        conn.commit()
        conn.close()

        loaded = load_local_ashare_sector_history(
            db, as_of_date="2026-12-25", sector_codes={"801050.SI"}
        )
        assert loaded["snapshot_count"] == 2
        assert loaded["first_date"] == "2026-12-24"
        assert loaded["latest_date"] == "2026-12-25"
        assert loaded["series"]["801050.SI"][-1]["close"] == pytest.approx(5956.05)


class TestAnalyzerAndRenderer:
    def test_full_analysis_common_date_spread_and_arithmetic_consistency(self):
        inputs = _make_full_inputs("2026-12-25")
        report = analyze_macro_cycle_card(inputs, today_date="2026-12-26")
        assert report["status"] == "ok"
        assert report["dxy"]["latest_close"] == pytest.approx(106.12)
        assert report["dxy"]["percentiles"]["5y"]["available"] is True
        assert report["dxy"]["percentiles"]["5y"]["percentile"] == pytest.approx(100.0)

        # 中美利差按 2026-12-24 共同日计算；观察句也必须使用共同日收益率而非 12-25 跳升后的收益率
        assert report["rates"]["cn"]["latest_date"] == "2026-12-25"
        assert report["rates"]["us"]["latest_date"] == "2026-12-24"
        sp10 = report["rates"]["spread_10y_cn_minus_us"]
        assert sp10["latest_common_date"] == "2026-12-24"
        assert sp10["date_mismatch_note"] is not None

        rate_obs = next(o for o in report["observations"] if o["tag"] == "中美利率剪刀差")
        assert f"{sp10['cn_10y_on_common_date']:.2f}%" in rate_obs["text"]
        assert f"{report['rates']['cn']['y10_pct']:.2f}%" not in rate_obs["text"]

        assert report["china_macro"]["historical_truncation_note"] is not None
        rel = report["ashare_transmission"]["relative_spreads_pp"]
        assert rel["resources_minus_consumption"]["250d"] > 15.0
        assert rel["dividend_minus_tech"]["250d"] > 10.0

        for obs in report["observations"]:
            assert obs["label"] == "[判断]"
            assert "买入" not in obs["text"] and "卖出" not in obs["text"]

        md = render_macro_cycle_markdown(report)
        assert "中美利率与美元周期" in md
        assert "中美休市错位" in md

        html = render_macro_cycle_html(report)
        assert "<svg " in html
        assert "http://" not in html and "https://" not in html
        assert "美 `" not in html  # 不应残留原始 Markdown 反引号

    def test_low_us_rate_positive_spread_dynamic_observation(self):
        inputs = _make_full_inputs("2026-12-25")
        # 构造中国 3.1%、美国 1.4% 的历史正利差低美债情景
        for row in inputs["cn_yields"]:
            row["y10"] = 3.10
        for row in inputs["us_yields"]:
            row["y10"] = 1.40
        report = analyze_macro_cycle_card(inputs, today_date="2026-12-26")
        rate_obs = next(o for o in report["observations"] if o["tag"] == "中美利率剪刀差")
        assert "正利差" in rate_obs["text"]
        assert "高位美债利率" not in rate_obs["text"]
        # 零波动序列应标 zero_variance 而非 insufficient_samples
        cn_p5 = report["rates"]["cn"]["y10_percentiles"]["5y"]
        assert cn_p5["available"] is False and cn_p5["reason"] == "zero_variance"
        md = render_macro_cycle_markdown(report)
        assert "零波动(" in md

    def test_scissors_calendar_month_gaps_and_positive_falling_copy(self):
        inputs = _make_full_inputs("2026-12-25")
        # 场景 1：正剪刀差下行（+3 -> +2 -> +1）应为 falling / 连续回落，不得错写成“走阔”
        inputs["money_supply"] = [
            {"month": "2026-09", "m1_yoy": 11.0, "m2_yoy": 8.0, "m1_yi_cny": 1e6, "m2_yi_cny": 3e6},
            {"month": "2026-10", "m1_yoy": 10.0, "m2_yoy": 8.0, "m1_yi_cny": 1e6, "m2_yi_cny": 3e6},
            {"month": "2026-11", "m1_yoy": 9.0, "m2_yoy": 8.0, "m1_yi_cny": 1e6, "m2_yi_cny": 3e6},
        ]
        rep = analyze_macro_cycle_card(inputs, today_date="2026-12-25")
        tr = rep["china_macro"]["money_supply"]["scissors_trend"]
        assert tr == {"direction": "falling", "streak": 2}
        md = render_macro_cycle_markdown(rep)
        assert "连续回落 2 个月" in md and "走阔" not in md

        # 场景 2：断月（缺 2026-10）不得跨缺口算 1M 变动或连续趋势
        inputs["money_supply"] = [
            {"month": "2026-09", "m1_yoy": 4.0, "m2_yoy": 7.0},
            {"month": "2026-11", "m1_yoy": 5.0, "m2_yoy": 7.0},
        ]
        rep_gap = analyze_macro_cycle_card(inputs, today_date="2026-12-25")
        ms = rep_gap["china_macro"]["money_supply"]
        assert ms["scissors_change_1m_pp"] is None
        assert ms["scissors_trend"] == {"direction": "insufficient", "streak": 0}

    def test_rates_partial_when_no_common_dates_and_ashare_stale_or_short_ma60(self):
        inputs = _make_full_inputs("2026-12-25")
        # 中美日期彻底无交集 -> rates 应为 partial
        inputs["cn_yields"] = [{"date": "2026-12-25", "y2": 1.1, "y10": 1.5}]
        inputs["us_yields"] = [{"date": "2026-12-24", "y2": 4.8, "y10": 5.0}]
        rep_no_common = analyze_macro_cycle_card(inputs, today_date="2026-12-26")
        assert rep_no_common["rates"]["status"] == "partial"
        assert rep_no_common["status"] == "partial"

        # A股：某行业停更滞后（仅到 12-24）应标 stale 不参与混算；某行业仅 30 日快照则 share_ma60_pct 必为 None
        inputs2 = _make_full_inputs("2026-12-25")
        inputs2["ashare_history"]["series"]["801050.SI"] = inputs2["ashare_history"]["series"]["801050.SI"][:-1]
        inputs2["ashare_history"]["series"]["801950.SI"] = inputs2["ashare_history"]["series"]["801950.SI"][-30:]
        rep_ash = analyze_macro_cycle_card(inputs2, today_date="2026-12-26")
        assert rep_ash["ashare_transmission"]["status"] == "partial"
        assert len(rep_ash["ashare_transmission"]["stale_sectors"]) == 1
        res_grp = next(g for g in rep_ash["ashare_transmission"]["groups"] if g["key"] == "resources")
        assert res_grp["valid_count"] == 2
        coal = next(m for m in res_grp["members"] if m["code"] == "801950.SI")
        assert coal["share_ma60_pct"] is None

    def test_no_local_db_marks_skipped_and_preserves_ok(self):
        inputs = _make_full_inputs("2026-12-25")
        inputs["ashare_skipped"] = True
        inputs["ashare_history"] = None
        report = analyze_macro_cycle_card(inputs, today_date="2026-12-26")
        assert report["ashare_transmission"]["status"] == "skipped"
        assert report["status"] == "ok"
        md = render_macro_cycle_markdown(report)
        assert "skipped" in md and "已通过 --no-local-db 跳过" in md
        html = render_macro_cycle_html(report)
        assert "已跳过" in html and "传导相对强弱" not in html

    def test_partial_and_source_failed_statuses(self):
        inputs = _make_full_inputs("2026-12-25")
        inputs["dxy_bars"] = []
        inputs["cn_yields"] = []
        inputs["us_yields"] = []
        inputs["money_supply"] = []
        inputs["cpi_series"] = []
        inputs["ppi_series"] = []
        inputs["commodities"] = {}
        failed = analyze_macro_cycle_card(inputs, today_date="2026-12-26")
        assert failed["status"] == "source_failed"
        # 缺失商品仍保留中文名而非英文 key
        assert [c["name"] for c in failed["commodities"]["items"]] == ["COMEX 黄金", "COMEX 铜", "布伦特原油"]

    def test_html_escapes_untrusted_text(self):
        inputs = _make_full_inputs("2026-12-25")
        inputs["errors"] = [{"panel": "dxy", "error": "<script>alert(1)</script>"}]
        report = analyze_macro_cycle_card(inputs, today_date="2026-12-25")
        html = render_macro_cycle_html(report)
        assert "<script>" not in html
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


class TestArchiveAndCli:
    def test_archive_roundtrip_and_corruption_detection(self, tmp_path):
        report = analyze_macro_cycle_card(_make_full_inputs("2026-12-25"), today_date="2026-12-26")
        with pytest.raises(ValueError, match="input-by"):
            archive_macro_cycle_card(report, input_by="  ", archive_root=tmp_path)

        receipt = archive_macro_cycle_card(report, input_by="USER", archive_root=tmp_path)
        assert receipt["schema_version"] == SCHEMA_VERSION
        jpath = Path(receipt["json_path"])
        assert jpath.exists() and Path(receipt["markdown_path"]).exists() and Path(receipt["html_path"]).exists()

        loaded = load_archived_macro_cycle_card("2026-12-25", archive_root=tmp_path)
        assert loaded["input_by"] == "USER"
        assert loaded["report"]["dxy"]["latest_close"] == pytest.approx(106.12)

        # 1. 跨日期调包：复制到 2026-12-24 目录，即便 SHA256 自身合法也必须拒绝
        swap_dir = tmp_path / "2026-12-24"
        swap_dir.mkdir()
        (swap_dir / "snapshot.json").write_text(jpath.read_text(encoding="utf-8"), encoding="utf-8")
        with pytest.raises(RuntimeError, match="日期与目录不匹配"):
            load_archived_macro_cycle_card("2026-12-24", archive_root=tmp_path)

        # 2. 外层信封含 NaN 必须拒绝
        outer_nan = jpath.read_text(encoding="utf-8").replace('"input_by": "USER"', '"input_by": NaN')
        jpath.write_text(outer_nan, encoding="utf-8")
        with pytest.raises(RuntimeError, match="非标准 JSON"):
            load_archived_macro_cycle_card("2026-12-25", archive_root=tmp_path)

        # 3. schema_version 不匹配必须拒绝
        archive_macro_cycle_card(report, input_by="USER", archive_root=tmp_path)
        raw = json.loads(jpath.read_text(encoding="utf-8"))
        raw["schema_version"] = "old-v0"
        jpath.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        with pytest.raises(RuntimeError, match="schema_version"):
            load_archived_macro_cycle_card("2026-12-25", archive_root=tmp_path)

        # 4. 内容篡改触发 SHA256 拒绝
        archive_macro_cycle_card(report, input_by="USER", archive_root=tmp_path)
        raw = json.loads(jpath.read_text(encoding="utf-8"))
        raw["report"]["dxy"]["latest_close"] = 999.0
        jpath.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        with pytest.raises(RuntimeError, match="SHA256"):
            load_archived_macro_cycle_card("2026-12-25", archive_root=tmp_path)

        # 5. 非法 JSON / 非 UTF-8 截断
        jpath.write_bytes(b"\xff\xfe{truncated")
        with pytest.raises((UnicodeDecodeError, json.JSONDecodeError)):
            load_archived_macro_cycle_card("2026-12-25", archive_root=tmp_path)

    def test_archive_rejects_path_traversal_and_symlink_escape(self, tmp_path):
        with pytest.raises(ValueError):
            load_archived_macro_cycle_card("../2026-12-25", archive_root=tmp_path)
        outside = tmp_path / "outside"
        outside.mkdir()
        root = tmp_path / "archive"
        root.mkdir()
        (root / "2026-12-25").symlink_to(outside)
        with pytest.raises(ValueError):
            load_archived_macro_cycle_card("2026-12-25", archive_root=root)

    def test_cli_validation_no_local_db_html_and_save_gates(self, tmp_path, capsys):
        parser = cli.build_parser()

        # 1. --save 缺少 --input-by 被拒
        args = parser.parse_args(["snapshot", "--save"])
        assert cli.run_snapshot(args, collector=lambda **kw: _make_full_inputs("2026-12-25"), now_date="2026-12-26") == 2

        # 2. 未来日期被拒
        args = parser.parse_args(["snapshot", "--as-of", "2026-12-30"])
        assert cli.run_snapshot(args, collector=lambda **kw: _make_full_inputs("2026-12-25"), now_date="2026-12-26") == 2
        capsys.readouterr()

        # 3. --no-local-db 端到端应返回 0 并允许正常 --save
        def _no_db_collector(**kw):
            assert kw["include_local_db"] is False
            inp = _make_full_inputs("2026-12-25")
            inp["ashare_skipped"] = True
            inp["ashare_history"] = None
            return inp

        nodb_root = tmp_path / "nodb"
        args = parser.parse_args([
            "snapshot", "--as-of", "2026-12-25", "--no-local-db", "--save",
            "--input-by", "USER", "--archive-root", str(nodb_root), "--json",
        ])
        rc = cli.run_snapshot(args, collector=_no_db_collector, now_date="2026-12-26")
        assert rc == 0
        captured = capsys.readouterr()
        assert captured.err == ""  # JSON 模式下不应污染 stderr
        out = json.loads(captured.out)
        assert out["status"] == "ok" and out["receipt"] is not None

        # 4. partial + --format html --save 跳过归档时 stderr 应打印提示与缺口
        def _partial_collector(**kw):
            inp = _make_full_inputs("2026-12-25")
            inp["ashare_history"] = None
            inp["errors"] = [{"panel": "ashare_sectors", "error": "db missing"}]
            return inp

        args = parser.parse_args([
            "snapshot", "--as-of", "2026-12-25", "--format", "html", "--save",
            "--input-by", "USER", "--archive-root", str(tmp_path),
        ])
        rc = cli.run_snapshot(args, collector=_partial_collector, now_date="2026-12-26")
        assert rc == 2
        cap = capsys.readouterr()
        assert "<!doctype html>" in cap.out
        assert "[提示]" in cap.err and "[缺口]" in cap.err

        # 5. --allow-partial 落带 partial 标记的归档（退出码仍 2）
        args = parser.parse_args([
            "snapshot", "--as-of", "2026-12-25", "--save", "--allow-partial", "--input-by", "USER",
            "--archive-root", str(tmp_path), "--json",
        ])
        rc = cli.run_snapshot(args, collector=_partial_collector, now_date="2026-12-26")
        assert rc == 2
        out = json.loads(capsys.readouterr().out)
        assert out["receipt"] is not None and out["status"] == "partial"

        # 6. show --format html & 缺失归档退出码 2
        show_html = parser.parse_args(["show", "--date", "2026-12-25", "--archive-root", str(nodb_root), "--format", "html"])
        assert cli.run_show(show_html) == 0
        assert "<!doctype html>" in capsys.readouterr().out

        show_missing = parser.parse_args(["show", "--date", "2026-12-01", "--archive-root", str(nodb_root), "--json"])
        assert cli.run_show(show_missing) == 2


class TestCollectorFallback:
    def test_yahoo_uses_period1_period2_and_missing_us_yield_records_error(self):
        yahoo_params_seen: dict = {}

        class _Resp:
            def __init__(self, text="", json_data=None, fail=False):
                self.text = text
                self._json = json_data
                self._fail = fail

            def raise_for_status(self):
                if self._fail:
                    raise RuntimeError("http 503")

            def json(self):
                return self._json

        class _FakeSession:
            def get(self, url, params=None, headers=None, timeout=None):
                if "NewForexService" in url:
                    return _Resp(fail=True)
                if "yahoo.com" in url:
                    yahoo_params_seen.update(params or {})
                    return _Resp(json_data={
                        "chart": {
                            "result": [{
                                "meta": {"symbol": "DX-Y.NYB"},
                                "timestamp": [1798070400, 1798156800],
                                "indicators": {"quote": [{"open": [106.0, 106.1], "high": [106.4, 106.3], "low": [105.9, 106.0], "close": [106.1, 106.12]}]},
                            }]
                        }
                    })
                return _Resp(fail=True)

        class _FakeAk:
            def bond_zh_us_rate(self, start_date):
                # 仅返回中债、美债全 NaN，验证在 pro=None 时仍正确记入 us_yield 缺口
                return pd.DataFrame([{
                    "日期": date(2026, 12, 25),
                    "中国国债收益率2年": 1.12,
                    "中国国债收益率10年": 1.55,
                    "美国国债收益率2年": math.nan,
                    "美国国债收益率10年": math.nan,
                }])

            def macro_china_money_supply(self):
                return pd.DataFrame([{"月份": "2026年11月份", "货币(M1)-同比增长": 4.2, "货币和准货币(M2)-同比增长": 7.1}])

            def macro_china_cpi(self):
                return pd.DataFrame([{"月份": "2026年11月份", "全国-同比增长": 0.6, "全国-环比增长": -0.2}])

        inputs = collect_macro_cycle_inputs(
            as_of_date="2026-12-25",
            today_date="2026-12-26",
            lookback_years=6,
            include_local_db=False,
            session=_FakeSession(),
            tushare_pro=None,
            ak_module=_FakeAk(),
        )
        assert "range" not in yahoo_params_seen
        assert isinstance(yahoo_params_seen.get("period1"), int)
        assert isinstance(yahoo_params_seen.get("period2"), int)
        assert yahoo_params_seen["period2"] > yahoo_params_seen["period1"]
        assert inputs["sources"]["dxy"] == "yahoo:DX-Y.NYB"
        assert inputs["sources"]["money_supply"] == "akshare:macro_china_money_supply"
        assert inputs["sources"]["cpi"] == "akshare:macro_china_cpi"
        assert inputs["ashare_skipped"] is True
        err_panels = [e["panel"] for e in inputs["errors"]]
        assert "us_yield" in err_panels

    def test_dual_macro_failure_merges_error_without_primary_duplicate(self):
        class _FailPro:
            def cn_m(self, **kw):
                raise RuntimeError("ts m err")

            def cn_cpi(self, **kw):
                raise RuntimeError("ts cpi err")

            def cn_ppi(self, **kw):
                raise RuntimeError("ts ppi err")

            def us_tycr(self, **kw):
                raise RuntimeError("ts us err")

        class _FailAk:
            def bond_zh_us_rate(self, **kw):
                raise RuntimeError("ak bond err")

            def macro_china_money_supply(self):
                raise RuntimeError("ak m err")

            def macro_china_cpi(self):
                raise RuntimeError("ak cpi err")

        class _FailSession:
            def get(self, *a, **kw):
                raise RuntimeError("net err")

        inputs = collect_macro_cycle_inputs(
            as_of_date="2026-12-25",
            include_local_db=False,
            session=_FailSession(),
            tushare_pro=_FailPro(),
            ak_module=_FailAk(),
        )
        panels = [e["panel"] for e in inputs["errors"]]
        assert "money_supply_primary" not in panels
        assert "cpi_primary" not in panels
        assert panels.count("money_supply") == 1
        assert panels.count("cpi") == 1

    def test_us_tycr_chunked_splits_multi_year_and_timeout_returns_fast(self):
        import time
        from services.macro_cycle_card.sources import _call_with_timeout, _fetch_us_tycr_chunked

        calls: list[tuple[str, str]] = []

        class _ChunkPro:
            def us_tycr(self, start_date: str, end_date: str):
                calls.append((start_date, end_date))
                return pd.DataFrame([{"date": end_date, "y2": 4.5, "y10": 4.8}])

        recs = _fetch_us_tycr_chunked(_ChunkPro(), date(2016, 12, 25), date(2026, 12, 25))
        assert len(calls) == 3  # 2016-2019, 2020-2023, 2024-2026
        assert calls[0] == ("20161225", "20191231")
        assert calls[1] == ("20200101", "20231231")
        assert calls[2] == ("20240101", "20261225")
        assert len(recs) == 3

        t0 = time.monotonic()
        with pytest.raises(TimeoutError):
            _call_with_timeout(lambda: time.sleep(2.0), timeout_sec=0.05)
        assert time.monotonic() - t0 < 0.8

    def test_cli_show_corrupted_archive_returns_code_2_json(self, tmp_path, capsys):
        bad_dir = tmp_path / "2026-12-25"
        bad_dir.mkdir()
        (bad_dir / "snapshot.json").write_bytes(b"\xff{corrupt")
        parser = cli.build_parser()
        args = parser.parse_args(["show", "--date", "2026-12-25", "--archive-root", str(tmp_path), "--json"])
        assert cli.run_show(args) == 2
        payload = json.loads(capsys.readouterr().out)
        assert payload["status"] == "error"
