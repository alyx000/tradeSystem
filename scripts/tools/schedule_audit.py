"""定时任务月报。默认输出本地汇总预览，保存时仅写 HTML，永不推送。"""
from __future__ import annotations

import argparse
from datetime import date, datetime
from html import escape
import json
import os
from pathlib import Path
import signal
import sys
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "scripts"))

from services import schedule_audit as audit

STATUS = {"complete": "完整", "ok": "完整", "ready": "已就绪", "partial": "部分",
          "source_failed": "来源失败", "blocked": "截止未就绪", "skipped": "跳过",
          "missing_data": "缺数据", "empty": "有效空", "failed": "失败", "unverified": "未核验"}
PARTS = {"no-new-low": "仅统计随原扫描收尾的标准成绩单", "pattern-scan": "仅统计六组形态复核",
         "daily-leaders": "就绪稿与等待截止回执，不等于已发",
         "board-break-intraday": "原三个时段按批次统计", "course-models": "按四个时段分别统计"}


def e(value):
    return escape(str(value), quote=True)


def execution(health):
    if not health:
        return ""
    lines = [f'当前安装时钟 {health["plan"] or "待核"}', f'系统状态 {health["system"] or "未核验"}']
    if health["starts"]:
        lines.append(f'本月启动 {health["starts"]} 次，已退出 {health["exits"]} 次')
        if health["exits"]:
            lines.append(f'非零退出 {health["failures"]} 次，平均 {health["elapsed"]} 秒')
        lines.append(f'最近 {health["last_start"]} → {health["last_end"] or "结束未核验"}')
        if health["code"] is not None:
            lines.append(f'退出码 {health["code"]}')
    elif health["passive"]:
        lines.append("独立运行入口，未接入逐次计时")
    else:
        lines.append("未见可核验的启动记录")
    if health["invalid"]:
        lines.append(f'记录异常 {health["invalid"]} 份')
    for label, child in health.get("members", {}).items():
        if child["problems"].get("start_failed"):
            lines.append(f'{label} 当日启动失败')
        elif child["problems"].get("expired"):
            lines.append(f'{label} 启动前过窗')
        elif child["problems"].get("invalid"):
            lines.append(f'{label} 当日记录待核')
        elif child["last_start"]:
            code = child["code"] if child["code"] is not None else "待核"
            lines.append(f'{label} {child["last_start"]}，退出码 {code}')
        else:
            lines.append(f'{label} 暂无可核记录')
        if child["bad_counts"]:
            lines.append(f'{label} 计量记录异常')
        meter = child["counts"]
        if "ai" in meter:
            lines.append(f'{label} 模型请求 {meter["ai"]} 次')
    if health.get("bad_counts"):
        lines.append("计量不全，以下仅列可核验部分")
    counts = health["counts"]
    if "tushare" in counts:
        lines.append(f'Tushare 请求 {counts["tushare"]} 次')
    if "ai" in counts:
        lines.append(f'模型请求 {counts["ai"]} 次')
    if "metered" in counts:
        lines.append(f'已计量 {counts["metered"]} 次，输入 {counts["input_tokens"]}、输出 {counts["output_tokens"]} tokens')
    if "priced" in counts:
        lines.append(f'已估价 {counts["priced"]} 次，共 {counts["micro_usd"]/1_000_000:.6f} 美元')
    if "ding_attempt" in counts:
        lines.append(f'通用钉钉请求 {counts["ding_attempt"]} 次，已确认 {counts.get("ding_ack", "待核")}')
    return '<div class="clock">' + e(" · ".join(lines)) + '</div>'


def health_panel(tasks):
    labels = dict(STATUS, delivery="送达待核", process="非零退出", unfinished="结束待核",
                  invalid="记录异常", meter_invalid="计量异常", expired="启动前过窗", start_failed="启动失败",
                  unloaded="当前未加载", schedule="计划待核")
    lines = []
    for task in tasks:
        if task["issues"]:
            flags = "、".join(f"{labels[k]} {n}" for k, n in task["issues"].items())
            lines.append(f'<li><b>{e(task["label"])}</b>　{e(flags)}</li>')
    return ("<ul>" + "".join(lines) + "</ul>") if lines else "<p>当日已接入的记录未见异常，未接入和无回执的任务仍待核。</p>"


def card(task):
    ident = task["key"]
    details = []
    states = "　".join(f"{STATUS[k]} {n}" for k, n in task["states"].items())
    if ident in PARTS:
        details.append(PARTS[ident])
    if task["last"]:
        details.append("最近回执 " + task["last"])
    if task["timed"]:
        details.append(f'平均用时 {task["seconds"]:.1f} 秒（{task["timed"]} 份）')
    if task["legacy"]:
        details.append(f'旧身份 {task["legacy"]} 份')
    if task["attempts"]:
        details.append(f'截止前累计 {task["attempts"]} 次就绪检查')
    if task["recovered"]:
        details.append(f'使用历史回执 {task["recovered"]} 次')
    if task["slots"]:
        slots = {"tail": "14:50", "open-review-5m": "09:35", "open-review": "09:40"}
        details.append("、".join(f'{slots.get(s, s[:2]+":"+s[2:])} 共 {n} 份' for s, n in task["slots"].items()))
    if task["gaps"]:
        details.append(f'另有 {task["gaps"]} 个日或时段无可核回执')
    q = task["quotes"]
    if q:
        details.append(f'日线复用 {q["hits"]}/{q["requests"]}，拒绝缓存 {q["rejected"]} 次')
    send = "送达未核验"
    if task["sent"]:
        send = f'已核送达 {task["sent"]} 批'
        if task["pages"]:
            send += f' · {task["pages"]} 页'
        if task["status_only"]:
            send += f' · 含状态通知 {task["status_only"]} 批'
    content = (f'<div class="states">{e(states)}</div>' if states else "")
    return f"""<article class="task" data-origin="{e(task['origin'])}" data-known="{int(bool(task['runs']))}">
        <div class="line"><b>{e(task['label'])}</b><small>{e(task['origin'])}</small></div>
        <div class="line number"><strong>{str(task['runs'])+' 份' if task['runs'] else '未核验'}</strong><span>{e(send)}</span></div>
        {execution(task.get("health"))}{content}<div class="note">{e(' · '.join(details))}</div></article>"""


