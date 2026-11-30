"""按署名老师覆盖、同名产业资料和提及日期生成行业关注榜。"""
from __future__ import annotations

import json
import math
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo


CONFIDENCE_LABEL_MAP = {"高": 0.9, "中": 0.5, "低": 0.3}


@dataclass(frozen=True)
class MarketView:
    note_id: int
    date: str
    teacher: str | None
    text: str


@dataclass(frozen=True)
class Catalyst:
    record_id: int
    date: str
    sector_name: str
    content: str
    confidence: str | None
    source: str | None


@dataclass(frozen=True)
class SectorHeat:
    sector_name: str
    mentions: int
    teacher_count: int
    previous_teachers: int
    latest_date: str
    age_days: int
    catalyst: Catalyst | None
    example_notes: tuple[tuple[str, int], ...] = ()

    @property
    def priority(self) -> tuple[int, bool, int]:
        # 同人数才比日期，总天数排序等价于按每位老师最近一次提及的平均年龄排序。
        return self.teacher_count, self.catalyst is not None, -self.age_days


@dataclass(frozen=True)
class AggregateResult:
    market_views: list[MarketView]
    sectors: list[SectorHeat]
    catalysts: list[Catalyst]
    window_start: str
    window_end: str
    lookback_days: int
    previous_start: str
    previous_end: str
    note_count: int
    teacher_count: int
    previous_teacher_count: int
    cutoff_ties: int
    incomplete_tags: int
    previous_incomplete_tags: int


@dataclass
class _Mentions:
    latest_date: str
    count: int = 0
    teacher_latest: dict[str, tuple[str, int]] = field(default_factory=dict)


def _sector_names(raw: str | None) -> tuple[set[str], bool]:
    """返回可用板块名与是否有标签无法解析，兼容旧笔记的 {name, view}。"""
    if raw is None or raw == "":
        return set(), False
    try:
        items = json.loads(raw)
    except (ValueError, TypeError):
        return set(), True
    if not isinstance(items, list):
        return set(), True
    names = set()
    incomplete = False
    for item in items:
        name = item.get("name") if isinstance(item, dict) else item
        if isinstance(name, str) and name.strip():
            names.add(name.strip())
        else:
            incomplete = True
    return names, incomplete


def _confidence(value: str | None) -> float:
    if value in CONFIDENCE_LABEL_MAP:
        return CONFIDENCE_LABEL_MAP[value]
    try:
        number = float(value)
    except (TypeError, ValueError):
        return -1.0
    return number if math.isfinite(number) else -1.0


def _industry_records(conn: sqlite3.Connection, start: str, end: str) -> list[Catalyst]:
    records = []
    for row in conn.execute(
        "SELECT id, date, sector_name, content, confidence, source FROM industry_info "
        "WHERE date BETWEEN ? AND ?", (start, end),
    ):
        name = (row["sector_name"] or "").strip()
        content = (row["content"] or "").strip()
        if name and content:
            source = (row["source"] or "").strip()
            if source in {"-", "—", "无", "未知", "不详", "未注明", "待核", "暂无"}:
                source = ""
            records.append(Catalyst(record_id=row["id"], date=row["date"], sector_name=name,
                                    content=content, confidence=row["confidence"], source=source or None))
    return sorted(records, key=lambda c: (_confidence(c.confidence), c.date, c.record_id), reverse=True)


def aggregate(conn: sqlite3.Connection, *, lookback_days: int, top_k: int,
              report_date: date | None = None) -> AggregateResult:
    """按资料标注日期取含报告日在内的 N 个上海自然日，对照紧邻的前 N 日。"""
    if lookback_days < 1 or top_k < 1:
        raise ValueError("回溯天数和展示行业数均须大于零")
    end = report_date or datetime.now(ZoneInfo("Asia/Shanghai")).date()
    start = end - timedelta(days=lookback_days - 1)
    start_iso = start.isoformat()
    previous_start = (start - timedelta(days=lookback_days)).isoformat()
    previous_end = (start - timedelta(days=1)).isoformat()

    records = _industry_records(conn, start_iso, end.isoformat())
    sourced: dict[str, Catalyst] = {}
    for record in records:
        if record.source:
            sourced.setdefault(record.sector_name, record)

    heat: dict[str, _Mentions] = {}
    previous: dict[str, set[str]] = defaultdict(set)
    current_authors: set[str] = set()
    previous_authors: set[str] = set()
    market_views: list[MarketView] = []
    seen_views: set[str] = set()
    note_count = 0
    incomplete_tags = 0
    previous_incomplete_tags = 0
    for row in conn.execute(
        "SELECT n.id, n.date, t.name AS teacher, n.sectors, n.core_view FROM teacher_notes n "
        "LEFT JOIN teachers t ON t.id = n.teacher_id WHERE n.date BETWEEN ? AND ? "
        "ORDER BY n.date DESC, n.id DESC", (previous_start, end.isoformat()),
    ):
        day = row["date"]
        teacher = (row["teacher"] or "").strip() or None
        names, incomplete = _sector_names(row["sectors"])
        if day < start_iso:
            previous_incomplete_tags += incomplete
            if names and teacher:
                previous_authors.add(teacher)
                for name in names:
                    previous[name].add(teacher)
            continue

        note_count += 1
        incomplete_tags += incomplete
        view = (row["core_view"] or "").strip()
        if view and view not in seen_views:
            seen_views.add(view)
            market_views.append(MarketView(row["id"], day, teacher, view))
        if names and teacher:
            current_authors.add(teacher)
        for name in names:
            if name not in heat:
                heat[name] = _Mentions(latest_date=day)
            counts = heat[name]
            counts.count += 1
            if teacher:
                counts.teacher_latest.setdefault(teacher, (day, row["id"]))

    ranked = []
    # 名字只确定完全同档时的展示顺序；cutoff_ties 保留展示上限处的并列情况。
    for name, counts in sorted(heat.items()):
        latest_dates = [day for day, _ in counts.teacher_latest.values()] or [counts.latest_date]
        age_days = sum((end - date.fromisoformat(day)).days for day in latest_dates)
        ranked.append(SectorHeat(
            sector_name=name, mentions=counts.count, teacher_count=len(counts.teacher_latest),
            previous_teachers=len(previous.get(name, ())), latest_date=counts.latest_date,
            age_days=age_days, catalyst=sourced.get(name),
            example_notes=tuple((teacher, note_id) for teacher, (_, note_id)
                                in list(counts.teacher_latest.items())[:2]),
        ))
    ranked.sort(key=lambda sector: sector.priority, reverse=True)
    shown = ranked[:top_k]
    cutoff_ties = sum(s.priority == shown[-1].priority for s in ranked[top_k:]) if shown else 0
    return AggregateResult(
        market_views=market_views, sectors=shown, catalysts=records, window_start=start_iso,
        window_end=end.isoformat(), lookback_days=lookback_days, previous_start=previous_start,
        previous_end=previous_end, note_count=note_count, teacher_count=len(current_authors),
        previous_teacher_count=len(previous_authors), cutoff_ties=cutoff_ties,
        incomplete_tags=incomplete_tags, previous_incomplete_tags=previous_incomplete_tags,
    )
