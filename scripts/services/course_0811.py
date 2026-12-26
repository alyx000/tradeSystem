"""鞠磊 20240811（teacher_notes #1503）本地研究批次。正式任务和历史回放物理隔离。"""

import json
import sqlite3
from contextlib import closing, nullcontext
from datetime import date, datetime, timedelta

from db.connection import get_readonly_connection
from services import course_0811_close, course_0811_monitor
from services import course_0811_rules as rules
from services.board_break_intraday.data import archive, expected_minutes
from services.board_break_intraday.store import lock
from services.course_model_scanner import (
    DEFAULT_ARCHIVE_ROOT,
    _atomic_write_text,
    _canonical_json_sha256,
)
from utils.realtime_quote import SHANGHAI_TZ, shanghai_now

SCHEMA = "course-0811-v1"
ROOT = DEFAULT_ARCHIVE_ROOT / "0811"
CLOSE = "2015"
SLOTS = tuple(s[11:16].replace(":", "") for s in expected_minutes("2000-01-01", "15:00")[4::5])
LABELS = {"complete": "核验完成", "partial": "部分覆盖", "source_failed": "来源或基准缺失"}


def open_days(conn, day, count):
    """从事实日逆推，穿过周末或假期时也须逐自然日验 SSE。"""
    rows = conn.execute(
        "SELECT date,is_open FROM trade_calendar WHERE exchange='SSE' AND date<=? ORDER BY date DESC LIMIT ?",
        (day, count * 3 + 30),
    )
    d = date.fromisoformat(day)
    days = []
    for stamp, flag in rows:
        if stamp != d.isoformat() or flag not in (0, 1):
            raise ValueError("SSE日历不连续")
        if not flag and stamp == day:
            return []
        if flag:
            days.append(stamp)
        if len(days) == count:
            return days[::-1]
        d -= timedelta(days=1)
    raise ValueError("SSE日历不足")


def read_report(folder, day, slot, live):
    obj = json.loads((folder / day / (slot + ".json")).read_text())
    r = obj["report"]
    if (
        r["schema"] != SCHEMA
        or r["date"] != day
        or r["slot"] != slot
        or r["live"] is not live
        or r["status"] not in LABELS
        or _canonical_json_sha256(r) != obj["sha256"]
    ):
        raise ValueError("报告身份或摘要不符")
    if slot == CLOSE and r["status"] != "source_failed":
        for g in r["seeds"]:
            if g["date"] != day or len(g["top"]) != 5 or len({s["code"] for s in g["top"]}) != 5:
                raise ValueError("固定样本损坏")
    return r, obj["sha256"]


def previous(folder, day, live):
    try:
        result, sha = read_report(folder, day, CLOSE, live)
        return (result if result["status"] != "source_failed" else None), sha
    except (OSError, TypeError, ValueError, KeyError):
        return None, None


def active_groups(folder, days, live):
    """只从原始建档日读前五。缺中间批次保留有效原档，损坏时拒绝重建同一题材。"""
    active, gaps, blocked = {}, [], set()
    damaged, witnessed = set(), set()
    history = days[-rules.TRACK_DAYS : -1]
    for d in history:
        if not (folder / d / (CLOSE + ".json")).exists():
            if (folder / d / (CLOSE + ".md")).exists():
                damaged.add(d)
            elif active:
                gaps.append(d + " 缺盘后批次")
            continue
        r, sha = previous(folder, d, live)
        if not r:
            if not sha:
                damaged.add(d)
            gaps.append(d + " 盘后来源失败或验签异常")
            continue
        for g in r["seeds"]:
            if g["code"] in active:
                blocked.add(g["code"])
            active[g["code"]] = g
        # 后续批次仅用于证明缺档、阻止重排，不用副本替换建档日原件。
        for g in r["groups"]:
            if g["date"] in history and active.get(g["code"]) != g:
                blocked.add(g["code"])
                witnessed.add(g["date"])
    for code in sorted(blocked):
        active.pop(code, None)
        gaps.append(code + " 原始固定名单缺失或冲突，暂停重排")
    uncertain = sorted(damaged - witnessed)
    if uncertain:
        gaps.append("、".join(uncertain) + " 原档损坏且无后续名单可核，暂停新增建榜")
    return active, gaps, blocked, uncertain


