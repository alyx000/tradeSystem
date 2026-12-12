"""未来七日宏观日程的只读报告消费；抓取收据不等于历史已知事实。"""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path
from urllib.parse import urlparse

import yaml

BJT = timezone(timedelta(hours=8))
GAP = "未来7个自然日事件窗数据不完整"
CORE_REGIONS = {"中国", "中国大陆", "中国香港", "香港", "美国", "欧元区", "日本", "英国"}


def _timestamp(value: object) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(str(value))
        return stamp.astimezone(BJT) if stamp.utcoffset() is not None else None
    except (ValueError, TypeError):
        return None


def _source_link(value: object) -> str:
    value = str(value or "")
    try:
        parsed = urlparse(value)
    except ValueError:
        return ""
    return value if parsed.scheme == "https" and parsed.netloc else ""


def _valid_day(value: object) -> bool:
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def load_event_window(calendar_path: str | Path, db_path: str | Path, report_date: str) -> dict:
    """只读 YAML 收据及交易日历；无网络、无 SQLite 隐式建库/迁移。"""
    day = date.fromisoformat(report_date)
    dates = [(day + timedelta(days=i)).isoformat() for i in range(1, 8)]
    result = {"report_date": report_date, "dates": dates, "market": {}, "events": [],
              "status": "partial", "source_status": "source_failed", "errors": [],
              "fetched_at": "", "source": "", "source_url": "", "covered_dates": []}
    errors = result["errors"]
    try:
        with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            rows = conn.execute("SELECT date, is_open FROM trade_calendar WHERE date BETWEEN ? AND ?",
                                (dates[0], dates[-1])).fetchall()
        market = {str(d): int(o) for d, o in rows if o in (0, 1)}
        if len(rows) != 7 or len(market) != 7:
            errors.append("交易日历未完整覆盖7个自然日")
        result["market"] = market
    except (sqlite3.Error, OSError, ValueError):
        errors.append("交易日历读取失败")
    try:
        payload = yaml.safe_load(Path(calendar_path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        payload = None
    if not isinstance(payload, dict) or not isinstance(payload.get("receipt"), dict):
        errors.append("缺少可验证的事件源抓取收据")
        return result
    receipt = payload["receipt"]
    stamp = _timestamp(receipt.get("fetched_at"))
    source = str(receipt.get("source") or "")
    result.update(source=source, source_url=_source_link(receipt.get("source_url")),
                  fetched_at=stamp.isoformat() if stamp else "",
                  source_status=str(receipt.get("status") or "source_failed"))
    covered = receipt.get("covered_dates")
    covered = set(covered) if isinstance(covered, list) and all(isinstance(d, str) for d in covered) else set()
    result["covered_dates"] = sorted(set(dates) & covered)
    if not source or not result["source_url"] or stamp is None:
        errors.append("事件源或抓取时点无效")
    if receipt.get("status") != "complete" or receipt.get("errors"):
        errors.append("事件来源未返回完整成功收据")
    if not set(dates).issubset(covered):
        errors.append(f"事件来源仅核验窗口{len(result['covered_dates'])}/7日")
    if not (_valid_day(receipt.get("from_date")) and _valid_day(receipt.get("to_date"))
            and str(receipt.get("from_date") or "") <= dates[0]
            and str(receipt.get("to_date") or "") >= dates[-1]):
        errors.append("抓取起止日期未覆盖事件窗")
    if stamp and stamp.date() != day:
        errors.append(f"抓取于{stamp.strftime('%Y-%m-%d %H:%M')}北京时间，缺少{report_date}同日历史快照")
    # 新格式独立保存本批清单；旧格式仍校验每项来源时间，不能误用累积旧事件。
    raw_events = payload.get("snapshot_events", payload.get("events"))
    if not isinstance(raw_events, list):
        errors.append("事件清单缺失")
        raw_events = []
    seen = set()
    for event in raw_events:
        if not isinstance(event, dict):
            errors.append("事件条目格式无效")
            continue
        if not _valid_day(event.get("date")):
            errors.append("事件日期格式无效")
            continue
        if event.get("date") not in dates:
            continue
        event_stamp = _timestamp(event.get("fetched_at"))
        if (not str(event.get("event") or "").strip() or not stamp or not event_stamp
                or event_stamp != stamp or event.get("source") != source
                or event.get("date") not in covered):
            errors.append("窗口内事件与本批来源收据不一致")
            continue
        # 只复制计划日程字段，actual/prior/expected 不进入报告数据模型。
        item = {k: str(event.get(k) or "") for k in
                ("date", "time", "event", "region", "importance", "source", "source_id")}
        key = (item["date"], item["time"], item["event"], item["region"])
        if key not in seen:
            seen.add(key)
            result["events"].append(item)
    result["events"].sort(key=lambda e: (e["date"], e["time"], e["event"]))
    result["errors"] = list(dict.fromkeys(errors))
    if not errors:
        result["status"] = "complete"
    return result


def _core(event: dict) -> bool:
    return event["importance"] == "高" and event["region"] in CORE_REGIONS


def render_event_window(window: dict) -> tuple[str, str]:
    """一行一天，详细日程限制每日至多三条，其余用精确计数及来源链接访问。"""
    report_date = window["report_date"]
    dates = window["dates"]
    events = window["events"]
    complete = window["status"] == "complete"
    core = [event for event in events if _core(event)]
    fetched = window["fetched_at"] or "未取得"
    source = {"wallstreetcn:macrodatas": "华尔街见闻财经日历"}.get(window["source"], window["source"]) or "未取得"
    summary = "；".join(f"{e['date'][5:]} {e['region']}{e['event']}" for e in core[:3])
    if complete:
        verdict = f"[事实] 宏观日程源已核验未来7日，共{len(events)}项，其中核心地区高重要性{len(core)}项"
    else:
        count_text = f"当前取得窗口内{len(events)}项" if events else "当前未取得可验证日程"
        verdict = f"[事实] 宏观日程源已接线，{count_text}；{report_date}事件窗仍为部分可验证"
    if summary:
        verdict += f"；重点日程：{summary}"
    stamp = escape(fetched)
    attrs = (f'data-window-start="{dates[0]}" data-window-end="{dates[-1]}" '
             f'data-as-of="{report_date}"')
    parts = [f'<p id="claim-event-window" data-claim-kind="fact" data-source="calendar_receipt" '
             f'data-as-of="{report_date}" data-event-window="verdict">{escape(verdict)}。</p>']
    if not complete:
        parts.append(f'<p class="callout risk">[事实] {escape("；".join(window["errors"]))}。</p>')
    parts.append(f'<details class="evidence" data-as-of="{report_date}" data-items="7">'
                 '<summary>未来7日宏观日程与来源覆盖（北京时间）</summary><div class="evidence-body">')
    parts.append(f'<p>[事实] 来源：{escape(source)}；抓取/补充时点：{stamp}（北京时间）；'
                 '仅表示该宏观日历源的已知计划，不涵盖全部行业展会；不展示公布值。</p>')
    if not complete:
        parts.append(f'<p data-event-window="missing-data" {attrs} data-source-status="partial">'
                     f'[事实] {GAP}，本日无法判定</p>')
    marker = 'data-event-window="v1"' if complete else 'data-event-window-supplement="v1"'
    parts.append(f'<table {marker} {attrs} data-source-status="{window["status"]}" '
                 f'data-fetched-at="{stamp}"><thead><tr><th>日期</th><th>市场</th>'
                 '<th>计划日程（每日最多3项）</th><th>次日验证</th></tr></thead><tbody>')
    for day in dates:
        daily = [event for event in events if event["date"] == day]
        chosen = sorted(daily, key=lambda e: (not _core(e), {"高": 0, "中": 1, "低": 2}.get(e["importance"], 3), e["time"]))[:3]
        status = window["market"].get(day)
        market = "交易" if status == 1 else "休市" if status == 0 else "未核验"
        market_attr = "open" if status == 1 else "closed" if status == 0 else "unknown"
        text = "<br>".join(escape(f"{e['time'] or '时间待定'} {e['region']} {e['event']}（{e['importance'] or '未分级'}）") for e in chosen)
        if not daily:
            text = "该源当日无已列计划" if day in window["covered_dates"] else "该源当日未核验"
        elif len(daily) > 3:
            text += f"<br>另{len(daily) - 3}项，详见来源日历"
        impact = ("[判断] 核心地区高重要性日程，发布后复核市场反应" if any(_core(e) for e in daily)
                  else "[事实] 无已列核心地区高重要性日程")
        if not daily and (day not in window["covered_dates"] or window["source_status"] != "complete"):
            impact = "[事实] 未完成重要日程核验"
        if not complete:
            impact += "；历史信息不完整"
        parts.append(f'<tr data-event-date="{day}" data-market-status="{market_attr}">'
                     f'<td>{day}</td><td>{market}</td><td>[事实] {text}</td><td>{impact}</td></tr>')
    parts.append('</tbody></table>')
    if window["source_url"]:
        parts.append(f'<p><a href="{escape(window["source_url"], quote=True)}" target="_blank" rel="noopener noreferrer">查看完整来源日历</a></p>')
    parts.append('</div></details>')
    ops = "" if complete else f'<p data-calendar-gap="v1">[事实] {GAP}：{escape("；".join(window["errors"]))}。</p>'
    return "\n".join(parts), ops


def replace_event_window(chunk: str, fragment: str) -> str:
    """⑥事件内容由来源模块接管；情绪节点在正式组装器后续独立注入。"""
    pattern = re.compile(r'(<section\b[^>]*\bid=["\']s6["\'][^>]*>)(.*?)(</section>)', re.S)
    matches = list(pattern.finditer(chunk))
    if len(matches) != 1:
        raise ValueError("事件源接线要求唯一 section#s6")
    match = matches[0]
    heading = re.search(r'<h2\b[^>]*>.*?</h2>', match.group(2), re.S)
    heading = heading.group(0) if heading else '<h2>⑥ 节点与事件窗</h2>'
    return chunk[:match.start()] + match.group(1) + heading + '\n' + fragment + match.group(3) + chunk[match.end():]


def refresh_event_ops(chunk: str, fragment: str) -> str:
    """移除旧事件缺口独立段落；混合缺口段落保留其余文本，不删其他业务缺口。"""
    section = re.search(r'(<section\b[^>]*\bid=["\']ops["\'][^>]*>)(.*?)(</section>)', chunk, re.S)
    if not section:
        raise ValueError("事件源接线要求 section#ops")
    body = section.group(2)
    body = re.sub(r'<p\b[^>]*data-calendar-gap=["\']v1["\'][^>]*>.*?</p>', '', body, flags=re.S)
    # 旧模版常将事件缺口接在持仓等限制之后，只删该句，不能删整条。
    for tag in ("p", "li", "tr"):
        def clean(match: re.Match) -> str:
            text = re.sub(r'<[^>]*>', '', match.group(0))
            if GAP not in text:
                return match.group(0)
            value = re.sub(r'(?:\[事实\]\s*)?' + GAP + r'[^。！？；;<]*[。！？；;]?', '', match.group(0))
            remaining = re.sub(r'<[^>]*>|\[事实\]|\s', '', value)
            return value if remaining else ""
        body = re.sub(rf'<{tag}\b[^>]*>.*?</{tag}>', clean, body, flags=re.S)
    return chunk[:section.start()] + section.group(1) + body + '\n' + fragment + section.group(3) + chunk[section.end():]
