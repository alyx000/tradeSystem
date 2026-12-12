"""market_timing.ma_state 单测：周/月聚合、均线状态、事件翻转检测（纯函数）。"""
import datetime

from services.market_timing import ma_state as MS


# ── 造数据 helpers ──

def _weekday_seq(start: str, n: int) -> list[str]:
    """从 start（须为工作日）起的连续 n 个工作日。"""
    d = datetime.date.fromisoformat(start)
    out = []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += datetime.timedelta(days=1)
    return out


def _bars_from_weeks(weeks: list[list[float]], start: str = "2026-01-05",
                     vol: float = 100.0) -> list[dict]:
    """每周一个 close 列表（周内逐日），生成升序日线。start 须为周一。"""
    bars = []
    monday = datetime.date.fromisoformat(start)
    for wi, closes in enumerate(weeks):
        day = monday + datetime.timedelta(weeks=wi)
        for c in closes:
            while day.weekday() >= 5:
                day += datetime.timedelta(days=1)
            bars.append({"trade_date": day.isoformat(), "open": c, "close": c, "vol": vol})
            day += datetime.timedelta(days=1)
    return bars


def _monthly_bars(closes: list[float], start_ym: tuple = (2024, 1)) -> list[dict]:
    """一月一根 bar（15号），open=close=当月值。"""
    y, m = start_ym
    bars = []
    for c in closes:
        bars.append({"trade_date": f"{y:04d}-{m:02d}-15", "open": c, "close": c, "vol": 100.0})
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return bars


# ── 聚合 ──

def test_aggregate_weeks_includes_partial_and_open_close():
    bars = [
        {"trade_date": "2026-01-05", "open": 10.0, "close": 11.0, "vol": 1},  # 周一
        {"trade_date": "2026-01-07", "open": 11.2, "close": 12.0, "vol": 1},
        {"trade_date": "2026-01-12", "open": 12.1, "close": 12.5, "vol": 1},  # 下周（未完成）
    ]
    weeks = MS.aggregate_periods(bars, "week")
    assert len(weeks) == 2
    assert weeks[0] == {"open": 10.0, "close": 12.0, "end_date": "2026-01-07"}
    assert weeks[1] == {"open": 12.1, "close": 12.5, "end_date": "2026-01-12"}


def test_aggregate_months():
    bars = _monthly_bars([10.0, 11.0]) + [{"trade_date": "2024-02-20", "open": 11.0, "close": 11.5, "vol": 1}]
    months = MS.aggregate_periods(bars, "month")
    assert len(months) == 2
    assert months[1] == {"open": 11.0, "close": 11.5, "end_date": "2024-02-20"}


# ── 状态 ──

def test_state_insufficient_history_all_none():
    st = MS.evaluate_ma_state(_bars_from_weeks([[10.0]] * 3))
    assert st["weekly"]["ma5"] is None
    assert st["weekly"]["above"] is None
    assert st["monthly"]["ma20"] is None


def test_state_above_and_direction_up():
    # 6 周逐周抬升 → MA5W 向上、收盘在其上
    weeks = [[10.0], [10.5], [11.0], [11.5], [12.0], [12.5]]
    st = MS.evaluate_ma_state(_bars_from_weeks(weeks))
    assert st["weekly"]["above"] is True
    assert st["weekly"]["dir"] == "up"


def test_state_below_and_direction_down():
    weeks = [[13.0], [12.5], [12.0], [11.5], [11.0], [10.0]]
    st = MS.evaluate_ma_state(_bars_from_weeks(weeks))
    assert st["weekly"]["above"] is False
    assert st["weekly"]["dir"] == "down"


# ── 事件 ──

def _flat_weeks(n: int, close: float = 10.0) -> list[list[float]]:
    return [[close] for _ in range(n)]


def test_break_above_5w_fires_once_with_volume_flag():
    # 5 个完成周收 10；本周第一天收 9（线下）、第二天放量收 14（上穿）
    weeks = _flat_weeks(5) + [[9.0, 14.0]]
    bars = _bars_from_weeks(weeks)
    bars[-1]["vol"] = 1000.0  # 前5日均量 100 → 放量
    events = MS.evaluate_ma_events(bars)
    assert {"event": "break_above_5w", "with_volume": True} in events
    # 次日仍在线上 → 不重复报
    nxt = bars + [{"trade_date": "2026-02-12", "open": 14.0, "close": 14.2, "vol": 100.0}]
    assert all(e["event"] != "break_above_5w" for e in MS.evaluate_ma_events(nxt))


def test_break_above_without_volume():
    weeks = _flat_weeks(5) + [[9.0, 14.0]]
    bars = _bars_from_weeks(weeks)  # 全部 vol=100 → 无放量
    events = MS.evaluate_ma_events(bars)
    assert {"event": "break_above_5w", "with_volume": False} in events


