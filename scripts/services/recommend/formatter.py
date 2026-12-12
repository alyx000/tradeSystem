"""行业关注榜钉钉卡片。板块排序、产业记录与老师原话均可由本地资料复核。"""
from __future__ import annotations

import logging

from .aggregator import AggregateResult, Catalyst, SectorHeat
from .market_views import Excerpt, excerpt_options, select_excerpts, short_text

logger = logging.getLogger(__name__)

# 红线关键词：LLM 输出中任一命中 → 整段 LLM 输出丢弃，降级到原始 core_view
#
# 2026-07-25 用户裁定删除「不给仓位建议」红线，故移出纯仓位档位词：满仓 / 加仓 / 空仓。
# 保留的三类仍受各自红线约束：买卖动作（买入/卖出/建仓）、价格目标（目标价/止损位）、
# 确定性断言（必涨）。**改这里前先分清动的是哪条红线**——三条红线曾长期混在这一个元组里。
REDLINE_KEYWORDS = ("买入", "卖出", "目标价", "必涨", "建仓", "止损位")


def _industry_line(record: Catalyst) -> str:
    confidence = f" · 录入置信度{record.confidence}" if record.confidence else ""
    attribution = "" if record.source else " · 来源未注明"
    return (f"{short_text(record.content, 76)}"
            f"（{record.date[5:]} 产业资料 #{record.record_id}{confidence}{attribution}）")


def _breadth_change(sector: SectorHeat, result: AggregateResult) -> str:
    if (not result.previous_teacher_count or not sector.teacher_count
            or result.incomplete_tags or result.previous_incomplete_tags):
        return ""
    current, previous = sector.teacher_count, sector.previous_teachers
    # 两期样本人数可能不同，只在人数和占比同向变化时提示方向。
    share_delta = current * result.previous_teacher_count - previous * result.teacher_count
    if previous == 0 and current >= 2:
        return " · 新见多人提及"
    if current > previous and share_delta > 0:
        return " · 提及面扩大"
    if current < previous and share_delta < 0:
        return " · 提及面收窄"
    return ""


def _date_range(start: str, end: str) -> str:
    if start == end:
        return start
    return f"{start} 至 {end[5:] if start[:4] == end[:4] else end}"


def render_daily(result: AggregateResult, commentary: str | None, *,
                 options: list[Excerpt] | None = None) -> tuple[str, str]:
    """日报和周报共享正文。模型只能选择原句编号，其自由文本不会进入卡片。"""
    if commentary:
        hit = next((word for word in REDLINE_KEYWORDS if word in commentary), None)
        if hit:
            logger.warning("模型选句命中红线关键词 '%s'，使用原始观点", hit)
            commentary = None

    title = f"行业推荐 · {result.window_end}"
    lines = [
        f"## {title}", "",
        f"{_date_range(result.window_start, result.window_end)} · "
        f"{result.lookback_days} 个自然日 · 已录入 {result.note_count} 篇笔记", "",
        "### 行业关注榜", "",
    ]
    shown_records = set()
    rank = 0
    for position, sector in enumerate(result.sectors, 1):
        if position == 1 or sector.priority != result.sectors[position - 2].priority:
            rank = position
        breadth = f"{sector.teacher_count}/{result.teacher_count} 位老师" if sector.teacher_count else "仅未署名提及"
        prior = (f" · 前期 {sector.previous_teachers}/{result.previous_teacher_count} 位"
                 if result.previous_teacher_count else "")
        change = _breadth_change(sector, result)
        lines.append(f"- **{rank}. {sector.sector_name}**　{breadth}{prior} · {sector.mentions} 篇{change}")
        if sector.catalyst:
            lines.extend(["", f"> 同名资料　{_industry_line(sector.catalyst)}", ""])
            shown_records.add(sector.catalyst.record_id)

    if result.sectors:
        if result.cutoff_ties:
            lines.extend(["", f"第 {rank} 名另有 {result.cutoff_ties} 个方向并列。"])
        first = result.sectors[0]
        if first.example_notes:
            evidence = "、".join(f"{teacher} #{note_id}" for teacher, note_id in first.example_notes)
            lines.extend(["", f"{first.sector_name}提及笔记举例　{evidence}。"])
        period = _date_range(result.previous_start, result.previous_end)
        comparison = (f"前期 {period}。" if result.previous_teacher_count
                      else f"前期 {period} 无可比署名样本。")
        lines.extend(["", f"分母为有板块标签的署名老师人数。{comparison}",
                      "按老师数排序，同数先看有来源的同名资料，再看各老师最近提及的平均日期。"])
    else:
        lines.append("本期笔记无可用板块标签。" if result.note_count else "本期未录入老师笔记。")

    if result.incomplete_tags or result.previous_incomplete_tags:
        lines.extend(["", f"标签未完整解析的笔记有本期 {result.incomplete_tags} 篇、"
                      f"前期 {result.previous_incomplete_tags} 篇。人数与篇数仅统计可解析标签。"])

    if not result.catalysts:
        lines.extend(["", "本期无可展示的产业资料。"])
    else:
        others = [c for c in result.catalysts if c.record_id not in shown_records]
        if others:
            lines.extend(["", "### 产业资料摘录", ""])
            for record in others[:2]:
                lines.append(f"- **{record.sector_name}**　{_industry_line(record)}")
            if len(others) > 2:
                lines.append(f"- 另有 {len(others) - 2} 条未展开。")

    lines.extend(["", "### 老师观点摘录", ""])
    if options is None:
        options = excerpt_options(result.market_views)
    selected = select_excerpts(options, commentary)
    for excerpt in selected:
        view = excerpt.view
        lines.append(f"- **{view.teacher or '未署名'}**　{excerpt.text}"
                     f"（{view.date[5:]} 笔记 #{view.note_id}）")
    if not selected:
        lines.append("本期未选出大盘观点。" if options else "本期暂无大盘观点录入。")
    return title, "\n".join(lines)
