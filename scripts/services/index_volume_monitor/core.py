"""固定收盘网格、严格上一开放日及同窗金额计算（全部只读/纯函数）。"""
from __future__ import annotations
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext

from db.connection import get_readonly_connection
from services.intraday_monitor.guards import shanghai_now
from .rules import INDEX_NAMES, INDEX_VOLUME_GROWTH

MIN_DELAY = timedelta(minutes=1)
MAX_DELAY = timedelta(minutes=5)
ALERT_TITLE = "指数分时成交额放量"


def verified_feed(event):
    """校验五分钟计算来源，禁止通达信明细冒充东财归档证据。"""
    if event.get("source") == "tdx:index_1min":
        return event.get("kline_endpoint") == "tdx_1m" and "data_origin" not in event
    if event.get("source") == "tdx:index_5min":
        return event.get("kline_endpoint") == "tdx" and "data_origin" not in event
    return (event.get("source") == "eastmoney:index_5min"
            and event.get("kline_endpoint") in (None, "eastmoney_7"))


def windows_at(now: datetime, *, periods=None) -> list[tuple[int,datetime]]:
    now = shanghai_now(now)
    periods = INDEX_VOLUME_GROWTH.periods if periods is None else periods
    out = []
    for hour, minute in ((9,30),(13,0)):
        start = now.replace(hour=hour,minute=minute,second=0,microsecond=0)
        for step in range(1,25):
            end = start + timedelta(minutes=5*step)
            if MIN_DELAY <= now-end <= MAX_DELAY:
                for period in periods:
                    if 5*step % period == 0:
                        out.append((period,end))
    return out


def calendar_basis(day: str, db_path=None) -> tuple[str,str | None]:
    try:
        today = date.fromisoformat(day)
        conn = get_readonly_connection(db_path)
        try:
            current = conn.execute("SELECT is_open FROM trade_calendar WHERE exchange='SSE' AND date=?",(day,)).fetchall()
            if len(current) != 1 or current[0]["is_open"] not in (0,1):
                return "blocked_calendar",None
            if current[0]["is_open"] == 0:
                return "non_trade_day",None
            previous = conn.execute("SELECT date FROM trade_calendar WHERE exchange='SSE' AND date<? AND is_open=1 ORDER BY date DESC LIMIT 1",(day,)).fetchone()
            if previous is None:
                return "blocked_calendar",None
            start = date.fromisoformat(previous["date"])
            rows = conn.execute("SELECT date,is_open FROM trade_calendar WHERE exchange='SSE' AND date>=? AND date<=? ORDER BY date",(str(start),day)).fetchall()
            expected = [str(start+timedelta(days=i)) for i in range((today-start).days+1)]
            if [r["date"] for r in rows] != expected or any(r["is_open"] not in (0,1) for r in rows):
                return "blocked_calendar",None
            return "complete",str(start)
        finally:
            conn.close()
    except Exception:
        return "blocked_calendar",None


def event_id(code: str, minutes: int, end: datetime, rule_id=None) -> str:
    return f"index-volume:{rule_id or INDEX_VOLUME_GROWTH.rule_id}:{code}:{minutes}:{end.strftime('%Y-%m-%dT%H:%M')}"


def money(raw) -> Decimal:
    if isinstance(raw,bool) or not re.fullmatch(r"\d{1,19}(?:\.\d{1,8})?",str(raw)):
        raise ValueError("指数成交额非法或缺失")
    return Decimal(str(raw))


def meets_growth(current, previous, growth_pct):
    with localcontext() as ctx:
        ctx.prec = 64  # 19整数位+8小数位的金额及配置乘数保持精确。
        return current*100 >= previous*(100+growth_pct)


def checked_window_total(parts, whole):
    """按可用分段核对整窗原值，缺失的分段保持未知。"""
    known = [value for value in parts if value is not None]
    subtotal = sum(known, Decimal(0))
    if whole is not None and (subtotal > whole or (len(known) == len(parts) and subtotal != whole)):
        raise ValueError("同源15分钟回执与已知五分钟原值冲突")
    return subtotal if len(known) == len(parts) else whole


