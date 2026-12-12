"""独立报告 CLI：python3 scripts/tools/top20_feedback.py --input-by USER。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
from services.review_feedback_trends import _calendar, _read, render_feedback_trends
from services.top20_feedback import compute_feedback, validate_point


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as handle:
            handle.write(content)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def run_report(end, input_by, *, registry=None, root=ROOT, now=None, collect_history=True):
    """共用编排；盘后只补当日，手工入口可补20日。返回状态，不抛 SystemExit。"""
    now = now or datetime.now(ZoneInfo('Asia/Shanghai'))
    end = end or now.date().isoformat()
    if not input_by or end > now.date().isoformat():
        return dict(status='source_failed', error='请求者缺失或日期未收盘')
    db_path = root / 'data/trade.db'
    with sqlite3.connect(f'{db_path.as_uri()}?mode=ro', uri=True) as conn:
        row = conn.execute("SELECT is_open FROM trade_calendar WHERE exchange='SSE' AND date=?", (end,)).fetchone()
    if row == (0,):
        return dict(status='skipped', reason='非交易日')
    if end == now.date().isoformat() and now.hour < 16:
        return dict(status='skipped', reason='尚未收盘')
    days = _calendar(db_path, end)
    if row != (1,) or not days:
        return dict(status='source_failed', error='交易日历不完整')
    from main import setup_providers, load_config
    from utils.network_env import without_standard_http_proxy
    directory = root / 'data/reports/top20-feedback'
    points = []
    with without_standard_http_proxy():
        if registry is None:
            registry = setup_providers(load_config())
            registry.initialize_all()
        for i in range(2, len(days)):
            day, prev = days[i], days[i-1]
            path = directory / f'{day}.json'
            old = _read(path)
            point = validate_point(old, prev, day)
            if point['status'] != 'ok' and (collect_history or day == end):
                envelope = _read(root / 'daily' / prev / 'post-market.yaml', yaml_file=True)
                try:
                    result = registry.call('get_market_daily_quotes', day)
                    rows = result.data if result.success else None
                    point = compute_feedback(envelope, rows, prev, day)
                    point['source'] = result.source
                except Exception as exc:
                    point = compute_feedback(envelope, None, prev, day)
                    point['gaps'].append(str(exc))
                point.update(input_by=input_by, generated_at=now.isoformat())
                atomic_write(path, json.dumps(point, ensure_ascii=False, indent=2))
            points.append(point)
    fragment, gaps = render_feedback_trends({'top20': points}, end, kinds=('top20',))
    html = '''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>成交额Top20次日反馈</title><style>body{max-width:1100px;margin:32px auto;padding:0 18px;font:16px system-ui;color:#25364a;background:#faf8f3}figure{margin:0}.feedback-panel{overflow-x:auto}[data-top20-feedback-trend] svg{min-width:920px}svg{width:100%;font-size:12px}figcaption span{display:block;margin:12px 0}table{border-collapse:collapse;white-space:nowrap}th,td{padding:8px;border-bottom:1px solid #ccc}.table-scroll-shell{overflow:auto}.feedback-line-legend{font-size:14px}.feedback-line-legend span{margin-right:15px}p{line-height:1.6}</style><h1>成交额 Top20 次日反馈</h1>''' + fragment + '</html>'
    target = directory / f'{end}.html'
    atomic_write(target, html)
    return dict(status='complete' if not gaps else 'partial', complete_days=sum(p['status']=='ok' for p in points), days=len(points), report=str(target))
