"""盘前检查与收尾核对。只从本机只读连接、调度配置和原任务证据取数。"""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta
import json
import os
import shutil
import sys

from check_ai_workflows import launch_jobs
from db.connection import get_readonly_connection
from ingest.coverage import audit as coverage
from providers.adj_factor_evidence import interface_factors
from services import schedule_audit as audit, schedule_health as clocks
from services.board_break_intraday import data as board_data
from services.intraday_events.archive import read_report
from services.intraday_events.limit_down_book import SLOTS as EVENT_SLOTS
from services.intraday_summary.archive import read_previous_report
from services.intraday_summary.schedule import SLOTS as SUMMARY_SLOTS
from tools import task_evidence, ths_watchlist
from utils.post_archive import read_archive

TZ = audit.TZ
BAD = task_evidence.PROBLEMS + (ImportError, RuntimeError)
GOOD = {"ok", "complete", "ready", "empty", "sent"}
ALERT = {"failed", "source_failed", "blocked", "missing_data", "attention"}
STATES = dict(ok="正常", complete="完整", empty="有效空", ready="已就绪", sent="已送达",
              failed="失败", source_failed="来源失败", blocked="阻断", missing_data="数据缺失",
              partial="部分覆盖", unverified="未核验", status_only="仅送达状态通知",
              skipped="跳过", pending="待披露", attention="需检查", uncomputed="未计算")
# 部分证据不作为失败，缺失执行记录也不能推定未启动。
HISTORY = 5
PHASES = {"pre": "盘前系统健康检查", "close": "全系统运行质量检查"}


def row(key, label, state, detail="", cause=""):
    return dict(key=key, label=label, state=state, detail=detail, cause=cause or state)


def calendar(db, day):
    """只跨越明确休市的日期。未知或重复日期截断向前追溯。"""
    flags = {}
    for d, value in db.execute(
        "SELECT date,is_open FROM trade_calendar WHERE exchange='SSE' AND date BETWEEN ? AND ?",
        ((day-timedelta(days=40)).isoformat(), (day+timedelta(days=14)).isoformat()),
    ):
        flags[d] = value if d not in flags and type(value) is int and value in (0, 1) else None
    previous = []
    for offset in range(1, 41):
        d = (day-timedelta(days=offset)).isoformat()
        if flags.get(d) is None or len(previous) >= HISTORY-1:
            break
        if flags[d]:
            previous.append(d)
    missing = sum(flags.get((day+timedelta(days=i)).isoformat()) is None for i in range(1, 15))
    return flags.get(day.isoformat()), previous, missing


def compare(rows, history):
    """同任务、同槽、同原因。无记录、不同原因、日历缺口均中断。"""
    days = [{r["key"]: r for r in one} for one in history]
    result = []
    for r in rows:
        key = r["key"]
        count = 0
        if r["state"] in ALERT | {"partial", "unverified", "status_only"}:
            count = 1
            for prior in days:
                if key not in prior or (prior[key]["state"], prior[key]["cause"]) != (r["state"], r["cause"]):
                    break
                count += 1
        recovered = bool(days and r["state"] in GOOD and
                         days[0].get(key, {}).get("state") in ALERT | {"partial", "status_only"})
        result.append(dict(r, days=count, recovered=recovered))
    return result


def process(root, job, label, day, now, plan):
    """对照当日安装时钟。多时段分别消耗启动证据，不能以启动总数代替。"""
    key = "run." + job
    if plan == "当日无时点":
        return row(key, label, "skipped", plan)
    if job in clocks.PASSIVE or not plan:
        return row(key, label, "unverified", "独立入口无逐次计时" if plan else "时钟不可核")
    base = root / "data/runs"
    grouped = job in clocks.GROUPS
    files = ((base / "report-slots" / job).glob(f"{day}-*.log") if grouped else
             (base / "schedule" / str(day)).glob(job + ".*.start"))
    starts, problems, errors = [], [], []
    for path in files:
        try:
            start, end, rc = clocks._slot(path) if grouped else clocks._single(path, job)
            if not (start <= now and (end is None or start <= end <= now)):
                raise ValueError
            starts.append(start.astimezone(TZ).strftime("%H:%M"))
            if rc is not None and rc != 0:
                errors.append(f"{starts[-1]} 退出 {rc}")
            if end is None:
                problems.append(starts[-1])
        except clocks.LaunchIssue as exc:
            errors.append("过窗" if str(exc) == "expired" else "启动失败")
        except BAD:
            problems.append("不可读")
    interval = plan.startswith("每 ")
    missing = []
    for slot in [] if interval else plan.split("、"):
        if slot in starts:
            starts.remove(slot)
        else:
            missing.append(slot)
    if errors or problems or missing:
        details = []
        if errors:
            details.append("、".join(sorted(errors)))
        if problems:
            details.append("起止记录不完整 " + "、".join(sorted(problems)))
        if missing:
            details.append("缺准点启动证据 " + "、".join(missing))
            if starts:
                details.append("另有延迟或额外启动 " + "、".join(sorted(starts)))
        text = "，".join(details)
        return row(key, label, "failed" if errors else "unverified", text, "start:"+text)
    if interval:
        return row(key, label, "unverified", f"已见 {len(starts)} 次启动，间隔唤醒不推算应有次数", "interval")
    if starts:
        return row(key, label, "attention", f"额外启动 {len(starts)} 次，核对是否重复执行", "extra")
    return row(key, label, "ok", f"{plan} 启动且退出码为 0")


