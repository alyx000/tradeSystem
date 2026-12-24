"""课程模式三（过大阴）盘后跨日跟踪机制单元测试与端到端隔离验证。"""
from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from providers.base import DataResult
from services.yin_break_tracker.report import render_html, render_markdown
from services.yin_break_tracker.rules import (
    advance_track_item,
    build_new_track_item,
    compute_levels_for_day,
    compute_qfq_ma,
    evaluate_level_status,
    mark_superseded,
)
from services.yin_break_tracker.service import rebuild_tracker, update_tracker
from services.yin_break_tracker.store import (
    load_latest_snapshot,
    load_snapshot,
    save_tracker_bundle,
)
from tools import yin_break_tracker as tracker_cli


def _bar(o, h, l, c, *, pre=None, vol=10000.0):
    return {
        "open": float(o),
        "high": float(h),
        "low": float(l),
        "close": float(c),
        "pre_close": float(pre if pre is not None else o),
        "vol": float(vol),
    }


def _sample_t0_item(*, yin_high=10.0, yin_open=9.5, brk_low=9.6, brk_high=10.6, brk_close=10.5):
    anchors = {
        "yin_open": yin_open,
        "yin_high": yin_high,
        "yin_low": 9.0,
        "yin_close": 9.1,
        "yin_adj_factor": 2.0,
        "breakout_open": 9.7,
        "breakout_high": brk_high,
        "breakout_low": brk_low,
        "breakout_close": brk_close,
        "breakout_vol": 10000.0,
        "breakout_turnover_f": 8.0,
        "breakout_turnover_t": 6.0,
        "breakout_adj_factor": 2.0,
    }
    meta = {
        "days_since_yin": 3,
        "prev_was_one_word": False,
        "prev_limit_times": 1,
        "yin_vol_ratio": 2.5,
        "yin_body_pct": 4.21,
        "breakout_pct_chg": 9.95,
        "vol_vs_yin": 0.75,
        "is_shrink_vol": True,
        "is_expand_vol": False,
        "volume_metric": "turnover_rate_f",
        "is_limit_up": True,
        "breakout_amount_yi": 2.5,
        "breakout_total_mv_yi": 45.0,
        "astra_verdict": "成立",
        "astra_status": "ok",
        "astra_reason": "阳线首次越过整根阴线",
    }
    return build_new_track_item(
        ts_code="603069.SH",
        name="测试股份",
        board="10cm",
        industry="通用设备",
        yin_date="2026-12-01",
        breakout_date="2026-12-04",
        signal_type="breakout",
        also_variant=False,
        anchors=anchors,
        breakout_meta=meta,
        cur_bar=_bar(9.7, brk_high, brk_low, brk_close, pre=9.55, vol=10000.0),
        cur_adj_factor=2.0,
        ma5=9.8,
        ma10=9.5,
        is_limit_up=True,
    )


def test_qfq_ma_and_cross_ex_dividend():
    # 前 4 天因子 2.0，价格 10.0；第 5 天 10送10 除权，因子 4.0，价格 5.0
    # 前复权到第 5 天坐标，前 4 天均折算为 10.0 * (2.0 / 4.0) = 5.0 -> MA5 严格为 5.0
    pairs = [(10.0, 2.0), (10.0, 2.0), (10.0, 2.0), (10.0, 2.0), (5.0, 4.0)]
    ma5 = compute_qfq_ma(pairs, 4.0, 5)
    assert ma5 == pytest.approx(5.0, rel=1e-9)

    # 缺因子或有未核缺口严格 fail-closed
    assert compute_qfq_ma(pairs, None, 5) is None
    assert compute_qfq_ma(pairs, 4.0, 5, has_unexplained_gap=True) is None
    assert compute_qfq_ma([(10.0, 0.0)] * 5, 4.0, 5) is None

    # 五线跨除权折算：原 yin_high=10.0, yin_open=9.5, brk_low=9.6 (因子2.0) -> 除权后(因子4.0)折算减半
    item = _sample_t0_item()
    bar_after_split = _bar(4.9, 5.2, 4.85, 5.1, pre=5.0, vol=20000.0)
    levels = compute_levels_for_day(
        item["anchors"], bar_after_split, 4.0, ma5=5.0, ma10=4.75
    )
    assert levels["yin_high"]["price"] == 5.0
    assert levels["yin_high"]["status"] == "intraday_touch_hold"  # low=4.85 <= 5.0, close=5.1 >= 5.0
    assert levels["yin_open"]["price"] == 4.75
    assert levels["yin_open"]["status"] == "above"
    assert levels["breakout_low"]["price"] == 4.8
    assert levels["breakout_low"]["status"] == "above"


def test_evaluate_level_status_five_states():
    b = _bar(10.2, 10.5, 9.9, 10.3)
    assert evaluate_level_status(b, 9.5)["status"] == "above"
    assert evaluate_level_status(b, 10.0)["status"] == "intraday_touch_hold"
    assert evaluate_level_status(b, 10.4)["status"] == "below"
    assert evaluate_level_status(b, None)["status"] == "missing"
    # 收盘恰好等于关键位（含 low == close == level）应判为贴线 at（N1 回归）
    b_at = _bar(10.2, 10.5, 10.0, 10.0)
    assert evaluate_level_status(b_at, 10.0)["status"] == "at"
    # T+0 日向上突破穿越参考线，不应误标为回踩收回
    assert evaluate_level_status(b, 9.9, is_t0=True)["status"] == "above"
    assert evaluate_level_status(b, 10.0, is_t0=True)["status"] == "above"


def test_stage_transitions_and_relaunch():
    item = _sample_t0_item()
    assert item["stage"] == "new_breakout"

    # T+1 缩量回踩触及大阴线高点 10.0 收盘 10.15（守住阴高与 MA5/MA10）-> pullback_watch + pullback_hold
    item, gap = advance_track_item(
        item,
        trade_date="2026-12-05",
        bar=_bar(10.3, 10.4, 9.98, 10.15, pre=10.5, vol=5000.0),
        cur_adj_factor=2.0,
        ma5=10.0,
        ma10=9.6,
        is_limit_up=False,
        cur_turnover_f=4.0,
        cur_turnover_t=3.0,
    )
    assert gap is None
    assert item["stage"] == "pullback_watch"
    assert "pullback_hold" in item["latest"]["events"]
    assert item["ever_pullback"] is True

    # T+2 放量阳线突破 breakout_high (10.6) -> relaunch + new_high
    item, gap = advance_track_item(
        item,
        trade_date="2026-12-08",
        bar=_bar(10.2, 10.9, 10.15, 10.85, pre=10.15, vol=12000.0),
        cur_adj_factor=2.0,
        ma5=10.2,
        ma10=9.75,
        is_limit_up=False,
        cur_turnover_f=9.5,
        cur_turnover_t=7.0,
    )
    assert gap is None
    assert item["stage"] == "relaunch"
    assert "relaunch" in item["latest"]["events"]
    assert "new_high" in item["latest"]["events"]


