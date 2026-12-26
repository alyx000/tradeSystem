"""无需外部脚本的本地页面。摘要在前，展开逐股、逐日和覆盖证据。"""

from html import escape

from .rules import SIGNALS

STATUS = {"complete": "已核完", "partial": "部分覆盖", "source_failed": "未核全"}
TITLES = {
    "amount_above": "额在双线上",
    "vol_above": "量在双线上",
    "amount_cross": "额严格上穿",
    "vol_cross": "量严格上穿",
}
STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f3f5f2;color:#1b3434;font:16px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;font-variant-numeric:tabular-nums}
main{margin:auto;max-width:1100px;padding:26px 22px 42px}section,header{background:#fff;border:1px solid #dce5e1;border-radius:14px;margin:0 0 16px;padding:20px 27px}
header{background:#123c38;color:#fff}header a{color:#baeadd}header small{color:#c2e0da}h1,h2,h3{line-height:1.4;margin:10px 0}h1{font-size:clamp(24px,4vw,32px)}h2{font-size:22px}h3{font-size:18px;margin-top:18px}p{margin:7px 0}
small,.note,footer{font-size:14px;color:#536d65}a{color:#076753;text-underline-offset:3px}details{margin:12px 0}summary{cursor:pointer;font-weight:600;color:#116454;padding:4px 0}
.warning{color:#965119;background:#fff6ea;padding:8px 13px;border-radius:6px}.lead{background:#eaf5f1;border-left:4px solid #378b78;padding:9px 14px;margin:12px 0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:14px;margin:18px 0}.box{padding:11px 14px;border-radius:9px;background:#f1f6f4}.box b{display:block;font-size:23px}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:14px;text-align:right;white-space:nowrap}th,td{padding:7px 10px;border-bottom:1px solid #e3eeea}td:first-child,th:first-child{text-align:left}th{background:#eaf1ec}tr:hover td{background:#f4f8f7}
.track{height:9px;width:86px;display:inline-block;margin-right:8px;background:#e9f0ec;vertical-align:middle;border-radius:3px;overflow:hidden}.track i,.track em{height:100%;display:block;background:#8ab5a9}.track em{background:#096853}
footer{text-align:center}nav{display:flex;flex-wrap:wrap;gap:3px 19px;margin:10px 0}.day{border-top:1px solid #dce6e1;padding:6px 0}h2[id]{scroll-margin-top:15px}
@media(max-width:650px){body{font-size:15px}main{padding:10px 7px}header,section{padding:16px 13px}.grid{grid-template-columns:1fr 1fr;gap:7px}.box{padding:8px}.box b{font-size:19px}.note,small{font-size:13px}h2{font-size:19px}td,th{padding:6px 5px}.track{width:45px;margin-right:5px}td:first-child,th:first-child{position:sticky;left:0;box-shadow:2px 0 3px #1b343410}td:first-child{background:#fff}.scroll{scrollbar-width:thin}}
@media print{body{background:#fff}main{padding:0}header,header small,header a{background:white;color:#123c38}.scroll{overflow:visible}table{font-size:11px}th,td{padding:4px}tr{break-inside:avoid}}
"""


def _fmt(value, suffix="", digits=0, sign=False):
    if value is None:
        return "—"
    return format(value, ("+" if sign else "") + f",.{digits}f") + suffix


def _table(labels, rows):
    head = "".join(f"<th>{label}</th>" for label in labels.split())
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _warnings(part):
    return "".join(f'<p class="warning">{escape(x)}</p>' for x in part.get("gaps", []))


def _bar(row, maximum):
    n = row["count"]
    return (
        f'<span class="track"><i style="width:{100 * n / maximum:.2f}%">'
        f'<em style="width:{100 * row["up"] / max(1, n):.2f}%"></em></i></span>{n}'
    )


def _name(x):
    return escape((x["name"] or "未核名") + " " + x["code"])


def _ranking(r):
    lines = [f"<h3>成交额前 100 · {STATUS[r['status']]}</h3>", _warnings(r)]
    if "stocks" not in r:
        return "".join(lines)
    named = {x["code"]: _name(x) for x in r["stocks"] + (r["previous_top10"] or [])}
    if r["entered"] is not None:
        add, drop = ("、".join(named[c] for c in r[key]) or "无" for key in ("entered", "exited"))
        lines.append(f"<p>前 10 留榜 {r['retained']} 只　新进 {add}　退出 {drop}</p>")
        old = {x["code"]: x["rank"] for x in r["previous_top10"]}
        ten = [
            (
                x["rank"],
                old.get(x["code"], "新进"),
                _name(x),
                escape(x["industry"]),
                _fmt(x["amount_yi"], digits=2),
                _fmt(x["pct_chg"], "%", 2, True),
            )
            for x in r["stocks"][:10]
        ]
        lines.append(
            "<details><summary>前 10 排名变化</summary>"
            + _table("今排名 昨前十 股票 行业 成交额（亿） 涨跌幅", ten)
            + "</details>"
        )
    lines.append(
        f'<p class="note">沪深北有行情 {r["market_count"]:,} 只，前百已分类 {r["classified"]} 只。'
        "先按成交额排名，再统计其中上涨家数。浅绿为行业席位，深绿为其中上涨。金额占比以榜内成交额为分母。</p>"
    )
    maximum = max(g["count"] for g in r["industries"])
    rows = []
    for g in r["industries"]:
        old = g["previous"] or {}
        rows.append(
            (
                escape(g["industry"]),
                old.get("count", "—"),
                _bar(g, maximum),
                old.get("up", "—"),
                g["up"],
                _fmt(g["amount_yi"], digits=2),
                _fmt(old.get("share_pct"), "%", 2),
                _fmt(g["share_pct"], "%", 2),
                str(old.get("top10", "—")) + " → " + str(g["top10"]),
            )
        )
    labels = "申万二级 昨家数 今家数 昨上涨 今上涨 今额（亿） 昨占比 今占比 前十席位"
    lines.append(_table(labels, rows[:6]))
    if len(rows) > 6:
        lines.append(
            "<details><summary>其余行业及退出前百的行业</summary>" + _table(labels, rows[6:]) + "</details>"
        )
    leaders = [
        (
            x["rank"],
            _name(x),
            escape(x["industry"]),
            _fmt(x["amount_yi"], digits=2),
            _fmt(x["pct_chg"], "%", 2, True),
        )
        for x in r["stocks"]
    ]
    lines.append(
        "<details><summary>前 100 完整名单</summary>"
        + _table("排名 股票 行业 成交额（亿） 涨跌幅", leaders)
        + "</details>"
    )
    return "".join(lines)


def _hour(h):
    lines = [f"<h3>首小时样本估算 · {STATUS[h['status']]}</h3>", _warnings(h)]
    samples = [x for x in (h["previous"], h["today"]) if x]
    if samples:
        rows = []
        for x in samples:
            a, b = x["halves"]
            rows.append(
                (
                    x["day"],
                    _fmt(a["amount_yi"], digits=1),
                    _fmt(b["amount_yi"], digits=1),
                    _fmt(x["amount_yi"], digits=1),
                    f"{x['up']} / {x['scanned']}",
                    _fmt(x["up_pct"], "%", 2),
                    f"{a['common']}/{a['scanned']} · {b['common']}/{b['scanned']}",
                    f"{a['quote']} · {b['quote']}",
                )
            )
        lines.append(_table("日期 前半小时 后半小时 合计（亿元） 上涨/扫描 上涨占比 两段可比/扫描 行情时间", rows))
        lines.append(
            '<p class="note">按两段各自可比样本估算，基线 09:30。金额覆盖率取原报告的一位小数。两段样本可有差异，上涨家数按 10:30 相对昨收计算。</p>'
        )
    if h["change_pct"] is not None:
        lines.append(
            "<p>较上一开放日，成交额 "
            + _fmt(h["change_pct"], "%", 2, True)
            + "，上涨占比 "
            + _fmt(h["up_change_pp"], " 个百分点", 2, True)
            + "。</p>"
        )
    if h["indices"]:
        floor = min(i["timely"] for i in h["indices"].values())
        lines.append(f"<details><summary>指数到数核对 · 截至 10:35 最少收到 {floor}/12 根</summary>")
        lines.append(
            _table(
                "指数 准时收到 已归档有效 最后取得时间",
                [(c, i["timely"], i["valid"], (i["last"] or "")[11:19] or "—") for c, i in h["indices"].items()],
            )
        )
        lines.append('<p class="note">仅核对各指数五分钟线，不相加，不用迟到行情替换当时快照。</p></details>')
    else:
        why = "归档核验失败" if h["index_status"] == "source_failed" else "无对应归档"
        lines.append(f'<p class="note">四指数五分钟线{why}，不影响个股快照独立统计。</p>')
    return "".join(lines)


def _wave(w):
    lines = [f"<h3>日线二波 · {STATUS[w['status']]}</h3>", _warnings(w)]
    if "pool" not in w:
        return "".join(lines)
    if w["original"]:
        lines.append(
            f"<p>14:50 原扫描 {w['original']['scanned']} 只，命中 {len(w['pool'])} 只，"
            f"收盘核实 {w['evaluated']} 只。仅复核原命中，缺全池快照，无法判断收盘新增。</p>"
        )
    else:
        slots = "、".join(x["slot"][:2] + ":" + x["slot"][2:] for x in w["parents"]) or "无"
        lines.append(f"<p>固定 {len(w['pool'])} 只，已核 {w['evaluated']} 只。可用的前序快照为 {slots}。</p>")
    if w["missing"]:
        lines.append(
            "<details><summary>未核实股票</summary>"
            + _table("代码 原因", [(escape(c), escape(reason)) for c, reason in w["missing"].items()])
            + "</details>"
        )
    if not w["changes"]:
        return "".join(lines)
    if not w["original"]:

        def count(x):
            return "—" if x is None else len(x)

        lines.append(
            _table(
                "条件 命中 本日首见 较上次新增 保留 消失 待核",
                [
                    (
                        TITLES[k],
                        *(count(m[key]) for key in ("hits", "first_seen", "new", "kept", "lost", "unknown")),
                    )
                    for k, m in w["changes"].items()
                ],
            )
        )
        lines.append('<p class="note">首见限同日已保存的观察。缺一侧行情不推断变化，横线表示无可比记录。</p>')
    movement = w["changes"]
    shown = [
        x
        for c, x in sorted(w["items"].items())
        if w["original"] or any(x[k] or c in (movement[k]["lost"] or []) for k in SIGNALS)
    ]
    if shown:

        def label(x, k):
            m = movement[k]
            if w["original"]:
                return "是" if x[k] else "否"
            if x["code"] in (m["unknown"] or []):
                return "命中·前次待核" if x[k] else "前次待核"
            if x["code"] in (m["lost"] or []):
                return "消失"
            if not x[k]:
                return "—"
            if x["code"] in m["first_seen"]:
                return "首见"
            if x["code"] in (m["kept"] or []):
                return "保留"
            return "重现" if x["code"] in (m["new"] or []) else "待核"

        rows = [
            (
                _name(x),
                "是" if x["turn"] else "否",
                *(label(x, k) for k in SIGNALS),
                "需核对" if x["reference_breaks"] else "连续",
            )
            for x in shown
        ]
        lines.append(_table("名称及代码 MA4转升 额在双线上 量在双线上 额上穿 量上穿 前收衔接", rows))
        numeric = []
        for x in shown:
            for k, title, factor in (("amount", "额（亿元）", 1e5), ("vol", "量（万手）", 1e4)):
                numeric.append(
                    (
                        escape(x["code"]),
                        title,
                        *(
                            _fmt(x[k][v] / factor, digits=3)
                            for v in ("previous", "prev_ma5", "prev_ma13", "today", "ma5", "ma13")
                        ),
                    )
                )
        lines.append(
            "<details><summary>量额双线原值</summary>"
            + _table("代码 指标 前日 前5均 前13均 当日 今5均 今13均", numeric)
            + "</details>"
        )
    else:
        lines.append("<p>可核验范围内无命中或消失记录。</p>")
    return "".join(lines)


def _headline(tape):
    facts = []
    r = tape.get("ranking", {})
    if r.get("classified") == 100:
        g = r["industries"][0]
        old = g["previous"]
        before = f"，前一日 {old['count']} 席中 {old['up']} 只上涨" if old else ""
        facts.append(f"成交额前百中，{escape(g['industry'])}占 {g['count']} 席，其中 {g['up']} 只上涨{before}。")
    h = tape.get("hour", {})
    if h.get("change_pct") is not None:
        facts.append(
            f"首小时样本成交额较上一开放日约 {_fmt(h['change_pct'], '%', 2, True)}，"
            f"10:30 上涨家数 {h['previous']['up']:,} → {h['today']['up']:,}。"
        )
    w = tape.get("wave", {})
    if w.get("original") and not w["pool"]:
        facts.append(f"14:50 扫描 {w['original']['scanned']} 只，未命中。旧档未保存全池，无法判断收盘新增。")
    elif w.get("changes"):
        cnt = [len(w["changes"][k]["hits"]) for k in SIGNALS]
        scope = f"14:50 命中 {len(w['pool'])} 只，收盘保留" if w["original"] else "已核股票中，成交额站上双线"
        facts.append(f"{scope} {cnt[0]} 只。成交额严格上穿 {cnt[2]} 只，成交量严格上穿 {cnt[3]} 只。")
    return "".join(f"<p>{x}</p>" for x in facts) or "<p>本批没有可核对的完整指标，见下方缺口。</p>"


def _history(days):
    rows = []
    original = [d.get("original_check", d["wave"]) for d in days]
    verified = [w for w in original if w.get("original") and w["status"] == "complete"]
    blocks = []
    if verified:
        hits = sum(len(w["pool"]) for w in verified)
        labels = ["原命中股次", "收盘保留", "额严格上穿", "量严格上穿"]
        values = [hits] + [
            sum(len(w["changes"][k]["hits"]) for w in verified)
            for k in ("amount_above", "amount_cross", "vol_cross")
        ]
        blocks.append(
            f"<p>14:50 原名单中可完整复核 {len(verified)} 天，"
            f"共扫描 {sum(w['original']['scanned'] for w in verified):,} 股次，"
            f"其中 {sum(bool(w['pool']) for w in verified)} 天有命中。</p>"
        )
        blocks.append(
            '<div class="grid">'
            + "".join(f'<div class="box"><small>{k}</small><b>{v}</b></div>' for k, v in zip(labels, values))
            + "</div>"
        )
    for d in reversed(days):
        r, h, w = d["ranking"], d["hour"], d.get("original_check", d["wave"])
        main = r["industries"][0] if r.get("classified") == 100 else {}
        change = _fmt(h["change_pct"], "%", 2, True)
        n = len(w["pool"]) if w.get("original") else "—"
        counts = [
            len(w["changes"][key]["hits"]) if w.get("changes") else "—"
            for key in ("amount_above", "amount_cross", "vol_cross")
        ]
        rows.append(
            (
                d["date"][5:],
                escape(main.get("industry", "—")),
                main.get("count", "—"),
                main.get("up", "—"),
                _fmt(main.get("share_pct"), "%", 1),
                change,
                n,
                *counts,
                STATUS[d["status"]],
            )
        )
    blocks.append(
        '<p class="note">二波各列只比较原 14:50 命中与收盘。新工具的同池观察另列在每日明细。横线表示未核实。</p>'
    )
    blocks.append(_table("日期 家数居首 席位 其中上涨 额占比 首小时较昨 原命中 收盘保留 额上穿 量上穿 状态", rows))
    return "".join(blocks)


def render(report):
    days = report["days"]
    slot = report["slot"]
    mode = "当日观察" if report["live"] else "历史回放"
    label = "盘后" if slot == "close" else slot[:2] + ":" + slot[2:]
    stamp = report["date"] + " " + label
    title = "鞠磊 0323 · " + stamp
    html = [
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>{title}</title><style>{STYLE}</style></head><body><main><header>",
        f"<small>老师观点 #1506　/　{mode}　/　{STATUS[report['status']]}　/　上海时间</small>",
        f"<h1>{title}</h1>",
        _headline(days[-1]),
        '<nav><a href="#latest">当日明细</a>',
        '<a href="#history">逐日对比</a>' if len(days) > 1 else "",
        '<a href="#method">核对口径</a><a href="report.json">来源与数据</a></nav></header>',
    ]
    for i, d in enumerate(reversed(days)):
        if i == 0:
            html.append('<section><h2 id="latest">[事实] 当日明细</h2>')
        else:
            if i == 1:
                html.append(f'<section><h2 id="history">[事实] 最近 {len(days)} 个开放日</h2>')
                html.append(_history(days))
                html.append("<h3>历史明细</h3>")
            html.append(f'<details class="day"><summary>{d["date"]}　{STATUS[d["status"]]}</summary>')
        html.append(f'<p class="note">观察日 {d["date"]}　上一开放日 {d["previous"]}</p>')
        for name, draw in (("ranking", _ranking), ("wave", _wave), ("hour", _hour)):
            if name in d:
                html.append(draw(d[name]))
            if name == "wave" and "original_check" in d:
                ref = d["original_check"]
                html.append(
                    f"<details><summary>独立对照原 14:50 扫描 · {STATUS[ref['status']]}</summary>"
                    + _wave(ref)
                    + "</details>"
                )
        html.append("</section>" if i == 0 else "</details>")
    if len(days) > 1:
        html.append("</section>")
    html.append(
        '<section><h2 id="method">核对口径</h2>'
        "<p>[判断] 成交额集中和同业普涨分开观察。首小时增加的成交额需与上涨面同看。</p>"
        "<p>成交榜按同日申万二级快照归类。只比较相邻开放日。快照差分经过四舍五入，与含竞价的累计成交额存在口径差异。</p>"
        "<p>二波沿用近 60 个自然日人工确认的历史龙头池。原始 4 日均价线连续两步下降后转升，"
        "排除按原程序判定的涨停。量、额分别与含当日的 5、13 日均线对比。"
        "严格上穿还要求前一日同时不高于两条线。前收不连续的原值保留并提示核对。</p>"
        '<p class="note">统计为规则出现次数。没有计算交易收益，不作买卖建议。保留原来源，仅读取或保存本地报告。</p></section>'
        "<footer>鞠磊 2024-03-23 线下课 · 论投资的性价比</footer></main></body></html>"
    )
    return "\n".join(html)
