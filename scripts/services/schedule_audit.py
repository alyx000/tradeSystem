"""从现有本地回执汇总调度质量。没有采集、发送、业务写入或模型调用。"""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta
import hashlib
import json
import math
import re
import sqlite3
import tomllib
from zoneinfo import ZoneInfo

from db.connection import get_readonly_connection
from providers.post_close_quotes import JOBS
from services import schedule_health
from services.board_break_intraday import store
from services.board_break_intraday.windows import WINDOWS
from services.daily_leaders.store import readiness_summary
from services.shape_pilot import pilot, review
from tools.tgb_wide_range_archive import read_receipt

TZ = ZoneInfo("Asia/Shanghai")
INVALID = (KeyError, TypeError, ValueError, OSError, AttributeError, OverflowError, RecursionError)
SLOTS = ("0935", "1400", "1450", "2015")
LABELS = {
    "system-preflight": "盘前系统健康检查",
    "evening-scans": "晚间选股",
    "calendar-sync": "宏观事件日历", "today-pre": "盘前主批次", "recommend": "行业推荐",
    "tzzb-executions-sync": "成交流水同步", "cognition-digest": "交易认知",
    "intraday-events": "盘中异动与采样", "opening-auction-brief": "竞价简报",
    "board-break-intraday": "断板反包盘中复核", "course-models": "课程三模式",
    "midday-review-sync": "午间复盘同步", "storage-maintenance": "每周存储维护",
    "tail-scan": "尾盘强势扫描", "ma-breakout": "均线二波", "monthly-pattern-monitor": "月线日监控",
    "today-post": "盘后主批次", "macro-flash": "宏观快讯", "holdings-checkup": "持仓体检",
    "volume-watch": "成交额集中度", "daily-leaders": "每日最票候选", "market-indicators": "盘后市场指标",
    "board-break": "断板反包盘后复核", "trend-leader": "趋势主升", "value-watch": "价值观察",
    "string-yang": "串阳首阴", "market-followup": "盘面跟踪", "earnings-digest": "业绩预告与快报",
    "pattern-scan": "形态扫描 · 六组复核", "monthly-pattern": "月线月度扫描",
    "no-new-low": "七天横盘 · 成绩单收尾", "intraday-summary": "半小时盘面与课程采样",
    "intraday-monitor": "盘中价位与指数监控",
}
AGENTS = {
    "交易日午间QQ课程资料归档": "qq-noon",
    "每日盘后情绪变化与核心生命周期分析": "emotion-leader", "宽幅震荡模式采集核对": "wide",
    "堆量与涨停后缩量回调双阶段观察": "volume", "交易系统每周缓存清理": "cleanup",
    "盘后采集校验 Agent": "inspection", "每日百度网盘课程文稿归档": "baidu",
    "每日量化研究 · 连续验证": "quant", "tradeSystem 每日代码巡检、自动合并与报告": "audit",
    "鞠磊燃气季节性观察提醒": "gas", "开盘啦百日新高与商品现货日报": "kaipanla",
    "每日慧博研报速读（Computer Use）": "huibo", "同花顺「今日观察」「情绪核心」盘后 MA20 清理": "watch",
    "每日QQ课程资料归档": "qq", "20:25 韭研公社题材板块证据采集": "jiuyan",
}


def require(value):
    if not value:
        raise ValueError("回执身份、时刻或内容不符")


def inventory(home):
    """只显示本项目已登记的名称，不输出自动化内容或个人任务。"""
    items = {}
    for job, label in LABELS.items():
        p = home / "Library/LaunchAgents" / f"com.alyx.tradesystem.{job}.plist"
        if p.is_file():
            items[job] = ("launchd", label)
    for p in (home / ".codex/automations").glob("*/automation.toml"):
        try:
            cfg = tomllib.loads(p.read_text())
            name = cfg["name"]
            if cfg["status"] == "ACTIVE" and name in AGENTS:
                items[AGENTS[name]] = ("Codex", name)
        except INVALID:
            continue
    return items