def test_break_below_5w_first_alert():
    weeks = _flat_weeks(5) + [[11.0, 8.0]]  # 先在线上，再跌破
    events = MS.evaluate_ma_events(_bars_from_weeks(weeks))
    assert {"event": "break_below_5w"} in events


def test_second_alert_5w_requires_turn_down_and_below():
    # 周线逐级走低：MA5W 已拐头向下；今日收盘首次落在线下 → 第二次警戒
    weeks = [[14.0], [13.5], [13.0], [12.5], [12.0], [13.5, 9.0]]
    bars = _bars_from_weeks(weeks)
    events = MS.evaluate_ma_events(bars)
    names = [e["event"] for e in events]
    assert "second_alert_5w" in names
    assert "break_below_5w" in names  # 同日也可同时是第一次跌破


def test_monthly_yin_break_fires_on_transition():
    # 21 个月收 10（MA5/10/20 = 10）→ 当月单根阴线 开 11 收 9 打穿三线
    bars = _monthly_bars([10.0] * 21) + [
        {"trade_date": "2025-10-20", "open": 11.0, "close": 9.0, "vol": 100.0}]
    events = MS.evaluate_ma_events(bars)
    assert {"event": "monthly_yin_break"} in events


def test_weekly_engulf_bear_and_bull():
    # 上周阳(9→11)，本周第二日才形成阴反包(开11.5 收8.5)
    base = _flat_weeks(4)
    bars = _bars_from_weeks(base)
    bars += [{"trade_date": "2026-02-02", "open": 9.0, "close": 11.0, "vol": 100.0}]   # 上周阳
    bars += [{"trade_date": "2026-02-09", "open": 11.5, "close": 10.0, "vol": 100.0}]  # 本周日1：未反包
    assert all(e["event"] != "weekly_engulf_bear" for e in MS.evaluate_ma_events(bars))
    bars += [{"trade_date": "2026-02-10", "open": 10.0, "close": 8.5, "vol": 100.0}]   # 收8.5≤上周开9
    events = MS.evaluate_ma_events(bars)
    assert {"event": "weekly_engulf_bear"} in events

    # 阳包阴（bull）带放量 flag
    bars2 = _bars_from_weeks(base)
    bars2 += [{"trade_date": "2026-02-02", "open": 11.0, "close": 9.0, "vol": 100.0}]  # 上周阴
    bars2 += [{"trade_date": "2026-02-09", "open": 8.8, "close": 11.5, "vol": 1000.0}]  # 阳反包+放量
    events2 = MS.evaluate_ma_events(bars2)
    assert {"event": "weekly_engulf_bull", "with_volume": True} in events2


def test_no_events_on_short_history():
    assert MS.evaluate_ma_events([{"trade_date": "2026-01-05", "open": 1, "close": 1, "vol": 1}]) == []


def test_event_labels_cover_all_events():
    for key in ("break_above_5w", "break_below_5w", "second_alert_5w", "monthly_yin_break",
                "weekly_engulf_bear", "weekly_engulf_bull", "monthly_engulf_bear", "monthly_engulf_bull"):
        assert key in MS.EVENT_LABELS


# ── 历史不足不得误报（门1 实测复现的回归） ──

def test_no_false_second_alert_when_sample_just_becomes_sufficient():
    """周线样本从 5 根变 6 根那天，dir 由 None 变 down，不得凭空报「第二次警戒」。

    复现序列：14→13→12→11→10→9 全程收在 5 周线下方、一路下行，
    第 6 周唯一的变化是「样本够了能算 dir 了」，不是任何状态翻转。
    """
    weeks = [[14.0], [13.0], [12.0], [11.0], [10.0], [9.0]]
    events = MS.evaluate_ma_events(_bars_from_weeks(weeks))
    assert all(e["event"] != "second_alert_5w" for e in events), events


def test_no_false_monthly_yin_break_when_20m_ma_just_available():
    """月线样本从 19 根变 20 根那天不得凭空报「月线阴线打穿」。"""
    closes = [10.0] * 19
    bars = _monthly_bars(closes) + [
        {"trade_date": "2025-08-15", "open": 11.0, "close": 9.0, "vol": 100.0}]
    events = MS.evaluate_ma_events(bars)
    assert all(e["event"] != "monthly_yin_break" for e in events), events


def test_conditions_use_none_for_insufficient_history():
    """「算不出来」必须是 None，不能折叠成 False。"""
    cond = MS._conditions(_bars_from_weeks([[10.0]] * 3))
    assert cond["above_5w"] is None
    assert cond["second_alert_5w"] is None
    assert cond["monthly_yin_break"] is None


