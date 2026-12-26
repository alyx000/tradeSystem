"""周线双突破离线阅读。候选和证据分列，只在同一榜单的可核样本内比较。"""

import math
from html import escape

from .html_report import STATUS, STYLE, _fmt, _name, _table, _warnings
from .weekly_rules import BAND, LABELS, LENGTH, NEAR

EXTRA = """
.week-nav a{background:#25504b;border-radius:6px;padding:4px 11px;text-decoration:none}
h2 span{font-size:14px;font-weight:500;color:#46645d}
.focus{border-top:1px solid #c5dcd6;padding:10px 0;display:grid;grid-template-columns:1fr 42%;gap:16px;align-items:center}
.focus h3{margin-top:0}.tag{font-size:13px;font-weight:600;color:#175d4c;background:#e4f4ee;padding:3px 8px;border-radius:5px}
svg{max-width:100%;display:block;width:100%;background:#f6f9f6;border-radius:8px}
section{scroll-margin-top:10px}td:first-child{font-weight:500}
@media(max-width:700px){.focus{grid-template-columns:auto;gap:3px}.focus h3{margin:5px 0}
.summary table{white-space:normal;table-layout:fixed}.summary :is(td,th){text-align:left;padding:6px 3px}
.summary :is(td,th):nth-child(n+4):nth-child(-n+7){display:none}
.summary :is(td,th):nth-child(1){width:95px;font-size:13px}.summary :is(td,th):nth-child(3){width:38%}
.summary :is(td,th):is(:nth-child(2),:nth-child(8)){text-align:center;width:15%}}
"""


def phase(d):
    return "周末确认" if d["phase"] == "final" else "周中预览"


def _line(line):
    if line["cross"]:
        return "本周金叉"
    if line["short_above"]:
        return "5 周线高于 13 周线"
    return "5 周线未高于 13 周线"


def _n(values):
    return "待核" if values is None else str(len(values)) + " 只"


def _wave_n(s, field):
    return _n(s[field]) if s["wave_complete"] == s["wave_days"] or s[field] else "待核"


def _hits(d):
    return sorted(
        (r for r in d["stocks"] if r["code"] in d["summary"]["double"]),
        key=lambda r: (r["industry"], r["signal"]["first_close"], r["rank"]),
    )


def _overlap(s):
    if not s["double"]:
        return "当期无首次双突破样本，交集不适用。"
    return (
        f"首次双突破中，当日 MA4 与双均额交集 {_n(s['ma4_double'])}（可核 {s['ma4_double_covered']}/{len(s['double'])} 只），"
        f"周内 14:50 保留交集 {_wave_n(s, 'wave_double')}（完整 {s['wave_complete']}/{s['wave_days']} 天）。"
    )


def text_report(report):
    out = [f"[事实] 周线双突破试算 · {STATUS[report['status']]}"]
    for d in reversed(report["days"]):
        out.append(f"{d['date']}　{phase(d)}")
        s = d.get("summary")
        if s and s["evaluated"]:
            out.append(
                f"  核对 {s['evaluated']}/{s['total']} 只，同业可比 {_fmt(s['peers'], ' 只')}。收过双线 {len(s['both'])} 只，符合首次双突破 {len(s['double'])} 只。"
            )
            for r in _hits(d):
                x = r["signal"]
                out.append(
                    f"  {r['name']} {r['code']}　{r['industry']}　近端 {x['near_high']:.2f}（{x['near_day']}）　远端 {x['far_high']:.2f}（{x['far_day']}）　首次日收过线 {x['first_close']}　均量 {_line(x['volume'])}　MACD 双线{'在零上' if x['macd']['above_zero'] else '未同时在零上'}"
                )
            out.append("  " + _overlap(s))
        out.extend(f"  [缺口] {gap}" for gap in d["gaps"])
    if "path" in report:
        out.append("本地报告　" + report["path"])
    return "\n".join(out)


