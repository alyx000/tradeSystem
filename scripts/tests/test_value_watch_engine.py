"""value-watch 引擎重放纯函数：回撤 episode / 卖出阶梯 / 稀缺周线状态机。

spec v8 核心不变量：状态与事件全集由行情历史确定性重放推导，与运行次数/推送成败无关。
"""
from __future__ import annotations

import datetime

from services.value_watch import engine
from services.value_watch.config import BASIS_WINDOW, KEY_VERSIONS


def _series(*closes, start="2026-01-05"):
    """按工作日序列造日线（跳过周末），start 须为周一。"""
    d = datetime.date.fromisoformat(start)
    out = []
    for c in closes:
        while d.weekday() >= 5:
            d += datetime.timedelta(days=1)
        out.append({"date": d.isoformat(), "close": float(c)})
        d += datetime.timedelta(days=1)
    return out


# ── ① 回撤 episode ──────────────────────────────────────────────

def test_drawdown_crossing_creates_enter_event():
    closes = _series(*([100] * 5 + [95, 92, 89]))   # dd 至 11%
    snap, events = engine.drawdown_events("801780.SI", closes, [10, 15])
    enters = [e for e in events if e.kind == "enter"]
    assert len(enters) == 1
    ev = enters[0]
    assert ev.key.startswith(f"v{KEY_VERSIONS['drawdown']}:drawdown:801780.SI:10:")
    assert ev.active
    assert snap["current_drawdown_pct"] >= 10


def test_drawdown_two_episodes_after_recross():
    # 16%→12%→创新高(基准刷新)→11%：修复且基准换人后再穿越 → 两 episode + 一 exit
    closes = _series(*([100] * 3 + [84, 88, 101, 90]))
    snap, events = engine.drawdown_events("X", closes, [10])
    enters = [e for e in events if e.kind == "enter"]
    exits = [e for e in events if e.kind == "exit"]
    assert len(enters) == 2 and len(exits) == 1
    assert exits[0].parent_key == enters[0].key
    assert not enters[0].active and enters[1].active   # 第一个已结束,第二个进行中


def test_drawdown_exit_requires_basis_refresh():
    """基准刷新门（用户 2026-07-25 采纳）：回撤读数变浅但滚动高点仍是进入时那个，
    不算本轮结束——实证 2025-11-11 判离开、22 个交易日后 2025-12-10 又进入，
    中间最浅仅 7.14%，板块从未脱离该轮回撤却被拆成两个 episode。"""
    # dd: 16% → 5%（远低于迟滞线 8%）但基准恒为首日 100 未被超越 → 不得 exit
    closes = _series(*([100] * 3 + [84, 95]))
    _, events = engine.drawdown_events("X", closes, [10])
    enters = [e for e in events if e.kind == "enter"]
    assert len(enters) == 1 and enters[0].active
    assert [e for e in events if e.kind == "exit"] == []


def test_drawdown_exit_when_basis_rolls_out_of_window():
    """基准刷新门有界：旧高点滚出 BASIS_WINDOW 后基准必然换人，episode 可正常关闭
    （否则 dd 长期 <8% 的 episode 会永挂）。"""
    # 首日 100 冲高后横在 95：dd=5% 一直 <8%，但基准锁在首日；
    # 待首日滚出 120 交易日窗口，基准换成 95 → dd=0 且基准已刷新 → exit
    closes = _series(*([100, 84] + [95] * (BASIS_WINDOW + 5)))
    _, events = engine.drawdown_events("X", closes, [10])
    exits = [e for e in events if e.kind == "exit"]
    assert len(exits) == 1
    # 恰好在首日滚出窗口那天关闭：早一天基准仍锁首日,门不开
    assert exits[0].occurred_date == closes[BASIS_WINDOW]["date"]
    assert exits[0].facts["entry_basis_date"] == closes[0]["date"]
    assert exits[0].facts["recovered_basis_date"] != closes[0]["date"]


def test_drawdown_hysteresis_no_boundary_chatter():
    """迟滞 2pp(用户 2026-07-22 采纳):dd 在 [8,10) 抖动不算修复——贴线震荡是同一轮
    回撤,不得拆成多次事件(回测实证:银行 9→5/长电 15→2)。"""
    # dd: 0,0,0,11%,9.5%,10.5%,9%,11% —— 全程未低于 8%,应为同一 episode
    closes = _series(*([100] * 3 + [89, 90.5, 89.5, 91, 89]))
    _, events = engine.drawdown_events("X", closes, [10])
    enters = [e for e in events if e.kind == "enter"]
    exits = [e for e in events if e.kind == "exit"]
    assert len(enters) == 1 and len(exits) == 0
    assert enters[0].active


def test_drawdown_sliding_basis_no_spurious_event():
    # 长期阴跌:每日 -0.3%,超过 BASIS_WINDOW 后 basis 缓降;滑窗不得产生新 episode
    closes = _series(*[100 * (0.997 ** i) for i in range(200)])
    _, events = engine.drawdown_events("X", closes, [10])
    assert len([e for e in events if e.kind == "enter"]) == 1


