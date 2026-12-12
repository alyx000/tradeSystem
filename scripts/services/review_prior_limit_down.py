"""按昨日连续跌停名单回验今日收盘，供复盘③只读展示。"""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from html import escape
from pathlib import Path
import sqlite3
from statistics import median
from zoneinfo import ZoneInfo

from analyzers import consecutive_limit_down, market_strength
from analyzers.strong_stock_feedback import _number, _row_code
from analyzers.strong_stock_feedback_history import _envelope
from analyzers.verified_limit_down import SOURCE
from services.emotion_leader.suspensions import load_suspensions
from services.review_consecutive_pool import _days

MARKER = "data-prior-limit-down-feedback"
TITLE = "昨日连续跌停股今日修复"
ERRORS = (KeyError, IndexError, TypeError, ValueError, AttributeError, OverflowError)


SH = ZoneInfo("Asia/Shanghai")


def _timestamp(value, default_zone=SH):
    if not isinstance(value, str) or len(value) < 16:
        raise ValueError("取得时刻缺少日期或时分")
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=default_zone)
    return stamp.astimezone(SH)


def _post(daily_dir, day, cutoff):
    envelope = _envelope(daily_dir, day, {})
    if not isinstance(envelope, dict) or envelope["raw_data"].get("date") != day:
        raise ValueError(f"{day} 盘后归档缺失或日期不符")
    raw = envelope["raw_data"]
    # 外层记录成档，内层记录该批启动。旧归档若只存其一，仍须有盘后时间证据。
    close = datetime.combine(date.fromisoformat(day), time(15), SH)
    stamps = [_timestamp(obj["generated_at"]) for obj in (raw, envelope) if "generated_at" in obj]
    if not stamps or stamps != sorted(stamps) or stamps[0] < close or stamps[-1] > cutoff:
        raise ValueError(f"{day} 盘后取得时点缺失、早于收盘或晚于可见截止")
    return raw, stamps[-1] if "generated_at" in envelope else cutoff


def _suspensions_at(conn, day, cutoff):
    proofs = load_suspensions(conn, day)
    if not proofs:
        return {}
    # 原读取器只产出最近一份同日快照；SQLite 默认 inserted_at 是 UTC。
    receipt_id = next(iter(proofs.values()))["raw_payload_id"]
    row = conn.execute("SELECT inserted_at FROM raw_interface_payloads WHERE id=?", (receipt_id,)).fetchone()
    if not row or _timestamp(row[0], timezone.utc) > cutoff:
        return {}
    return proofs


def load(daily_dir, db_path, report_date):
    payload = dict(report_date=report_date)
    try:
        with closing(sqlite3.connect(Path(db_path).resolve().as_uri()+"?mode=ro", uri=True)) as conn:
            calendar = conn.execute("SELECT date,is_open FROM trade_calendar WHERE exchange='SSE' AND date<=? "
                                    "ORDER BY date DESC LIMIT 150", (report_date,)).fetchall()
            day, previous = _days(calendar, report_date, 2)
            payload.update(calendar=calendar, fact_date=day, previous_date=previous)
            cutoff = min(datetime.combine(date.fromisoformat(report_date), time.max, SH), datetime.now(SH))
            try:
                payload["suspensions"] = _suspensions_at(conn, day, cutoff)
            except (TypeError, ValueError, sqlite3.Error):
                payload["suspensions"] = {}
        auction = datetime.combine(date.fromisoformat(day), time(9, 15), SH)
        # 必须在当日集合竞价开始之前已可见。
        prior, _ = _post(daily_dir, previous, min(cutoff, auction - timedelta(microseconds=1)))
        block = prior.get("consecutive_limit_down")
        if not isinstance(block, dict):
            raise ValueError(f"{previous} 缺少连续跌停归档或日期不符")
        payload["prior"] = block
        try:
            current, visible = _post(daily_dir, day, cutoff)
            payload.update(limits=current.get("limit_down"), strength=current.get("market_strength"),
                           visible_until=visible.isoformat())
        except (ValueError, TypeError) as exc:
            payload.update(limits=None, strength=None, current_gap=str(exc))
    except (TypeError, ValueError, KeyError, OSError, sqlite3.Error) as exc:
        payload["error"] = str(exc)
    return payload


