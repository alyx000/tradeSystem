"""严重异动反馈观察单测：事件读取 / 反馈计算 / 汇总 / 渲染 / 编排。

mock registry 隔离外网；行情一律走 apply_qfq（因子全 1.0 → 不改价），保证测的是真实调用链。
"""
from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest

from db.migrate import migrate
from services.shock_feedback import analyzer, collector
from services.shock_feedback import constants as C
from services.shock_feedback import renderer

DATE = "2026-08-14"
REASON = C.DEFAULT_REASON


# ---------------------------------------------------------------- fixtures


@pytest.fixture()
def conn(tmp_path):
    db = sqlite3.connect(tmp_path / "t.db")
    db.row_factory = sqlite3.Row
    migrate(db)
    yield db
    db.close()


def _insert_payload(conn: sqlite3.Connection, biz_date: str, rows: list[dict],
                    *, status: str = "success") -> None:
    payload = {"biz_date": biz_date, "interface_name": C.RAW_INTERFACE_NAME, "rows": rows}
    conn.execute(
        """
        INSERT INTO raw_interface_payloads
            (interface_name, provider, stage, biz_date, raw_table, dedupe_key,
             payload_json, payload_hash, row_count, status, params_json)
        VALUES (?, 'tushare', 'post_extended', ?, 'raw', ?, ?, ?, ?, ?, '{}')
        """,
        (C.RAW_INTERFACE_NAME, biz_date, f"{C.RAW_INTERFACE_NAME}:{biz_date}",
         json.dumps(payload, ensure_ascii=False), f"h{biz_date}", len(rows), status),
    )
    conn.commit()


def _event_row(code: str, trigger: str, *, name: str = "测试股", reason: str = REASON) -> dict:
    return {
        "code": code, "ts_code": code, "name": name, "reason": reason,
        "trade_date_norm": trigger, "trade_date": trigger.replace("-", ""),
        "trade_market": "深交所", "period_norm": f"{trigger}/{trigger}",
    }


def _bars(dates: list[str], closes: list[float], highs: list[float] | None = None) -> list[dict]:
    highs = highs or [c for c in closes]
    return [{"trade_date": d, "close": c, "high": h, "low": c, "open": c}
            for d, c, h in zip(dates, closes, highs)]


class _FakeRegistry:
    """按 code 返回预置 bars；因子恒 1.0（qfq 不改价，但调用链仍真实走一遍）。"""

    def __init__(self, bars_by_code: dict[str, list[dict]], *, fail: set[str] | None = None,
                 adj_fail: set[str] | None = None):
        self.bars_by_code = bars_by_code
        self.fail = fail or set()
        self.adj_fail = adj_fail or set()

    def call(self, method: str, **kwargs):
        code = kwargs.get("stock_code")
        if method == "get_stock_daily_range":
            if code in self.fail:
                return SimpleNamespace(success=False, data=None, source="fake")
            return SimpleNamespace(success=True, data=list(self.bars_by_code.get(code, [])),
                                   source="fake")
        if method == "get_stock_adj_factor_range":
            if code in self.adj_fail:
                return SimpleNamespace(success=False, data=None, source="fake")
            factors = [{"trade_date": b["trade_date"], "adj_factor": 1.0}
                       for b in self.bars_by_code.get(code, [])]
            return SimpleNamespace(success=True, data=factors, source="fake")
        raise AssertionError(f"未预期的 capability: {method}")


# ---------------------------------------------------------------- collector


def test_load_events_dedupes_across_payloads(conn):
    """同一事件被多天回溯采集重复带回，只能算一例。"""
    row = _event_row("300862.SZ", "2026-08-13")
    _insert_payload(conn, "2026-08-13", [row])
    _insert_payload(conn, "2026-08-14", [row])

    events = collector.load_events(conn, target_date=DATE)
    assert len(events) == 1
    assert events[0]["code"] == "300862.SZ"


def test_load_events_keeps_second_trigger_of_same_stock(conn):
    """同股窗口内二次触发是两个独立事件，不能按 code 折叠。"""
    _insert_payload(conn, DATE, [
        _event_row("301520.SZ", "2026-07-13", name="万邦医药"),
        _event_row("301520.SZ", "2026-08-13", name="万邦医药"),
    ])
    events = collector.load_events(conn, target_date=DATE)
    assert [e["trigger_date"] for e in events] == ["2026-07-13", "2026-08-13"]


