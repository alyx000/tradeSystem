"""复用形态扫描时钟，先归档二阴。两个组各持有一份发送回执。"""

import json
import os
from contextlib import closing
from pathlib import Path

from backtest.data.calendar import local
from backtest.data.daily import DailySources
from backtest.data.history import open_days
from backtest.data.sources import INVALID
from db.connection import get_readonly_connection
from services.board_break_intraday.data import digest
from services.board_break_intraday.store import lock
from services.course_model_delivery import deliver
from utils.post_archive import atomic_text
from utils.realtime_quote import shanghai_now

from . import FOLDER, GROUPS, STAGES, VERSION
from .archive import validate
from .feedback import follow, notify
from .scanner import Gap, scan

PRODUCTION = Path("/Users/alyx/tradeSystem")
SERVICE = "com.alyx.tradesystem.pattern-scan"


def live(root, day):
    now = shanghai_now()
    return (
        root == PRODUCTION
        and Path(__file__).resolve().parents[3] == root
        and os.environ.get("XPC_SERVICE_NAME") == SERVICE
        and now.weekday() < 5
        and local(day, "22:45") <= now < local(day, "23:20")
    )


def render(doc, leg, *, compact):
    title = ("【重点】" if leg == 2 else "") + GROUPS[leg] + " · " + doc["date"]
    rows = doc["rows"]
    if rows is None:
        head = "来源失败，无法确认名单"
    elif doc["status"] == "partial":
        head = f"部分覆盖，已核实 {len(rows)} 只"
    else:
        head = f"新增 {len(rows)} 只"
    f = doc["feedback"]
    lines = [f"### {title}", f"**{head}** · 突破日 {doc.get('breakout', '待核')}"]
    if doc["gaps"]:
        lines.append("缺口 · " + "，".join(doc["gaps"]))
    if doc.get("unknown") is not None:
        lines.append(f"题材内 {doc['universe']} 只，未判定 {doc['unknown']} 只")
    if any(r["status"] != "ok" for r in doc.get("risk", {}).values()):
        lines.append("风险历史覆盖有限，已过滤已知记录")
    for row in rows or []:
        themes = "、".join(t["theme"] for t in row["themes"][:3])
        lines.append(
            f"- **{row['name']}** {row['code'][:6]} · {themes} · {row['streak']} 连阳"
            f" · 较前日缩量 {1 - row['vol_ratio']:.1%} · 较突破日缩量 {1 - row['vs_break']:.1%}"
        )
    if f.get("error"):
        lines.append("历史反馈暂不可核验")
    if f["updates"]:
        lines.append("**二阴逐日反馈**" if leg == 2 else "**首阴到期反馈**")
        for row in f["updates"]:
            val = row["change"]
            change = "行情缺口" if val == "gap" else f"{val:+.2%}"
            lines.append(
                f"- {row['name']} {row['code'][:6]} · {row['signal'][5:]} 信号 · T+{row['age']} {change}"
            )
    if f["missing"]:
        lines.append(f"历史缺档或失败 {len(f['missing'])} 日，最近 {f['missing'][-1]}")
    if f["partial"]:
        lines.append(f"含部分覆盖 {len(f['partial'])} 日")
    if any(s["n"] or s["pending"] or s["gaps"] for s in f["summary"].values()):
        lines.append(f"**近 36 个交易日 · 有效归档 {f['valid_days']} 日**")
        for k, s in f["summary"].items():
            n = s["n"]
            score = (
                f"{s['wins']}/{n} 胜率 {s['wins'] / n:.1%} · 均值 {s['mean']:+.2%}"
                if n
                else "暂无可计算样本"
            )
            lines.append(f"- T+{k} · {score} · 待 {s['pending']} · 缺 {s['gaps']}")
    lines.append("[判断] 仅作观察。收益按信号日复权收盘计算，未扣费。")
    text = ""
    for line in lines:
        if compact and len((text + line).encode()) > 15500:
            text += "更多记录见本机日档。"
            break
        text += line + ("\n" if line.startswith("- ") else "\n\n")
    return title, text