def jobs(root, home, day, now, phase):
    rows = []
    active = audit.inventory(home)
    installed = {j["name"]: j for j in launch_jobs(root, home / "Library/LaunchAgents")}
    for job, label in audit.LABELS.items():
        if job in clocks.EVENING:
            continue
        info = installed.get(job)
        plan = clocks.planned(home, job, day)
        if not info:
            rows.append(row("launch." + job, label, "blocked", "未找到已登记的本机配置", "install"))
            continue
        if info["check"] != "一致":
            rows.append(row("launch." + job, label, "attention", "模板与加载入口或时钟" + info["check"], "clock"))
        elif phase == "pre":
            rows.append(row("launch." + job, label, "ok", "加载入口与时钟一致 · " + (plan or "时点待核")))
        if phase == "close" and day == now.date():
            rows.append(process(root, job, label, day, now, plan))
        elif phase == "close":
            rows.append(row("run."+job, label, "unverified", "历史日不按现有时钟推断漏跑"))
    for job, (origin, label) in active.items():
        if origin == "Codex" and job not in ("wide", "volume", "emotion-leader"):
            rows.append(row("agent."+job, label, "unverified", "配置启用，未接入独立执行回执"))
    return rows


def deliveries(root, day):
    """适配器计数是辅助证据。未接入、无计量或静默不判为漏发。"""
    rows = []
    for job, label in audit.LABELS.items():
        path = root / "data/runs/schedule" / day / (job + ".counts")
        if not path.is_file():
            continue
        try:
            counts = clocks._counts(path)
            requests = counts["ding_attempt"]
            if requests:
                ack = counts["ding_ack"]
                state = "ok" if requests == ack else "unverified"
                rows.append(row("send.meter."+job, label+" · 渠道计数", state,
                                f"请求 {requests} 次，平台确认 {ack} 次。与专项回执可能重叠"))
        except BAD:
            rows.append(row("meter."+job, label+" · 渠道计数", "unverified", "计量文件异常"))
    return rows