def compare_window(code: str, minutes: int, end: datetime, previous_day: str, rows: object,
                   *, rule=INDEX_VOLUME_GROWTH, previous_window_amount=None, tdx=False,
                   minute_aggregate=False) -> dict:
    if (code not in rule.codes or type(minutes) is not int or not isinstance(rows,list) or not rows
            or end.tzinfo is None or end.utcoffset() != timedelta(hours=8)
            or (minutes,end) not in windows_at(end+MIN_DELAY,periods=rule.periods)
            or date.fromisoformat(previous_day) >= end.date()):
        raise ValueError("指数成交额输入契约非法")
    by_time = {}
    base_minutes = rows[0].get("period_minutes") if isinstance(rows[0], dict) else None
    if tdx and (base_minutes != 5 or previous_window_amount is not None):
        raise ValueError("通达信仅使用单次回包的五分钟原值")
    if type(base_minutes) is not int or base_minutes not in (5,15) or minutes % base_minutes:
        raise ValueError("指数成交额基础周期非法")
    for row in rows:
        if (not isinstance(row,dict) or row.get("ts_code") != code
                or type(row.get("period_minutes")) is not int or row["period_minutes"] != base_minutes
                or row.get("amount_unit") != "CNY"):
            raise ValueError("指数成交额身份/周期/单位错位")
        stamp = row.get("trade_time")
        dt = datetime.strptime(stamp,"%Y-%m-%d %H:%M")
        if (dt.strftime("%Y-%m-%d %H:%M") != stamp or stamp in by_time
                or (base_minutes,shanghai_now(dt)) not in windows_at(shanghai_now(dt)+MIN_DELAY,periods=(base_minutes,))):
            raise ValueError("指数成交额时间非法或重复")
        by_time[stamp] = money(row.get("amount"))
    labels = [(end-timedelta(minutes=base_minutes*i)).strftime("%H:%M") for i in reversed(range(minutes//base_minutes))]
    def total(day):
        keys = [f"{day} {label}" for label in labels]
        if any(key not in by_time for key in keys):
            raise ValueError(f"缺少完整{minutes}分钟成交额：{day} {'/'.join(labels)}")
        return sum((by_time[key] for key in keys),Decimal(0))
    current = total(end.date().isoformat())
    if previous_window_amount is None:
        baseline = total(previous_day)
    else:
        if minutes != 15 or base_minutes != 5:
            raise ValueError("整窗回执仅供上日15分钟比较")
        parts = [by_time.get(f"{previous_day} {label}") for label in labels]
        baseline = checked_window_total(parts, money(previous_window_amount))
    if baseline <= 0:
        raise ValueError("上一交易日同窗成交额为0，不能计算增幅")
    growth = (current/baseline-1)*100
    evaluation = {"event_id":event_id(code,minutes,end,rule.rule_id), "rule_id":rule.rule_id,
            "code":code,"name":INDEX_NAMES[code],"period_minutes":minutes,
            "trade_date":end.date().isoformat(),"previous_trade_date":previous_day,
            "start_time":(end-timedelta(minutes=minutes)).strftime("%H:%M"),"end_time":end.strftime("%H:%M"),
            "current_amount":str(current),"previous_amount":str(baseline),"amount_unit":"CNY",
            "growth_pct":str(growth),"threshold_pct":rule.growth_pct,
            "matched":meets_growth(current,baseline,rule.growth_pct),
            "window_end":end.isoformat(),"expires_at":(end+MAX_DELAY).isoformat(),
            "source":f"eastmoney:index_{base_minutes}min",
            "calculation":f"{base_minutes}分钟原值；{minutes}分钟为同一交易时段内相邻{minutes//base_minutes}根合计"}
    if tdx:
        evaluation.update(source="tdx:index_5min", kline_endpoint="tdx")
        if minute_aggregate:
            evaluation.update(source="tdx:index_1min", kline_endpoint="tdx_1m",
                              calculation=f"同一通达信响应内两日各{minutes}根连续1分钟金额合计")
    if previous_window_amount is not None and None in parts:
        evaluation["calculation"] = "当日三根5分钟成交额合计，上日为已核验的15分钟整窗回执"
    if minutes == 15 and base_minutes == 5 and 5 in rule.periods and f"{previous_day} {labels[-1]}" in by_time:
        evaluation["last_5m_amounts"] = {
            "current": str(by_time[f"{end.date()} {labels[-1]}"]),
            "previous": str(by_time[f"{previous_day} {labels[-1]}"]),
        }
    return evaluation


def _amount_gain(event):
    return money(event["current_amount"]) - money(event["previous_amount"])


def _highlights(batch, *, show_each):
    def amount_text(gain):
        return f"{gain / Decimal('1e8'):+.1f}亿" if abs(gain) >= 10_000_000 else f"{gain / 10_000:+,.1f}万"

    if show_each or len(batch) <= 2:
        return "，".join(f"{e['name']} {Decimal(e['growth_pct']):+.1f}%（{amount_text(_amount_gain(e))}）"
                        for e in batch)

    def leaders(label, values, display):
        best = max(values)
        names = "、".join(e["name"] for e, value in zip(batch, values) if value == best)
        return f"{label} {names}（{display(best)}）"

    return "，".join([
        leaders("增幅最大", [Decimal(e["growth_pct"]) for e in batch], lambda n: f"{n:+.1f}%"),
        leaders("增额最多", [_amount_gain(e) for e in batch], amount_text),
    ])


def _growth_changes(batch, previous_windows):
    changes = []
    for e in batch:
        before = Decimal(previous_windows[e["event_id"]]["growth_pct"])
        after = Decimal(e["growth_pct"])
        if f"{before:+.1f}" != f"{after:+.1f}":
            changes.append((after - before, f"{e['name']} {before:+.1f}% → {after:+.1f}%"))
    if not changes:
        return "、".join(e["name"] for e in batch) + "增幅与上窗持平（保留一位小数）。"
    largest = max(d for d, _ in changes)
    smallest = min(d for d, _ in changes)
    return "，".join(text for d, text in changes
                    if (d == largest and d > 0) or (d == smallest and d < 0))


def _breadth_change(slot_ids, current_count, previous_windows):
    if any(key not in previous_windows for key in slot_ids.values()):
        return ""
    previous_count = sum(previous_windows[key]["matched"] for key in slot_ids.values())
    if previous_count == current_count:
        return ""
    direction = "扩大" if previous_count < current_count else "收窄"
    total = len(slot_ids)
    return f"放量范围{direction} {previous_count}/{total} → {current_count}/{total}"


def _price_line(batch):
    from .window_price import verified_window_change

    prices = []
    archived = False
    for event in batch:
        change = verified_window_change(event)
        if change is None:
            continue
        if change == 0:
            label = "持平"
        elif abs(change) < Decimal("0.01"):
            label = "涨不足0.01%" if change > 0 else "跌不足0.01%"
        else:
            label = f"{change:+.2f}%"
        prices.append(f"{event['name']} {label}")
        archived = archived or any(bar["origin"] == "archive" for bar in event["window_price"]["bars"])
    if not prices:
        return ""
    coverage = f" · 已核验{len(prices)}/{len(batch)}项" if len(prices) < len(batch) else ""
    source = " · 含同源归档价格" if archived else ""
    return "窗内涨跌（开→收） " + "，".join(prices) + coverage + source


def render_alert(events: list[dict], *, previous_windows=None, checked_ids=(), sent_ids=(), codes=None) -> str:
    """同一投递内按时段和周期分组，仅用已核验的相邻窗解释变化。"""
    lines = [f"### {ALERT_TITLE}"]
    if not events:
        return lines[0]
    previous_windows = previous_windows or {}
    codes = tuple(INDEX_NAMES if codes is None else codes)
    checked, sent = set(checked_ids), set(sent_ids)
    groups = {}
    for e in events:
        groups.setdefault((e["window_end"], e["period_minutes"]), []).append(e)
    for (stamp, period), batch in sorted(groups.items()):
        first = batch[0]
        end = datetime.fromisoformat(stamp)
        slot_ids = {code: event_id(code, period, end, first["rule_id"]) for code in codes}
        pending = {e["event_id"] for e in batch}
        already = sent.intersection(slot_ids.values())
        matched = pending | already
        known = checked | matched
        missing = [INDEX_NAMES[code] for code, key in slot_ids.items() if key not in known]
        count = len(matched)
        headline = f"{count}/{len(codes)} 达标"
        continued = all((prior := previous_windows.get(e["event_id"])) and prior["matched"]
                        and prior["event_id"] in sent for e in batch)
        breadth = "" if missing else _breadth_change(slot_ids, count, previous_windows)
        if breadth:
            headline = f"补充 {len(pending)} 项 · {breadth}" if already else breadth
        elif already:
            headline = f"补充 {len(pending)} 项 · 累计{headline}"
        elif continued:
            headline = f"{count}/{len(codes)} 继续达标"
        if not already and (continued or breadth) and count <= 2 and len(codes) > 2:
            headline += " · " + "、".join(e["name"] for e in batch)
        if missing:
            headline += " · " + "、".join(missing) + "待核"
        elif count == len(codes) - 1 and len(batch) > 2:
            headline += " · " + next(INDEX_NAMES[c] for c in codes if slot_ids[c] not in matched) + "未达标"
        lines.extend(["", f"**{first['start_time']}–{first['end_time']} · {period}分钟｜{headline}**", ""])
        if continued and not already:
            lines.append(_growth_changes(batch, previous_windows))
        else:
            lines.append(_highlights(batch, show_each=bool(already)))
            newly = [e["name"] for e in batch if e["event_id"] in previous_windows
                     and not previous_windows[e["event_id"]]["matched"]]
            if newly:
                lines.append("、".join(newly) + "本窗跨过门槛")
            if any(e["event_id"] in previous_windows for e in batch):
                no_prior = [e["name"] for e in batch if e["event_id"] not in previous_windows]
                if no_prior:
                    lines.append("、".join(no_prior) + "上窗缺少可比数据")
        price_line = _price_line(batch)
        if price_line:
            lines.extend(["", price_line])

    from .volume_split import split_lines
    for line in split_lines(events):
        lines.extend(["", line])
    first = events[0]
    baseline = f"较上一交易日 {first['previous_trade_date']} 同时段 · 触发条件≥{first['threshold_pct']}%"
    backup = list(dict.fromkeys(e["name"] for e in events if e.get("source") == "tdx:index_5min"))
    if backup:
        baseline += " · 通达信备源：" + "、".join(backup)
    minute = list(dict.fromkeys(e["name"] for e in events if e.get("source") == "tdx:index_1min"))
    if minute:
        baseline += " · 通达信1分钟汇总：" + "、".join(minute)
    if any(e.get("data_origin") for e in events):
        baseline += " · 含东财同源归档"
        origins = [e["data_origin"] for e in events if isinstance(e.get("data_origin"), dict)]
        if any(isinstance(bar, dict) and bar.get("source_kind") == "previous_receipt"
               for origin in origins if isinstance(origin.get("archive_rows"), list)
               for bar in origin["archive_rows"]):
            baseline += "（分母用到上日5分钟回执）"
        if any(origin.get("previous_window_receipt") for origin in origins):
            baseline += "（分母用到上日15分钟整窗回执）"
    lines.extend(["", baseline])
    return "\n".join(lines)