def test_load_events_filters_reason_and_window(conn):
    _insert_payload(conn, DATE, [
        _event_row("000001.SZ", "2026-08-10"),
        _event_row("000002.SZ", "2026-08-10", reason="连续10个交易日内收盘价格跌幅偏离值累计达-50%"),
        _event_row("000003.SZ", "2026-05-01"),  # 早于 60 日窗口
    ])
    events = collector.load_events(conn, target_date=DATE, lookback_days=60)
    assert [e["code"] for e in events] == ["000001.SZ"]


def test_has_source_distinguishes_empty_from_missing(conn):
    assert collector.has_source(conn, target_date=DATE, lookback_days=60) is False
    _insert_payload(conn, DATE, [])           # 采集成功但当日无事件
    assert collector.has_source(conn, target_date=DATE, lookback_days=60) is True


def test_has_source_counts_production_empty_status(conn):
    """生产端「采集成功但零行」落的是 status='empty'（`_store_payload` 的真实写法）。

    只认 success 会把一整段安静窗口误判成采集中断，每晚推假告警。
    """
    _insert_payload(conn, DATE, [], status="empty")
    assert collector.has_source(conn, target_date=DATE, lookback_days=60) is True
    assert collector.has_fresh_source(conn, target_date=DATE) is True


def test_has_fresh_source_detects_missing_target_date_collection(conn):
    """窗口内有旧 payload，但目标日没采集——不能当作「今天没有新触发」。"""
    _insert_payload(conn, "2026-08-10", [_event_row("000001.SZ", "2026-08-10")])
    assert collector.has_source(conn, target_date=DATE, lookback_days=60) is True
    assert collector.has_fresh_source(conn, target_date=DATE) is False


# ---------------------------------------------------------------- compute_feedback


def test_compute_feedback_basic_horizons():
    bars = _bars(
        ["2026-08-03", "2026-08-04", "2026-08-05", "2026-08-06", "2026-08-07", "2026-08-10"],
        [90.0, 100.0, 110.0, 99.0, 95.0, 120.0],
    )
    fb = analyzer.compute_feedback(bars, "2026-08-04", horizons=(1, 3, 5))
    assert fb["base_close"] == 100.0
    assert fb["r1"] == 10.0          # 110 / 100
    assert fb["r3"] == -5.0          # 95 / 100
    assert fb["r5"] is None          # 只走了 4 根
    assert fb["bars_after"] == 4
    assert fb["max_up"] == 20.0
    assert fb["min_close"] == -5.0
    assert fb["last"] == 20.0
    assert fb["peak_day"] == 4


def test_compute_feedback_counts_trading_bars_not_calendar_days():
    """停牌不占位：复牌那根是 T+1，不是 T+4。"""
    bars = _bars(["2026-07-30", "2026-07-31", "2026-08-06"], [100.0, 100.0, 110.0])
    fb = analyzer.compute_feedback(bars, "2026-07-31", horizons=(1,))
    assert fb["r1"] == 10.0
    assert fb["bars_after"] == 1


def test_compute_feedback_returns_none_when_trigger_bar_missing():
    bars = _bars(["2026-08-03", "2026-08-04"], [100.0, 101.0])
    assert analyzer.compute_feedback(bars, "2026-08-05") is None


def test_compute_feedback_trigger_is_last_bar_is_not_failure():
    """当天刚触发：尚无反馈但不是错误，各地平线一律 None 而非 0。"""
    bars = _bars(["2026-08-13", "2026-08-14"], [100.0, 110.0])
    fb = analyzer.compute_feedback(bars, "2026-08-14", horizons=(1,))
    assert fb is not None
    assert fb["r1"] is None and fb["max_up"] is None and fb["bars_after"] == 0


# ---------------------------------------------------------------- summarize


def test_compute_feedback_window_values_are_truncated_to_full_window():
    """全区间极值与窗口截断极值必须分开：观察窗越长全区间越极端，跨样本不可比。"""
    closes = [100.0] + [110.0] * 10 + [40.0]      # T+11 才崩，不属于 T+1..T+10 窗口
    dates = [f"2026-08-{d:02d}" for d in range(1, len(closes) + 1)]
    fb = analyzer.compute_feedback(_bars(dates, closes), "2026-08-01", horizons=(10,))
    assert fb["min_close"] == -60.0               # 全区间：含 T+11 的崩盘
    assert fb["window_min_close"] == 10.0         # 窗口内：只到 T+10
    assert fb["window_max_up"] == 10.0


