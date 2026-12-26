"""0323 初筛页展示可核证据。模型意见单独成页，不覆盖原 HTML 和数据摘要。"""

from html import escape
from pathlib import Path

from tools.tgb_wide_range_archive import atomic_write

from . import astra
from .html_report import STYLE, _name, _table

TITLES = {"weekly": "周线双突破", "monthly": "月线再启动", "wave": "日线二波"}
STATES = {
    "complete": "核验完成",
    "partial": "部分覆盖",
    "source_failed": "核验失败",
    "skipped": "已暂停",
    "not_run": "未调用",
    "missing_data": "资料待核",
    "unconfirmed": "计费待核",
    "preview": "周内预览，暂不送审",
    "ready": "证据齐备",
    "empty": "已核样本无命中",
}
TABLE_STYLE = """
@media screen and (max-width:720px){
 .review-table table,.review-table tbody{display:block;white-space:normal}
 .review-table thead{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
 .review-table tr{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:2px 9px;
   padding:10px 0;border-bottom:1px solid #dfeae4}
 .review-table tr:hover{background:#f4f8f7}.review-table tr:hover td{background:none}
 .review-table td,.review-table td:first-child{padding:0;border:0;position:static;
   background:none;box-shadow:none;overflow-wrap:anywhere}
 .review-table td:first-child{font-weight:650}
 .review-table td:nth-child(odd){text-align:left}
 .review-table td:last-child{grid-column:1/-1;color:#42675d;font-size:13px}
 .review-coverage td:nth-child(3)::before{content:"初筛"}
 .review-coverage td:nth-child(4)::before{content:"证据齐全 "}
 .review-evidence td:nth-child(3){grid-area:2/2;text-align:right}
 .review-evidence td:nth-child(3)::after{content:" 根"}
 .review-evidence td:nth-child(4){text-align:left}
}
"""
EXTRA = """
.shape{margin:11px 0;padding:12px 15px;border:1px solid #dfeae4;border-radius:10px;overflow-wrap:anywhere}
.shape .head{display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap}
.shape .tag{display:inline-block;padding:3px 10px;border-radius:6px;background:#eef2f2;font-size:14px}
.shape .yes{color:#06523d;background:#e3f4ea}.shape .unsure{color:#804409;background:#fff1dd}
.shape .no{color:#913d39;background:#fbeceb}.shape p{margin:4px 0}
@media(max-width:560px){.shape{padding:10px}.shape b{font-size:15px}}
"""


def line(record):
    if record["status"] == "not_run":
        return "Astra 复核　无正式回执"
    out = f"Astra 复核　{STATES.get(record['status'], '待核')}"
    if any(g["source_status"] == "partial" for g in record.get("groups", {}).values()):
        out += "　原筛选部分覆盖"
    if "reviewed" in record:
        out += (
            f"　请求 {record['attempted']}　核准 {record['reviewed']}　沿用 {record['reused']}"
            f"　估算 ${record['metered_usd']:.6f}　待确认预留 ${record['reserved_usd']:.6f}"
        )
    if record.get("reason"):
        out += "　" + record["reason"]
    if "source_failed" in (record.get("budget_page"), record.get("course_0408_page")):
        out += "　共用费用页未全部刷新，以计费回执为准"
    return out + ("　" + record["path"] if record.get("path") else "")


def _coverage(record):
    def row(k, g):
        ready = "待核" if g["ready"] is None else f"{g['ready']} / {g['count']}"
        return (
            TITLES[k],
            g.get("anchor", "—"),
            STATES.get(g["source_status"], "待核"),
            ready,
            STATES[g["status"]],
        )

    table = _table(
        "形态 确认期末 原筛选覆盖 证据齐全/命中 送审前检查", [row(k, record["groups"][k]) for k in TITLES]
    )
    return f'<div class="review-table review-coverage">{table}</div>'