def scores(data):
    if not data:
        return '<p>没有能通过核验的标准成绩单，暂不评价历史效果。</p>'
    parts = []
    for r in data["rows"]:
        mean = f'{100*r["mean"]:+.2f}%' if r["mean"] is not None else "未计算"
        sample = f'{r["days"]} 日 · {r["n"]} 条' if r["days"] else "无严格样本"
        linked = f'{r["linked"]} 日有批次' if r["linked"] else "关联未核验"
        parts.append(f"""<tr><td>{e(r['title'])}<small>{e(r['stage'])} · {e(r['key'])}</small></td>
            <td>{linked}</td><td>{sample}</td><td>{mean}</td></tr>""")
    return f"""<p>{e(data['start'])} 至 {e(data['day'])} 的标准成绩单，整体状态为 {e(STATUS.get(data['status'], '待核'))}。
    统计窗口独立于本月。仅展示原始归档全候选的严格 T+1 样本，已排除历史复算，按日等权。批次关联表明成绩单引用了该批次。
    策略样本可重叠，短样本不能证明长期收益或 AI 的增量价值。</p>
    <details><summary>查看 {len(parts)} 组策略与时段</summary><div class="scroll"><table>
    <thead><tr><th>策略与时段</th><th>下游使用</th><th>严格样本</th><th>T+1 日均</th></tr></thead>
    <tbody>{''.join(parts)}</tbody></table></div></details>"""


def render(data, actor):
    tasks = sorted(data["tasks"], key=lambda r: (not r["runs"], r["origin"], r["label"]))
    known = [t for t in tasks if t["runs"]]
    facts = data["inventory"]
    usage, requests = data["usage"], data["requests"]
    fee = f'&#36;{usage["micro_usd"]/1_000_000:.6f}' if usage else "未核验"
    calls = (f'{usage["calls"]} 条计费回执，共 {usage["unique"]} 种输入摘要。'
             f'输入 {usage["inputs"]:,} tokens，输出 {usage["outputs"]:,} tokens。' if usage else "没有可核算的用量。")
    pilot = (f'最近有效批次是试点第 {e(data["ordinal"])} / 20 个开放日。另有 {data["unmetered"]} 行无计费明细。'
             if data["ordinal"] else "试点进度未核验。")
    quotes = (f'{data["hits"]} / {requests}' if requests else "待观测")
    missing = "、".join(data["unknown_dates"])
    cal = f'日历待核 {e(missing)}' if missing else "本月截至统计日的 SSE 日历齐全"
    notifications = sum(t["sent"] or 0 for t in tasks) or "待核"
    fresh = f'{data["fresh"]} 条' if data["fresh"] else "未核验"
    template = Path(__file__).with_suffix(".html").read_text()
    from string import Template
    return Template(template).substitute(
        day=e(data["end"]), actor=e(actor), calendar=cal, days=data["open_days"], health=health_panel(tasks),
        jobs=sum(facts.values()) or "待核", launchd=facts.get("launchd", "待核"), agents=facts.get("Codex", "待核"),
        known=len(known), sent=notifications, fee=fee, calls=calls, pilot=pilot,
        quotes=quotes, fresh=fresh, cards="".join(card(t) for t in tasks), scores=scores(data["signals"]))


def save(root, day, html):
    folder = root / "data/reports/schedule-audit"
    audit.require(folder.resolve() == folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    out = folder / (day.isoformat()+".html")
    with NamedTemporaryFile(dir=folder, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(html.encode())
            f.flush()
            os.replace(tmp, out)
        finally:
            tmp.unlink(missing_ok=True)
    return out


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--date", required=True)
    cli.add_argument("--input-by", choices=["USER", "launchd"], required=True)
    cli.add_argument("--save", action="store_true")
    cli.add_argument("--no-push", action="store_true", required=True)
    args = cli.parse_args(argv)
    now = datetime.now(audit.TZ)
    try:
        day = date.fromisoformat(args.date)
    except ValueError:
        cli.error("日期须为 YYYY-MM-DD")
    if args.date != day.isoformat() or day > now.date():
        cli.error("日期须为上海当日或历史日 YYYY-MM-DD")
    if args.input_by == "launchd":
        if not (args.save and day == now.date() and now.weekday() < 5 and now.strftime("%H%M") >= "2320"
                and os.getenv("TRADE_AUDIT_SERVICE") == "com.alyx.tradesystem.no-new-low"
                and ROOT == Path.home() / "tradeSystem"):
            cli.error("定时月报只允许原服务当日收尾")
    data = audit.report(ROOT, day, Path.home())
    if args.save:
        print(save(ROOT, day, render(data, args.input_by)))
    else:
        print(json.dumps(data, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    signal.alarm(60)
    raise SystemExit(main())