def open_days(root, end):
    days, unknown = [], []
    try:
        with closing(get_readonly_connection(root / "data/trade.db")) as db:
            cal = dict(db.execute("SELECT date,is_open FROM trade_calendar WHERE exchange='SSE' AND date BETWEEN ? AND ?",
                                  (end.replace(day=1).isoformat(), end.isoformat())))
    except (sqlite3.Error, OSError):
        cal = {}
    for n in range(1, end.day + 1):
        day = end.replace(day=n).isoformat()
        if cal.get(day) == 1:
            days.append(day)
        elif cal.get(day) != 0:
            unknown.append(day)
    return days, unknown


def stamp(value, day):
    t = datetime.fromisoformat(value)
    require(t.tzinfo is not None and t <= datetime.now(TZ) and t.astimezone(TZ).date().isoformat() == day)
    return t.astimezone(TZ)


def read(path):
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 20_000_000:
        raise ValueError("回执不可用")
    return json.loads(path.read_bytes())


def course(base, day, slot):
    folder = base / "course-models/scheduled/runs" / day / slot
    scan = read(folder / "scan.json")
    require(scan["day"] == day and scan["slot"] == slot and scan["sample"] is False
            and scan["input_by"] in ("launchd", "codex_automation")
            and scan["status"] in ("complete", "partial", "source_failed"))
    event = dict(status=scan["status"], slot=slot, sent=None, legacy=scan["input_by"] == "codex_automation")
    try:
        receipt = read(folder / "receipt.json")
        attempt = stamp(receipt["attempted_at"], day)
        cutoff = datetime.fromisoformat(f"{day}T{slot[:2]}:{slot[2:]}").replace(tzinfo=TZ)
        card = (folder / "card.md").read_text()
        require(cutoff <= attempt < cutoff + timedelta(minutes=30 if slot == "2015" else 5)
                and receipt["input_by"] == scan["input_by"] and scan["card"] == card and card
                and type(receipt["http_status"]) is int and receipt["http_status"] == 200
                and type(receipt["errcode"]) is int and hashlib.sha256(card.encode()).hexdigest() == receipt["card_sha256"])
        if receipt["status"] == "sent" and receipt["errcode"] == 0:
            event.update(sent=1, at=attempt.strftime("%H:%M"))
        elif receipt["status"] == "failed" and receipt["errcode"] != 0:
            event.update(delivery_failed=True)
    except INVALID:
        pass
    return event


def board(base, day, stage):
    root = base / "board-break-intraday"
    folder = root / "live" / day / stage
    choices = list(folder.glob("*/manifest.json"))
    require(len(choices) == 1)
    result, digest = store.load(choices[0])
    require((result["date"], result["mode"], result["stage"]) == (day, "live", stage)
            and result["input_by"] in ("USER", "launchd", "codex_automation"))
    cutoff = datetime.fromisoformat(f"{day}T{WINDOWS[stage].cutoff}").replace(tzinfo=TZ)
    start = stamp(result["started_at"], day)
    end = stamp(result["finished_at"], day)
    require(stamp(result["cutoff"], day) == cutoff and cutoff <= start <= end)
    event = dict(status=result["status"], slot=stage, sent=None, legacy=result["input_by"] != "launchd",
                 at=end.strftime("%H:%M"), seconds=(end-start).total_seconds())
    try:
        r = read(root / "delivery" / f"{day}-{stage}-result.json")
        pages = r["pages"]
        sent_at = stamp(r["at"], day)
        require(r["manifest_sha256"] == digest and r["report_status"] == result["status"]
                and r["input_by"] == result["input_by"] and sent_at >= end
                and r["message_kind"] in ("report", "status"))
        if r["status"] == "failed" and pages and (pages[-1]["status"] == "not_sent"
                or store._platform_status(pages[-1]["platform"]) == "failed"):
            event.update(delivery_failed=True)
        require(r["status"] == "sent"
                # 发送意图登记后，渲染耗时仍可能令完整报告切换为延迟状态通知。
                and (r["message_kind"] == "status" or
                     (result["status"] == "complete" and sent_at <= cutoff + timedelta(seconds=600)))
                and all(type(r[k]) is int for k in ("pages_total", "pages_sent", "pages_attempted", "pages_unattempted"))
                and r["pages_total"] == r["pages_sent"] == r["pages_attempted"] == len(pages) > 0
                and r["pages_unattempted"] == 0 and all(type(v["page"]) is int and v["page"] == i
                    and v["status"] == "sent" and store._platform_status(v["platform"]) == "sent"
                    for i, v in enumerate(pages, 1)))
        event.update(sent=1, pages=len(pages), status_only=r["message_kind"] == "status")
    except INVALID:
        pass
    return event


