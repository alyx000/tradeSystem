"""对照当前默认盘后清单、SSE 日历、最新运行及原始回包。只读，不补历史。"""
import hashlib
import re
import json
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .registry import get_interface, list_interfaces


def row_day_matches(interface: dict[str, Any], row: Any, day: str) -> bool:
    """核对单日接口的业务日期，供覆盖检查与重试共用。"""
    if not isinstance(row, dict):
        return False
    name = interface["interface_name"]
    dates = (day, day.replace("-", ""))
    if name == "margin" and "requested_date" in row:
        # 两融汇总按请求日查最近已披露日，不能强求披露日等于请求日。
        raw = str(row.get("trade_date"))
        try:
            disclosed = date.fromisoformat(raw)
            requested = date.fromisoformat(day)
        except ValueError:
            return False
        return (str(row["requested_date"]) in dates and disclosed <= requested
                and raw in (disclosed.isoformat(), disclosed.isoformat().replace("-", "")))
    field = "date" if name == "research_report_list" else interface["params_policy"]
    return str(row.get(field)) in dates


def _market_codes(day, name, rows):
    """仅采用同日、同股的证据。盘中临停不从当日应交易名单扣除。"""
    dates = (day, day.replace("-", ""))
    codes = set()
    for item in rows:
        code = item["ts_code"]
        if (not re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", code)
                or item.get("code", code) != code or str(item["trade_date"]) not in dates):
            raise ValueError("证券代码或交易日不符")
        if name == "regulatory_suspend":
            if item.get("suspend_type") != "S" or item.get("suspend_timing", "?") not in ("", None):
                continue
        if name == "daily_basic" and code in codes:
            raise ValueError("每日指标证券重复")
        codes.add(code)
    if name == "daily_basic":
        from utils.market_coverage import check_exchanges
        check_exchanges(dates[1], codes)
    return codes


def _payload_status(row, *, securities=None):
    day, _, name, state, count, provider, raw, digest = row
    # 新包不可信、为空或仅部分完成时，不沿用旧名单。
    if securities is not None and day in securities:
        securities[day].pop(name, None)
    try:
        if hashlib.sha256(raw.encode()).hexdigest() != digest:
            return None
        data = json.loads(raw)
        if (data["biz_date"] == day and data["interface_name"] == name and data["provider"] == provider
                and isinstance(data["rows"], list) and len(data["rows"]) == count == data["summary"]["row_count"]):
            if count and name in ("daily_basic", "adj_factor", "regulatory_suspend"):
                codes = _market_codes(day, name, data["rows"])
                if securities is not None and state == "success":
                    securities.setdefault(day, {})[name] = codes
            elif count:
                cfg = get_interface(name)
                if (cfg and cfg["params_policy"] in {"trade_date", "float_date"}
                        and any(not row_day_matches(cfg, item, day) for item in data["rows"])):
                    return None
            return state, count, provider
    except (KeyError, AttributeError, TypeError, ValueError):
        pass
    return None


def _market_gap(evidence):
    if not {"daily_basic", "adj_factor", "regulatory_suspend"} <= evidence.keys():
        return False
    # 因子表还可能有已退市证券，不能将零星多余因子当成日线缺行。
    tradable = evidence["adj_factor"] - evidence["regulatory_suspend"]
    if evidence["daily_basic"] - tradable:
        return True
    missing = Counter(code[-2:] for code in tradable - evidence["daily_basic"])
    totals = Counter(code[-2:] for code in tradable)
    return any(n > totals[ex] * .01 for ex, n in missing.items())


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
    securities = {}
    # 同键更新保留原 id。先按写入时间选出最新记录，再读取大回包，校验失败不回退。
    for r in conn.execute(
        """WITH ranked AS (
               SELECT id, ROW_NUMBER() OVER (
                   PARTITION BY biz_date,stage,interface_name ORDER BY inserted_at DESC,id DESC
               ) AS rn
               FROM raw_interface_payloads WHERE biz_date BETWEEN ? AND ?
           )
           SELECT biz_date,stage,interface_name,status,row_count,provider,payload_json,payload_hash,target_date
           FROM raw_interface_payloads WHERE id IN (SELECT id FROM ranked WHERE rn=1)""", (start, end)):
        if (r[1], r[2]) in expected or (r[1], r[2]) in (
                ("post_core", "adj_factor"), ("post_extended", "regulatory_suspend")):
            # 先选出最新回包再核对目标日，避免错日或空日期被过滤后旧包顶替。
            *record, target = r
            payloads[tuple(r[:3])] = _payload_status(record, securities=securities) if target == r[0] else None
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
            elif interface == "daily_basic" and _market_gap(securities.get(day, {})):
                reason = "每日指标与同日复权因子、全天停牌名单未对齐"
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