def test_exit_two_consecutive_days_below_yin_open_and_suspension_isolation():
    item = _sample_t0_item(yin_high=10.0, yin_open=9.5, brk_low=9.6)

    # T+1 单日收盘 9.3 跌破实体上沿 9.5 -> weak_warning，尚不退出
    item, _ = advance_track_item(
        item,
        trade_date="2026-12-05",
        bar=_bar(9.9, 9.95, 9.25, 9.3, pre=10.5, vol=9000.0),
        cur_adj_factor=2.0,
        ma5=9.9,
        ma10=9.6,
        is_limit_up=False,
        cur_turnover_f=7.0,
        cur_turnover_t=5.5,
    )
    assert item["pool_status"] == "active"
    assert item["stage"] == "weak_warning"
    assert item["streak_below_yin_open"] == 1
    assert "first_below_yin_open" in item["latest"]["events"]

    # T+2 全天停牌：不得增加连破计数、不得增加有效交易日、不得误退出
    item, gap = advance_track_item(
        item,
        trade_date="2026-12-08",
        bar=None,
        cur_adj_factor=2.0,
        ma5=None,
        ma10=None,
        is_limit_up=None,
        cur_turnover_f=None,
        cur_turnover_t=None,
        suspended=True,
    )
    assert item["pool_status"] == "active"
    assert item["track_open_days"] == 2
    assert item["track_trading_days"] == 1
    assert item["streak_below_yin_open"] == 1
    assert gap is not None and gap["kind"] == "suspended"

    # T+3 复牌仍收在 9.2（连续第 2 个有效交易日跌破实体上沿）-> 正式退出
    item, _ = advance_track_item(
        item,
        trade_date="2026-12-09",
        bar=_bar(9.3, 9.4, 9.1, 9.2, pre=9.3, vol=8000.0),
        cur_adj_factor=2.0,
        ma5=9.7,
        ma10=9.55,
        is_limit_up=False,
        cur_turnover_f=6.5,
        cur_turnover_t=5.0,
    )
    assert item["pool_status"] == "exited"
    assert item["exit_reason"] == "lost_yin_open_2d"
    assert item["exit_date"] == "2026-12-09"


def test_exit_two_days_below_ma10_and_yin_high():
    # 实体上沿 9.0 仍在下方，但连续 2 日同时跌破 MA10(9.9) 与 阴高(10.0) -> 退出
    item = _sample_t0_item(yin_high=10.0, yin_open=9.0, brk_low=9.1)
    for idx, day in enumerate(("2026-12-05", "2026-12-08"), start=1):
        item, _ = advance_track_item(
            item,
            trade_date=day,
            bar=_bar(9.8, 9.85, 9.5, 9.6, pre=10.0, vol=8000.0),
            cur_adj_factor=2.0,
            ma5=9.95,
            ma10=9.9,
            is_limit_up=False,
            cur_turnover_f=6.0,
            cur_turnover_t=5.0,
        )
        if idx == 1:
            assert item["pool_status"] == "active"
        else:
            assert item["pool_status"] == "exited"
            assert item["exit_reason"] == "lost_ma10_below_yin_high_2d"


def test_strong_extension_and_expiry_rules():
    # 情况 A：第 15 有效交易日仍站稳阴高(10.0)与 MA10(10.4) -> 强势顺延；第 17 日破 MA10 -> 退出
    item = _sample_t0_item()
    params = {"max_track_days": 15, "extended_max_days": 30}
    for i in range(1, 16):
        day = (date(2026, 12, 4) + timedelta(days=i)).isoformat()
        item, _ = advance_track_item(
            item,
            trade_date=day,
            bar=_bar(10.6, 10.9, 10.55, 10.8, pre=10.6, vol=9000.0),
            cur_adj_factor=2.0,
            ma5=10.7,
            ma10=10.4,
            is_limit_up=False,
            cur_turnover_f=7.0,
            cur_turnover_t=5.0,
            params=params,
        )
    assert item["pool_status"] == "active"
    assert item["in_extended_window"] is True
    assert "extended_hold" in item["latest"]["events"]

    # 顺延第 16 日跌破 MA10 -> extended_lost_ma10 退出
    item, _ = advance_track_item(
        item,
        trade_date="2026-12-21",
        bar=_bar(10.6, 10.65, 10.1, 10.2, pre=10.8, vol=8000.0),
        cur_adj_factor=2.0,
        ma5=10.6,
        ma10=10.45,
        is_limit_up=False,
        cur_turnover_f=6.5,
        cur_turnover_t=4.8,
        params=params,
    )
    assert item["pool_status"] == "exited"
    assert item["exit_reason"] == "extended_lost_ma10"

    # 情况 B：一直强势到第 30 日上限 -> expired_extended
    item_b = _sample_t0_item()
    for i in range(1, 31):
        day = (date(2026, 12, 4) + timedelta(days=i)).isoformat()
        item_b, _ = advance_track_item(
            item_b,
            trade_date=day,
            bar=_bar(11.0, 11.3, 10.9, 11.2, pre=11.0, vol=9000.0),
            cur_adj_factor=2.0,
            ma5=11.0,
            ma10=10.7,
            is_limit_up=False,
            cur_turnover_f=7.0,
            cur_turnover_t=5.0,
            params=params,
        )
    assert item_b["pool_status"] == "exited"
    assert item_b["exit_reason"] == "expired_extended"


def test_risk_excluded_and_superseded():
    item = _sample_t0_item()
    exited, gap = advance_track_item(
        item,
        trade_date="2026-12-05",
        bar=_bar(10.5, 10.8, 10.4, 10.7, pre=10.5),
        cur_adj_factor=2.0,
        ma5=10.1,
        ma10=9.7,
        is_limit_up=False,
        cur_turnover_f=7.0,
        cur_turnover_t=5.0,
        risk_reason="ST或退市整理",
    )
    assert exited["pool_status"] == "exited"
    assert exited["exit_reason"] == "risk_excluded"
    assert gap is not None and gap["kind"] == "risk_excluded"

    sup = mark_superseded(
        item, trade_date="2026-12-10", new_track_id="603069.SH@2026-12-10@2026-12-08"
    )
    assert sup["pool_status"] == "exited"
    assert sup["exit_reason"] == "superseded"


