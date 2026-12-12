"""用定时原榜和次日事实日行情回验 PK 排名。所有读取均不触发取数。"""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, time, timedelta
from functools import lru_cache
import hashlib
from html import escape
import json
import math
from pathlib import Path
import re
import runpy
import sqlite3
from statistics import median
from zoneinfo import ZoneInfo

from db.connection import get_readonly_connection
from services.daily_leaders.store import readiness_summary
from services.intraday_summary.state import atomic_write_text
from utils.post_archive import archive_lock

SHANGHAI = ZoneInfo("Asia/Shanghai")
ROOT = Path(__file__).resolve().parents[3]
RUN_LOG = Path("/tmp/tradesystem-board-break.log")
GROUPS = ("top", "rest")


@lru_cache(maxsize=1)
def _parse():
    # 正式复盘的同一个解析器会重算逐场胜负及同胜场名次。
    path = ROOT / ".agents/skills/daily-review/references/html-report-template/assemble_report.py"
    return runpy.run_path(str(path))["_parse_board_break_ranking"]


def freeze_scheduled(path, day, text, actor, *, now=None):
    stamp = now or datetime.now(SHANGHAI)
    if actor != "launchd" or stamp.astimezone(SHANGHAI).date().isoformat() != day or stamp.astimezone(SHANGHAI).hour < 15:
        return
    dest = Path(path).parent / "published" / (day + ".json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with archive_lock(dest):
        if dest.exists():
            return
        entry = dict(date=day, input_by=actor, created_at=stamp.isoformat(), text=text,
                     sha256=hashlib.sha256(text.encode()).hexdigest())
        atomic_write_text(dest, json.dumps(entry, ensure_ascii=False))


def _logged_runs(log_path, wanted):
    header = re.compile(r"^===== (\d{4}-\d{2}-\d{2}) \d\d:\d\d:\d\d board-break daily start =====$")
    runs = {}
    day, lines = None, []
    try:
        with Path(log_path).open(encoding="utf-8") as stream:
            for line in stream:
                found = header.match(line)
                if found:
                    if day is not None:
                        runs.setdefault(day, []).append("".join(lines))
                    day = found[1] if found[1] in wanted else None
                    lines = []
                elif day is not None:
                    lines.append(line)
            if day is not None:
                runs.setdefault(day, []).append("".join(lines))
    except (OSError, UnicodeError):
        return {}
    return runs


def _original(root, day, next_day, logs):
    start = datetime.fromisoformat(day + "T15:00").replace(tzinfo=SHANGHAI)
    cutoff = datetime.fromisoformat(next_day + "T09:15").replace(tzinfo=SHANGHAI)
    frozen = root / "published" / (day + ".json")
    if frozen.exists():
        try:
            receipt = json.loads(frozen.read_bytes())
            at = datetime.fromisoformat(receipt["created_at"])
            text = receipt["text"]
            if (receipt["date"] == day and receipt["input_by"] == "launchd" and at.tzinfo
                    and start <= at < cutoff and hashlib.sha256(text.encode()).hexdigest() == receipt["sha256"]):
                return text, at.isoformat()
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            pass
        return "", ""
    # 旧版没有永久回执。要求原榜全文和带目标路径的成功落盘时间出现在同一定时批次。
    try:
        text = (root / (day + ".md")).read_text()
    except (OSError, UnicodeError):
        return "", ""
    legacy_unattributed = "## 候选清单（按加权分降序）" in text and "请求者：" not in text
    if not text.strip() or not (text.rstrip().endswith("请求者：launchd") or legacy_unattributed):
        return "", ""
    for section in logs.get(day, []):
        if text.rstrip() not in section:
            continue
        times = re.findall(r"(?m)^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ \[INFO\] cli\.board_break: "
                           r"\[board-break daily\] (?:失败报告|报告)已落盘 [^\n]*board-break/" + re.escape(day) + r"\.md\s*$", section)
        for recorded in times:
            at = datetime.fromisoformat(recorded).replace(tzinfo=SHANGHAI)
            if start <= at < cutoff:
                return text, at.isoformat()
    return "", ""


def _money(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
        return n if math.isfinite(n) and n > 0 else None
    except (ValueError, OverflowError, TypeError):
        return None


def _quotes(rows, wanted, day):
    out, seen = {}, set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        full = row.get("ts_code")
        if not isinstance(full, str) or full[:6] not in wanted:
            continue
        code = full[:6]
        if code in seen:
            out.pop(code, None)
            continue
        seen.add(code)
        if (not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", full) or row.get("code") != full
                or row.get("trade_date") not in (day, day.replace("-", ""))):
            continue
        # 代码与交易所同时核验。原榜只含 A 股六位代码。
        exchange = "SH" if code.startswith("6") else "BJ" if code.startswith(("4", "8", "92")) else "SZ"
        if full[-2:] != exchange:
            continue
        op, cl, ref = (_money(row.get(k)) for k in ("open", "close", "pre_close"))
        if ref is not None:
            out[code] = (100 * (op/ref-1) if op is not None else None, cl > ref if cl is not None else None)
    return out


def _stats(records):
    opens = [r[0] for r in records if r[0] is not None]
    closes = [r[1] for r in records if r[1] is not None]
    return dict(n=len(records), opens=len(opens), closes=len(closes), up=sum(closes),
                open_median=median(opens) if opens else None, up_pct=100*sum(closes)/len(closes) if closes else None)


def _load_day(conn, day):
    # 这里只使用同一盘后信封内收录的原始全市场日线。中字头样本和行业聚合均不参与。
    record = conn.execute("""SELECT json_extract(raw_data,'$.date','$.raw_data.date',
        '$.raw_data.zhong_prefix_effect.trade_date','$.raw_data.zhong_prefix_effect.evidence.quote_source',
        '$.raw_data.zhong_prefix_effect.evidence.quote_fetched_at','$.raw_data.zhong_prefix_effect.evidence.quotes')
        FROM daily_market WHERE date=?""", (day,)).fetchone()
    if not record:
        return []
    envelope_day, raw_day, quote_day, source, stamp, rows = json.loads(record[0])
    if (envelope_day != day or raw_day != day or quote_day != day or source != "tushare:daily"
            or not isinstance(rows, list) or not isinstance(stamp, str)):
        return []
    at = datetime.fromisoformat(stamp)
    at = at.astimezone(SHANGHAI) if at.tzinfo else at.replace(tzinfo=SHANGHAI)
    return rows if at.date().isoformat() == day and at.time() >= time(15) else []


def study(db_path, reports, as_of, *, log_path=RUN_LOG, now=None):
    from services.review_feedback_trends import _calendar

    reports = Path(reports)
    now = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    requested = date.fromisoformat(as_of)
    result = dict(as_of=as_of, calendar=False, effective_day=None, points=[], paired_days=0,
                  groups={}, latest_signal=None)
    if requested > now.date():
        result["gap"] = "请求日期晚于上海当前日期"
        return result
    before_close = requested == now.date() and now.time() < time(15)
    through = requested - timedelta(days=1) if before_close else requested
    days = _calendar(db_path, through.isoformat())
    if not days:
        return result
    effective = days[-1]
    result.update(calendar=True, effective_day=effective)
    total = {g: [] for g in GROUPS}
    root = reports / "board-break"
    needed = {d for d in days[1:] if not (root / "published" / (d + ".json")).exists()}
    logs = _logged_runs(log_path, needed) if needed else {}
    with closing(get_readonly_connection(db_path)) as conn:
        conn.execute("BEGIN")
        try:
            row = conn.execute("SELECT json_extract(raw_data,'$.raw_data.sector_concept') FROM daily_market WHERE date=?", (effective,)).fetchone()
            concept = json.loads(row[0]) if row and row[0] else {}
        except (ValueError, sqlite3.Error):
            concept = {}
        result["leaders"] = readiness_summary(effective, concept, reports / "daily-leaders")
        for prior, source, obs in zip(days, days[1:], days[2:]):
            text, at = _original(root, source, obs, logs)
            point = dict(source=source, date=obs, recorded_at=at, status="事前原榜缺失", groups={})
            result["points"].append(point)
            if not text:
                continue
            if text.startswith(f"# 断板反包 数据失败 · {source} "):
                point["status"] = "原榜来源失败"
                continue
            parsed = _parse()(text, source)
            point["sha256"] = parsed["digest"]
            if parsed["state"] == "missing-data" or parsed["prev_date"] != prior:
                point["status"] = "原榜校验失败"
                continue
            if not parsed.get("pk_only"):
                point["status"] = "旧版排名口径"
                continue
            rows = parsed["rows"]
            if not rows:
                point["status"] = "当日无候选"
                continue
            if parsed["pk_status"] != "ok" or parsed["invalid"] != 0:
                point["status"] = "PK 未完整完赛"
                continue
            try:
                quotes = _quotes(_load_day(conn, obs), {r["code"] for r in rows}, obs)
            except (ValueError, TypeError, sqlite3.Error):
                quotes = {}
            groups = {g: [] for g in GROUPS}
            for r in rows:
                groups["top" if r["pk_rank"] <= 3 else "rest"].append(quotes.get(r["code"], (None, None)))
            point["groups"] = {g: _stats(vals) for g, vals in groups.items()}
            if not all(groups.values()):
                point["status"] = "缺同日对照组"
            elif any(s["opens"] != s["n"] or s["closes"] != s["n"] for s in point["groups"].values()):
                point["status"] = "次日行情部分或缺失"
            else:
                point["status"] = "可比"
                result["paired_days"] += 1
                for g in GROUPS:
                    total[g].extend(groups[g])
        result["groups"] = {g: _stats(vals) for g, vals in total.items()}
    # 最新原榜也须有当时已发布的赛果。仅有文件名或未完赛不能列作待观察排名。
    tomorrow = (date.fromisoformat(effective) + timedelta(days=1)).isoformat()
    last_text, last_at = _original(root, effective, tomorrow, logs)
    if last_text:
        try:
            observed = datetime.fromisoformat(last_at)
            available = observed.tzinfo is not None and observed <= now and observed.astimezone(SHANGHAI).date().isoformat() == effective
        except ValueError:
            available = False
        if available:
            last = _parse()(last_text, effective)
            if (last.get("pk_only") and last["pk_status"] == "ok" and last["invalid"] == 0
                    and last["prev_date"] == days[-2]):
                result["latest_signal"] = effective
    return result


def _pct(value):
    return "—" if value is None else f"{value:.2f}%"


def render(result):
    html = ['<div data-pk-rank-feedback="v1"><h3>断板反包 PK 排名的次日表现</h3>']
    if not result["calendar"]:
        reason = result.get("gap", "交易日历不足，无法核验前后开放日")
        return "".join(html) + f'<p>{escape(reason)}。</p></div>'
    count = len(result["points"])
    html.append(f'<p>[事实] 截至最近已收盘的开放日 {escape(result["effective_day"])}，{result["paired_days"]}/{count} 个反馈日可完整对照。'
                '每只股票在每个入选日算一个样本，名次并列全部保留。开盘涨幅以次日行情昨收为基准。</p>')
    html.append('<table><thead><tr><th>原榜分组</th><th>开盘涨幅中位数</th><th>收盘上涨数 / 有效数</th><th>收涨占比</th></tr></thead><tbody>')
    for g, name in (("top", "PK 前三（含并列）"), ("rest", "同日其余候选")):
        s = result["groups"][g]
        bar = '' if s["up_pct"] is None else f'<meter min="0" max="100" value="{s["up_pct"]}" aria-label="收盘上涨占比"></meter>'
        html.append(f'<tr><td>{name}</td><td>{_pct(s["open_median"])}</td><td>{s["up"]} / {s["closes"]}</td><td>{bar}{_pct(s["up_pct"])}</td></tr>')
    directions = []
    for point in result["points"]:
        if point["status"] == "可比":
            top, rest = (point["groups"][g] for g in GROUPS)
            directions.append(top["up"] * rest["closes"] - rest["up"] * top["closes"])
    html.append('</tbody></table>')
    if directions:
        ahead = sum(v > 0 for v in directions)
        html.append(f'<p>按日比较收涨占比，前三组领先 {ahead} 天、持平 {directions.count(0)} 天、落后 {sum(v < 0 for v in directions)} 天。</p>')
    html.append(f'<details class="evidence" data-as-of="{result["effective_day"]}" '
                f'data-items="{count}" data-evidence-kind="pk-rank-feedback">'
                '<summary>逐日覆盖、有效分母与未纳入原因</summary><div class="evidence-body"><div class="table-scroll-shell">'
                '<table><thead><tr><th>原榜日 → 反馈日</th><th>状态</th><th>前三</th><th>其余</th></tr></thead><tbody>')
    for p in result["points"]:
        cells = []
        for g in GROUPS:
            s = p["groups"].get(g)
            cells.append('—' if not s else f'{s["n"]} 只 · 开盘 {_pct(s["open_median"])}（{s["opens"]}） · 收涨 {s["up"]}/{s["closes"]}')
        html.append(f'<tr><td>{p["source"]} → {p["date"]}</td><td>{escape(p["status"])}</td>'
                    f'<td>{cells[0]}</td><td>{cells[1]}</td></tr>')
    html.append('</tbody></table></div></div></details>')
    if result["latest_signal"]:
        html.append(f'<p>{escape(result["latest_signal"])} 原榜尚待下一个开放日反馈。</p>')
    leader = result.get("leaders", {})
    if leader:
        day = escape(leader.get("latest") or "待核验")
        text = {"archive_gap": "盘后来源有缺口", "ready": "已生成就绪稿", "blocked": "已到截止时间",
                "unverified": "尚无可核验的当日就绪稿"}[leader["state"]]
        detail = " · ".join(escape(str(leader[k])) for k in ("source", "reason") if leader.get(k))
        attempts = f' · 已检查 {leader["attempts"]} 次' if leader.get("attempts") else ""
        html.append(f'<p data-daily-leaders-readiness="v1"><strong>每日最票</strong>　{text} {detail}{attempts}。最近通过就绪检查的定时稿为 {day}。</p>')
    return "".join(html) + "</div>"