def shape(base, day):
    run = pilot.read(base / "shape-pilot/scheduled" / day / "report.json")
    require(run["mode"] == "scheduled" and run["date"] == run["run_day"] == day and run["input_by"] == "launchd"
            and run["version"] == review.VERSION and run["model"] == review.MODEL and isinstance(run["rows"], list))
    starts = stamp(run["started_at"], day)
    require(starts.date() >= pilot.START and pilot.in_window(starts)
            and type(run["ordinal"]) is int and 1 <= run["ordinal"] <= pilot.TRIAL_DAYS)
    try:
        with closing(get_readonly_connection(base.parent / "trade.db")) as db:
            _, ordinal = pilot.calendar(db, day, scheduled=True)
    except sqlite3.Error as exc:
        raise ValueError("试点日历不可核验") from exc
    require(run["ordinal"] == ordinal)
    pilot.budget([run], day[:7])
    metered = []
    for item in run["rows"]:
        if "usage" not in item:
            continue
        u = item["usage"]
        require(type(u["estimated_writes"]) is bool and all(type(u[k]) is int for k in
                ("cached_tokens", "write_tokens", "input_tokens", "output_tokens", "micro_usd")))
        details = {"cached_tokens": u["cached_tokens"]}
        if u["estimated_writes"] is False:
            details["cache_write_tokens"] = u["write_tokens"]
        usage = review.usage({"usage": {"input_tokens": u["input_tokens"], "output_tokens": u["output_tokens"],
                                       "input_tokens_details": details}})
        require(usage == u and type(u["micro_usd"]) is int and re.fullmatch("[0-9a-f]{64}", item["input_sha256"]))
        metered.append((item["input_sha256"], usage))
    return dict(status=run["status"], at=starts.strftime("%H:%M"), ordinal=run["ordinal"],
                usage=metered, unmetered=len(run["rows"]) - len(metered))


def daily(base, day, job):
    if job == "daily-leaders":
        out = readiness_summary(day, {}, base / job)
        require(out["state"] in ("blocked", "ready"))
        event = dict(status=out["state"], attempts=out.get("attempts"))
        if out["state"] == "blocked":
            # 只转交可公开的原因分类和经校验的概念缺码，禁止转发任意上游错误。
            if out.get("source") in ("sector_concept", "sector_industry", "limit_step", "limit_cpt_list"):
                event["source"] = out["source"]
            if (out.get("source") == "sector_concept" and
                    re.fullmatch(r"概念日线未完整覆盖目录 \d{1,5}/\d{1,5}，缺 \d{6}\.TI", str(out.get("reason")))):
                event["gap"] = out["reason"]
        return event
    if job == "emotion-leader":
        v = read(base / job / (day + ".json"))
        require(v["date"] == day and v["input_by"] == "codex_automation")
        return dict(status=v["status"], at=stamp(v["generated_at"], day).strftime("%H:%M"),
                    recovered=len(v.get("recovered_sources", [])))
    if job == "volume":
        folder = base / "volume-buildup/runs" / day
        v = read(folder / "run-receipt.json")
        require(v["input_by"] == "codex_automation" and v["run_date"] == day
                and v["artifact_sha256"]["report.json"] == hashlib.sha256((folder / "report.json").read_bytes()).hexdigest())
        return dict(status=v["status"], at=stamp(v["completed_at"], day).strftime("%H:%M"))
    if job == "wide":
        v = read_receipt(base / "tgb-wide-range/runs" / day)
        require(v["run_date"] == day and v["input_by"] == "automation-5" and v["run_kind"] == "scheduled")
        return dict(status=v["status"], at=stamp(v["verified_at"], day).strftime("%H:%M"))
    raise ValueError("未知任务")