def intraday(base, day):
    slots = {}
    damaged = 0
    for path in (base / "intraday-events" / day).glob("*/receipt.json"):
        try:
            receipt = audit.read(path)
            if receipt["input_by"] != "launchd":
                continue
            at = audit.stamp(receipt["scheduled_at"], day)
            slot = at.hour * 60 + at.minute
            audit.require(slot in EVENT_SLOTS and not (at.second or at.microsecond))
            report = read_report(path.parent, receipt)
            audit.require(report["status"] in ("complete", "partial", "source_failed"))
            if slot in slots:
                slots[slot] = None
                continue
            slots[slot] = (report["status"], "unverified")
        except BAD:
            damaged += 1
            continue
        try:
            ack = audit.read(path.with_name("delivery.json"))
            audit.require(ack["trade_date"] == day and ack["input_by"] == "launchd" and
                          ack["batch"] == receipt["batch"] and ack["report_sha256"] == receipt["sha256"]
                          and audit.stamp(ack["recorded_at"], day) >= at)
            audit.require(ack["status"] in ("accepted", "quiet", "no_comparison", "expired", "unconfigured"))
            if ack["status"] == "accepted":
                audit.require(isinstance(ack["content"], str) and ack["content"].strip())
            slots[slot] = (report["status"], ack["status"])
        except BAD:
            pass
    missing = [f"{s//60:02d}:{s%60:02d}" for s in EVENT_SLOTS if not slots.get(s)]
    coverage_counts = Counter(v[0] for v in slots.values() if v)
    delivery = Counter(v[1] for v in slots.values() if v)
    state = ("source_failed" if coverage_counts["source_failed"] else "unverified" if missing or damaged
             else "partial" if coverage_counts["partial"] else "complete")
    summary = (f"完整 {coverage_counts['complete']}，部分 {coverage_counts['partial']}，"
               f"来源失败 {coverage_counts['source_failed']}，异常回执 {damaged}")
    if missing:
        summary += "，缺失或冲突 " + "、".join(missing)
    sample_key = ",".join(f"{s}-{v[0]}" for s, v in sorted(slots.items()) if v and v[0] != "complete")
    rows = [row("intraday.samples", "盘中十分钟采样", state, summary,
                f"receipt:{sample_key}:{missing}:{damaged}")]
    quiet = delivery["quiet"] + delivery["no_comparison"]
    missed = delivery["expired"] + delivery["unconfigured"]
    unknown = len(EVENT_SLOTS) - delivery["accepted"] - quiet - missed
    send_key = ",".join(f"{s}-{v[1]}" for s, v in sorted(slots.items())
                        if v and v[1] not in ("quiet", "no_comparison", "accepted"))
    rows.append(row("send.samples", "盘中异动投递", "failed" if missed else "unverified" if unknown else "ok",
                    f"接收 {delivery['accepted']}，静默或无对照 {quiet}，过期或未配置 {missed}，待核 {unknown}",
                    f"send:{send_key}:{missing}"))
    gaps, partial = [], []
    for slot in SUMMARY_SLOTS:
        if slot.kind == "summary":
            data = read_previous_report(base / "intraday-summary", day=day, slot=slot.label)
            if data is None:
                gaps.append(slot.label)
            elif data["interval"]["status"] == "partial":
                partial.append(slot.label)
    rows.append(row("intraday.summaries", "盘中半小时报告", "unverified" if gaps else "partial" if partial else "ok",
                    f"部分 {len(partial)} 份，未核实 " + ("、".join(gaps) or "无"), f"receipt:{gaps}:{partial}"))
    return rows


def factor_gap(db, day, now):
    """调用方已验每日指标回包。额外要求同日唯一、正有限的逐证券因子覆盖该名单。"""
    try:
        factors, _ = interface_factors(day, now.date().isoformat(), connection=db)
        if not factors:
            return "日期、取得时刻、唯一性或因子数值未核实"
        payload = db.execute(
            "SELECT payload_json FROM raw_interface_payloads WHERE interface_name='daily_basic' "
            "AND stage='post_core' AND biz_date=? AND target_date=? ORDER BY id DESC LIMIT 1",
            (day, day)).fetchone()
        codes = {s["ts_code"] for s in json.loads(payload[0])["rows"]}
        audit.require(codes)
        if codes - factors.keys():
            return f"每日指标中 {len(codes - factors.keys())} 只缺有效因子"
    except BAD:
        return "缺少同日可比名单"
    return None


