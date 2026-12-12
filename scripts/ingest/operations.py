"""盘后运行面板和单项补采准入。任何证据缺口都不触发写入。"""
from contextlib import closing
from datetime import date, datetime, time
from pathlib import Path
import re
import sqlite3
from zoneinfo import ZoneInfo

from check_ai_workflows import launch_jobs
from db.connection import get_db, get_readonly_connection
from ingest.coverage import audit
from ingest.registry import get_interface

ROOT = Path(__file__).resolve().parents[2]
LOG = Path("/tmp/tradesystem-today-post.log")
TZ = ZoneInfo("Asia/Shanghai")
# 仅限能按 trade_date 独立定位的日终接口。延迟披露、日期区间、专项报告另行处理。
SAFE = frozenset({
    "adj_factor", "daily_basic", "daily_info", "limit_step", "limit_cpt_list",
    "moneyflow_cnt_ths", "moneyflow_concept_dc", "moneyflow_ind_dc",
    "moneyflow_ind_ths", "moneyflow_mkt_dc", "stock_st", "block_trade",
})
TRANSIENT = re.compile(r"超时|网络中断|连接重置|timed? ?out|connection reset|temporarily unavailable|bad gateway|gateway timeout", re.I)
DENIED = re.compile(r"权限|积分|认证|token|密钥|限流|配额|禁止|未配置|401|403|429|forbidden|unauthorized", re.I)


class Blocked(Exception):
    """补采条件已变化。"""


def clock():
    return datetime.now(TZ)


def post_steps(day, path=LOG):
    # 只读有日期的结构化标记，限定尾部读取，不向客户端暴露日志原文。
    try:
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - 8 * 1024 * 1024))
            text = stream.read().decode("utf-8", "replace")
    except OSError:
        return []
    steps = {}
    active = False
    started = None
    for line in text.splitlines():
        if line.startswith("===== ") and " today post start " in line:
            active = line.startswith(f"===== {day} 20:")
            if line.startswith(f"===== {day} "):
                steps = {}
                started = line[6:25] if active else None
        if active and (m := re.fullmatch(r"\[post\] date=(\d{4}-\d\d-\d\d) step=(\w+) exit=(\d+)", line)):
            if m[1] == day:
                steps[m[2]] = int(m[3])
    return [dict(name=k, exit_code=v, batch_start=started) for k, v in steps.items()]


def jobs(*, post_only=False):
    return launch_jobs(ROOT, Path.home() / "Library/LaunchAgents", only="today-post" if post_only else None)


def batch_gate(day, now, tasks, steps):
    if day != now.date().isoformat():
        return "仅当日可补采"
    if not time(20, 40) <= now.time() < time(22):
        return "未在 20:40–22:00 补采窗口"
    post = next((j for j in tasks if j["name"] == "today-post"), None)
    if not post or post["check"] != "一致" or post["state"] != "空闲":
        return "盘后任务仍在运行或无法核验"
    if not steps or steps[0]["name"] != "market" or steps[-1]["name"] != "chinext_weights":
        return "当日盘后批次缺少起止回执"
    return None


def _local(stamp):
    value = datetime.fromisoformat(stamp)
    return value.astimezone(TZ) if value.tzinfo else value.replace(tzinfo=TZ)


def db_gate(conn, day, steps, now):
    row = conn.execute("SELECT is_open FROM trade_calendar WHERE exchange='SSE' AND date=?", (day,)).fetchone()
    if not row or row[0] != 1:
        return "休市" if row and row[0] == 0 else "日历未核验"
    if conn.execute("SELECT 1 FROM ingest_runs WHERE (biz_date=? OR target_date=?) AND status='running' LIMIT 1",
                    (day, day)).fetchone():
        return "存在运行中批次"
    try:
        start = _local(steps[0]["batch_start"])
        if start.date().isoformat() == day and start.hour == 20:
            for r in conn.execute("""SELECT started_at,finished_at FROM ingest_runs
                    WHERE biz_date=? AND target_date=? AND stage IN ('post_core','post_extended')
                    AND triggered_by='system' AND finished_at IS NOT NULL AND status!='running'""", (day, day)):
                if start <= _local(r[0]) <= _local(r[1]) <= now:
                    return None
    except (IndexError, TypeError, KeyError, ValueError):
        pass
    return "缺少可绑定的当日原批次采集记录"