def score(base, day):
    from backtest.scorecard import storage
    from backtest.scorecard.brief import render_brief
    root = base / "backtest"
    valid = []
    for folder in (root / "scorecards").glob("sc-" + day.replace("-", "") + "-*"):
        meta = storage.load(root, folder.name)
        request = meta["request"]
        if request.get("input_by") == "launchd" and request.get("standard") is True:
            require(meta["date"] == day and request["lookback"] == 36)
            valid.append(meta)
    require(len(valid) == 1)
    m = valid[0]
    created = stamp(m["created_at"], day)
    require(created.strftime("%H:%M") >= "23:20")
    doc = json.loads(storage.read(root, m["score_id"], "scorecard.json"))
    require(all(doc[k] == m[k] for k in ("date", "schema", "status", "today_status", "today_signals", "signals", "start"))
            and doc["strategies"] == m["request"]["strategies"])
    event = dict(status=m["today_status"], at=created.strftime("%H:%M"), score_id=m["score_id"], sent=None)
    event["today_states"] = doc.get("today_states")
    try:
        notification = read(root / "dingtalk" / (day + ".json"))
        body = render_brief(doc)
        texts = (body, body.replace("详情见桌面「回测看板」。", "看板更新异常，请核对日期。"))
        require(notification["text_sha256"] in {hashlib.sha256(text.encode()).hexdigest() for text in texts}
                and notification["date"] == day and notification["score_id"] == m["score_id"]
                and notification["channel"] == "dingtalk"
                and created <= stamp(notification["started_at"], day) <= stamp(notification["finished_at"], day))
        if notification["status"] == "sent":
            event["sent"] = 1
        elif notification["status"] == "failed":
            event["delivery_failed"] = True
    except INVALID:
        pass
    return event


def downstream(base, event):
    """只读最新标准成绩单的严格分组，各策略、时槽、规则独立列示。"""
    from backtest.scorecard import storage
    data = json.loads(storage.read(base / "backtest", event["score_id"], "scorecard.json"))
    require(data["date"] == event["day"] and data["today_status"] == event["status"])
    rows = []
    for row in data["rows"]:
        if row["cohort"] != "all" or row["origin"] != "archive":
            continue
        horizon = row["scopes"]["strict"]["horizons"].get("1", {})
        n, days, mean = horizon.get("n"), horizon.get("days"), horizon.get("mean_daily")
        valid = (type(n) is int and n > 0 and type(days) is int and days > 0
                 and type(mean) in (float, int) and math.isfinite(mean))
        linked = {r["day"] for r in row["daily"] if r.get("batch") and r["day"] in data["days"]}
        rows.append(dict(title=row["title"], stage=row["stage"], key=row["id"], linked=len(linked),
                         n=n if valid else None, days=days if valid else None, mean=mean if valid else None))
    return dict(start=data["start"], day=data["date"], status=data["status"], rows=rows)


def quote_log(path, days):
    """按实际日期逐行计数。只读固定标签，不导出日志内容。"""
    actions = Counter()
    fresh = 0
    allowed = {d.replace("-", "") for d in days}
    try:
        with path.open("rb") as stream:
            for line in stream:
                if b"[market_daily_quotes]" not in line and b"[post-close-quotes]" not in line:
                    continue
                day = line[:10].replace(b"-", b"").decode("ascii", errors="replace")
                if day not in allowed or not b"20:00" <= line[11:16] <= b"23:59":
                    continue
                if re.search(rb"\[market_daily_quotes\] " + day.encode() + rb" ", line):
                    fresh += 1
                m = re.search(rb"\[post-close-quotes\] day=(\d{8}) job=([a-z-]+) action=(hit|miss|busy|bypass|stored|rejected)\s*$", line)
                if m and m[1].decode() == day and m[2].decode() in JOBS:
                    actions[m[2].decode(), m[3].decode()] += 1
    except OSError:
        return {}, None
    by_job = {}
    for job in JOBS:
        total = sum(actions[job, a] for a in ("hit", "miss", "busy", "bypass"))
        if total:
            by_job[job] = dict(requests=total, hits=actions[job, "hit"], rejected=actions[job, "rejected"])
    return by_job, fresh or None