def _previous_sample(payload, report_date):
    if not isinstance(payload, dict) or payload.get("report_date") != report_date:
        raise ValueError("报告日期或同日资料缺失")
    if payload.get("error"):
        raise ValueError(payload["error"])
    calendar = payload["calendar"]
    day, previous = _days(calendar, report_date, 2)
    if (day, previous) != (payload.get("fact_date"), payload.get("previous_date")):
        raise ValueError("观察日或样本日与开放日历不符")
    block = payload["prior"]
    if (block.get("schema") != "consecutive-limit-down-v1" or block.get("trade_date") != previous
            or block.get("status") not in ("complete", "partial")):
        raise ValueError(f"{previous} 连续跌停名单来源缺失或错位")
    days, sections = block["calendar_days"], block["evidence"]
    previous_calendar = [row for row in calendar if row[0] <= previous]
    if (not isinstance(days, list) or len(days) < 2
            or days != list(reversed(_days(previous_calendar, previous, len(days))))
            or not isinstance(sections, dict) or not set(sections) <= set(days)):
        raise ValueError("连续跌停原始名单与实际开放日窗口不一致")
    checked = consecutive_limit_down.calculate(previous, days, sections)
    if checked["status"] not in ("complete", "partial"):
        raise ValueError("、".join(checked["gaps"]))
    return day, previous, checked


def _quote_visible(receipt, day, visible_until):
    # 同日归档可为旧回执提供最迟已知时点；显式日期或取得时刻错位时拒用。
    if any(str(receipt.get(key, day)).replace("-", "") != day.replace("-", "")
           for key in ("date", "trade_date", "as_of_date", "target_date")):
        return False
    if receipt.get("fetched_at") is None:
        return True
    try:
        close = datetime.combine(date.fromisoformat(day), time(15), SH)
        return close <= _timestamp(receipt["fetched_at"]) <= _timestamp(visible_until)
    except (ValueError, TypeError):
        return False


def _feedback(payload, day, codes):
    gaps = [payload["current_gap"]] if payload.get("current_gap") else []
    strength = market_strength.view(payload.get("strength"), day)
    quotes = {}
    sources = strength.get("sources")
    receipt = sources.get("quotes") if isinstance(sources, dict) else None
    if (strength["status"] in ("complete", "partial") and isinstance(receipt, dict) and receipt.get("status") == "success"
            and receipt.get("source") == "tushare:daily" and not receipt.get("error")
            and _quote_visible(receipt, day, payload.get("visible_until"))):
        quotes = {code: row["pct_chg"] for row in strength["rows"]
                  if (code := _row_code(row)) in codes and _quote_visible(row, day, payload.get("visible_until"))}
    limits = None
    try:
        section = payload["limits"]
        if not isinstance(section, dict) or section.get("_source") != SOURCE:
            raise ValueError("缺少全市场逐股收盘与跌停价对账")
        indexed = consecutive_limit_down.index_limit_down_list(section, day)
        if not _quote_visible(section, day, payload.get("visible_until")) or any(
                not _quote_visible(row, day, payload.get("visible_until")) for row in indexed.values()):
            raise ValueError("跌停对账回执或逐股时间错位")
        limits = indexed
    except ERRORS as exc:
        gaps.append(f"{day} 收盘跌停状态待核（{exc}）")
    result = {}
    for code in codes:
        pct = quotes.get(code)
        match = limits.get(code) if limits is not None else None
        suspension = payload["suspensions"].get(code)
        proof = (isinstance(suspension, dict) and suspension.get("date") == day
                 and suspension.get("code") == code and suspension.get("full_day") is True
                 and suspension.get("suspend_type") == "S" and suspension.get("source") == "tushare:suspend_d"
                 and type(suspension.get("raw_payload_id")) is int and suspension["raw_payload_id"] > 0)
        if proof and (pct is not None or match is not None):
            state, pct = "停牌与交易证据冲突", None
        elif proof:
            state = "全天停牌"
        elif match is not None:
            state = "收盘仍跌停"
            listed_pct = match.get("pct_chg")
            if listed_pct is not None:
                try:
                    listed_pct = _number(listed_pct)
                    if pct is not None and abs(pct-listed_pct) > .02:
                        raise ValueError("涨跌幅冲突")
                    pct = listed_pct if pct is None else pct
                except ERRORS:
                    pct = None
        elif pct is not None and limits is not None:
            state = "收盘未跌停"
        else:
            state = "收盘状态待核"
        result[code] = (state, pct)
    missing_pct = sum(state != "全天停牌" and pct is None for state, pct in result.values())
    unknown_state = sum(state in ("收盘状态待核", "停牌与交易证据冲突") for state, pct in result.values())
    if missing_pct:
        gaps.append(f"{day} 有 {missing_pct} 只缺少一致的收盘涨跌幅")
    if unknown_state:
        gaps.append(f"{day} 有 {unknown_state} 只的交易与跌停状态待核")
    return result, gaps


