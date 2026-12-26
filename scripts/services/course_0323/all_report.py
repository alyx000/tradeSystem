"""0323 六项监控统一入口。本地静态页面，列出可核样本、日间变化和来源缺口。"""

from datetime import datetime
from html import escape

from utils.realtime_quote import SHANGHAI_TZ

from . import html_report as h
from . import review_report
from . import weekly_report as w
from .html_report import _fmt, _name, _table, _warnings

LABELS = {
    "ranking": "成交额前百",
    "hour": "首小时",
    "wave": "日线二波",
    "weekly": "周线双突破",
    "monthly": "月线再启动",
    "earnings": "低位业绩拐点",
}
STATUS = {**h.STATUS, "not_run": "无正式回执", "market_closed": "休市", "in_progress": "运行中"}
EXTRA = """
.box small{display:block;margin-top:4px}.box{text-decoration:none;color:#183c37}.box:hover{background:#deeee6}
input,select{font:inherit;padding:6px 10px;border:1px solid #b2ccc6;border-radius:6px;max-width:100%;background:white;color:#123c38}
.filters{display:flex;flex-wrap:wrap;align-items:center;gap:10px;margin:16px 0}
#results .scroll{max-height:72vh}#results th{position:sticky;top:0;z-index:2}
#results td:first-child{position:sticky;left:0;background:#fff} .scroll:focus{outline:2px solid #2d796b}
@media(min-width:720px){.grid{grid-template-columns:repeat(3,1fr)}}
@media print{#results .scroll{max-height:none}.filters{display:none}}
"""

FILTER = """<script>
const area=document.getElementById('results');
if(area){
 const search=document.getElementById('search'),choice=document.getElementById('choice');
 function filter(){
  let shown=0;
  const term=search.value.trim().toLowerCase();
  area.querySelectorAll('tbody tr').forEach(row=>{
   row.hidden=!row.textContent.toLowerCase().includes(term) || !row.textContent.includes(choice.value);
   if(!row.hidden) shown++;
  });
  document.getElementById('total').textContent='显示 '+shown+' 只';
 }
 search.addEventListener('input',filter);choice.addEventListener('change',filter);filter();
}
</script>"""


def description(s):
    def num(k):
        return str(s[k]) if s[k] is not None else "待核"

    phase = {"final": "本周确认", "preview": "周内预览"}.get(s.get("weekly_phase"), "周线待核")
    return {
        "ranking": (num("ranking_count") + " 席", "前十新进 " + num("top10_new")),
        "hour": (_fmt(s["hour_yi"], " 亿", 1), "同窗增幅 " + _fmt(s["change_pct"], "%", 2, True)),
        "wave": (
            num("wave") + " 只",
            "原 14:50 扫描 " + num("wave_scanned") + " 只"
            if s.get("wave_scope") == "legacy"
            else "额在双线上 · 已核 " + num("wave_evaluated"),
        ),
        "weekly": (num("weekly") + " 只", phase + " · 已核 " + num("weekly_evaluated")),
        "monthly": (
            num("monthly") + " 只",
            (s["monthly_end"][5:7] + " 月" if s["monthly_end"] else "完成月待核")
            + " · 月内预览 "
            + num("preview"),
        ),
        "earnings": (num("earnings") + " 只", "初筛 · 已核 " + num("earnings_evaluated")),
    }


def text_report(report):
    lines = [f"[事实] 0323 · {report['date']}　{STATUS[report['status']]}"]
    for k, r in report["slots"].items():
        lines.append(f"  {k}　{STATUS[r['status']]}　{r.get('path', '')}".rstrip())
    row = report if report.get("summary") else report["slots"].get("close", {})
    if row.get("summary"):
        for k, (count, note) in description(row["summary"]).items():
            lines.append(f"  {LABELS[k]}　{count}　{note}　{STATUS[row['modes'][k]]}")
    if report.get("review_preview", {}).get("status") == "source_failed":
        lines.append("  " + report["review_preview"]["reason"])
    elif report.get("review_preview"):
        preview = report["review_preview"]
        mode = "等待正式复核" if report["live"] else "历史免费预览，未调用模型"
        lines.append(f"  三项形态　证据齐全 {preview['ready']} 条　{mode}")
    if "astra" in report:
        lines.append("  " + review_report.line(report["astra"]))
    if report.get("path"):
        lines.append("本地报告　" + report["path"])
    return "\n".join(lines)


def _change(report, key):
    m = report["monitor"]
    item = m[key]
    if not item:
        return f'<p class="note">{m["previous"]} 无可比基线或指标待核，本期不判断增减。</p>'
    buf = [f"<p>同 {m['previous']} 可比 {item['common']} 只，保留 {len(item['kept'])} 只。"]
    for field, label in (("new", "新增"), ("lost", "退出"), ("unknown", "资料或版本待核")):
        codes = item[field]
        buf.append(f"{label} {len(codes)} 只。")
    buf.append("</p>")
    if item["new"] or item["lost"] or item["unknown"]:
        buf.append("<details><summary>变动明细</summary>")
        for field, label in (("new", "新增"), ("lost", "退出"), ("unknown", "待核")):
            if item[field]:
                buf.append("<p>" + label + "　" + escape("、".join(item[field])) + "</p>")
        buf.append("</details>")
    return "".join(buf)