def _chart(x):
    """周高低点、收盘和均量均来自同一组周线。短周保留实际总量。"""
    weeks = x["weeks"]
    closes = [b["close"] for b in weeks]
    volumes = [b["volume"] for b in weeks]
    top = max(b["high"] for b in weeks)
    bottom = min(b["low"] for b in weeks)
    ceiling = max(volumes)
    touched = {p["date"] for p in x["touches"]}

    def y(v):
        return 22 + 96 * (top - v) / (top - bottom or 1)

    def vy(v):
        return 209 - 55 * v / ceiling

    points = " ".join(f"{12 + i * 7},{y(v):.2f}" for i, v in enumerate(closes))
    bars = []
    for i, b in enumerate(weeks):
        col = 12 + i * 7
        day = b["trade_date"]
        title = (
            f"{day}　高 {b['high']:.2f}　低 {b['low']:.2f}　收 {b['close']:.2f}　成交 {b['volume']:,.0f} 手"
        )
        bars.append(
            f'<g><title>{title}</title><path d="M{col} {y(b["high"]):.2f}V{y(b["low"]):.2f}" stroke="#8baba3" stroke-width="2"/>'
            f'<path d="M{col} 209V{vy(b["volume"]):.2f}" stroke="#c1d8d1" stroke-width="4.8"/>'
        )
        if day in touched:
            bars.append(f'<circle cx="{col}" cy="{y(b["high"]):.2f}" r="3.2" fill="#aa5816" />')
        bars.append("</g>")
    means = []
    for n, color in [(5, "#096754"), (13, "#a15317")]:
        seq = " ".join(
            f"{12 + i * 7},{vy(math.fsum(volumes[i + 1 - n : i + 1]) / n):.2f}"
            for i in range(n - 1, len(weeks))
        )
        means.append(f'<polyline points="{seq}" stroke="{color}" stroke-width="1.9" fill="none"/>')
    lines = []
    levels = sorted([("near_high", "近", "#16796c"), ("far_high", "远", "#995928")], key=lambda r: -x[r[0]])
    for (k, label, color), dy in zip(levels, (-3, 13), strict=True):
        v = x[k]
        h = y(v)
        lines.append(
            f'<path d="M12 {h:.2f}H374" stroke="{color}" stroke-dasharray="4 3"/><text x="377" y="{h + dy:.2f}" fill="{color}">{label} {v:.2f}</text>'
        )
    return f"""<svg viewBox="0 0 474 235" role="img" aria-label="52 周前复权收盘价和高低点、前高与触点，下方为每周成交量与均量线" font-size="14">
    <rect x="310" y="15" width="55.5" height="110" fill="#e1f0e7"/>
    {"".join(bars)}
    <polyline points="{points}" fill="none" stroke="#153f3e" stroke-width="2" stroke-linejoin="round"/>
    {"".join(lines)}<circle cx="369" cy="{y(closes[-1]):.2f}" r="4" fill="#08725d"/>
    <text x="12" y="143" fill="#153f3e">周收盘</text>
    <circle cx="88" cy="138" r="3.5" fill="#aa5816"/><text x="98" y="143" fill="#995928">远端触点</text>
    <text x="309" y="143" fill="#506c67">近 8 周</text>
    {"".join(means)}
    <text x="377" y="169" fill="#506c67">周量</text>
    <text x="377" y="189" fill="#096754">5 周均量</text>
    <text x="377" y="207" fill="#a15317">13 周均量</text>
    <text x="12" y="227" fill="#506c67">{weeks[0]["trade_date"]}</text>
    <text x="369" text-anchor="end" y="227" fill="#506c67">{weeks[-1]["trade_date"]}</text></svg>"""


def _ma(r):
    x = r["ma4"]
    if x is None:
        return "待核"
    a = []
    for field, label in (("amount", "额"), ("vol", "量")):
        if x[field + "_above"]:
            a.append(label + ("上穿" if x[field + "_cross"] else "线上"))
    return ("、".join(a) or "未满足") + ("＊" if x["reference_breaks"] else "")