def preview(plan, live):
    if not plan:
        return ""
    if plan.get("status") == "source_failed":
        return (
            '<section id="astra"><h2>形态复核 · 待核</h2><p class="warning">'
            + escape(plan["reason"])
            + "</p></section>"
        )
    intro = (
        '<a href="../astra/index.html">查看本轮 Astra 意见与费用回执 →</a>'
        if live
        else "历史回放仅检查送审条件。本次未调用模型，费用为 0。"
    )

    def row(r):
        dates = "、".join(r.get("proof_dates", []))
        return (
            _name(r),
            TITLES[r["kind"]],
            str(r.get("count", "—")),
            astra.PROOFS[r["kind"]],
            escape(dates or r["reason"]),
        )

    evidence = _table("股票 模式 根数 核对项 本机证据日期", [row(r) for r in plan["rows"]])
    detail = (
        f'<details class="review-table review-evidence"><summary>逐股证据 · {len(plan["rows"])} 条</summary>'
        f"{evidence}</details>"
        if plan["rows"]
        else ""
    )
    return (
        f'<section id="astra"><h2>形态复核 · {plan["ready"]} 条证据齐全</h2><p class="lead">{intro}</p>'
        + _coverage(plan)
        + detail
        + '<p class="note">只核收盘后的原名单。周线日期为所在周最后开放日，实际前高日期见周线图。月内预览不送审。'
        "同一完成月、同一股票和相同证据沿用已核准的意见。</p></section>"
    )


def _detail(row):
    reuse = row.get("reuse")
    result = reuse or row
    label = result.get("verdict", STATES[row["status"]])
    tag = {"成立": "yes", "存疑": "unsure", "不成立": "no"}.get(label, "")
    provenance = "沿用 " + reuse["date"] + " 的意见" if reuse else "本次核准" if tag else "本次未核准"
    dates = "、".join(result.get("witness_dates", []))
    proof = f" · {astra.PROOFS[row['kind']]}　{dates}" if dates else ""
    return (
        f'<article class="shape"><div class="head"><b>{_name(row)}</b>'
        f'<span class="tag {tag}">{escape(label)}</span></div>'
        f"<p>{escape(result['reason'])}</p><small>{escape(provenance + proof)}</small></article>"
    )


def render(record):
    day = record["date"]
    parts = [
        f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <title>0323 形态复核 · {day}</title><style>{STYLE}{TABLE_STYLE}{EXTRA}</style></head>
    <body><main><header><small>鞠磊 0323　/　GPT-6.3 Astra　/　{day}</small>
    <h1>三项形态复核</h1><p><a href="../all/index.html">返回六项初筛和量价图</a></p></header>"""
    ]
    if "rows" not in record:
        parts.append(
            "<section><h2>待复核</h2><p>六项初筛已归档，尚未取得本轮复核回执。可稍后刷新或查询正式运行状态。</p></section>"
        )
    else:
        verdicts = [(r.get("reuse") or r).get("verdict") for r in record["rows"]]
        counts = "　".join(f"{k} {verdicts.count(k)}" for k in ("成立", "存疑", "不成立"))
        parts.append(f"""<section><h2>[事实] {STATES[record["status"]]}</h2>
        <p>{escape(record.get("reason", ""))}</p>
        <p>本次发起 {record["attempted"]} 条，核准 {record["reviewed"]} 条，沿用 {record["reused"]} 条。</p>
        <p class="lead">{counts}　未取得核准意见 {verdicts.count(None)}</p>{_coverage(record)}
        <p class="note">本批估算 ${record["metered_usd"]:.6f}，待确认预留 ${record["reserved_usd"]:.6f}。
        <a href="../../../../../shape-pilot/0323/close/{day}/report.json">本批费用与来源回执</a></p></section>""")
        for k, title in TITLES.items():
            rows = [r for r in record["rows"] if r["kind"] == k]
            rows.sort(
                key=lambda r: {"不成立": 0, "存疑": 1, "成立": 3}.get((r.get("reuse") or r).get("verdict"), 2)
            )
            parts.append(f"<section><h2>{title}</h2>")
            if not rows:
                parts.append("<p>" + STATES[record["groups"][k]["status"]] + "</p>")
            parts.extend(_detail(r) for r in rows)
            parts.append(f'<a href="../all/index.html#{k}">查看规则与原始筛选</a></section>')
    parts.append(
        "<footer>[判断] 模型只评估形态。证据日期由本机复算，原名单和统计分母保持不变。</footer></main></body></html>"
    )
    return "".join(parts).encode()


def publish(path: Path, body: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, body)
