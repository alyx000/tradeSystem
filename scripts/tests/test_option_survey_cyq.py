"""ETF 期权情绪 + 机构扎堆调研 + 本地筹码分布（CYQ）单元测试（全 mock 隔离外网）。"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from providers.base import DataResult
from providers.eastmoney_provider import EASTMONEY_SURVEY_SOURCE, EastmoneyProvider
from providers.sina_provider import SinaProvider
from services.chip_distribution import (
    archive_stock_cyq,
    calculate_stock_cyq,
    load_archived_stock_cyq,
    normalize_cyq_ts_code,
    render_cyq_ascii_histogram,
    render_cyq_markdown,
)
from services.etf_option_sentiment import (
    analyze_option_chain,
    archive_option_snapshot,
    load_archived_option_snapshot,
    render_option_snapshot_markdown,
)
from services.institution_survey import (
    analyze_institution_surveys,
    archive_survey_scan,
    is_briefing_only,
    load_archived_survey_scan,
    render_survey_detail_markdown,
    render_survey_scan_markdown,
)
from utils.cyq import compute_cyq


def _load_tool(filename: str, mod_name: str):
    path = Path(__file__).resolve().parents[1] / "tools" / filename
    spec = importlib.util.spec_from_file_location(mod_name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ============================================================================
# 1. ETF 期权情绪（SinaProvider + etf_option_sentiment + etf_options CLI）
# ============================================================================

def _sample_option_chain() -> dict[str, Any]:
    return {
        "underlying": "510050.SH",
        "underlying_name": "50ETF",
        "spot_price": 2.900,
        "spot_prev_close": 2.880,
        "spot_pct": 0.69,
        "spot_date": "2026-12-11",
        "spot_time": "15:00:00",
        "latest_option_time": "2026-12-11 15:00:00",
        "months": [
            {
                "month": "2612",
                "contract_count": 5,
                "contracts": [
                    {"code": "1001", "month": "2612", "option_type": "call", "name": "50ETF购12月2900", "is_adjusted": False, "strike": 2.90, "last": 0.05, "volume": 10000, "open_interest": 30000, "delta": 0.52, "iv": 0.16},
                    {"code": "1002", "month": "2612", "option_type": "put", "name": "50ETF沽12月2900", "is_adjusted": False, "strike": 2.90, "last": 0.04, "volume": 12000, "open_interest": 25000, "delta": -0.48, "iv": 0.18},
                    {"code": "1003", "month": "2612", "option_type": "call", "name": "50ETF购12月3000", "is_adjusted": False, "strike": 3.00, "last": 0.01, "volume": 5000, "open_interest": 20000, "delta": 0.24, "iv": 0.15},
                    {"code": "1004", "month": "2612", "option_type": "put", "name": "50ETF沽12月2800", "is_adjusted": False, "strike": 2.80, "last": 0.02, "volume": 6000, "open_interest": 15000, "delta": -0.26, "iv": 0.21},
                    {"code": "1005", "month": "2612", "option_type": "call", "name": "50ETF购12月2901D", "is_adjusted": True, "strike": 2.901, "last": 0.05, "volume": 100, "open_interest": 500, "delta": 0.50, "iv": 0.99},
                ],
            },
            {
                "month": "2701",
                "contract_count": 2,
                "contracts": [
                    {"code": "2001", "month": "2701", "option_type": "call", "name": "50ETF购1月2900", "is_adjusted": False, "strike": 2.90, "last": 0.08, "volume": 2000, "open_interest": 10000, "delta": 0.51, "iv": 0.14},
                    {"code": "2002", "month": "2701", "option_type": "put", "name": "50ETF沽1月2900", "is_adjusted": False, "strike": 2.90, "last": 0.07, "volume": 2000, "open_interest": 10000, "delta": -0.49, "iv": 0.16},
                ],
            },
        ],
    }


@pytest.mark.parametrize(
    "bad",
    ["600519.SH", "510050.SZ", "510050.XSHE", "510050.HK", "SHSZ510050", "SH510050.SH", ""],
)
def test_sina_option_chain_strict_whitelist(bad):
    p = SinaProvider({})
    assert "get_etf_option_chain" in p.get_capabilities()
    res = p.get_etf_option_chain(bad)
    assert not res.success


def test_sina_option_chain_protocol_parsing_and_con_so_offset(monkeypatch):
    """完整 mock 协议解析：月份 + 合约清单 + 43字段 T 型报价 + CON_SO_ 跳过3空串 + 调整合约识别。"""
    spot_fields = ["50ETF"] + ["2.880"] * 31
    spot_fields[2] = "2.880"
    spot_fields[3] = "2.900"
    spot_fields[30] = "2026-12-11"
    spot_fields[31] = "15:00:00"

    def _op_line(code, name, strike, oi, vol):
        f = ["0"] * 43
        f[1] = "0.0500"
        f[2] = "0.0510"
        f[3] = "0.0520"
        f[5] = str(oi)
        f[6] = "1.20"
        f[7] = f"{strike:.4f}"
        f[8] = "0.0500"
        f[32] = "2026-12-11 15:00:00"
        f[37] = name
        f[41] = str(vol)
        f[42] = "100000"
        return f'var hq_str_CON_OP_{code}="{",".join(f)}";'

    def _so_line(code, name, delta, iv, strike):
        # raw[1:4] 是 3 个空串，必须跳过
        raw = [name, "", "", "", "1000", f"{delta:.4f}", "0.10", "-0.02", "0.03", f"{iv:.4f}", "0.06", "0.04", "TC", f"{strike:.4f}", "0.05", "0.05"]
        return f'var hq_str_CON_SO_{code}="{",".join(raw)}";'

    class _Resp:
        def __init__(self, *, text: str = "", json_data=None, status_code: int = 200):
            self.text = text
            self._json = json_data
            self.status_code = status_code
            self.encoding = "utf-8"

        def json(self):
            return self._json

    class _Sess:
        headers: dict[str, str] = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url, timeout=None):
            if "getStockName" in url:
                return _Resp(json_data={"result": {"data": {"contractMonth": ["all", "2026-12", "2027-01"]}}})
            if "OP_UP_5100502612" in url:
                lines = [
                    f'var hq_str_sh510050="{",".join(spot_fields)}";',
                    'var hq_str_OP_UP_5100502612="CON_OP_1001,CON_OP_1005";',
                    'var hq_str_OP_DOWN_5100502612="CON_OP_1002";',
                ]
                return _Resp(text="\n".join(lines))
            if "CON_OP_" in url:
                lines = [
                    _op_line("1001", "50ETF购12月2900", 2.90, 30000, 10000),
                    _op_line("1005", "50ETF购12月2900D", 2.90, 500, 100),
                    _op_line("1002", "50ETF沽12月2900", 2.90, 25000, 12000),
                ]
                return _Resp(text="\n".join(lines))
            if "CON_SO_" in url:
                lines = [
                    _so_line("1001", "50ETF购12月2900", 0.52, 0.16, 2.90),
                    _so_line("1005", "50ETF购12月2900D", 0.50, 0.99, 2.90),
                    _so_line("1002", "50ETF沽12月2900", -0.48, 0.18, 2.90),
                ]
                return _Resp(text="\n".join(lines))
            return _Resp(status_code=404)

    p = SinaProvider({})
    monkeypatch.setattr(p, "_make_session", lambda: _Sess())
    res = p.get_etf_option_chain("510050.SH", months=1)
    assert res.success, res.error
    contracts = res.data["months"][0]["contracts"]
    c1001 = next(c for c in contracts if c["code"] == "1001")
    c1005 = next(c for c in contracts if c["code"] == "1005")
    assert c1001["delta"] == 0.52
    assert c1001["iv"] == 0.16
    assert c1001["is_adjusted"] is False
    assert c1005["is_adjusted"] is True


def test_analyze_option_chain_metrics_zero_oi_and_full_report_sha256(tmp_path):
    summary = analyze_option_chain(_sample_option_chain())
    assert summary["near_atm"]["atm_iv_pct"] == 17.0
    assert summary["next_atm_iv_pct"] == 15.0
    assert summary["term_spread_pp"] == 2.0
    assert summary["skew"]["skew_25d_pp"] == 6.0
    assert summary["near_pcr"]["volume_pcr"] == round(18000 / 15100, 4)
    assert summary["max_pain"] == 2.9

    # 零持仓时 Max Pain 必须返回 None，不得返回最低行权价
    zero_oi_chain = _sample_option_chain()
    for c in zero_oi_chain["months"][0]["contracts"]:
        c["open_interest"] = 0
    assert analyze_option_chain(zero_oi_chain)["max_pain"] is None

    report = {"status": "ok", "as_of_date": "2026-12-11", "items": [summary], "errors": []}
    md = render_option_snapshot_markdown(report)
    assert "50ETF" in md and "17.00%" in md and "+6.00pp" in md

    receipt = archive_option_snapshot(report, input_by="USER", archive_root=tmp_path)
    loaded = load_archived_option_snapshot("2026-12-11", archive_root=tmp_path)
    assert loaded["content_sha256"] == receipt["content_sha256"]

    # 篡改 report.status 也必须触发 SHA256 校验失败
    jp = Path(receipt["json_path"])
    raw = json.loads(jp.read_text(encoding="utf-8"))
    raw["report"]["status"] = "partial"
    jp.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(RuntimeError, match="SHA256"):
        load_archived_option_snapshot("2026-12-11", archive_root=tmp_path)

    with pytest.raises(ValueError):
        load_archived_option_snapshot("../escape", archive_root=tmp_path)


def test_etf_options_cli_and_partial_no_overwrite(tmp_path, capsys):
    cli = _load_tool("etf_options.py", "etf_options_cli")

    class _StubSina:
        def initialize(self):
            return True

        def get_etf_option_chain(self, underlying: str, months: int = 2) -> DataResult:
            if underlying == "588000":
                return DataResult(data=None, source="sina:etf_option_chain", error="timeout")
            return DataResult(data=_sample_option_chain(), source="sina:etf_option_chain")

    # --save 缺 --input-by 拒写
    args_no_actor = cli.build_parser().parse_args([
        "snapshot", "--underlyings", "510050", "--save", "--json", "--archive-root", str(tmp_path),
    ])
    assert cli.run_snapshot(args_no_actor, provider=_StubSina()) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "error"

    # 完整 ok 归档
    args_save = cli.build_parser().parse_args([
        "snapshot", "--underlyings", "510050", "--save", "--input-by", "USER",
        "--json", "--archive-root", str(tmp_path),
    ])
    assert cli.run_snapshot(args_save, provider=_StubSina()) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "ok"
    assert out["receipt"]["as_of_date"] == "2026-12-11"

    # partial 时不得落盘覆盖已有 ok 归档
    args_partial = cli.build_parser().parse_args([
        "snapshot", "--underlyings", "510050,588000", "--save", "--input-by", "USER",
        "--json", "--archive-root", str(tmp_path),
    ])
    assert cli.run_snapshot(args_partial, provider=_StubSina()) == 2
    out_p = json.loads(capsys.readouterr().out)
    assert out_p["status"] == "partial"
    assert out_p["receipt"] is None

    args_show = cli.build_parser().parse_args([
        "show", "--date", "2026-12-11", "--json", "--archive-root", str(tmp_path),
    ])
    assert cli.run_show(args_show) == 0
    assert json.loads(capsys.readouterr().out)["report"]["status"] == "ok"


# ============================================================================
# 2. 机构扎堆调研（EastmoneyProvider 多页非整除 limit + 截断抑制环比 + CLI）
# ============================================================================

def test_eastmoney_provider_fixed_pagesize_and_truncation(monkeypatch):
    import main as main_module

    reg = main_module.setup_providers({"providers": {"eastmoney": {"enabled": True, "priority": 7}}})
    em = reg.get_provider("eastmoney")
    assert isinstance(em, EastmoneyProvider)

    # 构造 120 条数据，page_size=50，limit=65（非整除）-> 必须固定 pageSize=50 请求第 1、2 页且不重复
    all_rows = [
        {
            "SECURITY_CODE": f"{300001 + i:06d}",
            "SECURITY_NAME_ABBR": f"标的{i}",
            "NOTICE_DATE": "2026-12-11 00:00:00",
            "RECEIVE_START_DATE": "2026-12-10 00:00:00",
            "RECEIVE_END_DATE": "2026-12-10 00:00:00",
            "SUM": 10 + i,
            "RECEIVE_WAY_EXPLAIN": "特定对象调研",
        }
        for i in range(120)
    ]
    req_log: list[tuple[int, int]] = []

    class _FakeResp:
        def __init__(self, payload, status_code=200):
            self._payload = payload
            self.status_code = status_code

        def json(self):
            return self._payload

    class _FakeSess:
        def get(self, url, params=None, timeout=None):
            p = int(params["pageNumber"])
            ps = int(params["pageSize"])
            req_log.append((p, ps))
            start = (p - 1) * ps
            return _FakeResp({
                "success": True,
                "result": {"count": len(all_rows), "pages": 3, "data": all_rows[start : start + ps]},
            })

        def close(self):
            return None

    monkeypatch.setattr("providers.eastmoney_provider._build_session", lambda: _FakeSess())
    em_fast = EastmoneyProvider({"min_interval": 0, "page_size": 50})
    res = em_fast.get_institution_surveys("2026-12-01", "2026-12-12", limit=65)
    assert res.success, res.error
    assert req_log == [(1, 50), (2, 50)]  # pageSize 固定 50，不缩小为 15 引发偏移错位
    assert res.data["returned_count"] == 65
    assert res.data["truncated"] is True
    assert len({r["code"] for r in res.data["records"]}) == 65  # 零重复

    # code==9201 合法空集
    class _EmptySess:
        def get(self, url, params=None, timeout=None):
            return _FakeResp({"success": False, "code": 9201, "result": None})

        def close(self):
            return None

    monkeypatch.setattr("providers.eastmoney_provider._build_session", lambda: _EmptySess())
    res_empty = em_fast.get_institution_surveys("2026-12-01", "2026-12-12")
    assert res_empty.success
    assert res_empty.data["returned_count"] == 0
    assert res_empty.data["truncated"] is False

    # 跨所错配码拒收
    assert not em_fast.get_institution_surveys("2026-12-01", "2026-12-12", stock_code="600519.SZ").success


def test_analyze_institution_surveys_filters_truncation_and_sha256(tmp_path):
    assert is_briefing_only("业绩说明会") is True
    assert is_briefing_only("业绩预告说明会") is True
    assert is_briefing_only("电话会议,路演活动") is False
    assert is_briefing_only("特定对象调研,业绩说明会") is False

    records = [
        {"ts_code": "300750.SZ", "name": "宁德时代", "notice_date": "2026-12-11", "survey_date": "2026-12-10", "org_count": 80, "survey_way": "特定对象调研"},
        {"ts_code": "002475.SZ", "name": "立讯精密", "notice_date": "2026-12-10", "survey_date": "2026-12-09", "org_count": 50, "survey_way": "电话会议,路演活动"},
        {"ts_code": "600719.SH", "name": "大连热电", "notice_date": "2026-12-11", "survey_date": "2026-12-11", "org_count": 10, "survey_way": "业绩预告说明会"},
        {"ts_code": "300750.SZ", "name": "宁德时代", "notice_date": "2026-12-02", "survey_date": "2026-12-01", "org_count": 20, "survey_way": "特定对象调研"},
    ]
    sector_map = {"300750.SZ": "电池", "002475.SZ": "消费电子"}
    report = analyze_institution_surveys(records, end_date="2026-12-12", days=7, sector_map=sector_map)
    assert report["filtered_briefings"] == 1
    assert report["overview"]["recent_companies"] == 2
    assert report["heating_sectors"][0]["sector"] == "电池"
    assert report["heating_sectors"][0]["delta_orgs"] == 60

    # truncated=True 时必须暂停环比增量与升温榜
    report_trunc = analyze_institution_surveys(records, end_date="2026-12-12", days=7, sector_map=sector_map, truncated=True)
    assert report_trunc["prev_window_complete"] is False
    assert report_trunc["heating_sectors"] == []
    assert report_trunc["top_sectors"][0]["delta_orgs"] is None
    assert "已暂停环比与升温榜" in render_survey_scan_markdown(report_trunc)

    # 归档 SHA256 防篡改与路径穿越拦截
    receipt = archive_survey_scan(report, input_by="USER", archive_root=tmp_path)
    jp = Path(receipt["json_path"])
    raw = json.loads(jp.read_text(encoding="utf-8"))
    raw["report"]["overview"]["recent_total_orgs"] = 99999
    jp.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(RuntimeError, match="SHA256"):
        load_archived_survey_scan("2026-12-12", days=7, archive_root=tmp_path)
    with pytest.raises(ValueError):
        load_archived_survey_scan("../escape", days=7, archive_root=tmp_path)

    detail_md = render_survey_detail_markdown({
        "stock_code": "300750.SZ",
        "start_date": "2026-09-14",
        "end_date": "2026-12-12",
        "total_count": 100,
        "truncated": True,
        "records": [
            {"notice_date": "2026-12-11", "survey_date": "2026-12-10", "survey_way": "特定对象调研", "org_count": 100, "org_name": "高瓴|资本", "org_type": "私募", "investigators": "张三"},
        ],
    })
    assert "被截断" in detail_md
    assert "高瓴｜资本" in detail_md


def test_institution_survey_cli_scan_and_show(tmp_path, capsys):
    cli = _load_tool("institution_survey.py", "institution_survey_cli")

    class _StubEM:
        def initialize(self):
            return True

        def get_institution_surveys(self, start_date, end_date, **kwargs) -> DataResult:
            return DataResult(
                data={
                    "start_date": start_date,
                    "end_date": end_date,
                    "truncated": False,
                    "records": [
                        {"ts_code": "300750.SZ", "name": "宁德时代", "notice_date": "2026-12-11", "survey_date": "2026-12-10", "org_count": 66, "survey_way": "特定对象调研"},
                    ],
                },
                source=EASTMONEY_SURVEY_SOURCE,
            )

    args = cli.build_parser().parse_args([
        "scan", "--days", "7", "--end-date", "2026-12-12",
        "--save", "--input-by", "USER", "--json", "--archive-root", str(tmp_path),
    ])
    assert cli.run_scan(args, provider=_StubEM(), sector_map={"300750.SZ": "电池"}) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["report"]["top_stocks"][0]["total_orgs"] == 66

    args_show = cli.build_parser().parse_args([
        "show", "--date", "2026-12-12", "--days", "7", "--json", "--archive-root", str(tmp_path),
    ])
    assert cli.run_show(args_show) == 0
    assert json.loads(capsys.readouterr().out)["report"]["top_sectors"][0]["sector"] == "电池"


# ============================================================================
# 3. 本地筹码分布（utils.cyq + chip_distribution service & CLI）
# ============================================================================

def test_compute_cyq_seeding_ordering_and_flat_day_continuity():
    # 1) 倒序 + 混合日期格式必须正确升序
    bars = [
        {"trade_date": "20261211", "high": 100.0, "low": 100.0, "close": 100.0, "turnover_rate": 1.0},
        {"trade_date": "2026-12-10", "high": 10.0, "low": 10.0, "close": 10.0, "turnover_rate": 1.0},
    ]
    r = compute_cyq(bars)
    assert r["as_of_date"] == "2026-12-11"
    assert r["window_turnover_warning"] is True
    assert 9.5 <= r["avg_cost"] <= 12.5
    assert r["profit_ratio_pct"] >= 99.0

    # 2) 一字板 100% 换手在不同价位不得出现 0% <-> 100% 离散跳变（均应稳定在 ~50%）
    for p in (10.74, 11.11, 13.33, 17.89):
        flat_bars = [
            {"trade_date": "2026-12-10", "high": 20.0, "low": 10.0, "close": 15.0, "turnover_rate": 5.0},
            {"trade_date": "2026-12-11", "high": p, "low": p, "close": p, "turnover_rate": 100.0},
        ]
        pr = compute_cyq(flat_bars)["profit_ratio_pct"]
        assert 40.0 <= pr <= 60.0, f"price={p} profit_ratio_pct={pr}"

    with pytest.raises(ValueError):
        compute_cyq(bars, decay=float("nan"))
    with pytest.raises(ValueError):
        normalize_cyq_ts_code("600519.SZ")


def test_calculate_stock_cyq_real_qfq_scaling_pd_na_and_archive_security(tmp_path, capsys):
    class _StubPro:
        def __init__(self, *, missing_latest: bool = False, use_pd_na: bool = False):
            self.missing_latest = missing_latest
            self.use_pd_na = use_pd_na

        def daily_basic(self, ts_code, start_date, end_date, fields):
            rows = [
                {
                    "ts_code": ts_code,
                    "trade_date": "20261210",
                    "turnover_rate": 10.0,
                    "turnover_rate_f": pd.NA if self.use_pd_na else 25.0,
                }
            ]
            if not self.missing_latest:
                rows.append({
                    "ts_code": ts_code,
                    "trade_date": "20261211",
                    "turnover_rate": 12.0,
                    "turnover_rate_f": 30.0,
                })
            return pd.DataFrame(rows)

    class _StubTS:
        def __init__(self, *, fail_adj: bool = False, missing_latest_turn: bool = False, use_pd_na: bool = False):
            self.fail_adj = fail_adj
            self.pro = _StubPro(missing_latest=missing_latest_turn, use_pd_na=use_pd_na)

        def get_stock_daily_range(self, ts_code, start_date, end_date):
            # 模拟 10 送 10 除权：12-10 未复权价 60，12-11 除权后 30（adj_factor 从 1.0 -> 2.0）
            return DataResult(
                data=[
                    {"trade_date": "20261210", "high": 62.0, "low": 58.0, "close": 60.0},
                    {"trade_date": "20261211", "high": 31.0, "low": 29.0, "close": 30.0},
                ],
                source="tushare",
            )

        def get_stock_adj_factor_range(self, ts_code, start_date, end_date):
            if self.fail_adj:
                return DataResult(data=None, source="tushare", error="adj failed")
            return DataResult(
                data=[
                    {"trade_date": "20261210", "adj_factor": 1.0},
                    {"trade_date": "20261211", "adj_factor": 2.0},
                ],
                source="tushare",
            )

    # 1) 缺复权因子 fail-closed
    with pytest.raises(RuntimeError, match="复权因子"):
        calculate_stock_cyq(_StubTS(fail_adj=True), "601579", end_date="2026-12-11")

    # 2) T 日缺失换手率必须 fail-closed，不得静默回退到 T-1
    with pytest.raises(RuntimeError, match="缺失换手率"):
        calculate_stock_cyq(_StubTS(missing_latest_turn=True), "601579", end_date="2026-12-11")

    # 3) 真除权缩放（60 -> 前复权 30）+ pd.NA 安全回退总流通换手率
    item = calculate_stock_cyq(_StubTS(use_pd_na=True), "601579", end_date="2026-12-11")
    assert item["meta"]["fallback_total_days"] == 1
    assert 29.0 <= item["cyq"]["avg_cost"] <= 31.0  # 证明 12-10 已被前复权为 ~30，不是未复权 60
    md = render_cyq_markdown([item])
    assert "回退总流通" in md
    assert "截止日" in md

    # 4) 归档 SHA256 防篡改与路径穿越拦截
    receipt = archive_stock_cyq(item, input_by="USER", archive_root=tmp_path)
    jp = Path(receipt["json_path"])
    tampered = json.loads(jp.read_text(encoding="utf-8"))
    tampered["item"]["cyq"]["profit_ratio_pct"] = 99.9
    jp.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(RuntimeError, match="SHA256"):
        load_archived_stock_cyq("601579", "2026-12-11", archive_root=tmp_path)
    with pytest.raises(ValueError):
        load_archived_stock_cyq("601579", "../escape", archive_root=tmp_path)

    # 5) CLI calc & show
    cli = _load_tool("chip_distribution.py", "chip_distribution_cli")
    args_calc = cli.build_parser().parse_args([
        "calc", "601579", "--end-date", "2026-12-11",
        "--save", "--input-by", "USER", "--json", "--archive-root", str(tmp_path),
    ])
    assert cli.run_calc(args_calc, provider=_StubTS()) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "ok"

    args_show = cli.build_parser().parse_args([
        "show", "601579", "--date", "2026-12-11", "--json", "--archive-root", str(tmp_path),
    ])
    assert cli.run_show(args_show) == 0
    assert json.loads(capsys.readouterr().out)["item"]["ts_code"] == "601579.SH"


@pytest.mark.parametrize("body", [{}, {"success": True, "result": None},
                                  {"result": {"count": 0}}, {"result": {"count": 1, "pages": 1, "data": []}}])
def test_survey_malformed_response_does_not_become_an_empty_list(monkeypatch, body):
    em = EastmoneyProvider()
    monkeypatch.setattr(em, "_throttled_get", lambda *_: body)
    result = em.get_institution_surveys("2026-12-01", "2026-12-12")
    assert not result.success and result.data is None


@pytest.mark.parametrize("value", [None, "", False, -1, 1.7, "NaN", "0", 0, 5])
def test_survey_counts_preserve_explicit_zero_only(monkeypatch, value):
    em = EastmoneyProvider()
    row = {"SECURITY_CODE": "300001", "NOTICE_DATE": "2026-12-10", "SUM": value}
    monkeypatch.setattr(em, "_throttled_get", lambda *_: {"result": {"count": 1, "pages": 1, "data": [row]}})
    result = em.get_institution_surveys("2026-12-01", "2026-12-12")
    if str(value) in {"0", "5"}:
        assert result.data["records"][0]["org_count"] == int(value)
    else:
        assert not result.success and result.data is None