def market(root, db, day, now, phase):
    """读原检查工具，不调用修复、联网、模型或推送。"""
    rows = []
    try:
        result = task_evidence.post(root, db, day)
        gaps = result["attention"]
        text = f"{day} 两份归档" + ("一致" if result["same"] else "不一致")
        if result["nonfinite_blocks"]:
            text += f"，非有限数涉及 {result['nonfinite_blocks']} 个字段"
        if gaps:
            text += "，待核 " + "、".join(gaps)
        state = "blocked" if not result["same"] else "partial" if gaps or result["nonfinite_blocks"] else "ok"
        rows.append(row("post", "盘后归档", state, text, "mismatch" if not result["same"] else ",".join(sorted(gaps))))
    except BAD:
        rows.append(row("post", "盘后归档", "blocked", f"{day} 文件与数据库未能完成对账"))
    try:
        raw, _ = board_data.archive(db, day)
        for name, label in (("limit_up", "涨停名单"), ("limit_down", "跌停名单")):
            try:
                stocks = board_data.limit_rows(raw, day, name)
                rows.append(row(name, label, "ok" if stocks else "empty", f"{day} 已核 {len(stocks)} 条"))
            except BAD:
                rows.append(row(name, label, "blocked", f"{day} 来源、日期或数量未通过校验"))
        strength = raw["market_strength"]
        audit.require(strength["trade_date"] == day and strength["status"] in ("complete", "partial")
                      and type(strength["coverage"]["valid_count"]) is int and strength["coverage"]["valid_count"] >= 4000)
        text = f"{day} 行情有效 {strength['coverage']['valid_count']} 条"
        if strength["status"] == "partial":
            text += "，市场强度指标部分覆盖"
        rows.append(row("quotes", "全市场行情与市场强度", strength["status"], text))
    except BAD:
        rows.append(row("quotes", "全市场行情", "blocked", f"{day} 行情覆盖或来源未核全"))
    try:
        result = coverage(db, day, day, None, None, now=now)
        audit.require(result["expected"] > 0 and not result["unknown_dates"] and not result["waiting_dates"])
        issues = {i["interface"]: i["reason"] for i in result["issues"]}
        if "adj_factor" not in issues:
            reason = ("缺少同日可比名单" if "daily_basic" in issues else factor_gap(db, day, now))
            if reason:
                issues["adj_factor"] = reason
        if phase == "close":
            rows.append(row("interfaces", "盘后默认接口", "partial" if issues else "ok",
                            f"已核非空回包 {result['verified']}/{result['expected']}，空值和待披露分列"))
        for name in sorted(set(issues) | {"daily_basic", "adj_factor"}):
            if phase == "pre" and name not in ("daily_basic", "adj_factor"):
                continue
            reason = issues.get(name)
            state = {"空回包": "empty", "待披露": "pending", "部分完成": "partial",
                     "采集失败": "source_failed", "未执行": "missing_data", None: "ok"}.get(reason, "attention")
            if name in ("daily_basic", "adj_factor") and reason:
                state = "blocked"
            label = {"daily_basic": "每日指标", "adj_factor": "复权因子"}.get(name, name)
            rows.append(row("ingest."+name, label, state, day+" "+(reason or "运行与原始回包一致"), reason))
    except BAD:
        rows.append(row("interfaces", "盘后接口与复权因子", "blocked", f"{day} 无法核对回包"))
    return rows


def prerequisites(root, previous):
    base = root / "data/reports"
    rows = []
    try:
        from services.board_break_intraday import service
        parent, _ = audit.store.load(audit.store.latest(base / "board-break-intraday", previous, "live"))
        audit.require(parent["schema"] == "board-break-intraday-v1" and parent["rules"] == service.RULES
                      and parent["rules_sha256"] == service.RULES_HASH and parent["candidate_coverage"] is True
                      and parent["status"] in ("complete", "partial") and isinstance(parent["candidates"], list))
        candidates = parent["candidates"]
        audit.require(type(parent["candidate_count"]) is int and not parent.get("unverified")
                      and all(isinstance(r, dict) and isinstance(r.get("code"), str) and r["code"].strip()
                              for r in candidates)
                      and parent["candidate_count"] == len(candidates) == len({r["code"] for r in candidates}))
        rows.append(row("parent.tail", "断板开盘复核", parent["status"],
                        f"{previous} 尾盘名单已核 {len(parent['candidates'])} 条"))
    except BAD:
        rows.append(row("parent.tail", "断板开盘复核", "blocked", f"{previous} 尾盘名单、覆盖或规则版本未通过"))
    try:
        from automations import course_models_daily as course
        audit.require(course.ROOT == base / "course-models/scheduled")
        parent = course.load_parent(previous)["report"]
        rows.append(row("parent.course", "课程次日复核", parent["status"],
                        f"{previous} 已核课程父池 {len(parent['hits'])} 条"))
    except BAD:
        rows.append(row("parent.course", "课程次日复核", "blocked", f"{previous} 缺少符合当前参数的课程父池"))
    return rows


