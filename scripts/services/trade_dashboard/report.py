"""只在本地生成个人交易看板，数据不含账本、交易流水或账户凭据。"""
from __future__ import annotations

import base64
from contextlib import closing
from datetime import date, datetime
from hashlib import sha256
from html import escape
import json
import os
from pathlib import Path
import re
import tempfile

from db.connection import get_readonly_connection
from . import market, patterns, timeline
from .sources import resolve_window, TZ

RESOURCES = Path(__file__).resolve().parent
OUTPUT = RESOURCES.parents[2] / "tmp" / "trade-dashboard"


def build(data_dir, report_date, *, requester, codes=()):
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}", requester):
        raise ValueError("请求人格式不合法")
    when = date.fromisoformat(report_date)
    if when.isoformat() != report_date or when > datetime.now(TZ).date():
        raise ValueError("复核日不合法")
    if any(not re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", c) for c in codes):
        raise ValueError("使用带交易所的代码")
    if codes and data_dir.name != "data":
        raise ValueError("形态观察需要本机项目的 data 目录")
    db = data_dir / "trade.db"
    with closing(get_readonly_connection(db)) as conn:
        if conn.execute("PRAGMA query_only").fetchone()[0] != 1:
            raise ValueError("需要只读连接")
        conn.execute("BEGIN")
        window = resolve_window(conn, db, report_date)
        series, cross = market.collect(conn, window)
        plans = [timeline.summary(conn, d) for d in window.days]
        samples = market.analogues(window.history, series)
    trends = patterns.observe(data_dir.parent, window.fact, list(dict.fromkeys(codes)))
    rows = [series[day] for day in window.days]
    partial = (any(r["status"] != "complete" for r in [cross, *rows, *plans, *trends])
               or "reason" in samples or any(not r.get("timely") for r in rows))
    return dict(requester=requester, report=report_date, fact=window.fact, start=window.start,
                local_only=True, status="partial" if partial else "complete", plans=plans,
                market=rows, cross_asset=cross, trends=trends, samples=samples)


def render(data):
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    payload = payload.replace("&", r"\u0026").replace("<", r"\u003c").replace(">", r"\u003e")
    payload = payload.replace("\u2028", r"\u2028").replace("\u2029", r"\u2029")
    style = (RESOURCES/"dashboard.css").read_text(encoding="utf-8")
    script = (RESOURCES/"dashboard.js").read_text(encoding="utf-8")
    digest = base64.b64encode(sha256(script.encode()).digest()).decode()
    policy = ("default-src 'none'; base-uri 'none'; form-action 'none'; connect-src 'none'; "
              f"script-src 'sha256-{digest}'; style-src 'unsafe-inline'; img-src data:")
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta http-equiv="Content-Security-Policy" content="{policy}">
<meta name="referrer" content="no-referrer">
<title>个人交易看板 · {escape(data['fact'])}</title>
<style>{style}</style>
</head>
<body>
<noscript>请在本机浏览器中允许 JavaScript 查看离线交互报告。</noscript>
<div id="app"></div>
<script id="evidence" type="application/json">{payload}</script>
<script>{script}</script>
</body>
</html>"""


def save_private(directory, name, contents):
    """同目录原子替换，限制输出到工作区 tmp。写入前拒绝符号链接。"""
    for folder in (directory.parent, directory):
        if folder.is_symlink():
            raise ValueError("私有输出目录不能是符号链接")
        folder.mkdir(mode=0o700, exist_ok=True)
    if directory.stat().st_uid != os.getuid() or directory.resolve().parent != directory.parent.resolve():
        raise ValueError("私有输出目录无效")
    directory.chmod(0o700)
    path = directory / name
    if path.is_symlink() or path.parent != directory:
        raise ValueError("私有报告路径无效")
    with tempfile.NamedTemporaryFile("w", dir=directory, encoding="utf-8", delete=False) as stream:
        tmp = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    return path


def write(data):
    name = f"{data['fact']}-asof-{data['report']}-offline.html"
    if not re.fullmatch(r"[0-9-]+-asof-[0-9-]+-offline\.html", name):
        raise ValueError("日期不合法")
    return save_private(OUTPUT, name, render(data))