def build(m, day, axis, leg, scheduled):
    try:
        if not axis:
            raise Gap("历史交易日历不连续，分型及反馈未计算")
        result = scan(m, axis, leg)
    except (*INVALID, RuntimeError) as exc:
        reason = str(exc) if isinstance(exc, Gap) else "日线或题材证据不可用"
        result = dict(
            status="source_failed",
            gaps=[reason],
            count=None,
            rows=None,
            breakout=axis[-leg - 1] if axis else "待核",
        )
    try:
        if not axis:
            raise Gap("历史交易日历不连续")
        feedback = follow(m, axis, leg)
    except (*INVALID, RuntimeError):
        feedback = dict(error=True, summary={}, updates=[], missing=[], partial=[])
    doc = dict(
        result,
        date=day,
        previous=axis[-2] if axis else None,
        version=VERSION,
        stage=STAGES[leg],
        input_by="launchd" if scheduled else "USER",
        feedback=feedback,
        created_at=shanghai_now().isoformat(),
        inputs=m.fingerprint(),
    )
    doc["sha256"] = digest(doc)
    return doc


def prior_delivery(folder, day, leg):
    """去重不代表已送达。已预留、未拿到回执的批次保持未知。"""
    try:
        original = validate((folder / "report.json").read_bytes(), day, leg)
        status = json.loads((folder / "delivery.json").read_bytes())
        if status["report_sha256"] == original["sha256"]:
            return status["status"]
    except INVALID:
        pass
    return "unknown"


def save_and_push(root, doc, leg):
    day = doc["date"]
    if not live(root, day):
        raise Gap("不在本机正式时段")
    folder = root / "data/reports" / FOLDER / day / STAGES[leg]
    folder.mkdir(parents=True, exist_ok=True)
    report = folder / "report.json"
    if any(
        (folder / f).exists() for f in ("report.json", "delivery.json", "receipt.json")
    ):
        return prior_delivery(folder, day, leg)
    title, card = render(doc, leg, compact=True)
    body = json.dumps(doc, ensure_ascii=False, allow_nan=False, indent=2)
    validate(body, day, leg)
    atomic_text(folder / "report.md", render(doc, leg, compact=False)[1])
    atomic_text(report, body)
    archived = validate(report.read_bytes(), day, leg)
    state = dict(report_sha256=archived["sha256"], status="unknown", input_by="launchd")
    receipt = folder / "delivery.json"
    atomic_text(receipt, json.dumps(state))
    if not notify(archived):
        state["status"] = "silent"
    elif not live(root, day):
        state["status"] = "expired"
    else:
        state.update(deliver(folder, title, card, "launchd", local(day, "23:20")))
    atomic_text(receipt, json.dumps(state))
    return state["status"]


def run(root, day, scheduled=False):
    if scheduled and not live(root, day):
        raise Gap("仅限本机 22:45 正式任务")
    with closing(get_readonly_connection(root / "data/trade.db")) as conn:
        current = conn.execute(
            "SELECT is_open FROM trade_calendar WHERE exchange='SSE' AND date=?", (day,)
        ).fetchone()
    if not current or current[0] not in (0, 1):
        raise Gap("交易日历缺失")
    if not current[0]:
        return dict(date=day, status="skipped")
    with DailySources(root, day, day) as m:
        try:
            axis = open_days(m, day, 62)
        except INVALID:
            axis = []
        results = {}
        for leg, label in GROUPS.items():
            try:
                folder = m.base / FOLDER / day / STAGES[leg]
                if scheduled and (folder / "report.json").exists():
                    archived = validate((folder / "report.json").read_bytes(), day, leg)
                    results[label] = dict(
                        status=archived["status"],
                        count=archived["count"],
                        delivery=prior_delivery(folder, day, leg),
                        duplicate=True,
                    )
                    continue
                doc = build(m, day, axis, leg, scheduled)
                if not scheduled:
                    results[label] = doc
                    continue
                state = save_and_push(root, doc, leg)
                results[label] = dict(
                    status=doc["status"], delivery=state, count=doc["count"]
                )
            except Exception as exc:
                # 一组的归档或通道异常不得中断另一组，日志不泄露请求正文。
                results[label] = dict(status="failed", error=type(exc).__name__)
    return dict(date=day, groups=results)


def scheduled_run(root, day):
    if not live(root, day):
        raise Gap("调度身份、路径或时间不符")
    base = root / "data/reports" / FOLDER
    with lock(base, day):
        result = run(root, day, True)
        if "groups" in result and not (base / "since").exists():
            atomic_text(base / "since", day)
        return result