def local_checks(root, day, now):
    rows = []
    try:
        import bootstrap_python
        version = (root / ".python-version").read_text().strip()
        expected = bootstrap_python.manifest_digest(version, (root / "scripts/requirements.txt").read_bytes())
        audit.require((root / ".runtime/python/current/.requirements-sha256").read_text().strip() == expected
                      and version == "%d.%d" % sys.version_info[:2]
                      and os.access(root / "scripts/project-python", os.X_OK))
        rows.append(row("python", "执行环境", "ok", "项目解释器与依赖清单匹配"))
    except BAD:
        rows.append(row("python", "执行环境", "blocked", "项目解释器或依赖清单不匹配"))
    try:
        free = shutil.disk_usage(root).free / 1024**3
        rows.append(row("space", "磁盘可用空间", "ok" if free >= 40 else "attention",
                        f"{free:.1f} GiB · 沿用存储维护的 40 GiB 门槛"))
    except OSError:
        rows.append(row("space", "磁盘可用空间", "unverified"))
    try:
        path = root / "data/pending_writes.json"
        pending = audit.read(path) if path.exists() else []
        audit.require(isinstance(pending, list))
        rows.append(row("pending", "等待同步", "attention" if pending else "ok", f"{len(pending)} 项"))
    except BAD:
        rows.append(row("pending", "等待同步", "attention", "队列格式或权限异常"))
    try:
        doc = read_archive(root / "daily" / day / "pre-market.yaml")
        audit.require(doc["date"] == day)
        stamp = datetime.fromisoformat(str(doc["generated_at"]))
        stamp = stamp.astimezone(TZ) if stamp.tzinfo else stamp.replace(tzinfo=TZ)
        audit.require(stamp.date().isoformat() == day and stamp.hour >= 7 and stamp <= now)
        rows.append(row("morning", "07:00 盘前归档", "ok", "事实日与归档日期一致"))
    except BAD:
        rows.append(row("morning", "07:00 盘前归档", "missing_data", "当日归档缺失或日期异常"))
    try:
        folder = root / "tmp/ths-watchlist"
        meta = folder.lstat()
        ok = (folder.resolve() == folder and folder.is_dir() and meta.st_uid == os.getuid()
              and not meta.st_mode & 0o077 and ths_watchlist.session_exists(folder / "account.session"))
    except (OSError, ths_watchlist.WatchlistError):
        ok = False
    rows.append(row("session", "同花顺自选", "unverified" if ok else "attention",
                    "仅核到私有会话文件，在线状态未验证" if ok else "未核到可用私有会话文件，需核对登录"))
    return rows


def event_rows(key, label, event):
    state = event["status"]
    audit.require(state in STATES)
    detail = []
    if event.get("legacy"):
        state = "unverified"
        detail.append("旧执行身份，不证明当前调度运行")
    if event.get("attempts"):
        detail.append(f"就绪检查 {event['attempts']} 次")
    reason = event.get("gap") or event.get("source") or ""
    if reason:
        detail.append(reason)
    counts = event.get("today_states")
    if counts and all(k in STATES and type(v) is int and v >= 0 for k, v in counts.items()):
        detail.extend(f"{STATES[k]} {v}" for k, v in counts.items())
    result = [row(key, label, state, " · ".join(detail), "legacy" if event.get("legacy") else reason)]
    if "sent" in event:
        delivery = ("failed" if event.get("delivery_failed") else "unverified" if event["sent"] != 1 else
                    "status_only" if event.get("status_only") else "sent")
        explanation = "只核验本批次的发送证据" if delivery == "unverified" else ""
        if delivery == "failed" and key == "no-new-low":
            delivery, explanation = "unverified", "发送器返回失败，实际送达未核验"
        result.append(row("send."+key, label+" · 投递", delivery, explanation))
    return result


def score_event(base, day):
    event = audit.score(base, day)
    if event["sent"] is None and not event.get("delivery_failed"):
        if not (base.parents[1] / ".runtime/backtest-scorecard.dingtalk").is_file():
            event.pop("sent")
    return event


def receipts(root, db, day):
    base = root / "data/reports"
    rows = []
    specs = [
        ("no-new-low", "标准成绩单", score_event, ()),
        *(("course-models."+s, f"课程 {s[:2]}:{s[2:]}", audit.course, (s,)) for s in audit.SLOTS),
        *(("board."+s, f"断板 {w.cutoff}", audit.board, (s,)) for s, w in audit.WINDOWS.items()),
        *((job, label, audit.daily, (job,)) for job, label in (
            ("daily-leaders", "每日最票"), ("emotion-leader", "情绪核心"),
            ("volume", "堆量"), ("wide", "宽幅震荡"))),
    ]
    try:
        if audit.pilot.calendar(db, day, scheduled=True)[1] is not None:
            specs.append(("shape", "形态试点", audit.shape, ()))
    except BAD:
        rows.append(row("shape", "形态试点", "unverified", "试点日历不足", "calendar"))
    for key, label, reader, args in specs:
        try:
            event = reader(base, day, *args)
            rows.extend(event_rows(key, label, event))
        except BAD:
            rows.append(row(key, label, "unverified", "正式回执缺失、冲突或未通过校验", "receipt"))
    return rows


def in_official_window(phase, now):
    hhmm = now.strftime("%H%M")
    return now.weekday() < 5 and (
        (phase == "pre" and "0845" <= hhmm < "0900")
        or (phase == "close" and "2320" <= hhmm < "2400")
    )