def alerts(folder, report, live):
    """事件按交易日、代码和条件去重。缺失时槽不猜测，历史时槽只读其之前的批次。"""
    seen = set()
    day = report["date"]
    current = {r["code"]: r for r in report["items"]}
    other_sources = {}
    for slot in SLOTS:
        if slot >= report["slot"]:
            break
        if (folder / day / (slot + ".json")).exists():
            earlier, _ = read_report(folder, day, slot, live)
            if earlier.get("parent_sha256") != report["parent_sha256"]:
                raise ValueError("盘中父批次发生变化")
            seen.update(a["id"] for a in earlier.get("alerts", []))
            for old in earlier.get("items", []):
                code = old["code"]
                if code in current and old["source"] != current[code]["source"]:
                    other_sources[code] = (old, slot)
    # 只对当前五分钟内的事件提醒。午后从 13:01 起，全天累计事实仍展示在逐股明细。
    t = report["slot"]
    window = {s[11:16] for s in expected_minutes(day, t[:2] + ":" + t[2:])[-5:]}
    if t == "0935":
        window.add("09:30")
    events = []
    for r in report["items"]:
        if r["code"] in other_sources:
            old, earlier_slot = other_sources[r["code"]]
            difference = course_0811_monitor.event_differences(old, r, earlier_slot)
            if difference:
                r["source_discrepancy"] = difference
                # 来源变化后不对同一只股票的存疑时间序列生成新提醒，原始时点仍可复核。
                continue
        for signal in r["alerts"]:
            key = f"{day}/{r['code']}/{signal['key']}"
            if signal["at"] in window and key not in seen:
                seen.add(key)
                events.append(dict(id=key, code=r["code"], name=r["name"], **signal))
    return sorted(events, key=lambda a: (a["at"], a["id"]))