def test_drawdown_same_day_two_buckets():
    closes = _series(*([100] * 3 + [83]))   # 一日直落 17%:10/15 同日穿越
    _, events = engine.drawdown_events("X", closes, [10, 15])
    keys = {e.key for e in events if e.kind == "enter"}
    assert len(keys) == 2


def test_drawdown_exit_occurred_on_recovery_day():
    # 12% → 创新高 101(基准刷新)且 dd=0 低于迟滞线 → 当日 exit
    closes = _series(*([100] * 3 + [88, 101]))
    _, events = engine.drawdown_events("X", closes, [10])
    ex = [e for e in events if e.kind == "exit"][0]
    assert ex.occurred_date == closes[-1]["date"]
    assert ex.active   # exit 事实已发生,恒 active(通知层再按 parent 判)


# ── ② 卖出阶梯 ─────────────────────────────────────────────────

def test_ladder_rungs_and_pullback():
    closes = _series(*[9.0, 9.5, 10.0, 10.9, 10.5])   # 峰值 +21.1%,当前 +16.7%
    snap, events = engine.ladder_events("601939.SH:2026-01-05", "建设银行", 9.0, closes)
    rungs = sorted(int(e.key.rsplit(":", 1)[-1]) for e in events if e.kind == "enter")
    assert rungs == [10, 15, 20]
    pulls = [e for e in events if e.kind == "exit"]
    assert len(pulls) == 1
    assert pulls[0].parent_key.endswith(":20")
    assert snap["max_rung"] == 20 and snap["current_gain_pct"] < 20


def test_ladder_rungs_permanent_and_no_pullback_without_20():
    closes = _series(*[9.0, 10.5, 9.2])    # 峰值 +16.7% 触 10/15,未触 20;现 +2.2%
    snap, events = engine.ladder_events("K", "N", 9.0, closes)
    enters = [e for e in events if e.kind == "enter"]
    assert sorted(int(e.key.rsplit(":", 1)[-1]) for e in enters) == [10, 15]
    assert all(e.active for e in enters)   # 已触档=持有期事实,永久 active(漏跑不丢)
    assert [e for e in events if e.kind == "exit"] == []   # 未触 20 无回落事件


def test_ladder_same_day_multi_rung_distinct_keys():
    closes = _series(*[9.0, 10.9])         # 一日 +21.1% 连跨三档
    _, events = engine.ladder_events("K", "N", 9.0, closes)
    assert len({e.key for e in events if e.kind == "enter"}) == 3


def test_ladder_pullback_survives_rebound():
    """门2 G2 high-1:触顶→跌破→重新站上 20%——exit 是历史既成事实,不得从全集消失
    (否则回落日推送失败后反弹即永久漏发解除提醒)。"""
    closes = _series(*[9.0, 10.9, 10.5, 11.0])   # +21%→+16.7%→+22.2%
    snap, events = engine.ladder_events("K", "N", 9.0, closes)
    exits = [e for e in events if e.kind == "exit"]
    assert len(exits) == 1
    assert exits[0].occurred_date == closes[2]["date"]   # 首次跌破日,不随反弹改变
    assert snap["current_gain_pct"] > 20


def test_ladder_insufficient_data_guard():
    """门2 G2 med:entry_price 无效/空序列 → insufficient_data,不伪造 0%、不抛异常。"""
    for bad_price in (None, 0, -1):
        snap, events = engine.ladder_events("K", "N", bad_price, _series(9.0, 9.5))
        assert snap["state"] == "insufficient_data"
        assert snap["current_gain_pct"] is None and events == []
    snap, events = engine.ladder_events("K", "N", 9.0, [])
    assert snap["state"] == "insufficient_data" and events == []


def test_ladder_ex_dividend_raw_close_semantics():
    """除息日跳空:raw close 口径下涨幅被机械压低——数值如实呈现,不复权修正(spec 取舍②)。"""
    closes = _series(*[10.0, 12.1, 11.0])  # 除息前 +21%,除息后价回 11 → 现 +10%
    snap, events = engine.ladder_events("K", "N", 10.0, closes)
    assert snap["max_rung"] == 20          # 历史触档不回溯修正
    assert 10 <= snap["current_gain_pct"] < 15


# ── ③ 稀缺周线重放 ──────────────────────────────────────────────

def _weeks(closes, start="2025-01-03"):
    base = datetime.date.fromisoformat(start)
    return [{"week_end": (base + datetime.timedelta(weeks=i)).isoformat(),
             "close": float(c), "volume": 1000.0} for i, c in enumerate(closes)]


def _signal_weeks(n_flat=40, n_rise=12):
    """前段横盘(MACD→0 附近)+末段温和抬升:粘合且上零轴。"""
    return _weeks([100.0] * n_flat + [100.0 + (i + 1) * 0.35 for i in range(n_rise)])


def test_scarcity_insufficient_history():
    snap, events = engine.scarcity_replay("600436.SH", _weeks([100] * 10))
    assert snap["state"] == "insufficient_history"
    assert events == []


