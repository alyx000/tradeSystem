"""腾讯 3 秒分笔成交 Provider + 服务 + CLI 单元测试（全 mock 隔离外网）。"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from providers.base import DataResult
from providers.registry import ProviderRegistry
from providers.tencent_provider import (
    TENCENT_QT_URL,
    TENCENT_TICK_SOURCE,
    TENCENT_TICK_URL,
    TencentProvider,
    normalize_tencent_symbol,
    normalize_trade_date,
)
from services.stock_ticks import (
    archive_stock_ticks,
    load_archived_stock_ticks,
    render_ticks_markdown,
    summarize_ticks,
)


def _load_cli_module():
    path = Path(__file__).resolve().parents[1] / "tools" / "stock_ticks.py"
    spec = importlib.util.spec_from_file_location("stock_ticks_cli", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_qt_body(
    symbol: str,
    *,
    day: str = "20261211",
    clock: str = "153500",
    price: float = 10.0,
    volume: int = 1000,
    amount_yuan: float = 1_000_000.0,
    after_hours_wan: str = "2.5000",
) -> bytes:
    fields = [""] * 60
    fields[1] = "测试股"
    fields[2] = symbol[2:]
    fields[3] = f"{price:.2f}"
    fields[30] = f"{day}{clock}"
    fields[35] = f"{price:.2f}/{volume}/{amount_yuan:.0f}"
    fields[58] = after_hours_wan
    body = f'v_{symbol}="{"~".join(fields)}";'
    return body.encode("gbk")


def _tick_str(seq: int, clock: str, price: float, change: float, vol: int, amt: float, side: str) -> str:
    return f"{seq}/{clock}/{price:.3f}/{change:.3f}/{vol}/{amt:.0f}/{side}"


class _FakeResponse:
    def __init__(self, *, status_code: int = 200, content: bytes = b"", payload: Any = None):
        self.status_code = status_code
        self.content = content
        self._payload = payload

    def json(self) -> Any:
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


class _FakeSession:
    def __init__(self, handler):
        self._handler = handler
        self.calls: list[tuple[str, dict | None]] = []

    def get(self, url: str, params=None, timeout=None):
        self.calls.append((url, dict(params) if params else None))
        return self._handler(url, params)

    def close(self):
        return None


# ---- 1. 代码白名单与日期校验 ----

@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("600519", ("600519.SH", "sh600519")),
        ("600519.SH", ("600519.SH", "sh600519")),
        ("sh600519", ("600519.SH", "sh600519")),
        ("600519.XSHG", ("600519.SH", "sh600519")),
        ("000001", ("000001.SZ", "sz000001")),
        ("300750.XSHE", ("300750.SZ", "sz300750")),
        ("688981", ("688981.SH", "sh688981")),
        ("510300", ("510300.SH", "sh510300")),
        ("560050.SH", ("560050.SH", "sh560050")),
        ("588000", ("588000.SH", "sh588000")),
        ("159915", ("159915.SZ", "sz159915")),
    ],
)
def test_normalize_tencent_symbol_valid(raw, expected):
    assert normalize_tencent_symbol(raw) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "",
        # 北交所（含伪装沪深前缀）
        "920021",
        "832982.BJ",
        "bj920021",
        "920021.SH",
        "sh920021",
        "832982.SZ",
        # 沪深及中证/国证指数
        "sh000001",
        "000300.SH",
        "sz399006",
        "399001.SZ",
        "931000",
        "930999.SH",
        "980001.SZ",
        # 跨所错配畸形码
        "600519.SZ",
        "sz600519",
        "300750.SH",
        "510300.SZ",
        "159915.SH",
        # B 股 / 债券 / 可转债 / 逆回购
        "900901.SH",
        "200002.SZ",
        "113050.SH",
        "123001.SZ",
        "204001.SH",
        # 畸形注入
        "6005190",
        "600519,sh000001",
    ],
)
def test_normalize_tencent_symbol_rejects_unsupported(bad):
    with pytest.raises(ValueError):
        normalize_tencent_symbol(bad)


def test_normalize_trade_date_calendar_check():
    assert normalize_trade_date("20261211") == "2026-12-11"
    assert normalize_trade_date("2026-12-11") == "2026-12-11"
    assert normalize_trade_date(None) is None
    for bad in ("2026-02-31", "2026-13-01", "../2026-12-11", "/tmp"):
        with pytest.raises(ValueError):
            normalize_trade_date(bad)


# ---- 2. 单批 / 跨批整秒拼接 / 对账校验 ----

def _build_two_page_fixture():
    """构造需要跨批拼接的全天数据（18 笔：连续竞价 16 笔 + 盘后 2 笔）。"""
    return [
        (0, "09:25:00", 10.00, 0.00, 100, 100000, "M"),
        (1, "09:30:03", 10.05, 0.05, 50, 50250, "B"),
        (2, "09:30:06", 10.10, 0.05, 200, 202000, "B"),
        (3, "09:30:09", 10.08, -0.02, 50, 50400, "S"),
        (4, "09:35:00", 10.20, 0.12, 1000, 1020000, "B"),
        (5, "10:15:00", 10.15, -0.05, 300, 304500, "S"),
        (6, "10:15:03", 10.16, 0.01, 100, 101600, "B"),
        (7, "10:15:06", 10.18, 0.02, 100, 101800, "B"),
        (8, "10:15:09", 10.19, 0.01, 100, 101900, "B"),
        (9, "10:15:12", 10.20, 0.01, 100, 102000, "B"),
        (10, "10:15:15", 10.21, 0.01, 100, 102100, "B"),
        (11, "10:15:18", 10.22, 0.01, 100, 102200, "B"),
        (12, "13:30:00", 10.30, 0.08, 400, 412000, "B"),
        (13, "14:45:00", 10.25, -0.05, 200, 205000, "S"),
        (14, "14:57:00", 10.28, 0.03, 150, 154200, "M"),
        (15, "15:00:00", 10.30, 0.02, 250, 257500, "M"),
        # 盘后定价
        (16, "15:10:00", 10.30, 0.00, 100, 103000, "M"),
        (17, "15:25:00", 10.30, 0.00, 100, 103000, "M"),
    ]


def test_tencent_provider_two_batch_stitch_and_reconcile(monkeypatch):
    all_rows = _build_two_page_fixture()
    session_sum = sum(r[5] for r in all_rows if r[1] <= "15:00:59")
    after_sum = sum(r[5] for r in all_rows if r[1] > "15:00:59")

    # 模拟腾讯多副本：第一批返回 seq 5..17；第二批先返回一次不匹配副本触发重试，第二次返回 seq 0..14（带整秒重叠）
    page_latest = list(reversed([_tick_str(*r) for r in all_rows[5:]]))
    page_bad_replica = list(reversed([_tick_str(r[0], r[1], r[2] + 0.5, r[3], r[4], r[5], r[6]) for r in all_rows[:15]]))
    page_earlier = list(reversed([_tick_str(*r) for r in all_rows[:15]]))
    earlier_attempts = {"n": 0}

    def handler(url: str, params: dict | None):
        if url.startswith(TENCENT_QT_URL):
            return _FakeResponse(
                content=_make_qt_body(
                    "sh600519",
                    amount_yuan=session_sum,
                    after_hours_wan=f"{after_sum / 1e4:.4f}",
                )
            )
        assert url == TENCENT_TICK_URL
        cursor = (params or {}).get("id")
        if cursor is None:
            items = page_latest
        else:
            earlier_attempts["n"] += 1
            items = page_bad_replica if earlier_attempts["n"] == 1 else page_earlier
        return _FakeResponse(payload={"code": 0, "data": {"date": "20261211", "data": items}})

    monkeypatch.setattr("providers.tencent_provider._build_retry_session", lambda: _FakeSession(handler))

    p = TencentProvider({"batch_sleep": 0, "retry_sleep": 0})
    p.initialize()
    res = p.get_stock_ticks("600519", trade_date="2026-12-11")

    assert res.success, res.error
    assert res.source == TENCENT_TICK_SOURCE
    assert earlier_attempts["n"] == 2  # 验证触发了接头重试并恢复
    data = res.data
    assert data["ts_code"] == "600519.SH"
    assert data["trade_date"] == "2026-12-11"
    assert data["tick_count"] == len(all_rows)
    assert data["session_tick_count"] == 16
    assert data["after_hours_tick_count"] == 2
    assert data["amount_diff"] == 0.0
    assert data["complete"] is True
    assert data["complete_reason"] == "verified_session_and_after_hours"
    assert data["missing_seq"] == []
    assert [t["seq"] for t in data["ticks"]] == list(range(len(all_rows)))


def test_tencent_provider_rejects_mismatched_trade_date(monkeypatch):
    def handler(url: str, params: dict | None):
        return _FakeResponse(content=_make_qt_body("sh600519", day="20261211"))

    monkeypatch.setattr("providers.tencent_provider._build_retry_session", lambda: _FakeSession(handler))

    p = TencentProvider({"batch_sleep": 0, "retry_sleep": 0})
    res = p.get_stock_ticks("600519.SH", trade_date="2026-12-10")
    assert not res.success
    assert "2026-12-10" in res.error
    assert "2026-12-11" in res.error


def test_tencent_provider_fails_on_session_amount_mismatch_and_intraday_bounds(monkeypatch):
    all_rows = _build_two_page_fixture()[:16]
    sess_sum = sum(r[5] for r in all_rows)
    items = list(reversed([_tick_str(*r) for r in all_rows]))

    # 1) 收盘静态快照：成交额偏差超容差 -> 失败
    def handler_static_bad(url: str, params: dict | None):
        if url.startswith(TENCENT_QT_URL):
            return _FakeResponse(content=_make_qt_body("sh600519", amount_yuan=sess_sum + 500_000.0, after_hours_wan="0"))
        return _FakeResponse(payload={"code": 0, "data": {"date": "20261211", "data": items}})

    monkeypatch.setattr("providers.tencent_provider._build_retry_session", lambda: _FakeSession(handler_static_bad))
    p = TencentProvider({"batch_sleep": 0, "retry_sleep": 0})
    res = p.get_stock_ticks("600519")
    assert not res.success
    assert "偏差" in res.error

    # 2) 盘中非静态快照：session_amount 远低于 amount_before -> 区间下界拦截失败
    qt_calls = {"n": 0}

    def handler_intraday_bad(url: str, params: dict | None):
        if url.startswith(TENCENT_QT_URL):
            qt_calls["n"] += 1
            amt = sess_sum + 200_000.0 if qt_calls["n"] == 1 else sess_sum + 400_000.0
            return _FakeResponse(content=_make_qt_body("sh600519", clock="103000", amount_yuan=amt, after_hours_wan=""))
        return _FakeResponse(payload={"code": 0, "data": {"date": "20261211", "data": items}})

    monkeypatch.setattr("providers.tencent_provider._build_retry_session", lambda: _FakeSession(handler_intraday_bad))
    res_intra = p.get_stock_ticks("600519")
    assert not res_intra.success
    assert "超出快照区间" in res_intra.error


def test_tencent_provider_gap_boundary_and_after_hours_checks(monkeypatch):
    all_rows = _build_two_page_fixture()
    p = TencentProvider({"batch_sleep": 0, "retry_sleep": 0})

    # 1) 连续竞价段内缺 seq=3 -> 直接失败
    gapped_session = [r for r in all_rows[:16] if r[0] != 3]
    session_sum = sum(r[5] for r in gapped_session)

    def handler_sess_gap(url: str, params: dict | None):
        if url.startswith(TENCENT_QT_URL):
            return _FakeResponse(content=_make_qt_body("sh600519", amount_yuan=session_sum, after_hours_wan="0"))
        return _FakeResponse(
            payload={"code": 0, "data": {"date": "20261211", "data": list(reversed([_tick_str(*r) for r in gapped_session]))}}
        )

    monkeypatch.setattr("providers.tencent_provider._build_retry_session", lambda: _FakeSession(handler_sess_gap))
    res_fail = p.get_stock_ticks("600519")
    assert not res_fail.success
    assert "缺序号" in res_fail.error

    # 2) 跨连续竞价/盘后边界缺号（删掉 seq=15 15:00:00 收盘集合竞价）-> 必须 fail-closed
    cross_boundary = [r for r in all_rows if r[0] != 15]
    sess_cb = sum(r[5] for r in cross_boundary if r[1] <= "15:00:59")

    def handler_cross_gap(url: str, params: dict | None):
        if url.startswith(TENCENT_QT_URL):
            return _FakeResponse(content=_make_qt_body("sh600519", amount_yuan=sess_cb, after_hours_wan="20.6000"))
        return _FakeResponse(
            payload={"code": 0, "data": {"date": "20261211", "data": list(reversed([_tick_str(*r) for r in cross_boundary]))}}
        )

    monkeypatch.setattr("providers.tencent_provider._build_retry_session", lambda: _FakeSession(handler_cross_gap))
    res_cb = p.get_stock_ticks("600519")
    assert not res_cb.success
    assert "缺序号" in res_cb.error

    # 3) 盘后段内部跳号（16 -> 18，缺 17）-> 成功但 complete=False 且 missing_seq=[17]
    ah_gap_rows = list(all_rows[:17]) + [(18, "15:25:00", 10.30, 0.00, 100, 103000, "M")]
    sess_ok = sum(r[5] for r in ah_gap_rows if r[1] <= "15:00:59")

    def handler_ah_gap(url: str, params: dict | None):
        if url.startswith(TENCENT_QT_URL):
            return _FakeResponse(content=_make_qt_body("sh600519", amount_yuan=sess_ok, after_hours_wan="20.6000"))
        return _FakeResponse(
            payload={"code": 0, "data": {"date": "20261211", "data": list(reversed([_tick_str(*r) for r in ah_gap_rows]))}}
        )

    monkeypatch.setattr("providers.tencent_provider._build_retry_session", lambda: _FakeSession(handler_ah_gap))
    res_ah = p.get_stock_ticks("600519")
    assert res_ah.success, res_ah.error
    assert res_ah.data["complete"] is False
    assert res_ah.data["complete_reason"] == "after_hours_missing_seq"
    assert res_ah.data["missing_seq"] == [17]

    # 4) 盘后无跳号但金额差超容差 -> complete=False 且 missing_seq=[]
    def handler_ah_amt_mismatch(url: str, params: dict | None):
        if url.startswith(TENCENT_QT_URL):
            return _FakeResponse(content=_make_qt_body("sh600519", amount_yuan=sess_ok, after_hours_wan="99.0000"))
        return _FakeResponse(
            payload={"code": 0, "data": {"date": "20261211", "data": list(reversed([_tick_str(*r) for r in all_rows]))}}
        )

    monkeypatch.setattr("providers.tencent_provider._build_retry_session", lambda: _FakeSession(handler_ah_amt_mismatch))
    res_ah_amt = p.get_stock_ticks("600519")
    assert res_ah_amt.success
    assert res_ah_amt.data["complete"] is False
    assert res_ah_amt.data["complete_reason"] == "after_hours_amount_mismatch"
    assert res_ah_amt.data["missing_seq"] == []
    md_ah = render_ticks_markdown(summarize_ticks(res_ah_amt.data))
    assert "盘后成交额对账超容差" in md_ah


def test_tencent_provider_star_board_and_protocol_errors(monkeypatch):
    rows = [
        (0, "09:25:00", 100.00, 0.00, 50, 500000, "M"),
        (1, "09:30:03", 101.00, 1.00, 100, 1010000, "B"),
    ]
    sess_sum = sum(r[5] for r in rows)
    p = TencentProvider({"batch_sleep": 0, "retry_sleep": 0})

    def handler_star(url: str, params: dict | None):
        if url.startswith(TENCENT_QT_URL):
            return _FakeResponse(content=_make_qt_body("sh688981", clock="140000", amount_yuan=sess_sum, after_hours_wan=""))
        return _FakeResponse(
            payload={"code": 0, "data": {"date": "20261211", "data": list(reversed([_tick_str(*r) for r in rows]))}}
        )

    monkeypatch.setattr("providers.tencent_provider._build_retry_session", lambda: _FakeSession(handler_star))
    res = p.get_stock_ticks("688981")
    assert res.success
    assert "科创板" in res.data["volume_note"]
    assert res.data["complete"] is None

    # 停牌 amount==0
    monkeypatch.setattr(
        "providers.tencent_provider._build_retry_session",
        lambda: _FakeSession(lambda u, pr: _FakeResponse(content=_make_qt_body("sh600519", amount_yuan=0))),
    )
    assert not p.get_stock_ticks("600519").success

    # 代码不存在 v_pv_none_match
    monkeypatch.setattr(
        "providers.tencent_provider._build_retry_session",
        lambda: _FakeSession(lambda u, pr: _FakeResponse(content=b'v_pv_none_match="1";')),
    )
    assert not p.get_stock_ticks("600519").success

    # HTTP 500
    monkeypatch.setattr(
        "providers.tencent_provider._build_retry_session",
        lambda: _FakeSession(lambda u, pr: _FakeResponse(status_code=500)),
    )
    assert not p.get_stock_ticks("600519").success


def test_setup_providers_registers_tencent():
    import main as main_module

    registry = main_module.setup_providers({"providers": {"tencent": {"enabled": True, "priority": 6}}})
    tc = registry.get_provider("tencent")
    assert isinstance(tc, TencentProvider)
    assert tc.priority == 6
    assert tc.get_capabilities() == ["get_stock_ticks"]

    reg_only = ProviderRegistry()
    reg_only.register(tc)
    assert reg_only.get_provider("tencent") is tc


# ---- 3. 汇总统计 + ETF 3 位小数 + 防篡改与路径穿越 + CLI ----

def _sample_payload(*, ts_code: str = "600519.SH", symbol: str = "sh600519", rows=None) -> dict[str, Any]:
    rows = rows if rows is not None else _build_two_page_fixture()
    ticks = [
        {
            "seq": r[0],
            "time": r[1],
            "price": r[2],
            "change": r[3],
            "volume": float(r[4]),
            "amount": float(r[5]),
            "side": r[6],
        }
        for r in rows
    ]
    sess_amt = sum(t["amount"] for t in ticks if t["time"] <= "15:00:59")
    ah_amt = sum(t["amount"] for t in ticks if t["time"] > "15:00:59")
    return {
        "ts_code": ts_code,
        "symbol": symbol,
        "trade_date": "2026-12-11",
        "snapshot_clock_before": "153500",
        "snapshot_clock": "153500",
        "snapshot_static": True,
        "snapshot_amount": sess_amt,
        "snapshot_amount_after": sess_amt,
        "snapshot_after_hours_amount": ah_amt,
        "session_amount": sess_amt,
        "after_hours_amount": ah_amt,
        "amount_diff": 0.0,
        "complete": True,
        "complete_reason": "verified_session_and_after_hours",
        "missing_seq": [],
        "http_calls": 2,
        "tick_count": len(ticks),
        "session_tick_count": sum(1 for t in ticks if t["time"] <= "15:00:59"),
        "after_hours_tick_count": sum(1 for t in ticks if t["time"] > "15:00:59"),
        "volume_unit": "lot",
        "volume_note": "",
        "is_level2": False,
        "granularity": "level1_3s_bucket",
        "ticks": ticks,
    }


def test_summarize_ticks_etf_precision_and_edge_cases():
    payload = _sample_payload()
    summary = summarize_ticks(payload, large_amount=1_000_000.0, small_amount=200_000.0, top_prices=5, top_ticks=3)
    assert summary["overview"]["total_ticks"] == 18
    assert summary["size_tiers"]["large"]["count"] == 1
    assert summary["poc_price"] == 10.20
    assert summary["price_decimals"] == 2

    # ETF 3 位小数分价表与涨跌精度保留
    etf_rows = [
        (0, "09:25:00", 3.951, 0.001, 1000, 395100, "B"),
        (1, "09:30:03", 3.952, 0.001, 2000, 790400, "B"),
        (2, "12:00:01", 3.953, 0.001, 500, 197650, "S"),  # 异常午间段必须落入 other 桶不丢笔
    ]
    etf_summary = summarize_ticks(_sample_payload(ts_code="510300.SH", symbol="sh510300", rows=etf_rows))
    assert etf_summary["price_decimals"] == 3
    assert any(p["key"] == "other" and p["count"] == 1 for p in etf_summary["periods"])
    etf_md = render_ticks_markdown(etf_summary)
    assert "3.952" in etf_md
    assert "3.951" in etf_md
    assert "+0.001" in etf_md

    # NaN 阈值必须被拦截
    with pytest.raises(ValueError):
        summarize_ticks(payload, large_amount=float("nan"))

    # 空分笔与 amount_diff=None 渲染不崩溃、不出现 None%
    empty_payload = _sample_payload(rows=[])
    empty_payload["amount_diff"] = None
    empty_md = render_ticks_markdown(summarize_ticks(empty_payload))
    assert "None%" not in empty_md
    assert "—" in empty_md


def test_archive_security_sha256_and_path_traversal(tmp_path):
    payload = _sample_payload()
    summary = summarize_ticks(payload)

    with pytest.raises(ValueError):
        archive_stock_ticks(payload, summary, input_by="", archive_root=tmp_path)

    # 路径穿越必须被拦截（写入与读取）
    bad_payload = dict(payload, trade_date="../escape")
    with pytest.raises(ValueError):
        archive_stock_ticks(bad_payload, summary, input_by="USER", archive_root=tmp_path)
    with pytest.raises(ValueError):
        load_archived_stock_ticks("600519", "../../etc", archive_root=tmp_path)
    with pytest.raises(ValueError):
        load_archived_stock_ticks("600519", "/tmp", archive_root=tmp_path)

    receipt = archive_stock_ticks(payload, summary, input_by="USER", archive_root=tmp_path)
    json_path = Path(receipt["json_path"])
    assert json_path.exists()
    assert Path(receipt["markdown_path"]).exists()

    loaded = load_archived_stock_ticks("600519", "2026-12-11", archive_root=tmp_path)
    assert loaded["input_by"] == "USER"
    assert loaded["ticks_sha256"] == receipt["ticks_sha256"]

    # 1) 删除 ticks_sha256 字段不得跳过校验
    raw = json.loads(json_path.read_text(encoding="utf-8"))
    raw.pop("ticks_sha256")
    json_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(RuntimeError, match="ticks_sha256"):
        load_archived_stock_ticks("600519", "2026-12-11", archive_root=tmp_path)

    # 2) JSON 根节点为列表 -> 明确抛 RuntimeError 而非 AttributeError
    json_path.write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(RuntimeError, match="根节点"):
        load_archived_stock_ticks("600519", "2026-12-11", archive_root=tmp_path)

    # 3) 篡改 ticks -> SHA256 校验失败
    archive_stock_ticks(payload, summary, input_by="USER", archive_root=tmp_path)
    tampered = json.loads(json_path.read_text(encoding="utf-8"))
    tampered["payload"]["ticks"][0]["price"] = 999.99
    json_path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(RuntimeError, match="SHA256"):
        load_archived_stock_ticks("600519", "2026-12-11", archive_root=tmp_path)


def test_cli_fetch_save_show_and_prevalidation(tmp_path, capsys):
    cli = _load_cli_module()
    payload = _sample_payload()
    called = {"count": 0}

    class _StubProvider:
        def initialize(self):
            return True

        def get_stock_ticks(self, stock_code: str, trade_date: str | None = None) -> DataResult:
            called["count"] += 1
            if stock_code == "920021":
                return DataResult(data=None, source=TENCENT_TICK_SOURCE, error="不支持北交所")
            return DataResult(data=payload, source=TENCENT_TICK_SOURCE)

    # 1) --save --json 缺 --input-by -> 不发请求，统一返回 JSON error 且退出码 2
    args_missing_actor = cli.build_parser().parse_args([
        "fetch", "600519", "--save", "--json", "--archive-root", str(tmp_path),
    ])
    assert cli.run_fetch(args_missing_actor, provider=_StubProvider()) == 2
    assert called["count"] == 0
    err_out = json.loads(capsys.readouterr().out)
    assert err_out["status"] == "error"

    # 2) 非法阈值前置拦截，不发网络请求
    args_bad_thresh = cli.build_parser().parse_args([
        "fetch", "600519", "--large-yuan", "100", "--small-yuan", "200", "--json",
    ])
    assert cli.run_fetch(args_bad_thresh, provider=_StubProvider()) == 2
    assert called["count"] == 0
    assert json.loads(capsys.readouterr().out)["status"] == "error"

    # 3) --save + --input-by USER + 部分失败 -> status=partial，返回码 2
    args_partial = cli.build_parser().parse_args([
        "fetch", "600519", "920021", "--save", "--input-by", "USER",
        "--archive-root", str(tmp_path), "--json",
    ])
    assert cli.run_fetch(args_partial, provider=_StubProvider()) == 2
    out_partial = json.loads(capsys.readouterr().out)
    assert out_partial["status"] == "partial"
    assert len(out_partial["items"]) == 1
    assert len(out_partial["errors"]) == 1

    # 4) show 只读回看
    args_show = cli.build_parser().parse_args([
        "show", "600519", "--date", "2026-12-11",
        "--archive-root", str(tmp_path), "--json",
    ])
    assert cli.run_show(args_show) == 0
    show_out = json.loads(capsys.readouterr().out)
    assert show_out["status"] == "ok"
    assert show_out["summary"]["poc_price"] == 10.20

    # 5) show 路径穿越日期 -> 优雅返回 JSON error + 退出码 2
    args_traversal = cli.build_parser().parse_args([
        "show", "600519", "--date", "../etc",
        "--archive-root", str(tmp_path), "--json",
    ])
    assert cli.run_show(args_traversal) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "error"
