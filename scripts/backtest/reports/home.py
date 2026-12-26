"""本机看板。只派生导航和列表，不向网页提供任意路径、归档命令或写入能力。"""

from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import logging
import os
import tempfile
from html import escape

from ..registry import catalog
from . import archive
from .formatting import STATUS, pct


def attempt(errors, name, fn, *args):
    """原档已成功发布。派生页单独报错，不让调用方误判需再跑一次实验。"""
    try:
        return fn(*args)
    except (
        OSError,
        ValueError,
        KeyError,
        AttributeError,
        IndexError,
        TypeError,
        ArithmeticError,
        RuntimeError,
    ) as exc:
        errors.append(name)
        logging.getLogger(__name__).warning(
            "原档已保存，未刷新 %s（%s）", name, type(exc).__name__
        )
        return None


def refresh_experiments(root, receipt):
    errors = []
    attempt(errors, "experiments.html", experiments, root)
    return {**receipt, "view_errors": errors} if errors else receipt


def write_page(path, text):
    if path.is_symlink():
        raise ValueError("不写入链接形式的展示页")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(text.encode("utf-8"))
    os.replace(f.name, path)


def _bar(root, current):
    links = [
        ("dashboard", "最新成绩"),
        ("signals", "信号历史库"),
        ("scorecards/index", "历史日期"),
        ("experiments", "回测实验"),
    ]
    study = root / "market-fit.html"
    if study.is_file() and not study.is_symlink():
        links.append(("market-fit", "环境专题"))
    links.append(("models", "模型接入"))
    tabs = "".join(
        f'<a href="{key}.html"'
        + (' aria-current="page"' if key == current else "")
        + f">{title}</a>"
        for key, title in links
        if not (root / (key + ".html")).is_symlink()
    )
    return (
        '<div class="homebar" role="navigation" aria-label="回测看板">'
        '<div class="wrap"><b>回测看板</b>' + tabs + "</div></div>"
    )


BAR_STYLE = """
.homebar{background:#092133;color:#fff;border-bottom:1px solid #274658}
.homebar .wrap{display:flex;align-items:center;gap:6px;flex-wrap:wrap;padding:10px 0}
.homebar b{font-size:16px;margin-right:20px;letter-spacing:1px}
.homebar a{color:#dceaf1;font-size:14px;font-weight:500;text-decoration:none;line-height:24px;padding:5px 13px;border-radius:6px}
.homebar a:hover,.homebar a:focus-visible{background:#224a60;color:#fff}
.homebar a[aria-current]{color:#9ef4db;background:#194548}
.homewarn{padding:9px 3vw;background:#fff2d5;color:#774512;font-size:14px}
@media(max-width:700px){.homebar b{display:none}.homebar .wrap{gap:2px;justify-content:space-between}
.homebar a{font-size:13px;padding:4px}.homebar .wrap{width:96vw}}
@media print{.homebar{display:none}}
"""
LIST_STYLE = """
*{box-sizing:border-box}body{margin:0;font:15px/1.65 system-ui,sans-serif;background:#f2f5f6;color:#122d3e;font-variant-numeric:tabular-nums}
.wrap{width:min(1472px,94vw);margin:auto}main{padding:26px 0 48px}h1{font-size:clamp(24px,3vw,32px);margin:0 0 6px}
p{margin:5px 0 12px;color:#466273}article,.panel{padding:16px 20px;margin:18px 0;border-radius:12px;background:white;border:1px solid #dce6e9}
time{white-space:nowrap}article b{color:#076862}article p:last-child{margin-bottom:0}
h2{font-size:19px;margin:20px 0 5px}.panel{padding:0;overflow-x:auto}table{width:100%;border-collapse:collapse;white-space:nowrap;font-size:14px}
td,th{padding:12px 14px;text-align:left;border-bottom:1px solid #e3e9eb}th{background:#eaf1f3;color:#365365}
small{display:block;color:#5a707c;font-size:12px}a{color:#006b69;text-underline-offset:4px;font-weight:600}
@media(max-width:650px){td,th{padding:10px 8px}td:first-child{position:sticky;left:0;background:white;white-space:normal;min-width:140px;max-width:48vw;overflow-wrap:anywhere}small{font-size:11px}main{padding-top:16px}}
"""


def _page(root, name, title, body):
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        "style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'\">"
        f"<title>{title} · 回测看板</title><style>{LIST_STYLE}{BAR_STYLE}</style></head>"
        f'<body>{_bar(root, name)}<main class="wrap"><h1>{title}</h1>{body}</main></body></html>'
    )


def _table(headers, rows):
    columns = "".join(f"<th>{name}</th>" for name in headers.split())
    return f'<div class="panel"><table><thead><tr>{columns}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'


def experiments(root):
    root = archive._root(root)
    # 实验和日更可能同时结束，持锁后重新列目录，避免较早的结果覆盖较新的列表。
    with os.fdopen(
        os.open(
            root / ".experiments.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600
        ),
        "wb",
    ) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        lines = []
        invalid = 0
        for key in sorted(archive.existing_ids(root), reverse=True)[:100]:
            try:
                item = archive.summary_for(archive.load(root, key).manifest)
                status = STATUS.get(
                    item["status"],
                    "旧口径" if item["status"] == "superseded" else "未核实",
                )
                kind = (
                    "参数实验"
                    if item.get("operation") == "optimize"
                    else {"vectorbt": "信号研究", "rqalpha": "组合模拟"}.get(
                        item["engine"], "研究"
                    )
                )
                lines.append(
                    f'<tr><td><a href="{key}/report.html">{escape(item["title"])}</a>'
                    f"<small>{escape(item['created_at'][:19].replace('T', ' '))}</small></td>"
                    f"<td>{kind}<small>{escape(item['engine'])}</small></td>"
                    f"<td>{escape(item['start'])} 至 {escape(item['end'])}</td>"
                    f"<td>{status}</td><td>{pct(item.get('signal_t1'))}</td>"
                    f"<td>{pct(item.get('total_return'))}</td><td>{pct(item.get('max_drawdown'))}</td></tr>"
                )
            except (ValueError, OSError, TypeError, KeyError, AttributeError):
                invalid += 1
        body = (
            f"<p>核验最近 100 份实验，已列 {len(lines)} 份，校验异常 {invalid} 份。点名称看参数、成交与证据。</p>"
            "<p>信号回报按收盘价计算。组合模拟另计交易限制与费用。横线表示无可用数值。</p>"
            + _table(
                "模型与生成时间 实验类型 区间 状态 信号T+1 组合收益 最大回撤", lines
            )
        )
        write_page(
            root / "experiments.html", _page(root, "experiments", "回测实验", body)
        )