def _leaders_summary(rows, highest, outcomes):
    leaders = [row for row in rows if row["days"] == highest]
    names = "、".join(escape(row["name"]) for row in leaders[:4])
    label = f"昨日最长 {highest} 日，{names}"
    if len(leaders) == 1:
        state, pct = outcomes[leaders[0]["code"]]
        change = f"，{pct:+.2f}%" if pct is not None else ("，涨跌幅待核" if state != "全天停牌" else "")
        return f"{label}，今日{state}{change}。"
    feedback = [outcomes[row["code"]] for row in leaders]
    known = [state for state, pct in feedback if state in ("收盘仍跌停", "收盘未跌停", "全天停牌")]
    moves = [pct for state, pct in feedback if pct is not None]
    n = len(leaders)
    count = f"其中 {known.count('收盘仍跌停')} 只仍跌停" if known else "仍跌停数待核"
    change = f"中位数 {median(moves):+.2f}%" if moves else "中位数待核"
    return (f"{label}{'等' if n > 4 else ''} {n} 只并列。该梯队收盘状态已核 {len(known)}/{n} 只，{count}；"
            f"涨跌幅已核 {len(moves)}/{n} 只，{change}。")


def render(payload, report_date):
    try:
        day, previous, sample = _previous_sample(payload, report_date)
        rows = [r for r in sample["rows"] if not r["is_st"]]
        unknown = [r for r in sample["unknown_rows"] if not r["is_st"]]
        outcomes, gaps = _feedback(payload, day, {r["code"] for r in rows}) if rows else ({}, [])
    except ERRORS as exc:
        reason = f"{TITLE}待核（{exc}）"
        return f'<div {MARKER}="missing"><p>[事实] {escape(reason)}</p></div>', [reason]

    if sample["market_count"] is None:
        gaps.append(f"{previous} 仅核到来源范围内的连续跌停样本，市场总数待核")
    uncertain = unknown or any(not r["days_exact"] for r in rows) or sample["market_count"] is None
    highest = max((r["days"] for r in rows), default=0)
    parts = [f'<div {MARKER}="v1"><h3>{TITLE}</h3><p>[事实] 名单日 {previous}，收盘观察日 {day}。']
    if unknown or any(not r["days_exact"] for r in rows):
        gaps.append(f"{previous} 部分连续天数边界待核")
    if rows:
        if uncertain:
            parts.append(f'已核非ST连续跌停 {len(rows)} 只，已证实最长至少 {highest} 日，最高梯队待核。')
        else:
            parts.append(_leaders_summary(rows, highest, outcomes))
        states = [state for state, pct in outcomes.values()]
        changes = [pct for state, pct in outcomes.values() if pct is not None]
        unknown_states = len(states) - sum(states.count(s) for s in ("收盘仍跌停", "收盘未跌停", "全天停牌"))
        known = len(states) - unknown_states
        parts.append(f'</p><p>昨日非ST连续≥2日全部已核样本 {len(rows)} 只，今日收盘状态已核 {known}/{len(rows)} 只。')
        if known:
            parts.append(f' 已核样本中，今日收盘仍跌停 {states.count("收盘仍跌停")} 只，'
                         f'未跌停 {states.count("收盘未跌停")} 只，全天停牌 {states.count("全天停牌")} 只。')
        if unknown_states:
            parts.append(f' 收盘状态待核 {unknown_states} 只。')
        if changes:
            up = sum(pct > 0 for pct in changes)
            parts.append(f' 涨幅已核 {len(changes)}/{len(rows)} 只，其中 {up} 只上涨，中位数 {median(changes):+.2f}%。')
        else:
            parts.append(' 今日涨跌幅无可用样本。')
        parts.append('</p><details><summary>逐股反馈及连续天数</summary><table><thead><tr><th>昨日梯队</th><th>股票</th><th>连续收盘跌停</th>'
                     '<th>今日收盘状态</th><th>今日涨跌幅</th></tr></thead><tbody>')
        for row in rows:
            state, pct = outcomes[row["code"]]
            days = row["days"]
            tier = "≥3日" if days >= 3 else ("2日" if row["days_exact"] else "至少2日，分层待核")
            duration = f'{days}日（自 {row["start_date"]}）' if row["days_exact"] else f'至少{days}日，起点待核'
            amount = f"{pct:+.2f}%" if pct is not None else ("—" if state == "全天停牌" else "待核")
            parts.append(f'<tr><td>{tier}</td><td>{escape(row["name"])} {escape(row["code"])}</td>'
                         f'<td>{duration}</td><td>{state}</td><td>{amount}</td></tr>')
        parts.append('</tbody></table></details>')
    else:
        parts.append('未发现已核验连续≥2日的非ST样本。' if uncertain else '昨日非ST连续≥2日收盘跌停 0 只。')
        parts.append('</p>')
    if unknown:
        parts.append(f'<details><summary>连续资格待核 {len(unknown)} 只</summary><p>'
                     +'、'.join(escape(r['name'])+' '+escape(r['code']) for r in unknown)+'</p></details>')
    if gaps:
        parts.append('<details><summary>覆盖缺口</summary><p>'+'；'.join(escape(g) for g in gaps)+'</p></details>')
    parts.append('<p>来源为盘后逐日跌停名单、事实日逐股涨跌幅及已核验的全天停牌披露。'
                 '名单按昨日身份固定，涨跌幅按今日收盘相对昨收计算。</p></div>')
    return "".join(parts), gaps