def test_scarcity_signal_fires_and_key_shape():
    snap, events = engine.scarcity_replay("600436.SH", _signal_weeks())
    signals = [e for e in events if e.kind == "enter"]
    assert signals, "构造序列应触发 signal"
    assert signals[0].key.startswith(f"v{KEY_VERSIONS['scarcity']}:scarcity_signal:600436.SH:")
    assert snap["state"] == "signaled"
    assert signals[-1].active


def test_scarcity_ma5_flat_does_not_fire():
    """收尾门 med-3 边界:粘合+MACD>0 但 MA5 走平(不向上) → 不触发(spec v8'粘合再向上'
    仅约束 MA5;文档已同步声明该条件)。"""
    # 长横盘:粘合成立、MACD 收敛后微正? 构造:横盘 100 → MA5 恒等,ma5[i]>ma5[i-1] 恒 False
    weeks = _weeks([100.0] * 50)
    snap, events = engine.scarcity_replay("600436.SH", weeks)
    assert [e for e in events if e.kind == "enter"] == []
    assert snap["state"] == "watching"


def test_scarcity_single_week_dip_no_invalidate():
    """signaled 后单周不满足不失效(连续 2 完成周才失效,去抖)。"""
    weeks = _signal_weeks()
    weeks.append({"week_end": "2026-01-30", "close": weeks[-1]["close"] * 0.90,
                  "volume": 1000.0})   # 单周大跌破坏条件
    snap, events = engine.scarcity_replay("600436.SH", weeks)
    assert [e for e in events if e.kind == "exit"] == []
    assert snap["state"] == "signaled"


def test_scarcity_two_week_invalidate_then_resignal_new_key():
    weeks = _signal_weeks()
    last = weeks[-1]["close"]
    weeks.append({"week_end": "2026-01-30", "close": last * 0.90, "volume": 1000.0})
    weeks.append({"week_end": "2026-02-06", "close": last * 0.80, "volume": 1000.0})
    snap, events = engine.scarcity_replay("600436.SH", weeks)
    exits = [e for e in events if e.kind == "exit"]
    assert len(exits) == 1
    assert exits[0].parent_key.startswith(f"v{KEY_VERSIONS['scarcity']}:scarcity_signal:")
    assert snap["state"] == "watching"


# ── 事件键族版本隔离（门2 2026-07-25 high finding） ─────────────

def _all_family_events():
    """三族各产出至少一个事件，用于键前缀对照。"""
    _, dd = engine.drawdown_events("X", _series(*([100] * 3 + [84])), [10])
    _, ladder = engine.ladder_events("K", "N", 9.0, _series(*[9.0, 10.5]))
    _, scarcity = engine.scarcity_replay("600436.SH", _signal_weeks())
    assert dd and ladder and scarcity, "用例前提：三族都应产出事件"
    return {"drawdown": dd, "ladder": ladder, "scarcity": scarcity}


def test_event_key_prefix_follows_own_family_version():
    for family, evs in _all_family_events().items():
        want = f"v{KEY_VERSIONS[family]}:"
        assert all(e.key.startswith(want) for e in evs), family


def test_bumping_one_family_leaves_other_families_keys_untouched(monkeypatch):
    """核心不变量：改一族口径 bump 其版本时，另两族键必须逐字不变——否则历史账本
    压不住它们，永久 active 的 ladder enter 与 signaled 期间的 scarcity signal
    会被当新事件重推钉钉（全局单一版本时的真实缺陷，本用例即其回归）。"""
    before = {f: [e.key for e in evs] for f, evs in _all_family_events().items()}

    for bumped in ("drawdown", "ladder", "scarcity"):
        patched = dict(KEY_VERSIONS)
        patched[bumped] += 1
        monkeypatch.setattr(engine, "KEY_VERSIONS", patched)
        after = {f: [e.key for e in evs] for f, evs in _all_family_events().items()}
        for family in before:
            if family == bumped:
                assert after[family] != before[family], f"{bumped} 自身键应随 bump 变化"
            else:
                assert after[family] == before[family], f"bump {bumped} 污染了 {family}"
        monkeypatch.undo()


def test_legacy_ledger_suppresses_unbumped_families_after_drawdown_bump(monkeypatch):
    """端到端回归：drawdown 单独 bump 后，历史账本（含 bump 前全部三族键）
    仍须压住未改口径的 ladder/scarcity，只让 drawdown 重新评价。"""
    from services.value_watch import notify

    legacy = {e.key for evs in _all_family_events().values() for e in evs}

    patched = dict(KEY_VERSIONS)
    patched["drawdown"] += 1
    monkeypatch.setattr(engine, "KEY_VERSIONS", patched)
    now = _all_family_events()

    unchanged = now["ladder"] + now["scarcity"]
    assert notify.select_candidates(unchanged, legacy) == []
    # 唯一被重新评价的是 drawdown 族
    assert notify.select_candidates(now["drawdown"], legacy) == [
        e for e in now["drawdown"] if e.kind == "enter" and e.active]