def decision(conn, day, name):
    cfg = get_interface(name)
    if (name not in SAFE or not cfg or not cfg["enabled_by_default"]
            or cfg["params_policy"] != "trade_date" or cfg["stage"] not in ("post_core", "post_extended")):
        return "不在单项补采清单"
    runs = conn.execute("""SELECT run_id,stage,biz_date,target_date,status,triggered_by,finished_at
                         FROM ingest_runs WHERE interface_name=? AND (biz_date=? OR target_date=?)
                         ORDER BY started_at DESC,rowid DESC""", (name, day, day)).fetchall()
    if any(r["triggered_by"] != "system" for r in runs):
        return "已有单项执行记录"
    if any(r["stage"] != cfg["stage"] or r["biz_date"] != day or r["target_date"] != day
           or r["status"] != "failed" or not r["finished_at"] for r in runs):
        return "保留既有结果或待核验"
    if has_payload(conn, day, name):
        return "已存在回包，禁止覆盖"
    for run in runs:
        errors = conn.execute("""SELECT error_type,retryable,error_message,resolved_at FROM ingest_errors
                                 WHERE run_id=? AND biz_date=? AND interface_name=? AND stage=?""",
                              (run["run_id"], day, name, cfg["stage"])).fetchall()
        if not errors or any(r["retryable"] != 1 or r["resolved_at"] or r["error_type"] not in ("provider", "network")
                             or DENIED.search(r["error_message"]) or not TRANSIENT.search(r["error_message"])
                             for r in errors):
            return "非明确可重试的网络错误"
    return None


def has_payload(conn, day, name):
    return conn.execute("""SELECT 1 FROM raw_interface_payloads
                           WHERE interface_name=? AND (biz_date=? OR target_date=?) LIMIT 1""",
                        (name, day, day)).fetchone() is not None


def issue_evidence(conn, day, item, now):
    """只输出归类后的原因与成功运行时间，绝不返回原始错误或请求参数。"""
    name, stage = item["interface"], item["stage"]
    success = conn.execute("""SELECT finished_at,biz_date FROM ingest_runs
        WHERE interface_name=? AND stage=? AND biz_date<=? AND target_date=biz_date AND status='success'
        AND row_count>0 AND finished_at IS NOT NULL ORDER BY finished_at DESC LIMIT 1""",
        (name, stage, day)).fetchone()
    item["last_success"] = success[0] if success else None
    item["success_date"] = success[1] if success else None
    if item["reason"] == "采集失败":
        error = conn.execute("""SELECT error_type,error_message FROM ingest_errors
            WHERE run_id=(SELECT run_id FROM ingest_runs WHERE interface_name=? AND stage=? AND biz_date=?
                ORDER BY started_at DESC,rowid DESC LIMIT 1) ORDER BY id DESC LIMIT 1""",
            (name, stage, day)).fetchone()
        if error:
            kind, message = error
            if DENIED.search(message):
                item["detail"] = "权限、配置或限额受限"
            elif TRANSIENT.search(message):
                item["detail"] = "网络连接或超时异常"
            else:
                item["detail"] = {"validation": "校验失败", "storage": "保存失败",
                                  "provider": "数据源异常", "network": "网络异常"}.get(kind, "原因未核验")
    elif name == "margin_detail" and item["reason"] == "部分完成":
        from services.margin_detail_refresh import load_published_margin_detail
        from providers.margin_detail import verified_receipt
        result = load_published_margin_detail(conn, day, as_of=now, allow_partial=True)
        if result:
            rows, meta = result
            note = verified_receipt(rows, meta, day)
            if note and note.get("invalid_fields"):
                item["detail"] = f"已收 {len(rows)} 行，隔离 {len(note['invalid_fields'])} 个异常字段"