def test_summarize_full_window_uses_truncated_values_and_excludes_short_samples():
    """只走 1 天的样本不得进窗口对齐统计；统计须用 window_* 而非全区间值。"""
    rows = [
        {"feedback": {"bars_after": 10, "r10": 5.0,
                      "max_up": 90.0, "min_close": -80.0,        # 全区间值，不该被用
                      "window_max_up": 20.0, "window_min_close": -15.0, "window_peak_day": 3}},
        {"feedback": {"bars_after": 1, "r10": None,
                      "max_up": 1.0, "min_close": -0.5,
                      "window_max_up": 1.0, "window_min_close": -0.5, "window_peak_day": 1}},
    ]
    s = analyzer.summarize(rows, horizons=(10,))
    assert s["full_window"]["n"] == 1
    assert s["full_window"]["min_close_median"] == -15.0        # 不是 -80.0
    assert s["full_window"]["max_up_median"] == 20.0            # 不是 90.0
    assert s["full_window"]["recovered"] == 1                   # 窗口内曾 <-10% 且 T+10 收正
    assert s["horizons"][10]["n"] == 1


def test_summarize_counts_kept_falling_and_peak_first_day():
    rows = [
        {"feedback": {"bars_after": 10, "r10": -8.0,
                      "window_max_up": 2.0, "window_min_close": -12.0, "window_peak_day": 1}},
    ]
    s = analyzer.summarize(rows, horizons=(10,))
    assert s["full_window"]["kept_falling"] == 1
    assert s["full_window"]["peak_on_first_day"] == 1
    assert s["full_window"]["recovered"] == 0


# ---------------------------------------------------------------- run_daily


def test_run_daily_source_failed_when_no_collection(conn):
    result = analyzer.run_daily(conn, _FakeRegistry({}), DATE)
    assert result["status"] == "source_failed"
    assert "无采集记录" in result["source_error"]


def test_run_daily_empty_is_not_failure(conn):
    _insert_payload(conn, DATE, [], status="empty")
    result = analyzer.run_daily(conn, _FakeRegistry({}), DATE)
    assert result["status"] == "empty"
    assert result["events_total"] == 0
    assert result["source_gaps"] == []


def test_run_daily_stale_source_degrades_to_partial(conn):
    """目标日无采集证据时不得报 ok/empty——当日新触发会静默缺席。"""
    _insert_payload(conn, "2026-08-10", [_event_row("000001.SZ", "2026-08-10")])
    bars = _bars(["2026-08-10", "2026-08-11", "2026-08-12"], [100.0, 110.0, 105.0])
    result = analyzer.run_daily(conn, _FakeRegistry({"000001.SZ": bars}), DATE)
    assert result["status"] == "partial"
    assert result["errors"] == []               # 不是逐票失败，是源新鲜度问题
    assert any(DATE in g for g in result["source_gaps"])


def test_run_daily_stale_source_with_no_events_is_partial_not_empty(conn):
    _insert_payload(conn, "2026-08-10", [], status="empty")
    result = analyzer.run_daily(conn, _FakeRegistry({}), DATE)
    assert result["status"] == "partial"
    assert result["source_gaps"]


def test_run_daily_source_failed_leaves_events_total_unknown(conn):
    """源不可用时从未数过事件，不能渲染成「0 例」与免责声明打架。"""
    result = analyzer.run_daily(conn, _FakeRegistry({}), DATE)
    assert result["status"] == "source_failed"
    assert result["events_total"] is None


def test_success_with_zero_bars_is_not_quote_failure(conn):
    """退市/长期停牌导致区间无 bar，是数据本就没有，不是数据源坏了。"""
    _insert_payload(conn, DATE, [_event_row("000001.SZ", "2026-08-10")])

    class _EmptyData(_FakeRegistry):
        def call(self, method: str, **kwargs):
            return SimpleNamespace(success=True, data=[], source="fake")

    calls = []

    class _Counting(_EmptyData):
        def call(self, method: str, **kwargs):
            calls.append(method)
            return super().call(method, **kwargs)

    out = analyzer.run_daily(conn, _Counting({}), DATE)
    assert out["errors"][0]["error"] == "no_bars"
    # 「成功但零行」不该被重试——重试只治瞬时失败
    assert calls.count("get_stock_daily_range") == 1


