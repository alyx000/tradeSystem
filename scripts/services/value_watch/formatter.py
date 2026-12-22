"""value-watch 渲染层：报告 markdown + 推送消息（钉钉手机端列表式，不用表格）。

红线（spec v8）：数字标 [事实]；条件/档位解读标 [判断]，按标的区分老师来源。
推送文案不用祈使句——"卖出一半/全部清仓"只能出现在"原笔记框架含义"引用行并标
"非操作指令"；脚注"不构成投资建议"。
"""
from __future__ import annotations

from .config import DIVIDEND_INDICES, SP_LOW_VOL, TEACHER_NOTE_REF
from .engine import Event

_FOOTER = (f"\n> 出处：{TEACHER_NOTE_REF}（鞠磊·价值投资年课）。"
           "以上为条件监控事实与框架引用，[判断] 不构成投资建议。")

_INDEX_FOOTER = ("\n> 边风炜 2026-12-21 复盘（teacher_notes#1620）提及回撤 10%。"
                 "120 个交易日窗口和解除条件沿用系统设置。不构成投资建议。")


def _index_label(code):
    return f"{DIVIDEND_INDICES[code]}（{code}）" if code in DIVIDEND_INDICES else code


def _index_source(code):
    if code == SP_LOW_VOL:
        return "Yahoo Finance，历史由 Balanced Portfolio 补足，回撤供参考"
    return "中证指数官网"


# 事件键前缀 → 原笔记框架含义（引用区文案，非操作指令）。
# 注：prefix 携带尾冒号即天然互斥（":ladder:" 不是 "v1:ladder_pullback:..." 的子串），
# 列表顺序不承载消歧职责，仅按可读性排列。
_MEANINGS = [
    ("drawdown:", "原笔记框架：银行板块指数/长电回撤 10%-15% 为红利价值买入观察区间（非操作指令）"),
    ("drawdown_recovered:", "原笔记框架：回撤修复离开观察档位，周期性等待下一轮（非操作指令）"),
    ("ladder_pullback:", "原笔记框架：冲高回落跌回 +20% 档内对应「全部清仓锁定利润」（非操作指令）"),
    ("ladder:", "原笔记框架：涨幅档位对应「分批减持一半」（非操作指令）"),
    ("scarcity_signal:", "原笔记框架：周线粘合且 MA5 向上+MACD 上零轴为稀缺价值波段进入条件（非操作指令）"),
    ("scarcity_invalidated:", "原笔记框架：周线条件失效，回到观察状态（非操作指令）"),
]


def _meaning(key: str) -> str:
    for prefix, text in _MEANINGS:
        if f":{prefix}" in key:
            return text
    return ""


def render_push_messages(candidates: list[Event]) -> list[tuple[str, str, list[str]]]:
    """候选事件 → [(title, markdown, keys)]。同标的合并一条；同轮 parent+exit
    （如首跑历史触档且已回落）合并为一条"曾触及且已回落"消息、两键同录。"""
    groups: dict[str, list[Event]] = {}
    for ev in candidates:
        # 键形如 v1:<type>:<subject>:...，subject 作分组轴
        parts = ev.key.split(":")
        subject = parts[2] if len(parts) > 2 else ev.key
        groups.setdefault(subject, []).append(ev)

    out = []
    for subject, evs in groups.items():
        if subject in DIVIDEND_INDICES:
            title = f"红利低波 · {_index_label(subject)}"
            lines = [f"### {title}"]
            for ev in evs:
                tag = "触发" if ev.kind == "enter" else "解除"
                lines.append(f"- [事实·{tag}] {ev.occurred_date} {ev.title}")
            facts = evs[0].facts
            lines.extend([
                f"- [事实] {facts['as_of']} 收盘 {facts['close']:,.2f}，回撤 {facts['drawdown']:.2f}%",
                f"- 近 120 个交易日最高收盘 {facts['peak']:,.2f}（{facts['peak_day']}）",
                f"- 行情取自 {_index_source(subject)}", _INDEX_FOOTER])
            out.append((title, "\n".join(lines), [e.key for e in evs]))
            continue
        lines = [f"### 价值观察 · {subject}"]
        for ev in evs:
            tag = "[事实]" if ev.kind == "enter" else "[事实·解除]"
            lines.append(f"- {tag} {ev.title}（发生日 {ev.occurred_date}）")
            facts = ", ".join(f"{k}={v}" for k, v in ev.facts.items() if v is not None)
            if facts:
                lines.append(f"  - {facts}")
            meaning = _meaning(ev.key)
            if meaning:
                lines.append(f"  - [判断] {meaning}")
        lines.append(_FOOTER)
        out.append((f"价值观察 · {subject}", "\n".join(lines), [e.key for e in evs]))
    return out