def overview(day, db_path=None, *, post_only=False):
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("日期须为 YYYY-MM-DD")
    tasks, steps, now = jobs(post_only=post_only), post_steps(day), clock()
    data = dict(date=day, checked_at=now.isoformat(timespec="seconds"), jobs=tasks, steps=steps,
                coverage=None, repairs=[], gate="采集库未核验")
    try:
        with closing(get_readonly_connection(db_path)) as conn:
            conn.execute("BEGIN")
            coverage = audit(conn, day, day, None, None, now=now)
            if not coverage:
                return data
            if coverage["status"] in ("休市", "未核验"):
                gate = coverage["status"]
            else:
                gate = batch_gate(day, now, tasks, steps) or db_gate(conn, day, steps, now)
            for item in coverage["issues"]:
                issue_evidence(conn, day, item, now)
                reason = item["reason"]
                if reason in ("采集失败", "未执行"):
                    item["hold"] = decision(conn, day, item["interface"]) or gate
                else:
                    item["hold"] = "保留原状，待披露或人工核对"
            repairs = [dict(r) for r in conn.execute("""SELECT interface_name AS name,status,row_count,
                       started_at FROM ingest_runs WHERE biz_date=? AND notes LIKE 'ops-repair:%'
                       ORDER BY started_at DESC""", (day,))]
            data.update(gate=gate, coverage=coverage, repairs=repairs)
    except sqlite3.Error:
        pass
    return data


def claim(conn, day, name, actor):
    """在和 ingest_runs 插入相同的写事务内重查。"""
    if not actor or not actor.strip():
        raise Blocked("缺少请求者")
    tasks, steps = jobs(post_only=True), post_steps(day)
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    now = clock()
    reason = batch_gate(day, now, tasks, steps) or db_gate(conn, day, steps, now) or decision(conn, day, name)
    if reason:
        raise Blocked(reason)


def verify_attempt(db_path, day, run):
    """仅在本次成功运行仍是最新回执、且原始回包核验通过时关闭同一接口的上次失败。"""
    name, stage = run["interface_name"], run["stage"]
    if run["status"] != "success":
        return False
    with get_db(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        records = conn.execute("""SELECT run_id,status,triggered_by FROM ingest_runs
            WHERE biz_date=? AND target_date=? AND stage=? AND interface_name=?
            ORDER BY started_at DESC,rowid DESC LIMIT 2""", (day, day, stage, name)).fetchall()
        if not records or records[0]["run_id"] != run["run_id"]:
            return False
        result = audit(conn, day, day, stage, name, now=clock())
        if not result or result["verified"] != 1:
            return False
        if len(records) == 2 and records[1]["status"] == "failed" and records[1]["triggered_by"] == "system":
            conn.execute("""UPDATE ingest_errors SET resolved_at=datetime('now')
                WHERE run_id=? AND interface_name=? AND stage=? AND biz_date=?
                AND retryable=1 AND resolved_at IS NULL""", (records[1]["run_id"], name, stage, day))
        return True


def repair(day, actor, service):
    """只执行首轮允许的项目；新缺口留到下一轮排查。"""
    if not actor or not actor.strip() or not service.repair_only:
        raise ValueError("必须指定请求者并使用受限采集服务")
    before = overview(day, service.db_path, post_only=True)
    if before["gate"]:
        return dict(status="blocked", reason=before["gate"], attempts=[], after=before)
    attempts = []
    for item in before["coverage"]["issues"]:
        if item["hold"]:
            continue
        name = item["interface"]
        try:
            run = service.execute_interface(name, day, input_by=actor)["run"]
            verified = verify_attempt(service.db_path, day, run)
        except Blocked as exc:
            attempts.append(dict(name=name, status="blocked", reason=str(exc)))
            break
        except Exception:
            attempts.append(dict(name=name, status="unverified", reason="执行异常，检查运行回执"))
            break
        attempts.append(dict(name=name, status=run["status"], row_count=run["row_count"], verified=verified))
    after = overview(day, service.db_path, post_only=True)
    audit_result = after["coverage"]
    for attempt in attempts:
        attempt["verified"] = bool(
            audit_result and attempt.get("verified") and audit_result["expected"]
            and not any(i["interface"] == attempt["name"] for i in audit_result["issues"])
            and any(r["name"] == attempt["name"] and r["status"] == "success"
                    and r["row_count"] == attempt["row_count"] for r in after["repairs"])
        )
    ok = (audit_result and audit_result["status"] == "稳定" and all(a["verified"] for a in attempts))
    return dict(status="ok" if ok else "partial", attempts=attempts, after=after)