def report(root, end, home):
    base = root / "data/reports"
    days, unknown = open_days(root, end)
    jobs = inventory(home)
    events = {job: [] for job in jobs}
    gaps = Counter()
    for day in days:
        readers = [
            ("pattern-scan", shape, ()), ("no-new-low", score, ()),
            *(("course-models", course, (slot,)) for slot in SLOTS),
            *(("board-break-intraday", board, (stage,)) for stage in WINDOWS),
            *((job, daily, (job,)) for job in ("daily-leaders", "emotion-leader", "volume", "wide")),
        ]
        for job, reader, extra in readers:
            try:
                entry = reader(base, day, *extra)
                require(entry["status"] in ("partial", "source_failed", "missing_data", "complete", "ready",
                                             "ok", "blocked", "skipped", "empty", "failed", "unverified"))
                events.setdefault(job, []).append(dict(day=day, **entry))
            except INVALID:
                gaps[job] += 1
    signals = None
    if events.get("no-new-low"):
        try:
            signals = downstream(base, events["no-new-low"][-1])
        except INVALID:
            pass
    meters = [u for r in events.get("pattern-scan", []) for u in r["usage"]]
    usage = None
    if meters:
        usage = dict(calls=len(meters), unique=len({k for k, _ in meters}),
                     inputs=sum(u["input_tokens"] for _, u in meters),
                     outputs=sum(u["output_tokens"] for _, u in meters),
                     micro_usd=sum(u["micro_usd"] for _, u in meters))
    quotes, fresh = quote_log(root / "scripts/trade_system.log", days)
    if "evening-scans" in jobs and "trend-leader" not in jobs and "trend-leader" in quotes:
        quotes["evening-scans"] = quotes.pop("trend-leader")
    tasks = []
    names = {**LABELS, **{job: name for name, job in AGENTS.items()}}
    live = schedule_health.loaded(root, home)
    for job, runs in events.items():
        state = live.get(job, "未加载") if live is not None and job in jobs else None
        health = (schedule_health.summarize(root, home, job, end, datetime.now(TZ), state)
                  if job in LABELS else None)
        states = Counter(x["status"] for x in runs)
        times = [x["seconds"] for x in runs if "seconds" in x]
        verified = [x for x in runs if x.get("sent") == 1]
        last = max((r["day"] + " " + r.get("at", "") for r in runs), default=None)
        tasks.append(dict(key=job, label=names[job], origin=jobs.get(job, ("历史",))[0],
                          health=health, issues=schedule_health.daily_issues(runs, end, health),
                          runs=len(runs) or None, last=last, states=dict(states), gaps=gaps.get(job),
                          legacy=sum(bool(r.get("legacy")) for r in runs),
                          seconds=sum(times)/len(times) if times else None, timed=len(times),
                          sent=len(verified) or None, status_only=sum(bool(r.get("status_only")) for r in verified),
                          pages=sum(r.get("pages", 0) for r in verified) or None,
                          attempts=sum(r.get("attempts") or 0 for r in runs) or None,
                          slots=dict(Counter(r["slot"] for r in runs if "slot" in r)),
                          recovered=sum(r.get("recovered", 0) for r in runs) or None,
                          quotes=quotes.get("market-timing" if job == "market-indicators" else job)))
    shape_runs = events.get("pattern-scan", [])
    return dict(end=end.isoformat(), open_days=len(days), unknown_dates=unknown, tasks=tasks,
                inventory=dict(Counter(source for source, _ in jobs.values())), usage=usage, signals=signals,
                ordinal=shape_runs[-1]["ordinal"] if shape_runs else None,
                unmetered=sum(r["unmetered"] for r in shape_runs) if shape_runs else None,
                fresh=fresh, requests=sum(q["requests"] for q in quotes.values()) if quotes else None,
                hits=sum(q["hits"] for q in quotes.values()) if quotes else None)