def _monthly(rows):
    if rows is None:
        return "<p>该时点未计算。</p>"
    if not rows:
        return "<p>已核样本中未命中。</p>"
    return _table(
        "股票 申万二级 前百同业 额排名 零上死叉 再金叉 MA5/10/20 DIF/DEA 成交量/5月均/13月均（万股） 量过双线",
        [
            (
                _name(x),
                escape(x["industry"]),
                _fmt(x["top100_peers"]),
                x["rank"],
                x["dead"][:7],
                x["date"][:7],
                " / ".join(_fmt(x[k], digits=2) for k in ("ma5", "ma10", "ma20")),
                " / ".join(_fmt(x[k], digits=2) for k in ("dif", "dea")),
                " / ".join(_fmt(x[k] / 10000, digits=1) for k in ("volume", "volume5", "volume13")),
                "是" if x["expanded"] else "否",
            )
            for x in rows
        ],
    )


def _months(report):
    m = report["monthly"]
    text = '<section id="monthly"><h2>月线再启动</h2>' + _warnings(m)
    if "total" in m:
        text += f"""<h3>完成月 · {m["through"] or "待核"}</h3><p>覆盖 {m["evaluated"]}/{m["total"]} 只。
        5、10、20 月均线多头排列 {_fmt(m["aligned"])} 只，零上死叉后再金叉 {_fmt(m["restarted"])} 只。
        两者同时满足者中，量过两条均线 {_fmt(m["expanded"])} 只。</p>"""
        text += _change(report, "monthly") + _monthly(m["hits"])
        text += f"<h3>当月累计 · 预览</h3><p>覆盖 {m['preview_evaluated']}/{m['total']} 只。月内量按实值累计，等待完成月认证。</p>"
        text += _change(report, "preview") + _monthly(m["preview_hits"])
    return (
        text
        + '<p class="note">[判断] 以 48 个月为窗，MACD 双线在零上，死叉到本次金叉之间不能跌回零轴。量过 5、13 月均量单列。行业席位只用于对照。</p></section>'
    )


def _financial(report):
    f = report["earnings"]
    text = '<section id="earnings"><h2>低位业绩拐点 · 初筛</h2>' + _warnings(f)
    p = report["parameters"]
    text += f"<p>[判断] 观察日收盘在前 {p['position_months']} 个完成月复权收盘区间的 {p['low_pct']}% 及以下，连续三年毛利率极差不超过 {p['stable_pp']} 个百分点，单季归母由亏损或零转正，或同比由不增转为增长且盈利。细分龙头和超预期待人工核实。</p>"
    if "total" not in f:
        return text + "</section>"
    source = report["sources"]
    last = source.get("price_history", {}).get("close_only")
    if last:
        text += f'<p class="note">上月月线尚未发布，低位区间末值仅取 {last["date"]} 的正式日收盘和当日因子，不用于月线形态确认。</p>'
    fresh = source.get("refresh")
    if fresh:
        text += (
            '<p class="note">当日财报增量　' + STATUS[fresh["status"]] + "，按公告日和实际观测日核对。</p>"
        )
    else:
        latest = (source.get("financial") or {}).get("latest_observed_at")
        text += (
            '<p class="note">仅读本地财报。可见版本中最晚观测时间 '
            + (
                datetime.fromisoformat(latest).astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M（上海）")
                if latest
                else "待核"
            )
            + "，未验证此后是否有新披露。</p>"
        )
    text += f"<p>当日 {f['total']} 只，价格可核 {f['price_count']} 只，财报可核 {f['financial_count']} 只。两项均可核 {f['evaluated']} 只，其中处于低位 {_fmt(f['low'])} 只，毛利稳定 {_fmt(f['stable'])} 只，单季转向 {_fmt(f['turn'])} 只。</p>"
    text += _change(report, "earnings")
    if not f["hits"]:
        return text + ("<p>未计算。</p>" if f["hits"] is None else "<p>已核样本中未命中。</p>") + "</section>"
    text += '<p class="note">按成交额排名展示。归母单位为亿元。同业分位按同一申万二级及同一年报期计算，右侧为同业样本数。负区间位置表示低于历史月收盘最低值。</p>'
    text += """<div class="filters"><input type="search" id="search" aria-label="筛选股票和行业" placeholder="输入名称、代码或行业">
    <select id="choice" aria-label="筛选转向类型"><option value="">全部类型</option><option>同比扭亏</option><option>由零转正</option><option>同比转增</option><option>可比新增</option></select><output id="total"></output></div>"""
    new = set((report["monitor"]["earnings"] or {}).get("new", []))

    def row(x):
        place = x["position"]
        return (
            _name(x),
            escape(x["industry"]),
            x["turn"] + (" · 可比新增" if x["code"] in new else ""),
            _fmt(place["pct"], "%", 1),
            x["period"],
            *[_fmt(x[k] / 1e8, digits=3) for k in ("profit", "prior_year", "previous", "previous_year")],
            _fmt(x["yoy_pct"], "%", 1, True),
            _fmt(x["sequential_change"] / 1e8, digits=3, sign=True),
            " / ".join(_fmt(v, "%", 2) for v in x["margins"]),
            _fmt(x["spread_pp"], digits=2),
            _fmt(x["peer_pct"], "%", 1) + " / " + _fmt(x["peer_count"]),
            x["years"][-1][:4],
            x["evidence"][x["period"]]["ann"],
            x["last_visible"],
            " / ".join(_fmt(place[k], digits=2) for k in ("close", "low", "high")),
        )

    return (
        text
        + '<div id="results">'
        + _table(
            "股票 行业 转向 区间位置 报告期 单季归母 去年同季 上一季 上季去年同期 同比 环比差 三年毛利率 极差 同业分位/样本 末年 公告日 最晚版本可见日 今收/低/高",
            map(row, f["hits"]),
        )
        + "</div></section>"
    )