def test_second_alert_still_fires_on_real_transition():
    """修复不得误伤真事件：历史充分时的真实翻转仍要报。"""
    weeks = [[14.0], [13.5], [13.0], [12.5], [12.0], [11.5], [13.5, 9.0]]
    events = MS.evaluate_ma_events(_bars_from_weeks(weeks))
    assert any(e["event"] == "second_alert_5w" for e in events), events


# ── 月线反包（门1 指出的零覆盖分支） ──

def test_monthly_engulf_bear_and_bull():
    # 基础 6 根（放量 qualifier 需前 5 日均量，日线级别；月 bar 每根即一天）
    base = _monthly_bars([10.0] * 6)
    bear = base + [{"trade_date": "2024-07-15", "open": 9.0, "close": 11.0, "vol": 100.0},
                   {"trade_date": "2024-08-15", "open": 11.5, "close": 8.5, "vol": 100.0}]
    assert {"event": "monthly_engulf_bear"} in MS.evaluate_ma_events(bear)

    bull = base + [{"trade_date": "2024-07-15", "open": 11.0, "close": 9.0, "vol": 100.0},
                   {"trade_date": "2024-08-15", "open": 8.8, "close": 11.5, "vol": 1000.0}]
    assert {"event": "monthly_engulf_bull", "with_volume": True} in MS.evaluate_ma_events(bull)


def test_event_labels_are_emoji_text_pairs():
    """EVENT_LABELS 单点定义 (emoji, 文本)：渲染层不再维护并行字典。"""
    for key, val in MS.EVENT_LABELS.items():
        assert isinstance(val, tuple) and len(val) == 2, key
        assert val[0] and val[1], key


# ── 反包事件的期身份去重（/code-review 抓到的漏报 + 误报）──

def test_engulf_three_state_distinguishes_unknown_from_no_signal():
    """None=算不出来、""=能算但不反包、'bear'/'bull'=反包，三态不可合并。"""
    assert MS._engulf([{"open": 1, "close": 2, "end_date": "x"}]) is None      # 不足 2 期
    flat = [{"open": 10.0, "close": 10.0, "end_date": "a"},
            {"open": 10.0, "close": 10.0, "end_date": "b"}]
    assert MS._engulf(flat) == ""                                              # 能算，不反包


def test_no_false_engulf_when_second_period_first_appears():
    """第 2 个周期刚出现那天不得凭空报反包（昨日视角只有 1 期、算不出来）。"""
    bars = [{"trade_date": "2026-01-05", "open": 9.0, "close": 11.0, "vol": 100.0},   # 第1周
            {"trade_date": "2026-01-12", "open": 11.5, "close": 8.5, "vol": 100.0}]   # 第2周首日
    assert all("engulf" not in e["event"] for e in MS.evaluate_ma_events(bars))


def test_same_direction_engulf_in_new_period_is_reported_again():
    """换了一根周 K 又出同向反包 → 必须再报一次（旧实现只比 bear/bull 值会静默吞掉）。

    边界取舍：最早那次（W2 对 W1，昨日视角只有 1 期、`_engulf` 为 None）**不报**——
    与 `above_5w` / `second_alert_5w` 共用同一条「None 不参与翻转」规则，宁可在数据
    接入初期漏一次，也不引入第二套推理方式。生产窗口 740 自然日下有 100+ 个周期，
    这个边界不会出现。
    """
    bars = [
        {"trade_date": "2026-01-05", "open": 9.0, "close": 12.0, "vol": 100.0},   # W1 阳
        {"trade_date": "2026-01-12", "open": 12.5, "close": 8.5, "vol": 100.0},   # W2 阴包 W1
        {"trade_date": "2026-01-19", "open": 8.0, "close": 13.0, "vol": 100.0},   # W3 阳
        {"trade_date": "2026-01-26", "open": 13.5, "close": 7.5, "vol": 100.0},   # W4 阴包 W3
    ]
    events = MS.evaluate_ma_events(bars)
    assert {"event": "weekly_engulf_bear"} in events   # W4 这次：与 W2 同向但不同周期
    # 反证：若按「值相同即无变化」去重，W4 会因 prev 也是 bear 而被吞掉
    assert MS._conditions(bars)["weekly_period"] != MS._conditions(bars[:-1])["weekly_period"]


def test_same_period_persisting_engulf_not_repeated():
    """同一根周 K 内条件持续为真 → 只报一次（去重仍然生效，没被期身份放开）。"""
    bars = [
        {"trade_date": "2026-01-05", "open": 9.0, "close": 12.0, "vol": 100.0},   # W1 阳
        {"trade_date": "2026-01-12", "open": 12.5, "close": 8.5, "vol": 100.0},   # W2 日1：阴包
        {"trade_date": "2026-01-13", "open": 8.5, "close": 8.4, "vol": 100.0},    # W2 日2：仍阴包
    ]
    assert all("engulf" not in e["event"] for e in MS.evaluate_ma_events(bars))