def test_run_daily_ok_and_partial(conn):
    _insert_payload(conn, DATE, [
        _event_row("000001.SZ", "2026-08-10", name="甲"),
        _event_row("000002.SZ", "2026-08-10", name="乙"),
    ])
    bars = _bars(["2026-08-10", "2026-08-11", "2026-08-12"], [100.0, 110.0, 105.0])
    reg = _FakeRegistry({"000001.SZ": bars, "000002.SZ": bars})
    ok = analyzer.run_daily(conn, reg, DATE)
    assert ok["status"] == "ok" and len(ok["rows"]) == 2

    reg_partial = _FakeRegistry({"000001.SZ": bars, "000002.SZ": bars},
                                adj_fail={"000002.SZ"})
    partial = analyzer.run_daily(conn, reg_partial, DATE)
    assert partial["status"] == "partial"
    assert partial["errors"][0]["error"] == "adj_failed"
    assert partial["summary"]["horizons"][1]["n"] == 1


def test_fetch_retries_once_before_giving_up(conn):
    """单票偶发超时应被一次重试救回，不该让整份报告落到 partial。"""
    _insert_payload(conn, DATE, [_event_row("000001.SZ", "2026-08-10")])
    bars = _bars(["2026-08-10", "2026-08-11"], [100.0, 110.0])

    class _FlakyOnce(_FakeRegistry):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.attempts = 0

        def call(self, method: str, **kwargs):
            if method == "get_stock_daily_range":
                self.attempts += 1
                if self.attempts == 1:
                    return SimpleNamespace(success=False, data=None, source="fake")
            return super().call(method, **kwargs)

    reg = _FlakyOnce({"000001.SZ": bars})
    out = analyzer.run_daily(conn, reg, DATE)
    assert out["status"] == "ok"
    assert reg.attempts == 2


def test_run_daily_all_failed_is_source_failed_not_empty(conn):
    """有事件却一只都算不出来，必须告警而不是报成空池。"""
    _insert_payload(conn, DATE, [_event_row("000001.SZ", "2026-08-10")])
    result = analyzer.run_daily(conn, _FakeRegistry({}, fail={"000001.SZ"}), DATE)
    assert result["status"] == "source_failed"


def test_run_daily_never_falls_back_to_unadjusted_price(conn):
    """复权因子对不齐时该票不可判，不得用未复权价硬算。"""
    _insert_payload(conn, DATE, [_event_row("000001.SZ", "2026-08-10")])
    bars = _bars(["2026-08-10", "2026-08-11"], [100.0, 110.0])

    class _BadAdj(_FakeRegistry):
        def call(self, method: str, **kwargs):
            if method == "get_stock_adj_factor_range":
                # 因子缺末根 → apply_qfq 返回 None
                return SimpleNamespace(success=True, source="fake",
                                       data=[{"trade_date": "2026-08-10", "adj_factor": 1.0}])
            return super().call(method, **kwargs)

    result = _BadAdj({"000001.SZ": bars})
    out = analyzer.run_daily(conn, result, DATE)
    assert out["status"] == "source_failed"
    assert out["errors"][0]["error"] == "qfq_failed"


# ---------------------------------------------------------------- renderer


def test_render_daily_has_redline_and_source_declaration():
    md = renderer.render_daily({"date": DATE, "status": "empty", "reason": REASON,
                                "window_start": "2026-06-15", "lookback_days": 60,
                                "events_total": 0, "rows": [], "errors": [], "summary": {}})
    assert "不构成买卖建议" in md and "不入关注池" in md
    assert "[事实]" in md and "[判断]" in md
    assert "停牌日不占位" in md