def _models(root, doc):
    members = set(doc.get("strategies", []))
    scored = {
        row["strategy"]
        for row in doc.get("rows", [])
        if row["cohort"] == "all" and row["scopes"]["observed"]["horizons"]["1"]["days"]
    }
    models = catalog()
    rows = []
    for m in models:
        state = (
            "可单独回测"
            if m.replay is None
            else "仅离线复算及历史回测"
            if not m.standard_scorecard
            else "未在这份成绩单中"
            if m.name not in members
            else "已有到期成绩"
            if m.name in scored
            else "暂无到期成绩"
        )
        rows.append(
            f"<tr><td>{escape(m.title)}<small>{escape(m.name)}</small></td>"
            f"<td>{state}</td><td>{len(m.stages)}</td><td>{escape(m.version)}</td></tr>"
        )
    count = sum(m.name in scored for m in models)
    body = (
        f"<p>回测从统一信号历史库读取名单。已注册 {len(models)} 个策略，其中 {sum(m.standard_scorecard for m in models)} 个参加标准日更，其余可单独研究。"
        f"最近标准成绩单截至 <time>{escape(doc.get('date', '待生成'))}</time>，"
        f"其中 {count} 个已注册策略有可计分的 T+1 样本。仅本机查看。</p>"
        "<article><b>已有选股程序时，发给助手</b>"
        "<p>把「模型名或脚本路径」接入回测和每日成绩单，核对原名单和时间，验证后更新本机看板。</p>"
        "<b>只有规则时，补充三个信息</b><p>从哪些股票里选、什么条件入选、几点确认。"
        "若要模拟资金，再说明成交时点、持有期和仓位。已有筛选名单与人工复核结果分开统计。</p></article>"
        "<h2>如何确认接入成功</h2><p>先查此表是否已注册，再查最新成绩中的批次和样本。"
        "原始扫描脚本需要显式适配和验证。将通过验证的模型部署到主项目后，标准日更和钉钉摘要自动纳入。"
        "没有可核历史时从第一份正式名单开始积累，待到期后再计分。规则复算另列。历史成绩按同名策略汇总，当前适配版本与各批次历史规则可能不同。</p>"
        + _table("模型 T+1反馈（历史同名） 当前时槽数 当前适配版本", rows)
    )
    write_page(root / "models.html", _page(root, "models", "接入选股模型", body))


# 固定页留在浏览器后台跨过晚间时段时，在用户回来后重读一次本地文件。
# 不轮询、不联网，不刷新历史原件或在前台查看中的页面。
RETURN = """
(() => {
  const slot = () => {
    const d = new Date(Date.now() + 8 * 3600000);
    const hm = 100 * d.getUTCHours() + d.getUTCMinutes();
    return d.toISOString().slice(0, 10) + (hm >= 2320 ? "-evening" : "-day");
  };
  const opened = slot();
  const resume = () => {
    if (!document.hidden && opened !== slot()) window.location.reload();
  };
  document.addEventListener("visibilitychange", resume);
  window.addEventListener("pageshow", e => { if (e.persisted) resume(); });
})();
"""


def dashboard(root, index, errors):
    from ..scorecard import storage

    root = archive._root(root)
    item = index["standard"]
    warning = ""
    if index["invalid"]:
        warning = f'<div class="homewarn">校验异常 {len(index["invalid"])} 份，未展示异常版本。请核对下方日期。</div>'
    doc = {}
    if item:
        key = item["score_id"]
        doc = json.loads(storage.read(root, key, "scorecard.json"))
        if doc["date"] != item["date"] or len(doc["strategies"]) != item["count"]:
            raise ValueError("成绩内容和清单不一致")
        page = storage.read(root, key, "index.html").decode()
        digest = base64.b64encode(hashlib.sha256(RETURN.encode()).digest()).decode()
        page = (
            page.replace(
                "script-src 'sha256-", f"script-src 'sha256-{digest}' 'sha256-", 1
            )
            .replace(
                "</head>",
                f'<meta name="score-id" content="{key}"><style>{BAR_STYLE}</style></head>',
                1,
            )
            .replace("<body>", "<body>" + _bar(root, "dashboard") + warning, 1)
            .replace("</body>", f"<script>{RETURN}</script></body>", 1)
        )
    else:
        page = _page(
            root,
            "dashboard",
            "暂无可核的标准日更",
            warning + "<p>自选范围的实验保留在历史日期中。</p>",
        )
    attempt(errors, "models.html", _models, root, doc)
    attempt(errors, "experiments.html", experiments, root)
    if errors:
        page = page.replace(
            "<body>",
            '<body><div class="homewarn">部分查看入口未刷新，请核对各页日期。</div>',
            1,
        )
    attempt(errors, "dashboard.html", write_page, root / "dashboard.html", page)