def _daily_lines(r):
    ladder = r["ladder"]
    hits = ladder["hits"]
    triggers = [w for w in r["waves"] if w.get("restart")]
    added = f"新增 {len(r['seeds'])} 组" if r["discovery"] != "source_failed" else "新增待核"
    lines = [
        (
            f"[事实] 沪深非ST梯量已核 {ladder['evaluated']}/{ladder['expected']} 只。"
            f"题材建档{LABELS[r['discovery']]}，{added}，跟踪 {len(r['groups'])} 组。"
        )
    ]
    if ladder["evaluated"]:
        lines.append(
            f"一阴 {sum(h['yin'] == 1 for h in hits)} 只，两阴 {sum(h['yin'] == 2 for h in hits)} 只。"
            f"期间破位 {sum(h['broken'] for h in hits)} 只。"
            f"次日观察 {sum(not h['broken'] and not h['already_crossed'] for h in hits)} 只。"
        )
    if r["waves"]:
        known = [w for w in r["waves"] if w.get("restart") is not None]
        waiting = {w["code"]: w["name"] for w in r["waves"] if w.get("watch_ma")}
        confirmed = str(len({w["code"] for w in triggers})) + " 只" if known else "待核"
        lines.append(
            f"二波已核 {len(known)}/{len(r['waves'])} 个题材席位。按股票去重，收盘符合 {confirmed}。"
        )
        if waiting:
            lines.append("回踩后待重上 MA5 · " + "、".join(f"{n} {c}" for c, n in waiting.items()))
    if triggers:
        lines.append("## [判断] 回踩后放量重上MA5")
        lines.extend(
            f"- {w['theme']} · {w['name']} {w['code']} · 量比 {w['vol_ratio']:.2f} 倍" for w in triggers
        )
    if r["feedback"]:
        valid = [b for b in r["feedback"] if not b.get("gap")]
        lines.append(f"## [事实] {r['previous']} 形态次日反馈")
        lines.append(f"已核 {len(valid)}/{len(r['feedback'])} 只。")
        if valid:
            lines.append(
                f"最高越线 {sum(b['crossed'] for b in valid)} 只，"
                f"收盘在线上 {sum(b['closed_above'] for b in valid)} 只，"
                f"第三阴失效 {sum(b['third_yin'] for b in valid)} 只。日线无法证明事件先后。"
            )
    if hits:
        lines.extend(
            [
                "## [判断] 梯量缩量",
                "| 名称与代码 | 阴线 | 首阴日 | 实体上沿 | 结构低点 | 状态 |",
                "|---|---:|---|---:|---:|---|",
            ]
        )
        for h in sorted(hits, key=lambda s: (s["broken"], s["already_crossed"], -s["yin"], s["code"])):
            label = "已破低点" if h["broken"] else "已越线" if h["already_crossed"] else "次日观察"
            lines.append(
                f"| {h['name']} {h['code']} | {h['yin']} | {h['first_yin']} | "
                f"{h['line']:.2f} | {h['floor']:.2f} | {label} |"
            )
    if r["followups"]:
        lines.append("\n越线后次日跟踪 · " + "、".join(h["name"] + " " + h["code"] for h in r["followups"]))
    for g in r["groups"]:
        lines.append(f"## {g['name']} · {g['date']} 固定前五 · 建档日涨停 {g['limit_count']} 家")
        lines.extend(
            [
                "| 名称与代码 | 建档涨幅 | 距峰值 | 调整天数 | 距144线 | 距233线 | 状态 |",
                "|---|---:|---:|---:|---:|---:|---|",
            ]
        )
        for w in (w for w in r["waves"] if w["theme_code"] == g["code"]):
            stock = g["top"][w["rank"] - 1]
            row = f"| {w['name']} {w['code']} | {stock['gain_pct']:+.2f}% | "
            if w.get("gap"):
                lines.append(row + "— | — | — | — | 待核 |")
                continue
            distances = [
                f"{w['distance_pct'][str(n)]:+.2f}%" if str(n) in w["distance_pct"] else "—"
                for n in rules.MA_WINDOWS
            ]
            label = (
                "放量重上MA5"
                if w["restart"]
                else "回踩后待重上MA5"
                if w["watch_ma"]
                else "部分待核"
                if w["restart"] is None
                else "跟踪"
            )
            peak = f"{w['drawdown_pct']:.2f}% | {w['days_since_peak']}" if w["peak_date"] else "— | —"
            lines.append(row + peak + f" | {distances[0]} | {distances[1]} | {label} |")
    lines.append(
        "\n工程参数 · 题材前十、沪深涨停≥10、上市满120日、20日涨幅前五、冻结120个开放日。"
        "建档后近10日回踩144或233线±3%，收盘深破5%或连续三日线下剔除该线，重上MA5并放量至前五日均量1.5倍。"
    )
    return lines