def _focus(r):
    x = r["signal"]
    peer = r["peer"]
    order = "同行业无可比样本" if r["industry"] != "未分类" else "缺同日行业，未比较"
    if peer:
        order = f"榜内同行可核 {peer['size']}/{peer['listed']} 只，回撤从浅到深第 {peer['drawdown_rank']}，"
        order += (
            "是可核同行中唯一首次双突破"
            if peer["double_count"] == 1
            else ("并列" if peer["tied"] > 1 else "") + f"第 {peer['order']} 个收过双线"
        )
    cross = x["volume"]
    last = f"（上次金叉 {cross['last_cross']}）" if cross["last_cross"] and not cross["cross"] else ""
    macd = x["macd"]
    intraday = ""
    if x["first_high"] and x["first_high"] != x["first_close"]:
        intraday = (
            f"<p>{x['first_high']} 盘中最高 {x['first_high_price']:.2f}，"
            f"收盘 {x['first_high_close']:.2f}，当天未收过两道前高。</p>"
        )
    return f"""<article class="focus"><div><h3>{_name(r)}　<span class="tag">{escape(r["industry"])} · 成交额第 {r["rank"]}</span></h3>
    <p>前 8 周高点 <b>{x["near_high"]:.2f}</b>（{x["near_day"]}），本周 {x["first_over_near"]} 首次收过。再向前 43 周高点 <b>{x["far_high"]:.2f}</b>（{x["far_day"]}），本周 {x["first_over_far"]} 首次收过。</p>
    {intraday}
    <p>{x["first_close"]} 首次日收过线，观察日收 {x["close"]:.2f}，高于较高压力位 {x["gap_pct"]:.2f}%。</p>
    <p>近端最大回撤 {x["drawdown_pct"]:.2f}%，远端 {len(x["touches"])} 次触及高位区。{order}。</p>
    <p class="note">均量 {_line(cross)}{last}，本周量{"超过" if cross["above"] else "未超过"}两条均量线。均额 {_line(x["amount"])}。MACD 双线{"在零轴上方" if macd["above_zero"] else "未同时在零轴上方"}。当日 MA4 量额条件　{_ma(r)}。</p>
    </div>{_chart(x)}</article>"""


def _comparison(d):
    c = d["comparison"]
    if c is None:
        return (
            "<p class='lead'>本周尚未结束。仅使用截至本日的价格与累计量额，最后开放日为 "
            + d["end"]
            + "。</p>"
            if d["phase"] == "preview"
            else "<p class='note'>本周没有在周末确认日之前开放的周四。</p>"
        )
    if c["status"] == "source_failed":
        return "<p class='note'>周四预览资料不可用，无法判定变化。</p>"
    names = {r["code"]: _name(r) for r in c["candidates"] + d["stocks"]}
    changes = [
        label + "　" + "、".join(names[x] for x in c[k])
        for k, label in [
            ("kept", "周四已出现，周末保留"),
            ("lost", "留榜后回落"),
            ("new", "留榜后新出现"),
            ("dropped", "退出前百，未判断"),
            ("entered", "新进榜且满足"),
            ("unknown", "两期未核全"),
        ]
        if c[k]
    ]
    if c["changed_history"]:
        changes.append(f"有 {len(c['changed_history'])} 只历史量价或复权因子不同，未比较状态。")
    return f"""<div class="lead">周四 {c["date"]} 核实 {c["coverage"]} 只，两期同榜且可核对 {c["common"]} 只。
    <br>{"<br>".join(changes) or "两次可核样本内均未见首次双突破。"}</div>"""