def official(path, day, phase):
    data = audit.read(path)
    audit.require(data["schema"] == "system-health-v1" and data["input_by"] == "launchd"
                  and data["phase"] == phase and data["date"] == day
                  and data["state"] in ("ok", "partial", "attention", "blocked"))
    audit.require(in_official_window(phase, audit.stamp(data["checked_at"], day)))
    rows = data["rows"]
    audit.require(isinstance(rows, list) and rows and len({r["key"] for r in rows}) == len(rows)
                  and all(isinstance(r["key"], str) and r["state"] in STATES and type(r["cause"]) is str for r in rows))
    return data


def counterpart(root, day, phase):
    """另一个时钟负责发现原任务完全没有启动的情况，不补跑。"""
    folder = root / "data/reports/system-health"
    path = folder / f"{day}-{phase}.json"
    label = ("上一开放日收尾" if phase == "close" else "当日盘前") + "检查"
    try:
        prior = official(path, day, phase)
        audit.require(path.with_suffix(".html").is_file())
        state = "attention" if prior["state"] == "blocked" else "ok"
        return row("cross."+phase, label, state, f"{day} 有正式回执，结论为" + STATES[prior["state"]])
    except BAD:
        seen = path.exists() or any(p.name[:10] < day for p in folder.glob(f"????-??-??-{phase}.json"))
        return row("cross."+phase, label, "unverified", f"{day} 未核到正式报告和回执" +
                   ("" if seen else "，可能早于首次运行"), "receipt" if seen else "first")


def past(root, day, phase):
    """只认本机正式检查。首次接入时，可用原始最票截止/就绪证据核实同因连续性。"""
    path = root / "data/reports/system-health" / f"{day}-{phase}.json"
    try:
        if path.exists():
            return official(path, day, phase)["rows"]
        if phase == "close":
            event = audit.daily(root / "data/reports", day, "daily-leaders")
            return event_rows("daily-leaders", "每日最票", event)
    except BAD:
        pass
    return []


def needs_attention(r):
    return (r["state"] in ALERT or r["state"] == "status_only" or
            (r["state"] == "unverified" and
             (r["cause"].partition(":")[0] in ("receipt", "start", "legacy") or r["key"].startswith("send."))))


def inspect(root, home, target, phase, now):
    day = date.fromisoformat(target)
    result = dict(schema="system-health-v1", date=target, checked_at=now.isoformat(), phase=phase,
                  state="blocked", previous=None, rows=[])
    try:
        with closing(get_readonly_connection(root / "data/trade.db")) as db:
            db.execute("BEGIN")
            opened, previous, missing = calendar(db, day)
            if opened == 0:
                return dict(result, state="skipped")
            if opened != 1:
                raise ValueError
            result["previous"] = previous[0] if previous else None
            rows = [row("calendar", "上交所日历和只读数据库", "ok", f"{target} 开放日")]
            if phase == "pre":
                rows.append(row("future", "未来 14 个自然日", "attention" if missing else "ok",
                                f"日历待核 {missing} 天" if missing else "上交所日历齐全"))
            if not previous:
                rows.append(row("previous", "上一开放日", "blocked", "日历断档或历史不足，停止跨日检查"))
            rows.extend(local_checks(root, target, now))
            if phase == "close":
                rows.append(counterpart(root, target, "pre"))
                rows.extend(market(root, db, target, now, phase))
                rows.extend(receipts(root, db, target))
            elif previous:
                rows.append(counterpart(root, previous[0], "close"))
                try:
                    score = score_event(root / "data/reports", previous[0])
                    rows.extend(event_rows("no-new-low", "前一日标准成绩单", score))
                except BAD:
                    rows.append(row("no-new-low", "前一日标准成绩单", "unverified", "未核到原批次", "receipt"))
                rows.extend(market(root, db, previous[0], now, phase))
                rows.extend(prerequisites(root, previous[0]))
    except BAD:
        result["rows"] = compare([row("calendar", "交易日历或数据库", "blocked",
                                      "只读查询失败或开放标记不唯一，不能判断休市")], [])
        return result
    rows.extend(jobs(root, home, day, now, phase))
    if phase == "close":
        rows.extend(deliveries(root, target))
        rows.extend(intraday(root / "data/reports", target))
    history = [past(root, d, phase) for d in previous]
    result["rows"] = compare(rows, history)
    urgent = [r for r in result["rows"] if needs_attention(r)]
    result["state"] = "attention" if urgent else "partial" if any(
        r["state"] in ("partial", "unverified", "uncomputed") for r in rows) else "ok"
    return result