def render_report(payload: dict, *, date: str, logic_version: int,
                  candidates: "list[Event] | None" = None) -> str:
    lines = [f"# 价值投资条件监控 · {date}",
             f"- snapshot_date: {date} / holdings_as_of: {payload.get('holdings_as_of')}"
             f" / logic_version: {logic_version}", ""]

    source_status = payload.get("source_status") or {}

    def _degraded_text(code: str) -> str:
        # stale_source 与 source_failed 必须区分呈现(门2 G3 round2 med):前者=数据
        # 延迟(源只给到 T-1,守卫拦截),后者=源真实故障;混用会掩盖守卫是否触发
        if source_status.get(code) == "calendar_missing":
            return "calendar_missing（交易日历不完整或非开放日，未评估）"
        if source_status.get(code) == "partial":
            return "partial（历史收盘点位不完整，未评估）"
        if source_status.get(code, "source_failed") == "stale_source":
            if code in DIVIDEND_INDICES:
                return "stale_source（未取得目标日收盘行情，本日不评估）"
            return "stale_source（源数据停在上一交易日，陈旧守卫拦截，本日不评估）"
        return "source_failed（当日跳过，不落假值）"

    lines.append("## ① 红利回撤观察")
    for code, snap in (payload.get("drawdown") or {}).items():
        label = _index_label(code)
        if snap is None:
            lines.append(f"- {label}: {_degraded_text(code)}")
            continue
        lines.append(
            f"- [事实] {label}: 收盘 {snap.get('current_close')} / "
            f"回撤 {snap.get('current_drawdown_pct')}%（基准 {snap.get('basis')} "
            f"@ {snap.get('basis_date')}）")
        if code in DIVIDEND_INDICES:
            lines.append(f"  - 行情取自 {_index_source(code)}")
        for b, st in (snap.get("buckets") or {}).items():
            state = "档内" if st.get("in_episode") else "档外"
            lines.append(f"  - [判断] {b}% 档：{state}"
                         + (f"（穿越日 {st.get('crossing_date')}）" if st.get("crossing_date") else ""))

    lines.append("")
    lines.append("## ② 卖出阶梯（持仓）")
    ladder = payload.get("ladder") or []
    if not ladder:
        lines.append("- 持仓池无监控标的")
    for p in ladder:
        if p.get("insufficient_identity"):
            lines.append(f"- [事实] {p.get('name')}({p.get('code')}): 缺成本价/建仓日期，"
                         "无法追踪阶梯（用 db holdings-add --entry-date 补录）")
            continue
        if p.get("state") == "source_failed":
            lines.append(f"- {p.get('name')}({p.get('code')}): {_degraded_text(p.get('code'))}")
            continue
        if p.get("state") == "insufficient_data":
            lines.append(f"- [事实] {p.get('name')}: 行情数据不足，本日不评估")
            continue
        lines.append(f"- [事实] {p.get('name')}: 价格涨幅 {p.get('current_gain_pct')}%"
                     f"（已达最高档 +{p.get('max_rung')}%；raw close 未含分红未复权，"
                     "高分红标的除息日会机械压低涨幅）")

    lines.append("")
    lines.append("## ③ 稀缺价值（周线观察）")
    for code, snap in (payload.get("scarcity") or {}).items():
        if snap is None:
            lines.append(f"- {code}: {_degraded_text(code)}")
            continue
        # 分层红线(门2 G3 med-4):周数/日期是客观数字标[事实],状态是框架解读标[判断]
        lines.append(f"- [事实] {code}: 完成周 {snap.get('completed_weeks')}，"
                     f"最近周末交易日 {snap.get('last_week_end')}")
        lines.append(f"  - [判断] 状态 {snap.get('state')}（watching=条件未成立/"
                     "signaled=粘合且 MA5 向上+MACD 上零轴成立，出处框架口径）")

    if candidates is not None:
        lines.append("")
        lines.append("## 本次候选事件")
        if candidates:
            for ev in candidates:
                lines.append(f"- [事实] {ev.kind}: {ev.title}（发生日 {ev.occurred_date}，"
                             f"key={ev.key}）")
        else:
            if any(source_status.get(c) not in (None, "ok") for c in DIVIDEND_INDICES):
                lines.append("- 已评估标的无新提醒，行情缺失的指数未判定。")
            else:
                lines.append("- 无（状态无变化或均已通知）")

    if DIVIDEND_INDICES.keys() & (payload.get("drawdown") or {}).keys():
        lines.append(_INDEX_FOOTER)
        lines.append("以下出处适用于银行、长江电力、持仓阶梯与稀缺价值。")
    lines.append(_FOOTER)
    return "\n".join(lines)
