"""market-timing scanner 编排 + 落库单测（in-memory DB + fake registry）。

覆盖：日线底分型生命周期 forming→confirmed→invalid（从 bars 无状态推导）、同日重跑 refreshed
幂等、斐波那契变盘点写入、市场级上下文（成交额分位/涨跌家数/跌停家数）、当日无数据跳过。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta

import pytest

from db.schema import init_schema
from providers.base import DataResult
from services.market_timing import formatter, limit_down, repo, scanner, web_payload


# ── fixtures / helpers ──

@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    init_schema(c)
    yield c
    c.close()


class FakeRegistry:
    """按 code 返回预置日线；call_specific 同样命中（供 avg_price 路由）。"""

    def __init__(self, bars_by_code, limit_down=None, changes=None):
        self.bars_by_code = bars_by_code
        self.limit_down = limit_down
        self.changes = changes

    def _range(self, code, start, end):
        data = [b for b in self.bars_by_code.get(code, []) if start <= b["trade_date"] <= end]
        return DataResult(data=data, source=f"fake:{code}")

    def call(self, method, *args):
        if method == "get_index_daily_range":
            return self._range(*args)
        if method == "get_limit_down_list":
            if self.limit_down is None:
                return DataResult(data=None, source="fake", error="no data")
            return DataResult(data=self.limit_down, source="fake")
        if method == "get_market_daily_changes":
            if self.changes is None:
                return DataResult(data=None, source="fake", error="no data")
            return DataResult(data=self.changes, source="fake")
        return DataResult(data=None, source="fake", error="unsupported")

    def call_specific(self, name, method, *args):
        if method == "get_index_daily_range":
            return self._range(*args)
        return DataResult(data=None, source="fake", error="unsupported")


def _dates_ending(end_date: str, n: int) -> list[str]:
    base = datetime.strptime(end_date, "%Y-%m-%d")
    return [(base - timedelta(days=n - 1 - i)).strftime("%Y-%m-%d") for i in range(n)]


def _bars(end_date: str, ocv: list[tuple]) -> list[dict]:
    """ocv: [(open, close, vol[, amount]), ...] 升序，末根日期=end_date。high/low 由 o/c 推。"""
    dates = _dates_ending(end_date, len(ocv))
    out = []
    for d, row in zip(dates, ocv):
        o, c, v = row[0], row[1], row[2]
        amount = row[3] if len(row) > 3 else 0.0
        out.append({"trade_date": d, "open": o, "high": max(o, c), "low": min(o, c),
                    "close": c, "vol": v, "amount": amount})
    return out


# 13 根：idx9 结构低点；idx10 成型日；idx11 放量中阳确认日；idx12 跌破结构低点
_LIFECYCLE_OCV = [
    (100, 100, 1000), (100, 100, 1000), (100, 100, 1000), (100, 100, 1000),
    (100, 100, 1000), (100, 100, 1000), (100, 99, 1000), (99, 98, 1000),
    (98, 97, 1000), (97, 96, 1000), (97, 98, 1000), (98, 102, 2000), (100, 90, 1500),
]
_LC_DATES = _dates_ending("2026-06-13", 13)
_D_FORM = _LC_DATES[10]      # 2026-06-11 成型
_D_CONFIRM = _LC_DATES[11]   # 2026-06-12 确认
_D_INVALID = _LC_DATES[12]   # 2026-06-13 失效


def _lifecycle_registry():
    return FakeRegistry({"TEST.SH": _bars("2026-06-13", _LIFECYCLE_OCV)})


_IDX = [{"code": "TEST.SH", "name": "测试指数"}]


# ── 底分型生命周期 ──

def test_fractal_forms_then_confirms_then_invalidates(conn):
    reg = _lifecycle_registry()
    r1 = scanner.run_daily(conn, reg, _D_FORM, indices=_IDX)
    assert r1["signals"][0]["fractal_status"] == "forming"
    assert r1["signals"][0]["fractal_low_price"] == 96.0

    r2 = scanner.run_daily(conn, reg, _D_CONFIRM, indices=_IDX)
    assert r2["signals"][0]["fractal_status"] == "confirmed"
    assert r2["signals"][0]["fractal_confirm_date"] == _D_CONFIRM

    r3 = scanner.run_daily(conn, reg, _D_INVALID, indices=_IDX)
    assert r3["signals"][0]["fractal_status"] == "invalid"


def test_fractal_can_confirm_on_three_bar_structure_completion_day(conn):
    """右沿 K 同时满足放量中阳并突破左侧高点时，scanner 当日即落 confirmed。"""
    ocv = [
        (100, 100, 1000), (100, 100, 1000), (100, 100, 1000), (100, 100, 1000),
        (100, 100, 1000), (100, 100, 1000), (100, 100, 1000), (100, 99, 1000),
        (99, 98, 1000), (97, 96, 1000), (98, 102, 2000),
    ]
    date = "2026-06-13"
    result = scanner.run_daily(
        conn,
        FakeRegistry({"TEST.SH": _bars(date, ocv)}),
        date,
        indices=_IDX,
    )
    signal = result["signals"][0]
    assert signal["fractal_status"] == "confirmed"
    assert signal["fractal_confirm_date"] == date


def test_stale_partial_long_window_retries_short_window_for_fractal(conn):
    """长窗非空但缺目标日时，须用短窗补采，不能把底分型整行静默跳过。"""
    date = "2026-06-13"
    complete = _bars(date, _LIFECYCLE_OCV)
    stale = complete[:-1]

    class WindowAwareRegistry(FakeRegistry):
        def __init__(self):
            super().__init__({})
            self.calls = []

        def call(self, method, *args):
            if method == "get_index_daily_range":
                code, start, end = args
                self.calls.append((code, start, end))
                requested_days = (datetime.strptime(end, "%Y-%m-%d")
                                  - datetime.strptime(start, "%Y-%m-%d")).days
                data = stale if requested_days > 365 else complete
                return DataResult(data=data, source=f"fake:{code}")
            return super().call(method, *args)

    reg = WindowAwareRegistry()
    result = scanner.run_daily(conn, reg, date, indices=_IDX)
    target_calls = [call for call in reg.calls if call[0] == "TEST.SH"]
    assert len(target_calls) == 2
    assert result["signals"][0]["fractal_status"] == "invalid"
    assert result["signals"][0]["trade_date"] == date
    # 长窗不完整时，周/月均线块必须降级未知，不能拿陈旧数据硬算。
    assert result["signals"][0]["ma_state_json"]["weekly"] == {
        "ma5": None, "dir": None, "above": None,
    }


def test_same_day_rerun_is_refreshed_not_duplicated(conn):
    reg = _lifecycle_registry()
    scanner.run_daily(conn, reg, _D_FORM, indices=_IDX)
    scanner.run_daily(conn, reg, _D_CONFIRM, indices=_IDX)
    scanner.run_daily(conn, reg, _D_CONFIRM, indices=_IDX)  # 重跑
    rows = repo.list_signals(conn, date=_D_CONFIRM)
    assert len(rows) == 1
    assert rows[0]["fractal_status"] == "confirmed"
    total = conn.execute("SELECT COUNT(*) FROM market_timing_signal").fetchone()[0]
    assert total == 2  # 仅 D_FORM + D_CONFIRM 两行，重跑未新增


def test_dry_run_does_not_persist(conn):
    reg = _lifecycle_registry()
    r = scanner.run_daily(conn, reg, _D_FORM, indices=_IDX, dry_run=True)
    assert r["signals"][0]["fractal_status"] == "forming"
    assert conn.execute("SELECT COUNT(*) FROM market_timing_signal").fetchone()[0] == 0


def test_pivot_override_date_not_in_window_raises(conn):
    reg = _lifecycle_registry()
    with pytest.raises(ValueError, match="不在"):
        scanner.run_daily(conn, reg, _D_CONFIRM, indices=_IDX, pivot_overrides={"TEST.SH": "2099-01-01"})


def test_pivot_override_unknown_index_raises(conn):
    reg = _lifecycle_registry()
    with pytest.raises(ValueError, match="不在本次扫描"):
        scanner.run_daily(conn, reg, _D_CONFIRM, indices=_IDX, pivot_overrides={"NOPE.SH": _D_FORM})


def test_pivot_override_hits_sets_manual_pivot(conn):
    reg = _lifecycle_registry()
    r = scanner.run_daily(conn, reg, _D_CONFIRM, indices=_IDX, pivot_overrides={"TEST.SH": _D_FORM})
    assert r["signals"][0]["swing_pivot_date"] == _D_FORM


def test_pivot_override_on_index_with_no_data_for_date_raises(conn):
    """被覆盖指数当日无数据 → 硬失败，不静默跳过（否则用户以为校准生效）。"""
    reg = _lifecycle_registry()  # TEST.SH 末日 2026-06-13
    with pytest.raises(ValueError, match="无数据"):
        scanner.run_daily(conn, reg, "2026-06-20", indices=_IDX, pivot_overrides={"TEST.SH": _D_FORM})


def test_confirm_recovers_when_forming_day_missing(conn):
    """成型日漏跑/跳过/dry_run（库中无成型行）→ 确认日仍能无状态推导出 confirmed。"""
    reg = _lifecycle_registry()
    r = scanner.run_daily(conn, reg, _D_CONFIRM, indices=_IDX)  # 直接跑确认日，无前置成型行
    assert r["signals"][0]["fractal_status"] == "confirmed"
    assert conn.execute("SELECT COUNT(*) FROM market_timing_signal").fetchone()[0] == 1


# ── 斐波那契变盘点 ──

def test_fib_hit_written_from_swing_pivot(conn):
    # 25 根：idx11 为峰值 swing 高点，到末根 idx24 共 13 个交易日 → 命中斐波那契 13
    prices = [100 + i * 2 for i in range(12)] + [122 - (i + 1) * 1.6 for i in range(13)]
    ocv = [(p, p, 1000) for p in prices]  # high=low=close=open，极值口径清晰
    reg = FakeRegistry({"PIV.SH": _bars("2026-06-13", ocv)})
    r = scanner.run_daily(conn, reg, "2026-06-13", indices=[{"code": "PIV.SH", "name": "峰值"}])
    sig = r["signals"][0]
    assert sig["swing_pivot_type"] == "high"
    assert sig["fib_day_count"] == 13
    assert sig["fib_hit"] == 13


# ── 当日点位（daily_market 未采集的指数：中证2000/平均股价 卡片用） ──

def test_today_quote_close_and_change_pct_written(conn):
    """末根 bar 收盘 + 对上一根求涨跌幅 → 写入 close/change_pct，并经 web_payload 暴露。"""
    from services.market_timing import web_payload
    ocv = [(100, 100, 1000)] * 11 + [(101, 102, 1000)]  # 上一根收 100，末根收 102 → +2%
    reg = FakeRegistry({"932000.CSI": _bars("2026-06-13", ocv)})
    r = scanner.run_daily(conn, reg, "2026-06-13", indices=[{"code": "932000.CSI", "name": "中证2000"}])
    sig = r["signals"][0]
    assert sig["close"] == 102
    assert sig["change_pct"] == pytest.approx(2.0)
    # 落库 → 只读查询 + 复盘网站 payload 均能取到
    assert repo.list_signals(conn, date="2026-06-13")[0]["close"] == 102
    payload_sig = web_payload.build_daily_payload(conn, "2026-06-13")["signals"][0]
    assert payload_sig["close"] == 102 and payload_sig["change_pct"] == pytest.approx(2.0)


def test_today_quote_change_pct_none_without_prior_bar(conn):
    """仅一根 bar（无上一根）→ change_pct 为 None，不臆造 0%。"""
    reg = FakeRegistry({"932000.CSI": _bars("2026-06-13", [(101, 102, 1000)])})
    r = scanner.run_daily(conn, reg, "2026-06-13", indices=[{"code": "932000.CSI", "name": "中证2000"}])
    sig = r["signals"][0]
    assert sig["close"] == 102
    assert sig["change_pct"] is None


# ── 市场级上下文 ──

def _down_block(day, *, empty=False):
    rows = [] if empty else [
        dict(code="600000.SH", name="浦发银行", is_st=False, close=10, down_limit=10),
        dict(code="000001.SZ", name="*ST样本", is_st=True, close=5.0, down_limit=5.0),
    ]
    return dict(_source="tushare:daily+stk_limit", trade_date=day, status="complete",
                count=len(rows), count_ex_st=sum(not r["is_st"] for r in rows), stocks=rows,
                coverage=dict(quoted=10, active=12, suspended_without_quote=2))


def _save_down(conn, day, block, *, inner_day=None, outer_day=None):
    envelope = dict(date=outer_day or day, raw_data=dict(date=inner_day or day, limit_down=block))
    conn.execute("INSERT OR REPLACE INTO daily_market(date,raw_data) VALUES (?,?)",
                 (day, json.dumps(envelope)))


def test_market_context_written(conn):
    flat = [(100, 100, 1000, 400000.0)] * 11
    # 今日成交额最低（地量）：上证+深证综指各 100000 千元 → 合计 200000 千元 = 2 亿。
    # 399106 深证综指只供量能口径、不在扫描清单内 → 走 scanner 的补拉路径（一并覆盖）。
    sh = _bars("2026-06-13", flat + [(100, 100, 1000, 100000.0)])
    sz = _bars("2026-06-13", flat + [(100, 100, 1000, 100000.0)])
    reg = FakeRegistry(
        {"000001.SH": sh, "399106.SZ": sz},
        # 旧榜单数与核验的非 ST 家数不同，生产择时不应请求旧榜。
        limit_down={"count": 3, "stocks": [{"code": "a"}, {"code": "b"}, {"code": "c"}]},
        changes=[{"pct_chg": 2.0}, {"pct_chg": 0.5}, {"pct_chg": 3.1},
                 {"pct_chg": -1.0}, {"pct_chg": -0.2}, {"pct_chg": 0.0}, {"pct_chg": None}],
    )
    day = "2026-06-13"
    _save_down(conn, day, _down_block(day))
    idx = [{"code": "000001.SH", "name": "上证综指"}]
    r = scanner.run_daily(conn, reg, day, indices=idx)
    sig = r["signals"][0]
    assert sig["market_amount_yi"] == 2.0
    assert sig["amount_pctile_20d"] == pytest.approx(1 / 12, abs=0.01)  # 今日地量→低分位
    assert sig["limit_down_count"] == 1
    assert r["context"]["limit_down_fact"]["coverage"]["quoted"] == 10
    assert "非 ST 收盘跌停：1 家" in formatter.render_daily(r)
    # 后续归档变更时，运行时的事实留存不随最新归档重写。
    _save_down(conn, day, _down_block(day, empty=True))
    ctx = web_payload.build_daily_payload(conn, day)["context"]
    assert ctx["limit_down_count"] == 0
    assert ctx["recorded_limit_down"] == r["context"]["limit_down_fact"]
    assert sig["advance"] == 3 and sig["decline"] == 2  # 平盘(0.0)与 pct_chg 缺失不计入
    assert r["resonance_count"] == 0  # 平盘无变盘点命中


def test_market_context_legacy_shapes_still_supported(conn):
    """涨跌家数兼容聚合，未核验的跌停榜单不填盘后缺口。"""
    flat = [(100, 100, 1000, 400000.0)] * 12
    sh = _bars("2026-06-13", flat)
    sz = _bars("2026-06-13", flat)
    reg = FakeRegistry(
        {"000001.SH": sh, "399106.SZ": sz},
        limit_down=[{"code": "a"}, {"code": "b"}],
        changes={"advance": 4500, "decline": 900},
    )
    r = scanner.run_daily(conn, reg, "2026-06-13", indices=[{"code": "000001.SH", "name": "上证综指"}])
    sig = r["signals"][0]
    assert sig["limit_down_count"] is None
    assert "非 ST 收盘跌停：待核验" in formatter.render_daily(r)
    assert sig["advance"] == 4500 and sig["decline"] == 900


def test_rerun_adds_indices_without_rewriting_earliest_market_observation(conn):
    day = "2026-06-13"
    # 早期只完成了一个指数，旧榜数为0；重跑时已具有同日价格核验。
    repo.upsert_signal(conn, dict(trade_date=day, index_code="000001.SH", index_name="上证",
                                  fractal_status="none", limit_down_count=0))
    _save_down(conn, day, _down_block(day))
    bars = _bars(day, [(100, 100, 1000, 400000.0)] * 12)
    indices = [dict(code="000001.SH", name="上证"), dict(code="399001.SZ", name="深成")]
    registry = FakeRegistry({i["code"]: bars for i in indices})
    for _ in range(2):
        result = scanner.run_daily(conn, registry, day, indices=indices)
        assert [r["limit_down_count"] for r in result["signals"]] == [1, 1]
        ctx = web_payload.build_daily_payload(conn, day)["context"]
        assert ctx["recorded_limit_down"] == dict(status="legacy", count=0, trade_date=day)
        assert ctx["limit_down_count"] == 1


def test_failed_rerun_rolls_back_all_index_rows(conn, monkeypatch):
    day = "2026-06-13"
    bars = _bars(day, [(100, 100, 1000, 400000.0)] * 12)
    indices = [dict(code="000001.SH", name="上证"), dict(code="399001.SZ", name="深成")]
    registry = FakeRegistry({i["code"]: bars for i in indices})
    _save_down(conn, day, _down_block(day))
    conn.commit()
    upsert = repo.upsert_signal

    def fail_second(db, row):
        if row["index_code"] == "399001.SZ":
            raise sqlite3.OperationalError("simulated failure")
        upsert(db, row)

    monkeypatch.setattr(repo, "upsert_signal", fail_second)
    with pytest.raises(sqlite3.OperationalError, match="simulated failure"):
        scanner.run_daily(conn, registry, day, indices=indices)
    assert not repo.list_signals(conn, date=day)
    assert not conn.in_transaction


@pytest.mark.parametrize("change", [
    {"coverage": {"active": 13, "quoted": 10, "suspended_without_quote": 2}},
    {"count_ex_st": 0}, {"count": 3}, {"trade_date": "2026-06-12"},
    {"status": "partial"}, {"_source": "tushare:limit_list_d"},
    {"stocks": []}, {"count_ex_st": True},
])
def test_unverified_daily_limit_down_is_unknown(conn, change):
    day = "2026-06-13"
    block = dict(_down_block(day), **change)
    _save_down(conn, day, block)
    assert limit_down.archive_fact(conn, day)["count"] is None


@pytest.mark.parametrize("inner,outer", [("2026-06-12", None), (None, "2026-06-12")])
def test_limit_down_rejects_wrong_envelope_date(conn, inner, outer):
    day = "2026-06-13"
    _save_down(conn, day, _down_block(day), inner_day=inner, outer_day=outer)
    assert limit_down.archive_fact(conn, day)["status"] == "unknown"


def test_limit_down_legacy_db_and_malformed_json_readonly(conn):
    conn.execute("INSERT INTO daily_market(date,raw_data) VALUES ('2026-06-13', 'invalid')")
    assert limit_down.archive_fact(conn, "2026-06-13")["count"] is None
    conn.execute("DROP TABLE daily_market")
    conn.execute("PRAGMA query_only = ON")
    assert limit_down.archive_fact(conn, "2026-06-13")["status"] == "unknown"


def test_market_amount_none_when_one_side_missing(conn):
    """单侧指数缺当日数据 → 不把半截成交额当两市总额落库（fail-safe 为 None）。"""
    flat = [(100, 100, 1000, 400000.0)] * 11
    sh = _bars("2026-06-13", flat + [(100, 100, 1000, 100000.0)])
    sz = _bars("2026-06-10", flat + [(100, 100, 1000, 100000.0)])  # 深证综指末日 != 目标日 → 当日缺
    reg = FakeRegistry({"000001.SH": sh, "399106.SZ": sz})
    idx = [{"code": "000001.SH", "name": "上证综指"}]
    r = scanner.run_daily(conn, reg, "2026-06-13", indices=idx)
    sh_sig = [s for s in r["signals"] if s["index_code"] == "000001.SH"][0]
    assert sh_sig["market_amount_yi"] is None
    assert sh_sig["amount_pctile_20d"] is None


# ── 跳过 ──

def test_index_skipped_when_no_data_for_date(conn):
    # 末根日期 != 目标日 → 当日无数据，跳过不写行
    reg = FakeRegistry({"TEST.SH": _bars("2026-06-10", _LIFECYCLE_OCV)})
    r = scanner.run_daily(conn, reg, "2026-06-13", indices=_IDX)
    assert r["signals"] == []
    assert len(r["skipped"]) == 1
    assert r["skipped"][0]["reason"] == "no_data_for_date"
    assert conn.execute("SELECT COUNT(*) FROM market_timing_signal").fetchone()[0] == 0


def test_init_schema_creates_market_timing_table(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(market_timing_signal)").fetchall()}
    assert {"trade_date", "index_code", "fractal_status", "fib_hit", "resonance_count",
            "amount_pctile_20d", "fractal_json"} <= cols


# ── 周/月均线状态落库 ──

def test_ma_state_json_roundtrips_as_structure(conn):
    """JSON 往返由 repo 收口：写入吃结构、读回也是结构（消费者无需自己 loads）。"""
    reg = _lifecycle_registry()
    scanner.run_daily(conn, reg, "2026-06-13", indices=_IDX)
    row = repo.list_signals(conn, date="2026-06-13")[0]
    st = row["ma_state_json"]
    assert isinstance(st, dict) and set(st) == {"weekly", "monthly"}
    # 13 根 bar 不足 5 个完整月 → 月线字段 None，不硬算
    assert st["monthly"]["ma20"] is None
    ev = row["ma_events_json"]
    assert ev is None or isinstance(ev, list)   # 无事件落 NULL（稀疏），有事件是数组


def test_json_columns_stored_as_text_in_db(conn):
    """落库层仍是 TEXT（结构只存在于业务层），确认 repo 真的序列化了而非塞进 dict。"""
    reg = _lifecycle_registry()
    scanner.run_daily(conn, reg, "2026-06-13", indices=_IDX)
    raw = conn.execute("SELECT ma_state_json FROM market_timing_signal "
                       "WHERE trade_date='2026-06-13'").fetchone()[0]
    assert isinstance(raw, str)
    assert json.loads(raw)["weekly"] is not None


def test_ma_columns_in_schema(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(market_timing_signal)").fetchall()}
    assert {"ma_state_json", "ma_events_json"} <= cols


def test_fractal_json_keeps_legacy_string_contract(conn):
    """既有 fractal_json **不得**被新功能顺手改成结构化返回。

    锁住的是「顺手统一 DRY 却破坏既有 CLI `--json` 字段类型」这类超范围改动
    （门2 codex medium 指出并已回退）：该列对外仍是 TEXT / 转义字符串。
    """
    reg = _lifecycle_registry()
    scanner.run_daily(conn, reg, _D_CONFIRM, indices=_IDX)
    row = repo.list_signals(conn, date=_D_CONFIRM)[0]
    assert isinstance(row["fractal_json"], str)
    assert json.loads(row["fractal_json"])["low_date"] == _LC_DATES[9]


def test_repo_json_helpers_normalize_empty_and_broken(conn):
    """dumps_or_none/loads_or_none 的空态与脏值归一（老库缺列、手工写入的坏 JSON）。"""
    assert repo.dumps_or_none(None) is None
    assert repo.dumps_or_none([]) is None          # 空事件列表落 NULL，不落 "[]"
    assert repo.dumps_or_none({"a": 1}) == '{"a": 1}'
    assert repo.loads_or_none(None) is None
    assert repo.loads_or_none("") is None
    assert repo.loads_or_none("{broken") is None   # 脏值不炸调用方
    assert repo.loads_or_none('{"a": 1}') == {"a": 1}


# ── 扩窗：740 长窗 + 180 切片必须与原 180 直取等价（门1 补漏）──

def test_detector_slice_equivalent_to_short_window_fetch(conn):
    """扩窗只为均线状态服务：检测器结论必须与「只有短窗数据」时逐字相同。

    锁死的是「切片写成 > 而非 >=、或误把长窗直接喂检测器」这类静默口径漂移
    （它不会让任何现有断言变红，只会让入池/变盘点结论悄悄改变）。
    """
    from services.market_timing import constants as C
    long_ocv = [(100, 100, 1000)] * 400 + _LIFECYCLE_OCV
    long_bars = _bars("2026-06-13", long_ocv)
    cutoff = (datetime.strptime("2026-06-13", "%Y-%m-%d")
              - timedelta(days=C.RANGE_LOOKBACK_DAYS)).strftime("%Y-%m-%d")
    short_bars = [b for b in long_bars if b["trade_date"] >= cutoff]

    r_long = scanner.run_daily(conn, FakeRegistry({"TEST.SH": long_bars}),
                               "2026-06-13", indices=_IDX, dry_run=True)
    r_short = scanner.run_daily(conn, FakeRegistry({"TEST.SH": short_bars}),
                                "2026-06-13", indices=_IDX, dry_run=True)
    for key in ("fractal_status", "fractal_low_date", "fractal_confirm_date",
                "swing_pivot_date", "swing_pivot_type", "fib_day_count", "fib_hit"):
        assert r_long["signals"][0][key] == r_short["signals"][0][key], key
    # 反证：长窗确实带来了短窗没有的月线能力。本 fixture 长窗≈13.6 个月、短窗=180 自然日≈6 个月
    # → 用 MA10M 区分（MA5M 两者都够、MA20M 两者都不够；生产窗口 740 天≈24 月才够 MA20M，
    # 由 test_market_timing_window_covers_20month_ma 单独锁）。
    assert r_long["signals"][0]["ma_state_json"]["monthly"]["ma10"] is not None
    assert r_short["signals"][0]["ma_state_json"]["monthly"]["ma10"] is None


def test_web_payload_exposes_ma_fields(conn):
    """API 契约：ma_state 透出结构、ma_events 空态归一为 []（前端可直接 map）。"""
    from services.market_timing import web_payload
    scanner.run_daily(conn, _lifecycle_registry(), "2026-06-13", indices=_IDX)
    sig = web_payload.build_daily_payload(conn, "2026-06-13")["signals"][0]
    assert "ma_state" in sig and isinstance(sig["ma_state"], dict)
    assert set(sig["ma_state"]) == {"weekly", "monthly"}
    assert isinstance(sig["ma_events"], list)      # 无事件也是 []，不是 None
    assert "ma_state_json" not in sig              # 落库列名不外泄到 API


def test_default_microcap_identity_does_not_overwrite_historical_proxy(conn):
    from services.market_timing.constants import INDEX_LIST
    codes = [item["code"] for item in INDEX_LIST]
    assert len(codes) == 6 and "880823.TDX" in codes and "932000.CSI" not in codes
    bars = _bars("2026-09-11", [(100, 100 + i, 1000) for i in range(30)])
    reg = FakeRegistry({"932000.CSI": bars, "880823.TDX": bars})
    scanner.run_daily(conn, reg, "2026-09-11", indices=[{"code": "932000.CSI", "name": "中证2000"}])
    scanner.run_daily(conn, reg, "2026-09-11")
    rows = repo.list_signals(conn, date="2026-09-11")
    names = {row["index_code"]: row["index_name"] for row in rows}
    assert names["932000.CSI"] == "中证2000"
    assert names["880823.TDX"] == "通达信微盘股"