def _intraday_lines(r):
    names = {row["code"]: row["name"] for row in r["items"]}

    def first(event, n):
        if n < 5:
            return f"待核（{n}/5）"
        return event["at"] + " " + "、".join(names[c] for c in event["codes"]) if event else "未出现"

    count = f"已核样本 {len(r['alerts'])} 项" if r["alerts_verified"] else "待核"
    lines = [
        f"[事实] 上一开放日 {r['previous']} 名单，本槽已核 {r['evaluated']}/{r['expected']} 只。",
        f"## 本槽新提醒 · {count}",
    ]
    for alert in r["alerts"]:
        lines.append(f"- **{alert['at']} {alert['name']} {alert['code']}** · {alert['label']}")
    setups = [row for row in r["items"] if "ladder" in row]
    if setups:
        crossed = [row for row in setups if row["ladder"]["breakout"]]
        eligible = [
            row["name"] for row in crossed if any(a["key"] == "ladder-breakout" for a in row["alerts"])
        ]
        lines.append(
            f"\n[事实] 开盘以来已核梯量股 {len(setups)} 只，最高越线 {len(crossed)} 只，"
            f"越线时结构有效 {len(eligible)} 只"
            + ("（" + "、".join(eligible) + "）" if eligible else "")
            + "。"
        )
    if r["groups"]:
        lines.extend(
            [
                "## [事实] 固定前五联动",
                "| 题材 | 已核 | 上涨 | 均涨幅 | 建档第一 | 涨幅最高 | 最早放量重上MA5 | 最早触及涨停 | 触及后回落 |",
                "|---|---:|---:|---:|---|---|---|---|---|",
            ]
        )
    for g in r["groups"]:
        avg = f"{g['mean_pct']:+.2f}%" if g["coverage"] else "—"
        up = g["up"] if g["coverage"] else "—"
        best = "、".join(names[c] for c in g["strongest"]) or "待核"
        opened = "、".join(names[c] for c in g["opened"]) or ("—" if g["touch_coverage"] == 5 else "待核")
        initial = (
            f"{names[g['original_first']]} {g['original_pct']:+.2f}%"
            if g["original_pct"] is not None
            else "待核"
        )
        lines.append(
            f"| {g['name']} | {g['coverage']}/5 | {up} | {avg} | {initial} | {best} | "
            f"{first(g['first_reclaim'], g['reclaim_coverage'])} | "
            f"{first(g['first_touch'], g['touch_coverage'])} | {opened} |"
        )
    if any("ladder" in row or "followup" in row for row in r["items"]):
        lines.append("## [事实] 从开盘至本槽的梯量明细")
    for row in r["items"]:
        for name, key in (("形态", "ladder"), ("越线后跟踪", "followup")):
            if key not in row:
                continue
            v = row[key]
            extra = ""
            if key == "followup":
                level = "低于开盘" if v["below_open"] else "不低于开盘"
                extra = f"上涨 {v['red_minutes']} 分钟，下跌 {v['green_minutes']} 分钟，现价{level}。"
            lines.append(
                f"- {row['name']} {row['code']} · {name} · 截止价 {row['price']:.2f}，"
                f"上沿 {v['line']:.3f}，低点 {v['floor']:.3f}，越线 {v['breakout'] or '—'}，"
                f"破位 {v['breach'] or '—'}，上攻梯量 {v['attack'] or '—'}，"
                f"倒梯量 {v['reverse'] or '—'}。{extra}{v['order'] or ''}"
            )
    return lines


def render(report):
    slot = report["slot"]
    lines = [
        f"# 鞠磊 0811 · {report['date']} {slot[:2]}:{slot[2:]} · "
        + ("定时观察" if report["live"] else "历史回放"),
        f"**{LABELS[report['status']]}** · [判断] 仅作量价观察，缺口不计作无命中。",
    ]
    if "ladder" in report:
        lines.extend(_daily_lines(report))
    elif "items" in report:
        lines.extend(_intraday_lines(report))
    if report["gaps"]:
        lines.append("## 待核")
        lines.extend("- " + line for line in dict.fromkeys(report["gaps"]))
    lines.append("来源 · SSE 开放日历、Tushare 行情与复权、当日归档题材成分。分钟来源逐股见同名 JSON。")
    return "\n".join(lines) + "\n"