def test_store_integrity_and_backfill_does_not_clobber_latest(tmp_path):
    base_snap = {
        "schema": "yin-break-tracker-v1",
        "trade_date": "2026-12-22",
        "prev_trade_date": "2026-12-21",
        "prev_snapshot_sha256": None,
        "origin": "manual_update",
        "status": "complete",
        "input_by": "USER",
        "generated_at": "2026-12-22T20:30:00+08:00",
        "params": {},
        "summary": {"active_count": 1, "by_stage": {}},
        "active_items": [_sample_t0_item()],
        "newly_added_ids": [],
        "exited_today": [],
        "archived_items": [],
        "sources": {},
        "gaps": [],
    }
    r1 = save_tracker_bundle(
        base_snap, render_markdown(base_snap), render_html(base_snap), root=tmp_path, input_by="USER"
    )
    assert r1["updated_latest"] is True
    loaded = load_latest_snapshot(root=tmp_path)
    assert loaded is not None and loaded["trade_date"] == "2026-12-22"

    # 补写较早日期 2026-12-18（重建起点）不应覆盖 latest.json / index.html
    older = {**base_snap, "trade_date": "2026-12-18", "origin": "rebuilt"}
    r2 = save_tracker_bundle(
        older, render_markdown(older), render_html(older), root=tmp_path, input_by="USER"
    )
    assert r2["updated_latest"] is False
    assert load_latest_snapshot(root=tmp_path)["trade_date"] == "2026-12-22"

    # 篡改快照文件后应拒绝加载
    snap_path = Path(r1["snapshot_path"])
    bad = json.loads(snap_path.read_text(encoding="utf-8"))
    bad["status"] = "empty"
    snap_path.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ValueError, match="SHA-256"):
        load_snapshot("2026-12-22", root=tmp_path)


class _FakeProvider:
    """构造 60 个开放日合成全市场行情，覆盖标准突破与一字板次日反包变体。"""

    def __init__(self):
        self.open_days: list[str] = []
        d = date(2026, 9, 1)
        while len(self.open_days) < 62:
            if d.weekday() < 5:
                self.open_days.append(d.isoformat())
            d += timedelta(days=1)

        # 第 45 天涨停、第 46 天放量大阴线、第 50 天标准突破（收阳>5%且过整根高点）
        # 另含一只 002001.SZ：第 55 天一字涨停、第 56 天放量大阴线、第 57 天次日反包变体
        self.daily: dict[str, list[dict]] = {}
        self.basic: dict[str, list[dict]] = {}
        self.adj: dict[str, list[dict]] = {}
        self.lu: dict[str, dict] = {}

        for idx, day in enumerate(self.open_days):
            rows = []
            basics = []
            adjs = []
            lu_stocks = []

            # 股票 A: 603069.SH 标准大阴突破 + 突破后稳健走强/回踩
            if idx < 45:
                o, h, l, c, pre, v, tr = 9.0, 9.2, 8.9, 9.1, 9.0, 10000.0, 4.0
            elif idx == 45:  # 涨停日
                o, h, l, c, pre, v, tr = 9.2, 10.01, 9.15, 10.01, 9.1, 12000.0, 5.0
                lu_stocks.append({"code": "603069.SH", "name": "标准测试", "industry": "设备", "limit_times": 1, "close": c})
            elif idx == 46:  # 放量大阴线（实体跌 > 3%，放量 3x）
                o, h, l, c, pre, v, tr = 10.2, 10.3, 9.4, 9.5, 10.01, 36000.0, 15.0
            elif idx in (47, 48, 49):
                o, h, l, c, pre, v, tr = 9.5, 9.9, 9.4, 9.7, 9.5, 11000.0, 5.0
            elif idx == 50:  # 首次收盘突破 10.3 且收阳涨幅 > 5%
                o, h, l, c, pre, v, tr = 9.8, 10.67, 9.75, 10.67, 9.7, 15000.0, 6.0
                lu_stocks.append({"code": "603069.SH", "name": "标准测试", "industry": "设备", "limit_times": 1, "close": c})
            elif idx == 51:  # T+1 缩量回踩守住大阴最高价 10.3
                o, h, l, c, pre, v, tr = 10.55, 10.6, 10.28, 10.45, 10.67, 8000.0, 3.2
            else:  # 持续走强
                base = 10.6 + (idx - 52) * 0.12
                o, h, l, c, pre, v, tr = base - 0.1, base + 0.2, base - 0.15, base + 0.1, base - 0.1, 12000.0, 5.5

            rows.append({"ts_code": "603069.SH", "trade_date": day, "open": o, "high": h, "low": l, "close": c, "pre_close": pre, "vol": v, "amount": v * c / 10.0})
            basics.append({"ts_code": "603069.SH", "trade_date": day, "close": c, "total_mv": 500000.0, "turnover_rate_f": tr, "turnover_rate": tr * 0.8})
            adjs.append({"ts_code": "603069.SH", "trade_date": day, "adj_factor": 2.0})

            # 股票 B: 002001.SZ 一字涨停 -> 大阴线 -> 次日反包变体
            if idx < 55:
                o2, h2, l2, c2, pre2, v2, tr2 = 15.0, 15.2, 14.9, 15.0, 15.0, 8000.0, 3.0
            elif idx == 55:  # 一字涨停
                o2, h2, l2, c2, pre2, v2, tr2 = 16.5, 16.5, 16.5, 16.5, 15.0, 4000.0, 1.5
                lu_stocks.append({"code": "002001.SZ", "name": "反包测试", "industry": "化工", "limit_times": 1, "close": c2})
            elif idx == 56:  # 放量大阴线
                o2, h2, l2, c2, pre2, v2, tr2 = 16.6, 16.7, 15.5, 15.6, 16.5, 24000.0, 9.0
            elif idx == 57:  # 紧邻次日直接反包最高价 16.7（高开、近开盘最低、盘中越过但涨幅控制在 4% 仅命中变体）
                o2, h2, l2, c2, pre2, v2, tr2 = 16.0, 16.9, 15.95, 16.25, 15.6, 18000.0, 7.0
            else:
                o2, h2, l2, c2, pre2, v2, tr2 = 16.3, 16.8, 16.2, 16.75, 16.25, 14000.0, 5.5

            rows.append({"ts_code": "002001.SZ", "trade_date": day, "open": o2, "high": h2, "low": l2, "close": c2, "pre_close": pre2, "vol": v2, "amount": v2 * c2 / 10.0})
            basics.append({"ts_code": "002001.SZ", "trade_date": day, "close": c2, "total_mv": 600000.0, "turnover_rate_f": tr2, "turnover_rate": tr2 * 0.8})
            adjs.append({"ts_code": "002001.SZ", "trade_date": day, "adj_factor": 1.5})

            # 背景涨停股（满足 _valid_list 每日非空涨停榜校验，高连板不进入大阴线池）
            rows.append({"ts_code": "600000.SH", "trade_date": day, "open": 10.0, "high": 11.0, "low": 10.0, "close": 11.0, "pre_close": 10.0, "vol": 10000.0, "amount": 11000.0})
            basics.append({"ts_code": "600000.SH", "trade_date": day, "close": 11.0, "total_mv": 30000000.0, "turnover_rate_f": 2.0, "turnover_rate": 1.5})
            adjs.append({"ts_code": "600000.SH", "trade_date": day, "adj_factor": 1.0})
            lu_stocks.append({"code": "600000.SH", "ts_code": "600000.SH", "name": "背景股", "industry": "银行", "limit_times": 5, "close": 11.0, "trade_date": day})

            self.daily[day] = rows
            self.basic[day] = basics
            self.adj[day] = adjs
            self.lu[day] = {"trade_date": day, "count": len(lu_stocks), "stocks": lu_stocks}

    def get_trade_calendar(self, target_date: str) -> DataResult:
        yr = int(str(target_date)[:4])
        open_set = set(self.open_days)
        cur = date(yr, 1, 1)
        end = date(yr, 12, 31)
        rows = []
        while cur <= end:
            iso = cur.isoformat()
            is_open = 1 if (iso in open_set or (cur < date(2026, 9, 1) and cur.weekday() < 5)) else 0
            rows.append({"cal_date": iso.replace("-", ""), "exchange": "SSE", "is_open": is_open})
            cur += timedelta(days=1)
        return DataResult(rows, "tushare:trade_cal")

    def get_market_daily_quotes(self, day: str) -> DataResult:
        return DataResult(self.daily.get(day), "tushare:daily")

    def get_daily_basic(self, day: str) -> DataResult:
        return DataResult(self.basic.get(day), "tushare:daily_basic")

    def get_adj_factor(self, day: str) -> DataResult:
        return DataResult(self.adj.get(day), "tushare:adj_factor")

    def get_limit_up_list(self, day: str) -> DataResult:
        return DataResult(self.lu.get(day), "tushare:limit_list_d")

    def get_suspend_list(self, day: str) -> DataResult:
        return DataResult([], "tushare:suspend_d")


