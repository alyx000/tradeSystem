"""指数周/月均线状态 + 事件检测（纯函数，无副作用）。

出处：老师《交易系统》课程第一课「方向判断体系」。检测：
  - 状态：收盘 vs 5周线（上/下）、5周线方向（拐头向上/向下）；5月线同款 + 5/10/20月线值
  - 事件：站上5周线（含放量 qualifier）/ 跌破5周线（第一次警戒）/
          5周线拐头向下且收于线下（第二次警戒）/ 月线阴线打穿5/10/20月线 /
          周线、月线反包K线（阴包阳=顶部警示、阳包阴=修复确认）

口径约定：
- **无状态**：全部从日线 bars（升序）推导（同 evaluate_fractal_status 抗漏跑口径）；
  事件 = 今日视角(bars) vs 昨日视角(bars[:-1]) 的条件翻转，不依赖历史落库行。
- 周/月聚合**包含当前未完成期**（看盘软件同款：当周/当月 bar 收盘=今日收盘）。
  与 value_watch.weekly 的"只认完成周"不同——那边是事件账本首发去重需要，
  这边是盘后逐日观察需要当日即时状态（老师原话：跌破五周均线当周就要检查，
  不能等周五收完）。
- 5周线方向 = 含当前 partial 周的 MA5W vs 截至上一完成周的 MA5W（均线的周斜率）；月线同理。
- 放量 qualifier 沿用日线口径：当日量 ≥ 前5日均量 × FRACTAL_VOLUME_RATIO（复用 detectors.is_volume_up）。

**与盘前 `collectors/market.py` 的 ma5w 的关系（勿误当重复实现删掉任一方）**：
`daily_market.{sh,sz,chinext,star50,avg_price}_above_ma5w` 走 `get_index_weekly` 周线表
+ `_augment_weekly_closes` 补当周；本模块走**日线自聚合**。两者口径设计上等价，
2026-07-23 用真实数据对账 25 个交易日 × 4 指数 = 100 个样本，`above` 判定**零不一致**。
保留两条路径是有意的：数据源不同（周线表 vs 日线），互为交叉验证；本模块另外提供
盘前那条没有的**方向、月线、事件**。若将来两者打架，以复盘当日的 `market_timing_signal`
为准（它与 K 线图同源），并回查 `get_index_weekly` 是否缺当周行。

守红线：只输出结构状态与事件，不做具体买卖建议。
（2026-07-25 用户裁定删除「不给仓位建议」红线；课程的仓位档位语义不再被禁止输出，但本模块
目前也**未实现**「结构状态 → 五成/七成/动态满仓」的映射——那是独立功能，需要时另行实现。）
"""
from __future__ import annotations

import datetime

from .detectors import is_volume_up, ma

# 事件 → (emoji, 中文标签)。单点定义：新增事件只改这里，渲染层不再维护并行字典
# （并行字典的失败模式是「漏配 emoji 不报错、静默少个图标」）。
EVENT_LABELS = {
    "break_above_5w": ("🟢", "站上5周线"),
    "break_below_5w": ("⚠️", "跌破5周线（第一次警戒）"),
    "second_alert_5w": ("🔴", "5周线拐头向下且收于线下（第二次警戒）"),
    "monthly_yin_break": ("🔴", "月线阴线打穿5/10/20月线"),
    "weekly_engulf_bear": ("⚠️", "周线阴线反包"),
    "weekly_engulf_bull": ("🟢", "周线阳线反包"),
    "monthly_engulf_bear": ("⚠️", "月线阴线反包"),
    "monthly_engulf_bull": ("🟢", "月线阳线反包"),
}


def _period_key(date_str: str, period: str) -> tuple:
    if period == "week":
        iso = datetime.date.fromisoformat(date_str).isocalendar()
        return (iso[0], iso[1])
    return (date_str[:7],)  # month：YYYY-MM