def run(day, slot, *, live, actor=None, root=ROOT, tp=None, provider_factory=None):
    now = shanghai_now()
    if slot not in (*SLOTS, CLOSE) or date.fromisoformat(day).isoformat() != day:
        raise ValueError("日期或时点不合法")
    if live:
        allowed = ("launchd", "codex_automation") if slot == CLOSE else ("launchd",)
        if day != now.date().isoformat() or actor not in allowed:
            raise ValueError("正式时点或身份不符")
    elif day >= now.date().isoformat() or actor not in (None, "USER"):
        raise ValueError("回放仅限历史日")
    target = datetime.fromisoformat(day + "T" + slot[:2] + ":" + slot[2:]).replace(tzinfo=SHANGHAI_TZ)
    if live and not target <= now < target + timedelta(minutes=45 if slot == CLOSE else 2):
        return {"status": "outside_window"}
    folder = root / ("scheduled" if live else "replay")
    path = folder / day / (slot + ".json")
    with closing(get_readonly_connection()) as conn:
        days = open_days(conn, day, rules.HISTORY if slot == CLOSE else 2)
        if not days:
            return {"status": "market_closed", "day": day}
        raw, origin = {}, None
        if slot == CLOSE:
            try:
                raw, origin = archive(conn, day)
            except (ValueError, KeyError, TypeError, sqlite3.Error):
                pass
    with lock(folder, day) if actor else nullcontext():
        if actor and path.exists():
            saved, _ = read_report(folder, day, slot, live)
            return {
                "status": "already_archived",
                "archived_status": saved["status"],
                "path": str(path.with_suffix(".md")),
            }
        parent, sha = previous(folder, days[-2], live)
        header = {
            "schema": SCHEMA,
            "date": day,
            "slot": slot,
            "live": live,
            "input_by": actor,
            "parent_sha256": sha,
            "previous": days[-2],
            "started_at": now.isoformat(),
        }
        try:
            # 先核日历、重复归档、前一开放日名单，再决定是否需要初始化行情源。
            if tp is None and provider_factory is not None and (slot == CLOSE or parent):
                tp = provider_factory()
            if slot == CLOSE:
                active, gaps, blocked, uncertain = active_groups(folder, days, live)
                data = course_0811_close.scan(tp, days, {} if uncertain else raw, active, parent, blocked)
                data["blocked_themes"] = sorted(blocked)
                data["unverified_dates"] = uncertain
                data["gaps"].extend(gaps)
                data["gaps"] = list(dict.fromkeys(data["gaps"]))
                data["origin"] = origin
                if gaps and data["status"] == "complete":
                    data["status"] = "partial"
            elif not parent:
                data = {"status": "source_failed", "gaps": [days[-2] + " 缺可验签的盘后基准，不使用其他日期"]}
            else:
                data = course_0811_monitor.monitor(
                    tp, day, slot[:2] + ":" + slot[2:], parent, live, target + timedelta(minutes=3)
                )
                try:
                    data["alerts"] = alerts(folder, {**header, **data}, live)
                    conflicts = [
                        r["source_discrepancy"] for r in data["items"] if r.get("source_discrepancy")
                    ]
                    if conflicts:
                        data["gaps"].append(
                            f"换源后 {len(conflicts)} 只事件时点不一致，逐股保留本源明细，暂停其新增提醒"
                        )
                        data["gaps"].extend(conflicts)
                        data["status"] = "partial"
                    data["alerts_verified"] = bool(data["items"]) or data["status"] == "complete"
                except (OSError, TypeError, ValueError, KeyError):
                    data["alerts"], data["alerts_verified"] = [], False
                    data["gaps"].append("早槽去重记录或前日基准摘要异常，本槽保留观察，暂停提醒")
                    if data["status"] == "complete":
                        data["status"] = "partial"
        except Exception as exc:  # noqa: BLE001 - 保留失败批次，不泄露上游原文。
            data = {"status": "source_failed", "gaps": ["来源或批次核验失败 " + type(exc).__name__]}
        report = {**header, **data, "collected_at": shanghai_now().isoformat()}
        md = render(report)
        result = {
            "status": report["status"],
            "expected": data.get("expected"),
            "evaluated": data.get("evaluated"),
            "gaps": len(data["gaps"]),
            "alerts": data.get("alerts", []),
        }
        if not actor:
            return dict(result, markdown=md)
        envelope = {"report": report, "sha256": _canonical_json_sha256(report)}
        _atomic_write_text(path.with_suffix(".md"), md)
        _atomic_write_text(path, json.dumps(envelope, ensure_ascii=False, allow_nan=False, indent=2))
        read_report(folder, day, slot, live)
        return dict(result, path=str(path.with_suffix(".md")))