def render(report):
    tape = report["days"][0]
    category = "正式采集" if report["live"] else "历史回放"
    title = f"鞠磊 0323 · 六项监控　{report['date']}"
    review_link = (
        '<a href="../astra/index.html">查看三项形态复核</a>'
        if report["live"]
        else '<a href="#astra">免费预览 · 未调用 LLM 复核</a>'
    )
    buf = [
        f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
    <style>{h.STYLE}{w.EXTRA}{EXTRA}{review_report.TABLE_STYLE}</style></head><body><main>
    <header><small>课程 #1506　/　{category}　/　{STATUS[report["status"]]}</small>
    <h1>鞠磊 0323 · 六项监控　<span style="white-space:nowrap">{report["date"]}</span></h1>
    <p>上一开放日 {tape["previous"]} · 仅本地</p><p>{review_link}</p>
    <a href="report.json">查看数据、版本与来源回执</a></header>
    <section><h2>[事实] 采样和计算结果</h2><div class="grid">"""
    ]
    for k, (amount, detail) in description(report["summary"]).items():
        buf.append(
            f'<a class="box" href="#{k}">{LABELS[k]}<b>{amount}</b>{detail}<small>{STATUS[report["modes"][k]]}</small></a>'
        )
    buf.append('</div><p class="note">命中数仅对应有证据的样本。点击上方各项可查看明细，横线表示未计算。</p>')
    if report["slots"]:
        buf.append(
            _table(
                "采样时点 状态 实际采集 另存尝试次数",
                [
                    (
                        slot[:2] + ":" + slot[2:],
                        STATUS[x["status"]],
                        (x.get("collected_at") or "")[11:19] or "待核",
                        x["attempts"],
                    )
                    for slot, x in report["slots"].items()
                ],
            )
        )
        buf.append(
            "<nav>"
            + " ".join(
                f'<a href="../{k}/index.html">{k} 原档</a>'
                for k, v in report["slots"].items()
                if v.get("path", "").endswith("/" + k + "/index.html")
            )
            + "</nav>"
        )
    buf.append("</section>")
    buf.append(review_report.preview(report.get("review_preview"), report["live"]))
    for k, draw in (("hour", h._hour), ("ranking", h._ranking), ("wave", h._wave)):
        part = tape[k]
        entry = draw(part) if k != "hour" or "today" in part else "<h3>首小时</h3>" + _warnings(part)
        if k == "hour" and "hour_at_capture" in tape:
            entry = "<h3>10:30 实采</h3>" + h._hour(tape["hour_at_capture"]) + "<h3>盘后重算</h3>" + entry
        if k == "wave" and tape.get("original_check"):
            entry += (
                "<details><summary>原 14:50 名单单独核对</summary>"
                + h._wave(tape["original_check"])
                + "</details>"
            )
        buf.append(f'<section id="{k}">' + entry + "</section>")
    week = report["weekly"]
    if week.get("phase") == "unavailable":
        buf.append('<section id="weekly"><h2>周线双突破</h2>' + _warnings(week) + "</section>")
    else:
        buf.append('<div id="weekly">' + w._period(week) + "</div>")
    buf.extend(
        (
            _months(report),
            _financial(report),
            "<footer>形态和财务门槛为试算条件。缺数据的标的不判断退出。</footer></main>",
            FILTER,
            "</body></html>",
        )
    )
    return "".join(buf)
