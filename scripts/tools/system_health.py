"""两次本机系统检查。人工只预览，--save 另存预览页。仅原定时入口可产生正式回执和本机提醒。"""
import argparse
from datetime import date, datetime
import fcntl
from html import escape
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "scripts"))

from services import system_health as health


def in_window(phase, day, service, now):
    name = "system-preflight" if phase == "pre" else "no-new-low"
    return (service == "com.alyx.tradesystem."+name and day == now.date().isoformat()
            and health.in_official_window(phase, now))


def priority(r):
    if health.needs_attention(r):
        return 0 if r["state"] in health.ALERT else 1
    return 2 if r["recovered"] else 3 if r["state"] == "partial" else 4 if r["state"] not in health.GOOD else 5


def render(data):
    title = health.PHASES[data["phase"]]
    items = sorted(data["rows"], key=lambda r: (priority(r), -r["days"]))
    counts = sum(health.needs_attention(r) for r in items)
    restored = sum(r["recovered"] for r in items)
    partial = sum(r["state"] == "partial" for r in items)
    headline = f"{counts} 项需检查" if counts else "未发现需提醒的异常"
    scope = "定时核验" if data["input_by"] == "launchd" else "人工预览 · 当前配置与历史回执分列"
    when = datetime.fromisoformat(data["checked_at"]).strftime("%Y-%m-%d %H:%M:%S")
    body = []
    for r in items:
        level = priority(r)
        n = r["days"]
        note = "恢复" if r["recovered"] else ""
        if n >= 2:
            note = ("至少 " if n >= health.HISTORY else "") + f"{n} 个开放日"
            if level < 2:
                note += " · 优先排查" if n >= 3 else " · 重点"
        body.append(f'<tr class="s{level}"><th>{escape(r["label"])}</th>'
                    f'<td>{health.STATES[r["state"]]}</td><td>{escape(r["detail"])}</td><td>{note}</td></tr>')
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{title} · {data["date"]}</title><style>
body{{font:15px/1.65 -apple-system,system-ui,sans-serif;color:#172f41;background:#f4f7f9;margin:3vw auto;max-width:1060px;padding:16px}}
h1{{line-height:1.2;letter-spacing:.025em}}p,small{{color:#556b78}}section{{border-top:4px solid #086860;padding:20px;background:white}}
strong{{font-size:21px;color:#086860}}div{{overflow:auto}}table{{text-align:left;width:100%;border-collapse:collapse;background:#fff;min-width:665px}}
td,th{{padding:11px 14px;border-bottom:1px solid #e5eaed}}thead{{background:#1b3b4d;color:#fff}}
td:nth-child(2){{white-space:nowrap}}.s0,.s1{{background:#fff6ea}}.s0 td:nth-child(2){{color:#a6311b;font-weight:700}}
.s1 td:nth-child(2){{color:#93540a}}.s2{{background:#dcf5ed}}.s4 td:nth-child(2){{color:#086860}}
</style><section><small>{scope}　/　{data["date"]}　/　上海时间</small>
<h1>{title}</h1><strong>{headline}　·　部分覆盖 {partial} 项　·　恢复 {restored} 项</strong>
<p>核验于 {when}　上一开放日 {data["previous"] or "未核验"}。连续性仅计算最近 5 个开放日，有缺口即中断。</p></section>
<div><table><thead><tr><th>检查项</th><th>结果</th><th>证据与影响</th><th>连续或恢复</th></tr></thead>
<tbody>{''.join(body)}</tbody></table></div>
<p>启动、数据完整度和投递分别核对。缺启动证据需排查休眠、延迟与记录覆盖。未接入或未核验不等于漏跑。仅本机检查，不补采、不重发。</p></html>"""


def atomic(path, content):
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(content.encode())
            f.flush()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def notify(data):
    issues = sorted([r for r in data["rows"] if health.needs_attention(r)],
                    key=lambda r: (priority(r), -r["days"]))
    if not issues:
        return
    # 只传固定检查项和计数作参数，不嵌入脚本文本，也不转发原始错误或任何账户信息。
    script = ('on run a\ndisplay notification (item 2 of a) with title (item 1 of a)\nend run')
    text = f'{data["date"]} · {issues[0]["label"]}等 {len(issues)} 项需核对，详见本地系统检查。'
    try:
        subprocess.run(["/usr/bin/osascript", "-e", script, health.PHASES[data["phase"]], text],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4, check=True)
    except (OSError, subprocess.SubprocessError):
        print("本机提醒未确认，请查看本地检查页", file=sys.stderr)


def save(root, data):
    folder = root / "data/reports/system-health"
    if folder.resolve() != folder:
        raise ValueError("报告路径异常")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    phase = data["phase"]
    stem = f'{data["date"]}-{phase}'
    page = render(data)
    if data["input_by"] == "USER":
        path = folder / f"preview-{stem}.html"
        atomic(path, page)
        return path
    path = folder / f"{stem}.html"
    receipt = folder / f"{stem}.json"
    with os.fdopen(os.open(folder / ".lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600), "wb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if receipt.exists() or receipt.is_symlink():
            if not path.is_file() or path.is_symlink() or receipt.is_symlink():
                raise ValueError("正式记录不完整，请核实原件")
            return path
        atomic(path, page)
        atomic(folder / f"latest-{phase}.html", page)
        atomic(receipt, json.dumps(data, ensure_ascii=False, allow_nan=False))
    notify(data)
    return path


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--date", required=True)
    cli.add_argument("--phase", required=True, choices=health.PHASES)
    cli.add_argument("--input-by", required=True, choices=("USER", "launchd"))
    cli.add_argument("--no-push", action="store_true", required=True)
    cli.add_argument("--save", action="store_true")
    args = cli.parse_args(argv)
    now = datetime.now(health.TZ)
    try:
        day = date.fromisoformat(args.date)
    except ValueError:
        cli.error("日期格式必须为 YYYY-MM-DD")
    if day.isoformat() != args.date or day > now.date():
        cli.error("日期必须为上海当日或历史日期")
    if args.input_by == "launchd":
        if ROOT != Path.home() / "tradeSystem" or not args.save:
            cli.error("定时入口仅允许在主项目记录本机检查")
        if not in_window(args.phase, args.date, os.environ.get("TRADE_AUDIT_SERVICE"), now):
            print("跳过，非原服务当日检查时窗")
            return 0
    data = health.inspect(ROOT, Path.home(), args.date, args.phase, now)
    data["input_by"] = args.input_by
    if args.save and data["state"] != "skipped":
        print(save(ROOT, data))
    else:
        print(json.dumps(data, ensure_ascii=False, allow_nan=False))
    return 2 if data["state"] == "blocked" else 0


if __name__ == "__main__":
    signal.alarm(90)
    raise SystemExit(main())