def _tables(d):
    rows = d["stocks"]
    signals = [r for r in rows if r["signal"]]
    order = {k: i for i, k in enumerate(LABELS)}
    full = []
    levels = []
    for r in sorted(
        signals, key=lambda r: (r["industry"], order[r["signal"]["status"]], r["signal"]["drawdown_pct"])
    ):
        x, p = r["signal"], r["peer"]
        leader = f"{p['order']}{' 并列' if p['tied'] > 1 else ''}" if p and p["order"] else "—"
        rank = f"{p['drawdown_rank']}/{p['size']}" if p else "—"
        full.append(
            (
                _name(r),
                escape(r["industry"]),
                r["rank"],
                LABELS[x["status"]],
                _fmt(x["drawdown_pct"], "%", 2),
                rank,
                _fmt(p["median_pct"] if p else None, "%", 2),
                x["first_close"] or "—",
                leader,
                _line(x["volume"]),
                _line(x["amount"]),
                "双线零上" if x["macd"]["above_zero"] else "未同时零上",
                _ma(r),
            )
        )
        v = x["volume"]
        levels.append(
            (
                _name(r),
                _fmt(x["close"], digits=2),
                _fmt(x["near_high"], digits=2),
                _fmt(x["far_high"], digits=2),
                len(x["touches"]),
                _fmt(x["spread_pct"], "%", 2),
                x["prior_far_close"] or "—",
                x["first_high"] or "—",
                _fmt(v["ma5"], digits=0),
                _fmt(v["ma13"], digits=0),
                v["last_cross"] or "—",
                _fmt(x["macd"]["dif"], digits=3),
                _fmt(x["macd"]["dea"], digits=3),
            )
        )
    out = []
    if full:
        out += [
            "<details><summary>同行业比较与周线条件 · " + str(len(full)) + " 只</summary>",
            "<p class='note'>排名只含当日榜内同业可核样本。首次日收按本周首次日收过双线统计，先后只排符合首次双突破的股票。回撤越浅越靠前。</p>",
            _table(
                "名称代码 申万二级 成交排名 形态 近端回撤 浅至深 同业中位 首次日收 同业先后 周均量 周均额 MACD 当日MA4",
                full,
            ),
            "</details><details><summary>前高、触点、周量和 MACD 明细</summary>",
            _table(
                "名称代码 收盘 近高 远高 触点 前高差 此前周收过远高 本周首次越线 5周均量（手） 13周均量（手） 最近量金叉 DIF DEA",
                levels,
            ),
            "</details>",
        ]
    ma_rows = [
        (
            _name(r),
            r["rank"],
            _ma(r),
            "、".join(r["wave_dates"]) or "—",
            LABELS[r["signal"]["status"]] if r["signal"] else "待核",
        )
        for r in rows
        if r["wave_dates"]
        or not r["ma4"]
        or r["ma4"]["amount_above"]
        or r["ma4"]["vol_above"]
        or r["ma4"]["reference_breaks"]
    ]
    out += [
        "<details><summary>日线二波交叉对照 · 周内原样本及当日前百</summary>",
        "<p class='note'>周内按当时固定名单或 14:50 原命中查收盘保留。当日另按前百逐股复算 MA4 与 5/13 日均量或均额，未加历史龙头池限制。＊标出前收不连续。</p>",
        _table(
            "日期 来源 覆盖 该池收盘命中 其中14:50保留 核对说明",
            [
                (
                    a["date"],
                    {"legacy": "原 14:50 命中", "frozen": "固定名单"}.get(a["scope"], "待核"),
                    STATUS[a["status"]],
                    _n(a.get("close_hits", a["hits"])),
                    len(a["hits"]) if a["hits"] is not None else "待核",
                    escape("、".join(a.get("gaps", []))) or "—",
                )
                for a in d["wave"]
            ],
        ),
        _table("名称代码 成交排名 当日MA4 周内收盘保留日 周线形态", ma_rows)
        if ma_rows
        else "<p>已核样本内未见交集或当日量额条件成立。</p>",
        "</details>",
    ]
    gaps = [
        (_name(r), r["rank"], escape(r["industry"]), escape(r["missing"])) for r in rows if not r["signal"]
    ]
    if gaps:
        out += [
            "<details><summary>未核全的股票 · " + str(len(gaps)) + " 只</summary>",
            _table("名称代码 排名 行业 原因", gaps),
            "</details>",
        ]
    return "".join(out)


def _period(d):
    h = f'<section id="w{d["date"]}"><h2>{d["date"]}　{phase(d)}　<span>{STATUS[d["status"]]}</span></h2>'
    if not d.get("summary"):
        return h + _warnings(d) + "</section>"
    s = d["summary"]
    if s["evaluated"]:
        h += f"<p>前百中可核实 {s['evaluated']} 只。{len(s['both'])} 只收过双线，其中 {len(s['double'])} 只满足首次双突破。另有 {len(s['lost'])} 只周内越过双线后回落。</p>"
        h += _comparison(d)
        h += "".join(_focus(r) for r in _hits(d))
        peer = (
            f"同业可比 {s['peers']} 只，涉及 {s['peer_groups']} 个行业。"
            if s["classified"]
            else "行业资料待核。"
        )
        h += f"<p class='note'>{peer}当天 MA4 与双均额条件核实 {s['ma4_covered']} 只，符合 {_n(s['ma4'])}。周内原样本保留与本期榜单重合 {_wave_n(s, 'wave')}。{_overlap(s)}</p>"
        lost = [_name(r) for r in d["stocks"] if r["code"] in s["lost"]]
        if lost:
            h += (
                "<details><summary>越线后回落 · "
                + str(len(lost))
                + " 只</summary><p>"
                + "、".join(lost)
                + "</p></details>"
            )
    return h + _warnings(d) + _tables(d) + "</section>"