def test_render_daily_renders_missing_horizon_as_dash_not_zero():
    result = {
        "date": DATE, "status": "ok", "reason": REASON, "window_start": "2026-06-15",
        "lookback_days": 60, "events_total": 1, "errors": [], "summary": {},
        "rows": [{"code": "300862.SZ", "name": "蓝盾光电", "trigger_date": "2026-08-13",
                  "feedback": {"r1": 20.0, "r3": None, "r5": None, "r10": None,
                               "max_up": 20.0, "min_close": 20.0, "last": 20.0,
                               "bars_after": 1, "peak_day": 1}}],
    }
    md = renderer.render_daily(result)
    assert "| +20.0% | — | — | — |" in md
    assert "+0.0%" not in md


def test_render_daily_source_failed_disclaims_empty_pool():
    md = renderer.render_daily({"date": DATE, "status": "source_failed",
                                "source_error": "行情源不可用", "reason": REASON,
                                "window_start": "2026-06-15", "lookback_days": 60,
                                "events_total": 3, "rows": [], "errors": [], "summary": {}})
    assert "不代表" in md and "未完成观察" in md


def test_render_partial_status_line_covers_both_causes():
    """partial 有两种成因：逐票不可判 与 源新鲜度缺口（此时不可判数可能是 0）。"""
    base = {"date": DATE, "status": "partial", "reason": REASON, "window_start": "2026-06-15",
            "lookback_days": 60, "events_total": 3, "rows": [], "summary": {}}
    only_gap = renderer.render_daily({**base, "errors": [], "source_gaps": ["源缺口"]})
    assert "事件源有缺口" in only_gap and "0 只不可判" not in only_gap
    only_err = renderer.render_daily({
        **base, "source_gaps": [],
        "errors": [{"code": "000001.SZ", "name": "甲", "error": "adj_failed"}]})
    assert "1 只不可判" in only_err


def test_render_source_failed_still_lists_per_stock_gaps():
    """全票不可判时也要看得见是哪几只、卡在哪一步，不能只剩一句汇总。"""
    md = renderer.render_daily({
        "date": DATE, "status": "source_failed", "source_error": "全部候选行情或复权取数失败",
        "reason": REASON, "window_start": "2026-06-15", "lookback_days": 60,
        "events_total": 2, "rows": [], "summary": {}, "source_gaps": [],
        "errors": [{"code": "000001.SZ", "name": "甲", "error": "qfq_failed"}],
    })
    assert "000001.SZ" in md and "前复权对不齐" in md


def test_render_unknown_event_total_is_not_zero():
    md = renderer.render_daily({
        "date": DATE, "status": "source_failed", "source_error": "无采集记录",
        "reason": REASON, "window_start": "2026-06-15", "lookback_days": 60,
        "events_total": None, "rows": [], "errors": [], "summary": {}, "source_gaps": [],
    })
    assert "未知（源不可用，未统计）" in md
    assert "0 例" not in md


def test_render_horizon_columns_follow_constants(monkeypatch):
    """逐票表列必须跟着 C.HORIZONS 走，硬编码会让改口径后新地平线静默消失。"""
    monkeypatch.setattr(C, "HORIZONS", (1, 20))
    result = {
        "date": DATE, "status": "ok", "reason": REASON, "window_start": "2026-06-15",
        "lookback_days": 60, "events_total": 1, "errors": [], "summary": {}, "source_gaps": [],
        "rows": [{"code": "000001.SZ", "name": "甲", "trigger_date": "2026-07-01",
                  "feedback": {"r1": 5.0, "r20": 12.0, "max_up": 20.0, "min_close": -3.0,
                               "last": 12.0, "bars_after": 25, "peak_day": 4}}],
    }
    md = renderer.render_daily(result)
    assert "T+20" in md and "+12.0%" in md
    assert "T+3 " not in md


def test_truncate_for_push_respects_dingtalk_budget():
    big = "# t\n" + "\n".join(f"| row {i} |" for i in range(20000))
    out = renderer.truncate_for_push(big, report_path="/x/y.md")
    assert len(out.encode("utf-8")) <= renderer.PUSH_BODY_MAX_BYTES
    assert "已截断" in out and "/x/y.md" in out
    short = "# t\n短报告\n"
    assert renderer.truncate_for_push(short) == short


# ---------------------------------------------------------------- cmd_post 折入


