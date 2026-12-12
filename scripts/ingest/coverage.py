"""对照当前默认盘后清单、SSE 日历、最新运行及原始回包。只读，不补历史。"""
import hashlib
import json
from collections import Counter
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .registry import list_interfaces


def _payload_status(row):
    day, _, name, state, count, provider, raw, digest = row
    try:
        if hashlib.sha256(raw.encode()).hexdigest() != digest:
            return None
        data = json.loads(raw)
        if (data["biz_date"] == day and data["interface_name"] == name and data["provider"] == provider
                and isinstance(data["rows"], list) and len(data["rows"]) == count == data["summary"]["row_count"]):
            return state, count, provider
    except (KeyError, AttributeError, TypeError, ValueError):
        pass
    return None


def audit(conn, start, end, stage, name, *, now=None):
    now = now or datetime.now(ZoneInfo("Asia/Shanghai"))
    expected = [(i["stage"], i["interface_name"]) for i in list_interfaces()
                if i["enabled_by_default"] and i["stage"] in ("post_core", "post_extended")
                and (not stage or i["stage"] == stage) and (not name or i["interface_name"] == name)]
    if not expected:
        return None
    calendar = dict(conn.execute(
        "SELECT date,is_open FROM trade_calendar WHERE exchange='SSE' AND date BETWEEN ? AND ?", (start, end)))
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    due, unknown, waiting = [], [], []
    for offset in range((last-first).days+1):
        d = first + timedelta(days=offset)
        day = d.isoformat()
        if calendar.get(day) not in (0, 1):
            unknown.append(day)
        elif calendar[day]:
            if d > now.date() or (d == now.date() and now.hour < 20):
                waiting.append(day)
            else:
                due.append(day)

    runs = {}
    for row in conn.execute("""SELECT biz_date,stage,interface_name,status,row_count,target_date,provider,started_at FROM ingest_runs
            WHERE biz_date BETWEEN ? AND ? ORDER BY started_at,rowid""", (start, end)):
        runs[tuple(row[:3])] = tuple(row[3:])
    payloads = {}
    for r in conn.execute(
        """SELECT biz_date,stage,interface_name,status,row_count,provider,payload_json,payload_hash FROM raw_interface_payloads
           WHERE biz_date BETWEEN ? AND ? AND target_date=biz_date ORDER BY id""", (start, end)):
        if (r[1], r[2]) in expected:
            payloads[tuple(r[:3])] = _payload_status(r)
    issues = []
    for day in due:
        for phase, interface in expected:
            key = (day, phase, interface)
            status, count, target, provider, started = runs.get(key, (None, 0, None, None, None))
            payload = payloads.get(key)
            if not status:
                reason = "未执行"
            elif status in {"failed", "running"}:
                reason = {"failed": "采集失败", "running": "执行中"}[status]
            elif target != day:
                reason = "运行日期错位"
            elif key not in payloads:
                reason = "缺原始回包"
            elif payload is None:
                reason = "原始回包校验失败"
            elif status == "partial":
                if payload[0] == "success" and payload[1] > 0:
                    reason = "最新部分完成，保留旧回包"
                elif payload == ("partial", count, provider) and count > 0:
                    reason = "部分完成"
                else:
                    reason = "部分回包不一致"
            elif status == "empty" and payload[1] > 0:
                reason = "最新为空，保留旧回包"
            elif status == "empty" and count == 0 and payload == ("empty", 0, provider):
                reason = "空回包"
                if interface == "margin_detail":
                    reason = "待披露"
                    if due[-1] > day and started[:10] <= day:
                        reason = "缺次日复查"
            elif payload != ("success", count, provider) or count <= 0:
                reason = "回包不一致"
            else:
                continue
            issues.append(dict(date=day, stage=phase, interface=interface, reason=reason))
    total = len(due)*len(expected)
    counts = Counter(i["reason"] for i in issues)
    if counts["采集失败"]:
        label = "采集失败"
    elif unknown:
        label = "未核验"
    elif not total:
        label = "未到时点" if waiting else "休市"
    elif counts["未执行"] == total:
        label = "未执行"
    elif issues:
        label = "待披露" if set(counts) == {"待披露"} else "部分完成"
    else:
        label = "稳定"
    notes = [f"{key} {n}" for key, n in counts.items()]
    if unknown:
        notes.append(f"日历未核验 {len(unknown)} 天")
    if waiting:
        notes.append(f"未到盘后时点 {len(waiting)} 天")
    if not total and not notes:
        notes.append("窗口内无开放日")
    coverage = dict(expected=total, verified=total-len(issues), issues=issues,
                    unknown_dates=unknown, waiting_dates=waiting, status=label)
    coverage["reason"] = "，".join([f"按当前默认清单核对，成功且回包条数相符 {total-len(issues)}/{total}"]+notes
                                   if total else notes)
    return coverage