def aggregate_periods(bars: list[dict], period: str) -> list[dict]:
    """日线（升序）→ 周/月 bar 列表 [{"open","close","end_date"}]，**含当前未完成期**。

    open=期内首根日线 open，close=期内末根日线 close（bars 升序，后来者覆盖）。
    """
    out: list[dict] = []
    cur_key = None
    for b in bars:
        d = b.get("trade_date")
        if d is None or b.get("close") is None:
            continue
        key = _period_key(d, period)
        if key != cur_key:
            out.append({"open": b.get("open"), "close": b["close"], "end_date": d})
            cur_key = key
        else:
            out[-1]["close"] = b["close"]
            out[-1]["end_date"] = d
    return out


def _direction(closes: list[float], n: int) -> str | None:
    """含当前期的 MA(n) vs 截至上一期的 MA(n)：up / down / flat；不足 → None。"""
    now = ma(closes, n)
    prev = ma(closes[:-1], n)
    if now is None or prev is None:
        return None
    if now > prev:
        return "up"
    if now < prev:
        return "down"
    return "flat"


def _r(v: float | None) -> float | None:
    return round(v, 3) if v is not None else None


def _state_from(weekly: list[dict], monthly: list[dict], close: float | None) -> dict:
    """已聚合的周/月列表 → 状态快照。历史不足的字段为 None（不硬算）。

    与 evaluate_ma_state 分开，是为了让 _conditions 只聚合一次就能同时喂状态与事件——
    否则「含当前未完成期」这条关键口径会被复制到每个各自聚合的函数里。
    """
    w_closes = [p["close"] for p in weekly]
    m_closes = [p["close"] for p in monthly]
    ma5w = ma(w_closes, 5)
    ma5m = ma(m_closes, 5)
    return {
        "weekly": {
            "ma5": _r(ma5w),
            "dir": _direction(w_closes, 5),
            "above": (close > ma5w) if (close is not None and ma5w is not None) else None,
        },
        "monthly": {
            "ma5": _r(ma5m),
            "ma10": _r(ma(m_closes, 10)),
            "ma20": _r(ma(m_closes, 20)),
            "dir": _direction(m_closes, 5),
            "above": (close > ma5m) if (close is not None and ma5m is not None) else None,
        },
    }


def evaluate_ma_state(bars: list[dict]) -> dict:
    """周/月均线状态快照（对外入口）。"""
    return _state_from(aggregate_periods(bars, "week"), aggregate_periods(bars, "month"),
                       bars[-1].get("close") if bars else None)


def _engulf(periods: list[dict]) -> str | None:
    """当前期 bar 对上一期 bar 的实体反包。

    返回值**三态可辨**（不可合并成 None）：
      - None：不足 2 期或价格缺失 → 「算不出来」
      - ""  ：能算，但不构成反包 → 「条件不成立」
      - 'bear' / 'bull'：阴包阳 / 阳包阴
    二者若都用 None 表达，事件层就无法区分「首次能算」与「刚由不成立转为成立」，
    会在样本刚够那天凭空报一次反包（与 second_alert_5w 同款失败模式）。
    """
    if len(periods) < 2:
        return None
    prev, cur = periods[-2], periods[-1]
    po, pc, co, cc = prev.get("open"), prev.get("close"), cur.get("open"), cur.get("close")
    if None in (po, pc, co, cc):
        return None
    if pc > po and cc < co and co >= pc and cc <= po:
        return "bear"
    if pc < po and cc > co and co <= pc and cc >= po:
        return "bull"
    return ""


def _yin_break_all_monthly_ma(monthly: list[dict]) -> bool | None:
    """当月 K 为阴线，且开盘在 5/10/20 月线最高者之上、收盘打穿三线全部。

    历史不足（20 月均线算不出）返回 **None** 而非 False——"算不出来"必须与
    "条件不成立"分开，否则样本从 19 个月长到 20 个月那天，False→True 会被当成
    真实翻转、凭空推一条「月线阴线打穿」。
    """
    if not monthly:
        return None
    m_closes = [p["close"] for p in monthly]
    mas = [ma(m_closes, n) for n in (5, 10, 20)]
    if any(v is None for v in mas):
        return None
    cur = monthly[-1]
    o, c = cur.get("open"), cur.get("close")
    if o is None or c is None:
        return None
    return c < o and o > max(mas) and c < min(mas)