def test_run_for_post_never_raises_system_exit(monkeypatch, conn, tmp_path):
    """折进 cmd_post 的入口绝不能抛 SystemExit —— 走**真实 `_execute` 全链路**。

    SystemExit 继承 BaseException，会绕过 cmd_post 的 `except Exception` 直接终止
    整个盘后流程——一个只读观察任务不该有能力打掉盘后采集。

    这里刻意不 monkeypatch `_execute`：把它整个替掉只能验证「run_for_post 不把 status
    翻译成 SystemExit」，日后有人在 `_execute` 的落盘/推送分支加回 `sys.exit(1)`，
    假测试仍会绿而盘后流程被打掉。故构造真实的 source_failed（库里无采集记录）跑完整条路。
    """
    from cli import shock_feedback as cli_mod

    monkeypatch.setattr(cli_mod, "get_connection", lambda: conn)
    monkeypatch.setattr("utils.trade_date.is_non_trading_day", lambda *a, **k: False)
    write_report = cli_mod.renderer.write_report
    monkeypatch.setattr(cli_mod.renderer, "write_report",
                        lambda md, date: write_report(md, date, root=tmp_path))
    monkeypatch.setattr(cli_mod, "_push_to_dingtalk",
                        lambda *a, **k: pytest.fail("盘后异动反馈失败也不推钉钉"))

    # 库里没有任何 stk_high_shock 采集记录 → 真实 source_failed 路径
    out = cli_mod.run_for_post({}, DATE, registry=_FakeRegistry({}))
    assert out["status"] == "source_failed"           # 状态照实返回，但不抛
    assert (tmp_path / C.REPORT_DIR / f"{DATE}.md").is_file()


def test_run_for_post_keeps_local_trading_day_guard(monkeypatch, conn, tmp_path):
    """本地非交易日守卫必须保留：cmd_post 上游那层是 fail-open（except Exception: pass）。

    少这层兜底，法定假日遇上日历/库异常时会落报告并推钉钉——删掉独立 launchd 后
    这是唯一生产调度路径，错误更隐蔽。
    """
    from cli import shock_feedback as cli_mod

    _insert_payload(conn, DATE, [_event_row("000001.SZ", "2026-08-10")])
    monkeypatch.setattr(cli_mod, "get_connection", lambda: conn)
    monkeypatch.setattr("utils.trade_date.is_non_trading_day", lambda *a, **k: True)
    monkeypatch.setattr(cli_mod.renderer, "write_report",
                        lambda md, date: pytest.fail("非交易日不得落报告"))
    monkeypatch.setattr(cli_mod, "_push_to_dingtalk",
                        lambda *a, **k: pytest.fail("非交易日不得推送"))

    out = cli_mod.run_for_post({}, DATE, registry=_FakeRegistry({}))
    assert out["status"] == "skipped_non_trading"


def test_run_for_post_reuses_caller_registry(monkeypatch, conn, tmp_path):
    """复用 cmd_post 已初始化的 registry，不再自建（否则一次盘后初始化两遍 provider）。"""
    from cli import shock_feedback as cli_mod

    _insert_payload(conn, DATE, [_event_row("000001.SZ", "2026-08-10")])
    bars = _bars(["2026-08-10", "2026-08-11"], [100.0, 110.0])
    sentinel = _FakeRegistry({"000001.SZ": bars})
    pushed: list[str] = []

    monkeypatch.setattr(cli_mod, "get_connection", lambda: conn)
    write_report = cli_mod.renderer.write_report
    monkeypatch.setattr(cli_mod.renderer, "write_report",
                        lambda md, date: write_report(md, date, root=tmp_path))
    monkeypatch.setattr(cli_mod, "_push_to_dingtalk",
                        lambda title, md, path=None: pushed.append(title) or True)
    monkeypatch.setattr("main.setup_providers",
                        lambda *a, **k: pytest.fail("不应自建 registry"))

    out = cli_mod.run_for_post({}, DATE, registry=sentinel)
    assert out["status"] in {"ok", "partial"}
    assert pushed == []
    assert (tmp_path / C.REPORT_DIR / f"{DATE}.md").is_file()


def test_write_report_is_atomic_and_leaves_no_tmp(tmp_path):
    path = renderer.write_report("# hi\n", DATE, root=tmp_path)
    assert path.read_text(encoding="utf-8") == "# hi\n"
    assert list(path.parent.glob("*.tmp")) == []
    renderer.write_report("# updated\n", DATE, root=tmp_path)
    assert path.read_text(encoding="utf-8") == "# updated\n"
