#!/usr/bin/env python3
"""将已确认归档的短线复盘关键时间锚幂等同步至本人私有 Google Calendar。

仅在用户明确回复「确认录入」（或完成 amend 修订）且通过本地归档构建后执行。
默认优先匹配同名本人私有副日历「A股交易锚」；若尚未创建则安全回退至本人主日历 `primary`
（硬拦截 `Family` 等共享日历，绝不添加任何受邀人）。

同步范围（严格零账本金额、零持仓股数、零原始账户 ID，全用 `+08:00` 北京时间）：
  1) 盘前 09:10 Notion 盯盘快捷入口（颜色 9 钴蓝，仅针对 >= from_date 的次开放日）
  2) 未来 7 日高优宏观/催化事件（颜色 11 番茄红，从「未来 7 日核心事件」表提取加粗高优项）
  3) 重点监控出监时间点（颜色 6 橘色，读取开盘啦 market-alerts.csv 监管期证券）
  4) 停牌标的重组/公告最晚披露截止日（颜色 6 橘色全天日程，仅写公告与技术失效锚）

运行入口（仓库根目录）：
  scripts/project-python .agents/skills/review-and-plan/scripts/sync_review_gcalendar.py \
    --date YYYY-MM-DD [--from-date YYYY-MM-DD] --input-by USER [--dry-run]
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[4]
REVIEW_ROOT = REPO_ROOT / "data" / "handwritten-review"
KAIPANLA_ROOT = REPO_ROOT / "data" / "reports" / "kaipanla-daily"

TZ_SHANGHAI = timezone(timedelta(hours=8))

DEFAULT_CALENDAR_NAME = "A股交易锚"
DEFAULT_NOTION_URL = "https://app.notion.com/p/43bb3083d66181a09b1eca1b7f9a260f"

COLOR_PREMARKET = "9"  # Blueberry / Cobalt Blue
COLOR_MACRO = "11"  # Tomato Red
COLOR_REGULATORY = "6"  # Tangerine Orange

ANCHOR_TAG_RE = re.compile(r"\[ts-anchor:([A-Za-z0-9_.-]+)\]")
OBS_DATE_RE = re.compile(r"观察日期[：:]\s*\*\*(\d{4}-\d{2}-\d{2})")
MD_DATE_RE = re.compile(r"(?:(\d{4})-)?(\d{2})-(\d{2})")
TIME_HHMM_RE = re.compile(r"\b([01]\d|2[0-3]):([0-5]\d)\b")
BOLD_RE = re.compile(r"\*\*([^*]+?)\*\*")
LINK_LINE_RE = re.compile(r"https://(?:www\.)?google\.com/calendar/\S+")

SENSITIVE_PATTERNS: list[tuple[str, str]] = [
    (r"\bfundKey\b|\brzrqFundKey\b|\bmanualId\b|\bcustId\b", "不得暴露 TZZB 原始账户参数字段"),
    (r"资金账号\s*[:：]?\s*\d{6,}", "不得暴露原始证券账户标识"),
    (r"同花顺投资账本", "日历提醒不得包含实盘账本来源明细"),
    (r"账户总资产|可用现金\s*\d|期末在持", "日历提醒不得包含账户资产或持仓明细"),
    (r"持\s*\d+\s*股|成本\s*\d+(?:\.\d+)?|占总资产|累盈|市值\s*[\d,]+", "日历提醒不得包含持仓股数、成本或仓位金额"),
]


@dataclass
class PlannedEvent:
    anchor_key: str
    category: str
    summary: str
    description: str
    color_id: str
    all_day: bool
    start: str  # RFC3339 (+08:00) for timed, YYYY-MM-DD for all-day
    end: str  # RFC3339 (+08:00) for timed, exclusive YYYY-MM-DD for all-day

    @property
    def start_date(self) -> date:
        return date.fromisoformat(self.start[:10])

    @property
    def end_date(self) -> date:
        return date.fromisoformat(self.end[:10])


def _clean_plain(text: str) -> str:
    s = re.sub(r"<br\s*/?>", " · ", text)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = s.replace("**", "")
    return re.sub(r"\s+", " ", s).strip()


def _check_privacy(event: PlannedEvent) -> None:
    payload = f"{event.summary}\n{event.description}"
    for idx, line in enumerate(payload.splitlines(), 1):
        for pat, desc in SENSITIVE_PATTERNS:
            if re.search(pat, line):
                raise RuntimeError(
                    f"隐私门禁硬拦截：日程 {event.anchor_key} L{idx} {desc}（命中内容={line[:80]}）"
                )


def _run_cli(binary: str, args: list[str], *, max_retries: int = 3) -> str:
    cmd = [binary, *args]
    delay = 4.0
    last_err = ""
    for attempt in range(max_retries + 1):
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode == 0:
            return proc.stdout
        combined = f"{proc.stdout}\n{proc.stderr}"
        last_err = combined.strip()
        is_rate_limit = any(
            k in combined
            for k in ("RATE_LIMIT_EXCEEDED", "rateLimitExceeded", "Error 429", "Quota exceeded", "403")
        )
        if is_rate_limit and attempt < max_retries:
            print(
                f"[{binary}] 触发速率限制，{delay:.0f}s 后第 {attempt + 1}/{max_retries} 次重试...",
                file=sys.stderr,
            )
            time.sleep(delay)
            delay *= 2
            continue
        break
    raise RuntimeError(f"{binary} 命令失败 ({' '.join(cmd)}): {last_err}")


def _parse_json_output(raw: str, context: str) -> Any:
    text = raw.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"解析 {context} JSON 失败: {exc}; 原始输出={text[:300]}") from exc


def _is_forbidden_calendar(cal: dict[str, Any]) -> bool:
    cal_id = str(cal.get("id", "")).lower()
    summary = str(cal.get("summary", "")).lower()
    if "family" in cal_id or summary == "family" or "group.calendar.google.com" in cal_id and "family" in summary:
        return True
    if str(cal.get("accessRole", "")).lower() != "owner":
        return True
    return False


def _resolve_target_calendar(
    *,
    preferred_name: str,
    explicit_cal_id: str | None,
    max_retries: int,
) -> dict[str, Any]:
    raw = _run_cli("gcalendar", ["readonly", "calendars", "--json"], max_retries=max_retries)
    calendars = _parse_json_output(raw, "calendars") or []
    if not isinstance(calendars, list) or not calendars:
        raise RuntimeError("未查询到任何 Google Calendar，请先确认 gcalendar 插件已登录授权")

    if explicit_cal_id:
        for cal in calendars:
            if not isinstance(cal, dict):
                continue
            if cal.get("id") == explicit_cal_id or (explicit_cal_id == "primary" and cal.get("primary")):
                if _is_forbidden_calendar(cal):
                    raise RuntimeError(
                        f"隐私红线硬拦截：禁止写入非本人或共享家庭日历 ({cal.get('summary')} / {cal.get('id')})"
                    )
                return cal
        raise RuntimeError(f"未找到指定日历 ID: {explicit_cal_id}")

    # 优先匹配专属私有副日历（如「A股交易锚」）
    for cal in calendars:
        if not isinstance(cal, dict):
            continue
        if str(cal.get("summary", "")).strip() == preferred_name.strip() and not _is_forbidden_calendar(cal):
            return cal

    # 安全回退至本人主日历 primary
    for cal in calendars:
        if not isinstance(cal, dict):
            continue
        if cal.get("primary") is True and not _is_forbidden_calendar(cal):
            return cal

    raise RuntimeError("未找到可安全写入的本人私有日历（已拦截所有共享/非 owner 日历）")


def _extract_section_between(lines: list[str], start_pat: str, end_pats: list[str]) -> list[str]:
    start_idx = -1
    for i, line in enumerate(lines):
        if re.match(start_pat, line.strip()):
            start_idx = i
            break
    if start_idx < 0:
        return []
    end_idx = len(lines)
    for j in range(start_idx + 1, len(lines)):
        s = lines[j].strip()
        if any(re.match(ep, s) for ep in end_pats):
            end_idx = j
            break
    return lines[start_idx:end_idx]


def _parse_md_table(lines: list[str]) -> list[list[str]]:
    rows: list[list[str]] = []
    seen_sep = False
    for raw in lines:
        s = raw.strip()
        if not (s.startswith("|") and s.endswith("|")):
            if rows:
                break
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
            seen_sep = True
            continue
        if not seen_sep:
            continue
        rows.append(cells)
    return rows


def _resolve_md_date(token: str, fact_date: date) -> date | None:
    m = MD_DATE_RE.search(token)
    if not m:
        return None
    yr_s, mo_s, dy_s = m.group(1), m.group(2), m.group(3)
    mo, dy = int(mo_s), int(dy_s)
    if yr_s:
        yr = int(yr_s)
    else:
        yr = fact_date.year
        # 处理 12 月末跨年到次年 1 月的事件日期
        if fact_date.month >= 11 and mo <= 2:
            yr += 1
        elif fact_date.month <= 2 and mo >= 11:
            yr -= 1
    try:
        return date(yr, mo, dy)
    except ValueError:
        return None


def _fmt_dt_sh(d: date, hh: int, mm: int) -> str:
    dt = datetime(d.year, d.month, d.day, hh, mm, 0, tzinfo=TZ_SHANGHAI)
    return dt.isoformat()


def _build_premarket_event(
    *,
    lines: list[str],
    fact_date: date,
    from_date: date,
    notion_url: str,
) -> list[PlannedEvent]:
    text = "\n".join(lines)
    m = OBS_DATE_RE.search(text)
    if not m:
        return []
    obs_date = date.fromisoformat(m.group(1))
    if obs_date < from_date:
        return []

    # 提取重点 5 股名称与锚价
    stock_sec = _extract_section_between(lines, r"^####\s*重点\s*\d+\s*股", [r"^####\s+", r"^##\s+"])
    stock_rows = _parse_md_table(stock_sec)
    stock_briefs: list[str] = []
    for row in stock_rows[:5]:
        if len(row) < 2:
            continue
        name_cell = _clean_plain(row[0])
        name_cell = re.sub(r"^H\d+-\d+\s*", "", name_cell).strip()
        anchor_m = re.search(r"锚\s*([\d.]+)", _clean_plain(row[1]))
        anchor = anchor_m.group(1) if anchor_m else ""
        stock_briefs.append(f"{name_cell}({anchor})" if anchor else name_cell)

    # 提取唯一涨停必触线/红线警报
    alert_line = ""
    for line in lines:
        if "触线警报" in line or "涨停必触线" in line:
            alert_line = _clean_plain(re.sub(r"^\s*[-*]\s*", "", line))
            break

    desc_parts = [
        f"📱 Notion 手机盯盘卡：{notion_url}",
        f"来源复盘事实日：{fact_date.isoformat()}",
    ]
    if alert_line:
        desc_parts.append(f"🚨 红线警报：{alert_line}")
    if stock_briefs:
        desc_parts.append("⭐ 重点盯盘：" + " / ".join(stock_briefs))
    anchor_key = f"premarket-{obs_date.isoformat()}"
    desc_parts.append(f"[ts-anchor:{anchor_key}]")

    return [
        PlannedEvent(
            anchor_key=anchor_key,
            category="premarket_shortcut",
            summary=f"🎯 09:10 盘前盯盘锚｜{obs_date.isoformat()}（Notion 速查）",
            description="\n".join(desc_parts),
            color_id=COLOR_PREMARKET,
            all_day=False,
            start=_fmt_dt_sh(obs_date, 9, 10),
            end=_fmt_dt_sh(obs_date, 9, 20),
        )
    ]


def _pick_macro_start_hm(col1: str, col2: str, bold_items: list[str]) -> tuple[int, int]:
    # 1) 优先取加粗高优项自身携带的最早非 00:00 北京时间
    bold_times: list[tuple[int, int]] = []
    for b in bold_items:
        for h_s, m_s in TIME_HHMM_RE.findall(b):
            hm = (int(h_s), int(m_s))
            if hm != (0, 0):
                bold_times.append(hm)
    if bold_times:
        return min(bold_times)

    # 2) 按分号段位对齐 col1 中的时间序列（例如 06:00 / 12:02 对应第 1/2 段）
    col1_times = [(int(h_s), int(m_s)) for h_s, m_s in TIME_HHMM_RE.findall(col1)]
    segments = [seg.strip() for seg in re.split(r"[；;]", col2) if seg.strip()]
    aligned_times: list[tuple[int, int]] = []
    for idx, seg in enumerate(segments):
        if "**" in seg and idx < len(col1_times) and col1_times[idx] != (0, 0):
            aligned_times.append(col1_times[idx])
    if aligned_times:
        return min(aligned_times)

    # 3) 回退取 col1 最早非 00:00 时间，否则默认 09:00
    non_zero = [hm for hm in col1_times if hm != (0, 0)]
    return min(non_zero) if non_zero else (9, 0)


def _build_macro_events(
    *,
    lines: list[str],
    fact_date: date,
    from_date: date,
    notion_url: str,
    include_all: bool,
) -> list[PlannedEvent]:
    sec = _extract_section_between(lines, r"^####\s*未来\s*\d+\s*日核心事件", [r"^####\s+", r"^##\s+", r"^---$"])
    rows = _parse_md_table(sec)
    events: list[PlannedEvent] = []
    seen_dates: set[date] = set()

    for row in rows:
        if len(row) < 2:
            continue
        col1, col2 = row[0], row[1]
        col3 = row[2] if len(row) >= 3 else ""
        ev_date = _resolve_md_date(col1, fact_date)
        if ev_date is None or ev_date < from_date or ev_date in seen_dates:
            continue

        bold_items = [_clean_plain(b) for b in BOLD_RE.findall(col2) if _clean_plain(b)]
        if not bold_items and not include_all:
            # 无加粗高优标记（如周末普通行业会议）默认跳过，避免日历噪音
            continue

        hh, mm = _pick_macro_start_hm(col1, col2, bold_items)
        start_dt = datetime(ev_date.year, ev_date.month, ev_date.day, hh, mm, 0, tzinfo=TZ_SHANGHAI)
        end_dt = start_dt + timedelta(minutes=30)

        # 组装精炼中文标题（去除冗余前缀时间，按优先级排前面）
        if bold_items:
            # 若某条带主时间则放前，保持可读性
            timed_first = sorted(bold_items, key=lambda x: (0 if TIME_HHMM_RE.search(x) else 1))
            stripped_items = [re.sub(r"^\d{2}:\d{2}\s*", "", item).strip() for item in timed_first]
            core_title = " ＋ ".join(stripped_items[:2])
            if len(stripped_items) > 2:
                core_title += f" 等{len(stripped_items)}项"
        else:
            core_title = _clean_plain(col2)[:50]

        if len(core_title) > 68:
            core_title = core_title[:67].rstrip("；;，, ") + "…"

        anchor_key = f"macro-{ev_date.isoformat()}"
        desc_lines = [
            f"📌 核心事件[事实]：{_clean_plain(col2)}",
        ]
        if col3:
            desc_lines.append(f"🧭 映射判断[判断]：{_clean_plain(col3)}")
        desc_lines.extend(
            [
                f"时间参考（北京时间）：{_clean_plain(col1)}",
                f"来源复盘事实日：{fact_date.isoformat()}",
                f"📱 手机盯盘卡：{notion_url}",
                f"[ts-anchor:{anchor_key}]",
            ]
        )

        events.append(
            PlannedEvent(
                anchor_key=anchor_key,
                category="macro_catalyst",
                summary=f"🔴 {core_title}",
                description="\n".join(desc_lines),
                color_id=COLOR_MACRO,
                all_day=False,
                start=start_dt.isoformat(),
                end=end_dt.isoformat(),
            )
        )
        seen_dates.add(ev_date)

    return events


def _build_monitoring_exit_events(
    *,
    fact_date: date,
    from_date: date,
    notion_url: str,
) -> list[PlannedEvent]:
    csv_path = KAIPANLA_ROOT / fact_date.isoformat() / "market-alerts.csv"
    if not csv_path.exists():
        return []

    events: list[PlannedEvent] = []
    seen_keys: set[str] = set()

    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if (row.get("section") or "").strip() != "监管期证券":
                continue
            name = (row.get("name") or "").strip()
            code = (row.get("code") or "").strip()
            status = (row.get("status") or "").strip()
            m_start = (row.get("monitor_start") or "").strip()
            m_end = (row.get("monitor_end") or "").strip()
            if not (name and code and m_end):
                continue

            m = re.match(r"^(\d{4}-\d{2}-\d{2})\s+(\d{2}):(\d{2})$", m_end)
            if not m:
                continue
            exit_date = date.fromisoformat(m.group(1))
            if exit_date < from_date:
                continue
            exit_hh, exit_mm = int(m.group(2)), int(m.group(3))
            exit_dt = datetime(exit_date.year, exit_date.month, exit_date.day, exit_hh, exit_mm, 0, tzinfo=TZ_SHANGHAI)
            start_dt = exit_dt - timedelta(minutes=5)
            end_dt = exit_dt + timedelta(minutes=10)

            anchor_key = f"exit-{code}-{exit_date.isoformat()}"
            if anchor_key in seen_keys:
                continue
            seen_keys.add(anchor_key)

            desc_lines = [
                f"标的：{name}（{code}）",
                f"重点监控区间：{m_start or '待核'} 至 {m_end} 北京时间（采集状态：{status or '监管期'}）",
                "盘面观察：临近出监留意尾盘资金抢跑与次开放日出监正反馈成色",
                f"来源事实日：{fact_date.isoformat()}",
                f"📱 手机盯盘卡：{notion_url}",
                f"[ts-anchor:{anchor_key}]",
            ]
            events.append(
                PlannedEvent(
                    anchor_key=anchor_key,
                    category="monitoring_exit",
                    summary=f"🔓 {name}（{code}）{exit_hh:02d}:{exit_mm:02d} 结束重点监控出监",
                    description="\n".join(desc_lines),
                    color_id=COLOR_REGULATORY,
                    all_day=False,
                    start=start_dt.isoformat(),
                    end=end_dt.isoformat(),
                )
            )

    return events


def _build_suspension_deadline_events(
    *,
    lines: list[str],
    fact_date: date,
    from_date: date,
    notion_url: str,
) -> list[PlannedEvent]:
    events: list[PlannedEvent] = []
    seen_keys: set[str] = set()

    # 提取失效锚参考（不含任何持仓股数、成本、金额或仓位）
    invalidation_by_code: dict[str, str] = {}
    for line in lines:
        code_m = re.search(r"(\d{6})\.(?:SZ|SH|BJ)", line)
        if not code_m:
            continue
        code6 = code_m.group(1)
        inv_m = re.search(r"(跌破\s*\d+\s*日均线（[\d.]+\s*元）|跌破\s*[\d.]+\s*元)", _clean_plain(line))
        if inv_m and code6 not in invalidation_by_code:
            invalidation_by_code[code6] = inv_m.group(1)

    pattern = re.compile(
        r"停牌[^。\n]*?\*\*([^*`]+?)\s*`(\d{6})\.(?:SZ|SH|BJ)`\*\*[^。\n]*?不晚于\s*\*\*(\d{4}-\d{2}-\d{2}|(?:\d{2}-\d{2}))"
    )
    alt_pattern = re.compile(
        r"\*\*([^*|]+?)\*\*\s*`(\d{6})\.(?:SZ|SH|BJ)`[^|\n]*停牌[^|\n]*?不晚于\s*(\d{4}-\d{2}-\d{2}|\d{2}-\d{2})\s*披露"
    )

    for line in lines:
        m = pattern.search(line) or alt_pattern.search(line)
        if not m:
            continue
        name = _clean_plain(m.group(1))
        code6 = m.group(2)
        deadline_date = _resolve_md_date(m.group(3), fact_date)
        if deadline_date is None or deadline_date < from_date:
            continue

        anchor_key = f"suspend-{code6}-{deadline_date.isoformat()}"
        if anchor_key in seen_keys:
            continue
        seen_keys.add(anchor_key)

        inv_anchor = invalidation_by_code.get(code6, "复牌按既有技术失效锚严格执行")
        end_exclusive = (deadline_date + timedelta(days=1)).isoformat()

        desc_lines = [
            f"标的：{name}（{code6}）",
            f"事项：筹划重大资产重组停牌，预案不晚于 {deadline_date.isoformat()} 披露",
            f"技术失效锚：关注盘前/晚间复牌公告，复牌沿用 {inv_anchor}",
            "隐私边界：本提醒仅含公告时间与技术锚，不含任何持仓股数、成本与仓位金额",
            f"来源复盘事实日：{fact_date.isoformat()}",
            f"📱 手机盯盘卡：{notion_url}",
            f"[ts-anchor:{anchor_key}]",
        ]
        events.append(
            PlannedEvent(
                anchor_key=anchor_key,
                category="suspension_deadline",
                summary=f"📌 {name}（{code6}）重大资产重组预案最晚披露截止日",
                description="\n".join(desc_lines),
                color_id=COLOR_REGULATORY,
                all_day=True,
                start=deadline_date.isoformat(),
                end=end_exclusive,
            )
        )

    return events


def _list_existing_anchor_events(
    *,
    cal_id: str,
    window_start: date,
    window_end: date,
    max_retries: int,
) -> dict[str, dict[str, Any]]:
    start_rfc = _fmt_dt_sh(window_start - timedelta(days=1), 0, 0)
    end_rfc = _fmt_dt_sh(window_end + timedelta(days=2), 23, 59)
    raw = _run_cli(
        "gcalendar",
        [
            "readonly",
            "events",
            "--cal",
            cal_id,
            "--start",
            start_rfc,
            "--end",
            end_rfc,
            "--max",
            "250",
            "--json",
        ],
        max_retries=max_retries,
    )
    items = _parse_json_output(raw, "events") or []
    by_key: dict[str, dict[str, Any]] = {}
    for ev in items:
        if not isinstance(ev, dict):
            continue
        desc = str(ev.get("description") or "")
        m = ANCHOR_TAG_RE.search(desc)
        if m:
            by_key[m.group(1)] = ev
    return by_key


def _parse_rfc3339_utc(value: str) -> datetime | None:
    if not value:
        return None
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(s).astimezone(timezone.utc)
    except ValueError:
        return None


def _event_matches(existing: dict[str, Any], planned: PlannedEvent) -> tuple[bool, bool]:
    """返回 (完全一致, 起止时间一致)。"""
    ex_start = existing.get("start") or {}
    ex_end = existing.get("end") or {}
    if planned.all_day:
        time_same = ex_start.get("date") == planned.start and ex_end.get("date") == planned.end
    else:
        t1_a = _parse_rfc3339_utc(str(ex_start.get("dateTime") or ""))
        t1_b = _parse_rfc3339_utc(planned.start)
        t2_a = _parse_rfc3339_utc(str(ex_end.get("dateTime") or ""))
        t2_b = _parse_rfc3339_utc(planned.end)
        time_same = (t1_a is not None and t1_a == t1_b) and (t2_a is not None and t2_a == t2_b)

    fields_same = (
        str(existing.get("summary") or "") == planned.summary
        and str(existing.get("description") or "") == planned.description
        and str(existing.get("colorId") or "") == planned.color_id
        and str(existing.get("visibility") or "default") == "private"
        and str(existing.get("transparency") or "opaque") == "transparent"
    )
    return (time_same and fields_same), time_same


def _extract_event_receipt(raw: str, fallback_id: str = "") -> tuple[str, str]:
    text = raw.strip()
    if text.startswith("{"):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                ev_id = str(obj.get("id") or fallback_id)
                link = str(obj.get("htmlLink") or "")
                return ev_id, link
        except json.JSONDecodeError:
            pass
    m_link = LINK_LINE_RE.search(text)
    return fallback_id, (m_link.group(0) if m_link else "")


def _sync_one_event(
    *,
    cal_id: str,
    planned: PlannedEvent,
    existing: dict[str, Any] | None,
    dry_run: bool,
    max_retries: int,
) -> dict[str, Any]:
    _check_privacy(planned)

    if existing is not None:
        ev_id = str(existing.get("id") or "")
        link = str(existing.get("htmlLink") or "")
        all_same, time_same = _event_matches(existing, planned)
        if all_same:
            return {
                "anchor_key": planned.anchor_key,
                "category": planned.category,
                "summary": planned.summary,
                "start": planned.start,
                "end": planned.end,
                "all_day": planned.all_day,
                "color_id": planned.color_id,
                "action": "dry_run_unchanged" if dry_run else "unchanged",
                "event_id": ev_id or None,
                "web_url": link or None,
            }

        action = "update"
        if not dry_run:
            args = [
                "mutate",
                "update",
                ev_id,
                "--cal",
                cal_id,
                "--summary",
                planned.summary,
                "--description",
                planned.description,
                "--color",
                planned.color_id,
                "--visibility",
                "private",
                "--transparency",
                "transparent",
                "--send-updates",
                "none",
                "--json",
            ]
            if not (planned.all_day and time_same):
                args.extend(["--start", planned.start, "--end", planned.end])
            raw = _run_cli("gcalendar", args, max_retries=max_retries)
            ev_id, new_link = _extract_event_receipt(raw, fallback_id=ev_id)
            link = new_link or link
    else:
        ev_id = ""
        link = ""
        action = "create"
        if not dry_run:
            args = [
                "mutate",
                "create",
                "--cal",
                cal_id,
                "--summary",
                planned.summary,
                "--description",
                planned.description,
                "--start",
                planned.start,
                "--end",
                planned.end,
                "--color",
                planned.color_id,
                "--visibility",
                "private",
                "--transparency",
                "transparent",
                "--send-updates",
                "none",
                "--json",
            ]
            if planned.all_day:
                args.append("--all-day")
            raw = _run_cli("gcalendar", args, max_retries=max_retries)
            ev_id, link = _extract_event_receipt(raw)

    return {
        "anchor_key": planned.anchor_key,
        "category": planned.category,
        "summary": planned.summary,
        "start": planned.start,
        "end": planned.end,
        "all_day": planned.all_day,
        "color_id": planned.color_id,
        "action": f"dry_run_{action}" if dry_run else action,
        "event_id": ev_id or None,
        "web_url": link or None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="将已确认短线复盘关键时间锚幂等同步至私有 Google Calendar")
    parser.add_argument("--date", required=True, help="已归档复盘事实日 YYYY-MM-DD")
    parser.add_argument(
        "--from-date",
        default="",
        help="起始过滤日期 YYYY-MM-DD（跳过早于该日的历史事件；默认取上海时间今日）",
    )
    parser.add_argument("--notion-url", default=DEFAULT_NOTION_URL, help="Notion 手机盯盘卡链接")
    parser.add_argument("--calendar-name", default=DEFAULT_CALENDAR_NAME, help="优先匹配的私有副日历名称")
    parser.add_argument("--cal-id", default="", help="显式指定目标日历 ID（仍强核私有与非家庭日历）")
    parser.add_argument("--include-all-events", action="store_true", help="包含未加粗的普通未来事件行")
    parser.add_argument("--input-by", required=True, help="触发请求者标识（如 USER）")
    parser.add_argument("--dry-run", action="store_true", help="仅预演，不执行远端创建或更新")
    parser.add_argument("--max-retries", type=int, default=3, help="触发限流时的最大重试次数")
    args = parser.parse_args()

    fact_date = date.fromisoformat(args.date)
    from_date = (
        date.fromisoformat(args.from_date)
        if args.from_date
        else datetime.now(TZ_SHANGHAI).date()
    )

    supp_path = REVIEW_ROOT / fact_date.isoformat() / "supplement.md"
    if not supp_path.exists():
        raise FileNotFoundError(f"未找到本地已归档复盘定稿：{supp_path}（请先确认录入并完成 handwritten_review.py import）")

    lines = supp_path.read_text(encoding="utf-8").splitlines()

    planned: list[PlannedEvent] = []
    planned.extend(
        _build_premarket_event(
            lines=lines,
            fact_date=fact_date,
            from_date=from_date,
            notion_url=args.notion_url,
        )
    )
    planned.extend(
        _build_macro_events(
            lines=lines,
            fact_date=fact_date,
            from_date=from_date,
            notion_url=args.notion_url,
            include_all=args.include_all_events,
        )
    )
    planned.extend(
        _build_monitoring_exit_events(
            fact_date=fact_date,
            from_date=from_date,
            notion_url=args.notion_url,
        )
    )
    planned.extend(
        _build_suspension_deadline_events(
            lines=lines,
            fact_date=fact_date,
            from_date=from_date,
            notion_url=args.notion_url,
        )
    )

    # 统一按日期时间排序并先跑隐私硬拦截
    planned.sort(key=lambda e: (e.start, e.anchor_key))
    for ev in planned:
        _check_privacy(ev)

    cal = _resolve_target_calendar(
        preferred_name=args.calendar_name,
        explicit_cal_id=args.cal_id or None,
        max_retries=args.max_retries,
    )
    cal_id = "primary" if cal.get("primary") else str(cal["id"])

    existing_by_key: dict[str, dict[str, Any]] = {}
    if planned:
        min_d = min(e.start_date for e in planned)
        max_d = max(e.end_date for e in planned)
        existing_by_key = _list_existing_anchor_events(
            cal_id=cal_id,
            window_start=min_d,
            window_end=max_d,
            max_retries=args.max_retries,
        )

    results = [
        _sync_one_event(
            cal_id=cal_id,
            planned=ev,
            existing=existing_by_key.get(ev.anchor_key),
            dry_run=args.dry_run,
            max_retries=args.max_retries,
        )
        for ev in planned
    ]

    receipt = {
        "status": "dry_run_ok" if args.dry_run else "synced",
        "fact_date": fact_date.isoformat(),
        "from_date": from_date.isoformat(),
        "input_by": args.input_by,
        "synced_at": datetime.now(TZ_SHANGHAI).isoformat(timespec="seconds"),
        "calendar": {
            "id": cal_id,
            "summary": cal.get("summary"),
            "primary": bool(cal.get("primary")),
            "time_zone": cal.get("timeZone"),
            "dedicated_calendar_detected": str(cal.get("summary") or "").strip() == args.calendar_name.strip(),
        },
        "event_count": len(results),
        "events": results,
    }
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