def _conditions(bars: list[dict]) -> dict:
    """某一日视角下的全部事件条件，供今昨对比取翻转。周/月各只聚合一次。

    **历史不足一律用 None 表达**（不折叠成 False）：事件是「昨 False → 今 True」的
    翻转，若把「算不出来」记成 False，样本刚够的那天会凭空产出一次伪事件。
    实测复现过：周线 5 根→6 根时 `second_alert_5w` 由 dir=None 变 dir=down，
    在指数横盘无任何动作的情况下误报「第二次警戒」。
    """
    weekly = aggregate_periods(bars, "week")
    monthly = aggregate_periods(bars, "month")
    w = _state_from(weekly, monthly, bars[-1].get("close") if bars else None)["weekly"]
    # dir/above 任一未知 → 第二次警戒未知（它是两者的合取，缺一不可判）
    second_alert = None if (w["dir"] is None or w["above"] is None) else (
        w["dir"] == "down" and w["above"] is False)
    return {
        "above_5w": w["above"],
        "second_alert_5w": second_alert,
        "monthly_yin_break": _yin_break_all_monthly_ma(monthly),
        "weekly_engulf": _engulf(weekly),
        "monthly_engulf": _engulf(monthly),
        # 当前期身份：用于区分「同一根 K 内条件持续」与「换了一根 K 又出同向反包」，
        # 后者是新事件、必须报（只比 bear/bull 值会把它当成「没变化」静默吞掉）。
        "weekly_period": _period_key(weekly[-1]["end_date"], "week") if weekly else None,
        "monthly_period": _period_key(monthly[-1]["end_date"], "month") if monthly else None,
    }


def evaluate_ma_events(bars: list[dict]) -> list[dict]:
    """当日新触发的事件列表（与昨日视角对比的翻转；同条件持续为真不重复报）。

    已知限制（defer，触发条件＝把本模块事件接入钉钉推送时必须先解决）：
    去重是「昨→今」的布尔翻转，只挡连续为真，**挡不住同一根周/月 K 内的反复穿越**——
    月中价格在三线上下震荡，「月线阴线打穿」可在同一根月 K 内被报多次。
    当前只落库 + 每日一份 MD 报告，重复出现在不同日期的报告里尚可接受；
    一旦推送就会变成骚扰，届时需把去重键改为带期标识（`periods[-1]["end_date"]` 所属期）。
    """
    if len(bars) < 2:
        return []
    today, prev = _conditions(bars), _conditions(bars[:-1])
    with_volume = is_volume_up(bars)   # 与底分型确认共用放量口径（detectors 单点定义）
    events: list[dict] = []

    # 全部用 is True / is False 身份判定：None（历史不足）不参与翻转，
    # 否则「样本刚够」会被误当成「状态改变」。
    if prev["above_5w"] is False and today["above_5w"] is True:
        events.append({"event": "break_above_5w", "with_volume": with_volume})
    if prev["above_5w"] is True and today["above_5w"] is False:
        events.append({"event": "break_below_5w"})
    if today["second_alert_5w"] is True and prev["second_alert_5w"] is False:
        events.append({"event": "second_alert_5w"})
    if today["monthly_yin_break"] is True and prev["monthly_yin_break"] is False:
        events.append({"event": "monthly_yin_break"})
    for scope in ("weekly", "monthly"):
        cur_e, prev_e = today[f"{scope}_engulf"], prev[f"{scope}_engulf"]
        # prev_e is None（昨日视角还算不出）不参与翻转，避免「样本刚够」被当成新事件；
        # 期身份变化时即便方向相同也算新事件（新一根 K 的反包，不是旧事件的延续）。
        new_period = today[f"{scope}_period"] != prev[f"{scope}_period"]
        if cur_e and prev_e is not None and (cur_e != prev_e or new_period):
            ev = {"event": f"{scope}_engulf_{cur_e}"}
            if cur_e == "bull":
                ev["with_volume"] = with_volume
            events.append(ev)
    return events