def render(report):
    days = report["days"][::-1]
    links = "".join(f'<a href="#w{d["date"]}">{d["date"][5:]} {phase(d)}</a>' for d in days)
    out = [
        f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>周线双突破 · {report["date"]} · 鞠磊 0323</title><style>{STYLE}{EXTRA}</style>
    <main><header><small>鞠磊 0323　/　第 8、9 集　/　{STATUS[report["status"]]}</small>
    <h1>周线双突破与同业比较</h1>
    <p>截至 {report["date"]} · 每次取当日成交额前百，按当日申万二级分组</p>
    <nav class="week-nav">{links}</nav></header>"""
    ]
    overview = []
    for d in days:
        s = d.get("summary")
        stats = ["待核"] * 6
        if s and s["evaluated"]:
            stats = [
                f"{s['evaluated']}/{s['total']}",
                _fmt(s["peers"]),
                len(s["both"]),
                len(s["double"]),
                len(s["lost"]),
                "、".join(escape(r["name"] or r["code"]) for r in _hits(d)) or "—",
            ]
        overview.append(
            (f'<a href="#w{d["date"]}">{d["date"]}</a>', stats[3], stats[5], phase(d), *stats[:3], stats[4])
        )
    out.append("<section><h2>逐周核对</h2><div class='summary'>")
    out.append(
        _table("观察日 双突破 首次双突破名单 阶段 周线可核 同业可比 收过双线 越线回落", overview) + "</div>"
    )
    done = [d for d in days if d["phase"] == "final" and d.get("summary", {}).get("evaluated")]
    if done:
        hits = [r for d in done for r in d["stocks"] if r["code"] in d["summary"]["double"]]
        paired = [d["summary"] for d in done if d["summary"]["wave_complete"] == d["summary"]["wave_days"]]
        checked = sum(len(s["double"]) for s in paired)
        matched = sum(len(s["wave_double"]) for s in paired)
        n = sum(d["summary"]["evaluated"] for d in done)
        cards = [
            ("可核股次", str(n) + " / " + str(sum(d["summary"]["total"] for d in done))),
            ("首次双突破", len(hits)),
            ("其中本周均量金叉", sum(r["signal"]["volume"]["cross"] for r in hits)),
            (
                "其中周内二波交集",
                f"{matched} / {checked}" if checked else "待核" if hits else "不适用",
            ),
        ]
        out.append(
            '<div class="grid">'
            + "".join(f'<div class="box">{label}<b>{value}</b></div>' for label, value in cards)
            + "</div>"
        )
        if hits:
            prior = sum(
                x["signal"]["volume"]["short_above"]
                and not x["signal"]["volume"]["cross"]
                and bool(x["signal"]["volume"]["last_cross"])
                for x in hits
            )
            above = sum(x["signal"]["volume"]["above"] for x in hits)
            zero = sum(x["signal"]["macd"]["above_zero"] for x in hits)
            out.append(
                f"<p class='lead'>首次双突破的 {len(hits)} 个样本中，{prior} 个在此前已出现金叉，突破时 5 周均量仍高于 13 周均量。另按当周指标核对，{above} 个成交量超过两条均量线，{zero} 个 MACD 双线在零轴上方。各项可重叠。</p>"
            )
        out.append(
            f"<p class='note'>汇总只含 {len(done)} 个有可核样本的已结束交易周。同一股票跨周可重复。二波交集仅统计每日保留名单都核全的 {len(paired)} 周，分母为其中首次双突破股次。</p>"
        )
    out.append(f"""<details><summary>试算条件和资料边界</summary>
    <p>[判断] 取 {LENGTH} 个有交易的自然周。近端为本周前 {NEAR} 周，远端为再前 {LENGTH - NEAR - 1} 周。远端最高价下方 {BAND:.0%} 内须至少两次触及，中间至少一周最高价离开该区。上述数字为试算参数。</p>
    <p>首次双突破要求本周收盘严格高于两个窗口的最高价，且近端没有周收盘先过远端前高。周中只看截至观察日的预览。越线回落以周内最高价越过两线、最新收盘未站上为准，含远端触点不足的样本。</p>
    <p>近端最大回撤从窗口内的日高算至后续日低。前复权只调整价格。周均量、周均额分别看 5 周线上穿 13 周线，MACD 取 12/26/9 的 DIF 和 DEA。量额、零轴、二波各自核对。浅色背景标出前 8 周。</p>
    <p>只比较当日成交榜内有数据的同行，不代表整个行业。首次日收过线以本周日线回看，未必当日已经入榜。原二波缺少全池旧档时仅核原命中。未验证后续收益。</p></details></section>""")
    out.extend(_period(d) for d in days)
    out.append('<footer>仅本地研究　·　<a href="report.json">逐股数据与来源摘要</a></footer></main></html>')
    return "".join(out)