def test_rebuild_incremental_update_and_cli(tmp_path, capsys):
    tp = _FakeProvider()
    day_prev = tp.open_days[60]
    day_last = tp.open_days[61]
    tracker_root = tmp_path / "yin-break-tracker"
    course_root = tmp_path / "course-models"

    # 1) CLI rebuild 缺少 --input-by 时必须报错拦截
    rc_err = tracker_cli.main(
        ["rebuild", "--end-date", day_prev, "--days", "15", "--save", "--no-selection-risk", "--tracker-root", str(tracker_root), "--course-root", str(course_root)],
        tushare_provider=tp,
    )
    assert rc_err == 2
    capsys.readouterr()

    # 2) CLI rebuild --save --input-by USER
    rc = tracker_cli.main(
        [
            "rebuild",
            "--end-date", day_prev,
            "--days", "15",
            "--save",
            "--input-by", "USER",
            "--no-selection-risk",
            "--tracker-root", str(tracker_root),
            "--course-root", str(course_root),
            "--json",
        ],
        tushare_provider=tp,
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    snap_prev = out["snapshot"]
    codes = {it["ts_code"]: it for it in snap_prev["active_items"]}
    assert "603069.SH" in codes
    assert "002001.SZ" in codes
    assert codes["603069.SH"]["signal_type"] == "breakout"
    assert codes["002001.SZ"]["signal_type"] == "variant"
    assert (tracker_root / "index.html").exists()
    html_text = (tracker_root / "index.html").read_text(encoding="utf-8")
    assert "过大阴突破跨日跟踪看板" in html_text
    assert "标准测试" in html_text and "反包测试" in html_text

    # 3) 次日增量 update 衔接前一日快照
    snap_last = update_tracker(
        tp,
        day_last,
        tracker_root=tracker_root,
        course_root=course_root,
        use_selection_risk=False,
        input_by="USER",
    )
    assert snap_last["prev_trade_date"] == day_prev
    assert snap_last["prev_snapshot_sha256"] == snap_prev["content_sha256"]
    last_codes = {it["ts_code"]: it for it in snap_last["active_items"]}
    assert last_codes["603069.SH"]["track_open_days"] == codes["603069.SH"]["track_open_days"] + 1
    assert last_codes["002001.SZ"]["track_open_days"] == codes["002001.SZ"]["track_open_days"] + 1

    # 4) 只读 status 查询单股
    rc_st = tracker_cli.main(
        ["status", "--code", "603069", "--tracker-root", str(tracker_root), "--json"]
    )
    assert rc_st == 0
    st_out = json.loads(capsys.readouterr().out)
    assert len(st_out["active_items"]) == 1
    assert st_out["active_items"][0]["ts_code"] == "603069.SH"


def test_course_models_daily_2015_isolates_tracker_failure(monkeypatch, tmp_path):
    """验证 20:15 正式任务收尾调用跟踪器，且跟踪器失败不影响原卡片与状态（若当前分支含本地自动化入口）。"""
    cmd = pytest.importorskip("automations.course_models_daily")
    from datetime import datetime
    from zoneinfo import ZoneInfo

    day = "2026-12-22"
    fake_now = datetime(2026, 12, 22, 20, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    monkeypatch.setattr(cmd, "ROOT", tmp_path / "scheduled")
    monkeypatch.setattr(cmd, "shanghai_now", lambda: fake_now)
    monkeypatch.setattr(cmd, "_init_tushare_provider", lambda: object())
    monkeypatch.setattr(cmd.scanner, "load_verified_calendar_map", lambda tp, years: {day: True})
    monkeypatch.setattr(
        cmd,
        "scan",
        lambda *a, **kw: (
            {
                "macd-cyq": {"model": "macd-cyq", "status": "empty", "hits": [], "summary": {"hit_count": 0}},
                "yin-break": {"model": "yin-break", "status": "empty", "breakouts": [], "variants": [], "new_entries": [], "pullback_dojis": [], "variant_watchlist": []},
            },
            None,
        ),
    )
    monkeypatch.setattr(cmd.shape_review, "review_batch", lambda *a, **kw: None)
    monkeypatch.setattr(cmd, "render", lambda *a, **kw: ("title", "card body"))
    monkeypatch.setattr(cmd, "deliver", lambda *a, **kw: {"status": "sent"})
    monkeypatch.setattr(cmd, "_observe_courses", lambda *a, **kw: {"course_0823": {"status": "complete"}})

    called = {}

    def _boom(*args, **kwargs):
        called["invoked"] = True
        raise RuntimeError("模拟跟踪器异常")

    monkeypatch.setattr("services.yin_break_tracker.service.run_scheduled_post_update", _boom)

    args = cmd.argparse.Namespace(
        slot="2015",
        sample_date=None,
        non_tail=False,
        all_models=False,
        seed=False,
        save=True,
        preview_sha256=None,
        input_by="codex_automation",
        push=True,
        send_sample=False,
        no_push=False,
    )
    result = cmd.execute(args)
    assert called.get("invoked") is True
    assert result["status"] == "complete"
    assert result["delivery"]["status"] == "sent"
    assert result["yin_break_tracker"]["status"] == "source_failed"
    assert result["yin_break_tracker"]["error_type"] == "RuntimeError"

    # --no-push --save 预览不得触发正式跟踪器（M10 回归）
    called.clear()
    args_nopush = cmd.argparse.Namespace(**{**vars(args), "push": False, "no_push": True})
    res_np = cmd.execute(args_nopush)
    assert called.get("invoked") is None
    assert "yin_break_tracker" not in res_np


def _save_test_day(root, day):
    snap = {
        "schema": "yin-break-tracker-v1", "trade_date": day,
        "origin": "rebuilt", "status": "empty",
    }
    return save_tracker_bundle(snap, "report " + day, "view " + day, root=root, input_by="USER")


@pytest.mark.parametrize("reuse", [False, True])
@pytest.mark.parametrize("damage", ["missing", "truncated", "non_object", "stale"])
def test_older_save_cannot_roll_back_latest(tmp_path, reuse, damage):
    older, newest = "2026-12-22", "2026-12-23"
    pointer, index = tmp_path / "latest.json", tmp_path / "index.html"
    _save_test_day(tmp_path, "2026-12-21")
    stale = pointer.read_bytes()
    if reuse:
        _save_test_day(tmp_path, older)
    receipt = _save_test_day(tmp_path, newest)
    original = Path(receipt["snapshot_path"]).read_bytes()
    if damage == "missing":
        pointer.unlink()
    else:
        pointer.write_bytes({"truncated": b"{", "non_object": b"[]", "stale": stale}[damage])
    before = pointer.read_bytes() if pointer.exists() else None

    history = _save_test_day(tmp_path, older)
    assert history["reused"] is reuse and not history["updated_latest"]
    assert index.read_text() == "view " + newest
    assert (pointer.read_bytes() if pointer.exists() else None) == before
    assert Path(history["view_path"]).read_text() == "view " + older
    if damage in ("missing", "stale"):
        assert load_latest_snapshot(root=tmp_path)["trade_date"] == newest
    else:
        with pytest.raises(ValueError):
            load_latest_snapshot(root=tmp_path)

    repaired = _save_test_day(tmp_path, newest)
    assert repaired["reused"] and repaired["updated_latest"]
    assert json.loads(pointer.read_text())["content_sha256"] == receipt["content_sha256"]
    assert Path(receipt["snapshot_path"]).read_bytes() == original
    assert not _save_test_day(tmp_path, newest)["updated_latest"]


@pytest.mark.parametrize("stem", ["backup-old", "2026-12-32", "2026-W52-5"])
def test_non_date_files_do_not_block_latest(tmp_path, stem):
    _save_test_day(tmp_path, "2026-12-22")
    extra = tmp_path / "snapshots" / f"{stem}.json"
    extra.write_text("unrelated")
    assert load_latest_snapshot(root=tmp_path)["trade_date"] == "2026-12-22"
    assert _save_test_day(tmp_path, "2026-12-23")["updated_latest"]
    assert load_latest_snapshot(root=tmp_path)["trade_date"] == "2026-12-23"
    with pytest.raises(ValueError, match="trade_date"):
        _save_test_day(tmp_path, stem)
    assert extra.read_text() == "unrelated"


def test_stale_pointer_does_not_hide_corrupt_newer_snapshot(tmp_path):
    _save_test_day(tmp_path, "2026-12-22")
    pointer = tmp_path / "latest.json"
    previous = pointer.read_bytes()
    receipt = _save_test_day(tmp_path, "2026-12-23")
    pointer.write_bytes(previous)
    path = Path(receipt["snapshot_path"])
    snapshot = json.loads(path.read_text())
    snapshot["status"] = "partial"
    path.write_text(json.dumps(snapshot))
    with pytest.raises(ValueError, match="SHA-256"):
        load_latest_snapshot(root=tmp_path)
    with pytest.raises(ValueError, match="SHA-256"):
        _save_test_day(tmp_path, "2026-12-22")
    assert (tmp_path / "index.html").read_text() == "view 2026-12-23"


def test_save_rejects_date_with_whitespace_before_writing(tmp_path):
    with pytest.raises(ValueError, match="trade_date"):
        _save_test_day(tmp_path, " 2026-12-23 ")
    assert not (tmp_path / "snapshots").exists()
    assert not (tmp_path / "latest.json").exists()


def test_latest_after_interrupted_pointer_write(tmp_path, monkeypatch):
    from services.yin_break_tracker import store

    older, newest = "2026-12-22", "2026-12-23"
    _save_test_day(tmp_path, older)
    before = (tmp_path / "latest.json").read_bytes()
    write = store.atomic_write_text

    def interrupt(path, text):
        if path.name == "latest.json":
            raise OSError("interrupted")
        write(path, text)

    with monkeypatch.context() as patch:
        patch.setattr(store, "atomic_write_text", interrupt)
        with pytest.raises(OSError, match="interrupted"):
            _save_test_day(tmp_path, newest)
    assert load_latest_snapshot(root=tmp_path)["trade_date"] == newest
    assert (tmp_path / "latest.json").read_bytes() == before
    assert _save_test_day(tmp_path, newest)["updated_latest"]
    assert load_latest_snapshot(root=tmp_path)["trade_date"] == newest


def test_invalid_pointer_cannot_bypass_missing_predecessor(tmp_path):
    tp = _FakeProvider()
    (tmp_path / "latest.json").write_text("[]")
    result = update_tracker(tp, tp.open_days[-1], tracker_root=tmp_path,
                            course_root=tmp_path / "course", use_selection_risk=False)
    assert result["chain_broken"] and result["status"] == "source_failed"
    assert (tmp_path / "latest.json").read_text() == "[]"


def test_c1_immutable_snapshot_idempotent_and_rejects_conflict(tmp_path):
    base_snap = {
        "schema": "yin-break-tracker-v1",
        "trade_date": "2026-12-21",
        "prev_trade_date": None,
        "prev_snapshot_sha256": None,
        "origin": "rebuilt",
        "status": "complete",
        "input_by": "USER",
        "generated_at": "2026-12-21T20:30:00+08:00",
        "params": {"max_track_days": 15},
        "summary": {"active_count": 1, "by_stage": {}},
        "active_items": [_sample_t0_item()],
        "newly_added_ids": [],
        "exited_today": [],
        "archived_items": [],
        "sources": {},
        "gaps": [],
    }
    r1 = save_tracker_bundle(
        base_snap, render_markdown(base_snap), render_html(base_snap), root=tmp_path, input_by="USER"
    )
    assert r1["reused"] is False

    # 同日同语义重复保存：幂等复用且保持原 SHA-256
    same_later = {**base_snap, "generated_at": "2026-12-21T21:00:00+08:00"}
    r2 = save_tracker_bundle(
        same_later, render_markdown(same_later), render_html(same_later), root=tmp_path, input_by="USER"
    )
    assert r2["reused"] is True
    assert r2["content_sha256"] == r1["content_sha256"]

    # 同日不同语义尝试覆盖：拒绝
    conflict = {**base_snap, "status": "empty", "active_items": []}
    with pytest.raises(FileExistsError):
        save_tracker_bundle(
            conflict, render_markdown(conflict), render_html(conflict), root=tmp_path, input_by="USER"
        )


def test_c2_gap_resets_streaks_and_holding_yin_high_clears_dual_break():
    """复现并回归验证 Codex C2：缺失行情与 MA10 缺失期间守住阴高不得跨缺口合并成连续两日破位。"""
    item = _sample_t0_item(yin_high=10.0, yin_open=9.5, brk_low=9.6)

    # T+1 收盘 9.70 低于阴高(10.0)与 MA10(9.86) -> streak_below_ma10_and_yin_high = 1
    item, _ = advance_track_item(
        item,
        trade_date="2026-12-05",
        bar=_bar(9.8, 9.85, 9.65, 9.70, pre=10.5, vol=8000.0),
        cur_adj_factor=2.0,
        ma5=9.95,
        ma10=9.86,
        is_limit_up=False,
        cur_turnover_f=6.0,
        cur_turnover_t=4.5,
    )
    assert item["streak_below_ma10_and_yin_high"] == 1
    assert item["pool_status"] == "active"

    # T+2 未经核实的行情缺失 -> 必须清零连破计数，且当日五线与涨跌均为待核（M3 回归）
    item, gap = advance_track_item(
        item,
        trade_date="2026-12-08",
        bar=None,
        cur_adj_factor=None,
        ma5=None,
        ma10=None,
        is_limit_up=None,
        cur_turnover_f=None,
        cur_turnover_t=None,
        suspended=False,
    )
    assert gap is not None and gap["kind"] == "missing_data"
    assert item["streak_below_ma10_and_yin_high"] == 0
    assert item["latest"]["pct_chg"] is None
    assert item["latest"]["levels"]["yin_high"]["status"] == "missing"

    # T+3..T+5 收盘 10.10 守住阴高但 MA10 暂缺 -> 阶段为 unverified（M5 回归），计数恒为 0
    for d in ("2026-12-09", "2026-12-10", "2026-12-11"):
        item, _ = advance_track_item(
            item,
            trade_date=d,
            bar=_bar(10.05, 10.2, 10.02, 10.10, pre=10.0, vol=8000.0),
            cur_adj_factor=2.0,
            ma5=None,
            ma10=None,
            is_limit_up=False,
            cur_turnover_f=6.0,
            cur_turnover_t=4.5,
        )
        assert item["streak_below_ma10_and_yin_high"] == 0
        assert item["stage"] == "unverified"

    # T+6 再次双破 -> 计数应为 1，绝不误退出
    item, _ = advance_track_item(
        item,
        trade_date="2026-12-12",
        bar=_bar(9.8, 9.85, 9.65, 9.70, pre=10.1, vol=8000.0),
        cur_adj_factor=2.0,
        ma5=10.0,
        ma10=10.06,
        is_limit_up=False,
        cur_turnover_f=6.0,
        cur_turnover_t=4.5,
    )
    assert item["streak_below_ma10_and_yin_high"] == 1
    assert item["pool_status"] == "active"


def test_c3_broken_chain_blocks_save_and_preserves_latest(tmp_path):
    """已有历史快照但严格前驱缺失时，update_tracker 返回 chain_broken 且拒绝覆盖 latest。"""
    tp = _FakeProvider()
    day_d1 = tp.open_days[58]
    day_d3 = tp.open_days[60]  # 跳过 day_d2 = open_days[59]
    tracker_root = tmp_path / "yin-break-tracker"
    course_root = tmp_path / "course-models"

    snap_d1 = rebuild_tracker(
        tp, day_d1, days=10, course_root=course_root, use_selection_risk=False, input_by="USER"
    )
    save_tracker_bundle(
        snap_d1, render_markdown(snap_d1), render_html(snap_d1), root=tracker_root, input_by="USER"
    )

    snap_d3 = update_tracker(
        tp, day_d3, tracker_root=tracker_root, course_root=course_root, use_selection_risk=False
    )
    assert snap_d3.get("chain_broken") is True
    assert snap_d3["status"] == "source_failed"
    assert snap_d3["last_valid_snapshot_date"] == day_d1

    with pytest.raises(ValueError, match="前驱快照缺失"):
        save_tracker_bundle(
            snap_d3, render_markdown(snap_d3), render_html(snap_d3), root=tracker_root, input_by="USER"
        )
    # 原最新快照保持完好
    assert load_latest_snapshot(root=tracker_root)["trade_date"] == day_d1


def test_m1_combo2_strict_and_single_fire_and_m5_relaunch_no_repeat():
    """验证 M1（组合②仅限涨停+缩量标准突破且仅触发一次）与 M5（二次启动不连续重复触发）。"""
    # 1) 非涨停突破绝不触发组合②
    non_lu = _sample_t0_item()
    non_lu["breakout_meta"]["is_limit_up"] = False
    non_lu, _ = advance_track_item(
        non_lu,
        trade_date="2026-12-05",
        bar=_bar(10.10, 10.25, 9.95, 10.12, pre=10.5, vol=4000.0),
        cur_adj_factor=2.0,
        ma5=10.0,
        ma10=9.6,
        is_limit_up=False,
        cur_turnover_f=3.0,
        cur_turnover_t=2.5,
    )
    assert "pullback_doji" not in non_lu["latest"]["events"]

    # 2) 涨停+缩量标准突破首次真实缩量回踩十字星触发一次，次日再出十字星不重复触发
    lu_item = _sample_t0_item()
    lu_item, _ = advance_track_item(
        lu_item,
        trade_date="2026-12-05",
        bar=_bar(10.10, 10.25, 9.95, 10.12, pre=10.5, vol=4000.0),
        cur_adj_factor=2.0,
        ma5=10.0,
        ma10=9.6,
        is_limit_up=False,
        cur_turnover_f=3.0,
        cur_turnover_t=2.5,
    )
    assert "pullback_doji" in lu_item["latest"]["events"]
    assert lu_item["pullback_doji_triggered"] is True

    lu_item, _ = advance_track_item(
        lu_item,
        trade_date="2026-12-08",
        bar=_bar(10.12, 10.22, 9.98, 10.14, pre=10.12, vol=3500.0),
        cur_adj_factor=2.0,
        ma5=10.05,
        ma10=9.65,
        is_limit_up=False,
        cur_turnover_f=2.8,
        cur_turnover_t=2.2,
    )
    assert "pullback_doji" not in lu_item["latest"]["events"]

    # 3) 二次启动触发后重置 ever_pullback，次日继续上涨转为 strong_trend 而非重复 relaunch
    lu_item, _ = advance_track_item(
        lu_item,
        trade_date="2026-12-09",
        bar=_bar(10.2, 10.9, 10.15, 10.85, pre=10.14, vol=12000.0),
        cur_adj_factor=2.0,
        ma5=10.2,
        ma10=9.75,
        is_limit_up=False,
        cur_turnover_f=9.0,
        cur_turnover_t=7.0,
    )
    assert lu_item["stage"] == "relaunch"
    assert lu_item["ever_pullback"] is False

    lu_item, _ = advance_track_item(
        lu_item,
        trade_date="2026-12-10",
        bar=_bar(10.9, 11.4, 10.85, 11.3, pre=10.85, vol=13000.0),
        cur_adj_factor=2.0,
        ma5=10.5,
        ma10=9.9,
        is_limit_up=False,
        cur_turnover_f=9.5,
        cur_turnover_t=7.2,
    )
    assert lu_item["stage"] == "strong_trend"
    assert "relaunch" not in lu_item["latest"]["events"]


def test_m4_extended_explicit_break_exits_even_if_other_line_missing():
    """顺延期间已明确跌破阴高，即使 MA10 缺失也立即退出（M4 回归）。"""
    item = _sample_t0_item(yin_high=10.0, yin_open=9.0, brk_low=9.1)
    item["track_open_days"] = 16
    item["track_trading_days"] = 16
    item["in_extended_window"] = True
    exited, _ = advance_track_item(
        item,
        trade_date="2026-12-22",
        bar=_bar(9.9, 9.95, 9.75, 9.80, pre=10.2, vol=8000.0),
        cur_adj_factor=2.0,
        ma5=9.95,
        ma10=None,
        is_limit_up=False,
        cur_turnover_f=6.0,
        cur_turnover_t=5.0,
    )
    assert exited["pool_status"] == "exited"
    assert exited["exit_reason"] == "extended_lost_ma10"


def test_m2_single_daily_log_on_superseded_and_n2_n3_n4_edge_cases():
    """验证 M2 单条替换日志、N2 未舍入量比、N3 Markdown/HTML 转义与 N4 动态参数文案。"""
    # M2: 同股替换后，被替换日只有 1 条日志
    old_item = _sample_t0_item()
    sup = mark_superseded(
        old_item,
        trade_date="2026-12-05",
        new_track_id="603069.SH@2026-12-05@2026-12-04",
        bar=_bar(10.5, 11.55, 10.4, 11.55, pre=10.5, vol=15000.0),
        cur_adj_factor=2.0,
        ma5=10.3,
        ma10=9.8,
        is_limit_up=True,
    )
    day_logs = [d for d in sup["daily_logs"] if d["trade_date"] == "2026-12-05"]
    assert len(day_logs) == 1
    assert day_logs[0]["open_day_age"] == 1
    assert day_logs[0]["trading_day_age"] == 1

    # N2: 精确量比 0.996（四舍五入为 1.00）仍判定为缩量回踩守线
    item = _sample_t0_item()
    item, _ = advance_track_item(
        item,
        trade_date="2026-12-05",
        bar=_bar(10.3, 10.4, 9.99, 10.15, pre=10.5, vol=9960.0),
        cur_adj_factor=2.0,
        ma5=10.0,
        ma10=9.6,
        is_limit_up=False,
        cur_turnover_f=7.968,  # 7.968 / 8.0 = 0.996 -> round 1.00
        cur_turnover_t=5.976,
    )
    assert item["latest"]["vol_vs_breakout"] == 1.0
    assert "pullback_hold" in item["latest"]["events"]

    # N3 & N4: Markdown 单元格转义 + HTML JSON 尖括号转义 + 非默认参数退出文案
    special = _sample_t0_item()
    special["name"] = "测试|股<script>"
    special["exit_reason"] = "lost_yin_open_2d"
    snap = {
        "schema": "yin-break-tracker-v1",
        "trade_date": "2026-12-22",
        "origin": "manual_update",
        "status": "complete",
        "input_by": "USER",
        "generated_at": "2026-12-22T20:30:00+08:00",
        "params": {
            "max_track_days": 12,
            "extended_max_days": 25,
            "yin_open_break_days": 3,
            "ma10_break_days": 4,
            "include_variants": True,
            "archive_retention_days": 60,
        },
        "summary": {"active_count": 1, "exited_today_count": 1, "by_stage": {}, "exited_stats": {}},
        "active_items": [special],
        "newly_added_ids": [],
        "exited_today": [special],
        "archived_items": [],
        "sources": {},
        "gaps": [],
    }
    md = render_markdown(snap)
    assert "测试\\|股&lt;script&gt;" in md
    assert "连续3日破阴线实体上沿" in md
    html = render_html(snap)
    assert "\\u003cscript\\u003e" in html
    assert "连续 3 日破实体退出" in html


def test_cli_blocks_no_selection_risk_save_to_default_root(capsys):
    rc = tracker_cli.main(
        ["rebuild", "--end-date", "2026-12-22", "--days", "5", "--save", "--input-by", "USER", "--no-selection-risk"]
    )
    assert rc == 2
    err = capsys.readouterr().err
    assert "禁止在使用 --no-selection-risk 时写入默认正式目录" in err


def test_r2_three_hop_chain_verification_idempotent_repair_and_concurrent_cold_start(tmp_path):
    """验证 C1 三层历史断链、幂等修复 latest/index、C3 锁内并发冷启动阻断及 source_failed 禁封存。"""
    def _mk(day, prev_day=None, prev_sha=None, origin="manual_update", status="complete"):
        return {
            "schema": "yin-break-tracker-v1",
            "trade_date": day,
            "prev_trade_date": prev_day,
            "prev_snapshot_sha256": prev_sha,
            "origin": origin,
            "status": status,
            "input_by": "USER",
            "generated_at": f"{day}T20:30:00+08:00",
            "params": {"max_track_days": 15, "include_variants": True},
            "summary": {"active_count": 0, "by_stage": {}},
            "active_items": [],
            "newly_added_ids": [],
            "exited_today": [],
            "archived_items": [],
            "sources": {},
            "gaps": [],
        }

    # 1) source_failed 禁止封存为不可变日档
    failed = _mk("2026-12-18", origin="rebuilt", status="source_failed")
    with pytest.raises(ValueError, match="source_failed"):
        save_tracker_bundle(failed, render_markdown(failed), render_html(failed), root=tmp_path, input_by="USER")

    # 2) 构建三层链 D1 -> D2 -> D3
    s1 = _mk("2026-12-18", origin="rebuilt")
    r1 = save_tracker_bundle(s1, render_markdown(s1), render_html(s1), root=tmp_path, input_by="USER")
    s2 = _mk("2026-12-21", prev_day="2026-12-18", prev_sha=r1["content_sha256"])
    r2 = save_tracker_bundle(s2, render_markdown(s2), render_html(s2), root=tmp_path, input_by="USER")
    s3 = _mk("2026-12-22", prev_day="2026-12-21", prev_sha=r2["content_sha256"])
    r3 = save_tracker_bundle(s3, render_markdown(s3), render_html(s3), root=tmp_path, input_by="USER")

    # 3) 模拟写完快照后 latest.json/index.html 丢失，同日幂等重试自动修复
    (tmp_path / "latest.json").unlink()
    (tmp_path / "index.html").unlink()
    r3_repair = save_tracker_bundle(s3, render_markdown(s3), render_html(s3), root=tmp_path, input_by="USER")
    assert r3_repair["reused"] is True
    assert r3_repair["updated_latest"] is True
    assert (tmp_path / "latest.json").exists() and (tmp_path / "index.html").exists()

    # 4) 并发冷启动：锁内已有历史快照时，拒绝保存无前驱摘要的增量快照
    cold_d4 = _mk("2026-12-23", prev_day="2026-12-22", prev_sha=None, origin="manual_update")
    with pytest.raises(ValueError, match="冷启动增量快照"):
        save_tracker_bundle(cold_d4, render_markdown(cold_d4), render_html(cold_d4), root=tmp_path, input_by="USER")

    # 5) 删除 D1 后，加载 D3（三层链）必须检测到更早历史断链
    Path(r1["snapshot_path"]).unlink()
    with pytest.raises(ValueError, match="2026-12-18"):
        load_snapshot("2026-12-22", root=tmp_path, verify_prev_link=True)


def test_r2_m1_gap_terminates_combo2_and_m5_strict_ma_both_known_and_m2_last_valid():
    """验证 M1 缺口终止组合②、M5 单缺/双缺均线均判 unverified、M2 superseded 同步 last_valid。"""
    # M1: T+1 缺行情后，T+2 即使出现缩量十字星也不得误报首次回踩组合②
    item = _sample_t0_item()
    item, _ = advance_track_item(
        item,
        trade_date="2026-12-05",
        bar=None,
        cur_adj_factor=None,
        ma5=None,
        ma10=None,
        is_limit_up=None,
        cur_turnover_f=None,
        cur_turnover_t=None,
        suspended=False,
    )
    assert item["pullback_doji_triggered"] is True
    item, _ = advance_track_item(
        item,
        trade_date="2026-12-08",
        bar=_bar(10.10, 10.25, 9.95, 10.12, pre=10.5, vol=4000.0),
        cur_adj_factor=2.0,
        ma5=10.0,
        ma10=9.6,
        is_limit_up=False,
        cur_turnover_f=3.0,
        cur_turnover_t=2.5,
    )
    assert "pullback_doji" not in item["latest"]["events"]

    # M5: 仅缺 MA10 不得判 strong_trend；仅缺 MA5 不得判 pullback_watch；双缺突破新高不得判 relaunch
    i_no_ma10 = _sample_t0_item()
    i_no_ma10, _ = advance_track_item(
        i_no_ma10,
        trade_date="2026-12-05",
        bar=_bar(10.6, 11.0, 10.55, 10.9, pre=10.5, vol=11000.0),
        cur_adj_factor=2.0,
        ma5=10.2,
        ma10=None,
        is_limit_up=False,
        cur_turnover_f=8.5,
        cur_turnover_t=6.5,
    )
    assert i_no_ma10["stage"] == "unverified"

    i_no_ma5 = _sample_t0_item()
    i_no_ma5, _ = advance_track_item(
        i_no_ma5,
        trade_date="2026-12-05",
        bar=_bar(10.3, 10.4, 9.98, 10.15, pre=10.5, vol=5000.0),
        cur_adj_factor=2.0,
        ma5=None,
        ma10=9.6,
        is_limit_up=False,
        cur_turnover_f=4.0,
        cur_turnover_t=3.0,
    )
    assert i_no_ma5["stage"] == "unverified"

    i_no_both = _sample_t0_item()
    i_no_both["ever_pullback"] = True
    i_no_both, _ = advance_track_item(
        i_no_both,
        trade_date="2026-12-05",
        bar=_bar(10.2, 11.0, 10.15, 10.9, pre=10.15, vol=12000.0),
        cur_adj_factor=2.0,
        ma5=None,
        ma10=None,
        is_limit_up=False,
        cur_turnover_f=9.0,
        cur_turnover_t=7.0,
    )
    assert i_no_both["stage"] == "unverified"
    assert "relaunch" not in i_no_both["latest"]["events"]

    # M2: mark_superseded 同步更新 last_valid
    sup = mark_superseded(
        _sample_t0_item(),
        trade_date="2026-12-05",
        new_track_id="603069.SH@2026-12-05@2026-12-04",
        bar=_bar(10.5, 11.55, 10.4, 11.55, pre=10.5, vol=15000.0),
        cur_adj_factor=2.0,
        ma5=10.3,
        ma10=9.8,
        is_limit_up=True,
    )
    assert sup["last_valid"]["trade_date"] == "2026-12-05"
    assert sup["last_valid"]["close"] == 11.55
    assert sup["last_valid"]["cum_return_pct"] == 10.0


def test_r2_m10_cancel_event_blocks_write_after_timeout(tmp_path):
    """验证超时取消信号置位后，save_tracker_bundle 在锁内立即中止写盘。"""
    import threading

    cancel = threading.Event()
    cancel.set()
    snap = {
        "schema": "yin-break-tracker-v1",
        "trade_date": "2026-12-22",
        "origin": "scheduled_2015",
        "status": "complete",
        "input_by": "codex_automation",
        "generated_at": "2026-12-22T20:20:00+08:00",
        "params": {"include_variants": False},
        "summary": {"active_count": 0, "by_stage": {}},
        "active_items": [],
        "newly_added_ids": [],
        "exited_today": [],
        "archived_items": [],
        "sources": {},
        "gaps": [],
    }
    md = render_markdown(snap)
    assert "仅标准突破" in md
    html = render_html(snap)
    assert "仅标准突破" in html
    with pytest.raises(TimeoutError):
        save_tracker_bundle(snap, md, html, root=tmp_path, input_by="codex_automation", cancel_event=cancel)
    assert not (tmp_path / "snapshots" / "2026-12-22.json").exists()
