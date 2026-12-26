"""0812 本地行情核查页。图线仅使用归档中已验证的同一窗口。"""

from html import escape

from services.index_volume_monitor.rules import INDEX_NAMES

from .rules import pct
from .service import EVENTS

STATUS = {"complete": "核验完成", "partial": "部分覆盖", "source_failed": "来源缺失"}
MODE = {"live": "盘中观察", "replay": "离线回放", "history": "历史回放 · 允许补取"}
STYLE = """
*{box-sizing:border-box}body{background:#f6f7f4;color:#1b3538;font:16px/1.7 system-ui,'PingFang SC',sans-serif;margin:0;font-variant-numeric:tabular-nums}
main{max-width:1150px;margin:auto;padding:35px 26px 80px}header{border-top:4px solid #136754;padding:18px 0 0}
h1,h2,h3{line-height:1.45}h1{font-size:clamp(24px,4vw,36px);margin:14px 0}h2{font-size:22px;margin:26px 0 12px}h3{font-size:17px;margin:18px 0 8px}
p{margin:8px 0}small,.meta,footer{color:#52666c;font-size:14px}small{display:block}strong,summary,b{color:#096354}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:20px 0}.stats div{background:#e5eee9;padding:13px 17px;border-radius:6px}
.stats b{font-size:27px;display:block}.scroll{overflow:auto}table{background:#fff;border-collapse:collapse;min-width:660px;width:100%;font-size:15px;text-align:left}
td,th{padding:10px 12px;border-bottom:1px solid #dfe8e3}th{background:#e3ebe7;font-size:14px;white-space:nowrap}
tr:hover{background:#f4faf6}tr.hit{background:#ecf6ef}summary{cursor:pointer;font-weight:600}details{padding:12px 2px;border-bottom:1px solid #d2e0db}
.notes{padding:12px 16px;background:#fff2dd;border-left:3px solid #ad6829;margin:15px 0;color:#754115}svg{display:block;max-width:860px;width:100%;margin:10px auto;background:white}
a{color:#116554}footer{margin-top:22px}li{overflow-wrap:anywhere}@media(max-width:670px){main{padding:18px 14px}.stats{grid-template-columns:1fr 1fr}td,th{padding:8px}.stats div{padding:10px}}
"""


def esc(value):
    return escape(str(value))


def num(value):
    return "待核" if value is None else str(value)


def percent(value):
    return "待核" if value is None else f"{value:+.2f}%"


def flag(value):
    return "—" if value is None else ("是" if value else "否")


def stats(r):
    part = r["stocks"]
    counts = part.get("counts", {})
    examined = f"{part['evaluated']} / {part['expected']}" if "expected" in part else "待核"
    return [("分钟齐全 / 已知候选", examined)] + [(v, num(counts.get(k))) for k, v in EVENTS.items()]


def index_rows(part):
    # 归档时 JSON 按代码排序，展示始终沿用系统的四指数顺序。
    indices = part.get("indices", {})
    return (indices[code] for code in INDEX_NAMES if code in indices)


def live_text(r):
    if r.get("reused"):
        return "该时点已归档，本次只回读"
    labels = {**EVENTS, "recovery": "首次收复昨收", "hour_low": "首小时末创时段新低"}
    return (
        "、".join(f"{e['at']} {e['name']} {labels[e['event']]}" for e in r["new_events"] + r["index_events"])
        or "无可确认的新事件"
    )


def summary(r):
    lines = [
        f"{r['date']} {r['cutoff']}　{MODE[r['mode']]}　{STATUS[r['status']]}",
        "　".join(f"{k} {v}" for k, v in stats(r)),
    ]
    if r["mode"] == "live":
        lines.extend(["最近五分钟　" + live_text(r), "当日累计明细"])
    for item in r["stocks"].get("items", []):
        path = item.get("path")
        if path and path["first"]:
            lines.append(
                item["name"]
                + " "
                + item["code"]
                + "　"
                + "　".join(f"{label} {path[key]['at']}" for key, label in EVENTS.items() if path[key])
            )
    for row in index_rows(r["market"]):
        if row["recovery"]:
            hit = row["recovery"]
            lines.append(
                row["name"]
                + " "
                + hit["at"]
                + (f"（{hit['available_at'][11:16]} 到齐，迟到）" if not hit["timely"] else "")
                + " 收复昨收，报价齐全组 "
                + hit["coverage"]
                + "　"
                + names(hit["leaders"])
            )
    lines.extend("待核　" + g for g in r["gaps"])
    if "path" in r:
        lines.append(r["path"])
    return "\n".join(lines)


def names(values):
    return "待核" if values is None else "、".join(values) or "已核样本无正涨幅"


def table(headers, rows):
    head = "".join("<th>" + h + "</th>" for h in headers)
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'


def tr(*cells, hit=False):
    return ('<tr class="hit">' if hit else "<tr>") + "".join(f"<td>{v}</td>" for v in cells) + "</tr>"


def chart(item):
    bars = item["bars"]
    p = item["path"]
    prices = [pct(b["close"], p["pre_close"]) for b in bars]
    bottom = min(0, min(prices)) - 0.5
    top = max(6, max(prices)) + 0.75

    def x(i):
        return 55 + 745 * i / max(1, len(bars) - 1)

    def y(v):
        return 206 - 178 * (v - bottom) / (top - bottom)

    svg = [
        '<svg role="img" aria-label="分钟收盘相对昨收涨幅" viewBox="0 0 850 258" font-size="14" fill="#506360">'
    ]
    for level in (0, 6):
        color = "#ad6829" if level else "#bac9c6"
        svg.append(
            f'<path d="M55 {y(level)} H800" stroke="{color}" stroke-dasharray="5 3"/><text x="16" y="{y(level) + 4}">{level}%</text>'
        )
    points = []
    for i, (b, value) in enumerate(zip(bars, prices)):
        if b["vol"] > 0:
            points.append(f"{x(i):.1f},{y(value):.1f}")
    svg.append(
        '<polyline fill="none" stroke="#0b7762" stroke-width="2.3" points="' + " ".join(points) + '"/>'
    )
    for i in sorted({0, len(bars) // 2, len(bars) - 1}):
        svg.append(f'<text x="{x(i):.1f}" y="239" text-anchor="middle">{bars[i]["time"][11:16]}</text>')
    for key in EVENTS:
        if p[key]:
            at = p[key]["at"]
            i = next(i for i, b in enumerate(bars) if b["time"][11:16] == at)
            svg.append(
                f'<circle cx="{x(i):.1f}" cy="{y(prices[i]):.1f}" r="4.5" fill="#ae601f"><title>{EVENTS[key]} {at}</title></circle>'
            )
    return "".join(svg) + "</svg>"


def stock_panel(part, groups):
    if not part.get("items"):
        return (
            "<p>断板日覆盖不足，名单待核。</p>" if part["gaps"] else "<p>已核验范围内无符合条件的断板股。</p>"
        )
    rows, graphs = [], []
    for item in sorted(
        part["items"],
        key=lambda x: (
            (x.get("path", {}).get("recross") or {}).get("at", "99:99"),
            (x.get("path", {}).get("first") or {}).get("at", "99:99"),
        ),
    ):
        title = f"<b>{esc(item['name'])}</b><small>{esc(item['code'])}</small>"
        height = (
            f"{item['height']} 板<small>{percent(item['break_pct'])}"
            + (" · 跌停" if item["limit_down"] else "")
            + "</small>"
        )
        p = item.get("path")
        if not p:
            rows.append(f'<tr><td>{title}</td><td>{height}</td><td colspan="6">{esc(item["gap"])}</td></tr>')
            continue
        if p["open_above"]:
            title += "<small>开盘已超过 6%</small>"
        if p.get("fallback_reason"):
            title += f'<small title="{esc(p["fallback_reason"])}">整段使用备源</small>'

        def step(k, path=p):
            hit = path[k]
            if not hit:
                return "—"
            value = hit["close_pct"] if k == "pullback" else hit["high_pct"]
            return hit["at"] + "<small>" + percent(value) + "</small>"

        volume = " / ".join(flag(p[k]) for k in ("first_expanded", "contracted", "reexpanded"))
        avg = (
            ("待核" if p["pullback"] else "—")
            if p["held_vwap"] is None
            else "守住"
            if p["held_vwap"]
            else ("收复 " + p["reclaimed_at"] if p["reclaimed_at"] else "曾跌破")
        )
        opening = p["first_half_hour"]
        rows.append(
            tr(
                title,
                height,
                percent(opening["high_pct"]) if opening else "—",
                *(step(k) for k in EVENTS),
                volume,
                avg,
                hit=bool(p["recross"]),
            )
        )
        if p["first"]:
            notes = []
            group = groups.get(item["code"])
            if group:
                if not group["rows"]:
                    notes.append("再破前没有可核的组内位置")
                for row in group["rows"]:
                    label = "概念成分" if row["kind"] == "previous_session_full_concept" else "事前点名组合"
                    rank = f"第 {row['rank']}/{row['valid']}" if row["price_complete"] else "缺报价未排名"
                    notes.append(f"{group['slot']} {label}「{esc(row['name'])}」{rank}")
            if p["intrabar_uncertain"]:
                notes.append("首次冲高当分钟收在线下，分钟内顺序待核")
            if p["pullback_mean_vol"] is not None:
                notes.append(f"回落段均量 {p['pullback_mean_vol']:,.0f} 股")
            notes.append(f"截至 {p['last']['at']} 收盘涨幅 {percent(p['last']['close_pct'])}")
            label = esc(item["name"]) + "　" + " · ".join(p[k]["at"] for k in EVENTS if p[k])
            graphs.append(
                f"<details><summary>{label}　查看分时</summary><p>{'，'.join(notes)}。</p>"
                + chart(item)
                + f"<small>曲线为分钟收盘涨幅，圆点标出事件所在分钟。来源 {esc(p['source'])}，已核 {p['minutes']} 根。</small></details>"
            )
    return table(
        [
            "断板股",
            "此前高度 / 断板日",
            "前半小时最高",
            "首破",
            "回落",
            "再破",
            "放 / 缩 / 放",
            "均价线",
        ],
        rows,
    ) + "".join(graphs)


def ranked(rows):
    if rows is None:
        return "没有报价齐全的组，暂不排名"
    return esc("、".join(r["name"] + " " + percent(r["change_pct"]) for r in rows) or "已核样本无符合项")


def indices_panel(part, cutoff):
    rows = []
    for v in index_rows(part):
        h = v["first_hour"]
        if h:
            when = h["available_at"][11:16]
            low = (
                f"{h['low_at']} · {h['low']:g}<small>资料齐于 {when}"
                + (" · 迟到" if not h["timely"] else "")
                + "</small>"
            )
            later = h["next_lower_at"] or ("未出现" if h["next_complete"] else "待核完")
        else:
            low = "尚未到时" if cutoff < "10:30" else "资料不足"
            later = "—"
        hit = v["recovery"]
        label = "待核" if v["missing"] else "未出现"
        if hit:
            label = (
                hit["at"]
                + (f"（{hit['available_at'][11:16]} 到齐，迟到）" if not hit["timely"] else "")
                + "<small>报价齐全组 "
                + hit["coverage"]
                + "　"
                + esc(names(hit["leaders"]))
                + "</small>"
            )
        rows.append(
            tr(
                esc(v["name"]),
                f"{v['observed']}/{v['expected']}",
                low,
                flag(h["new_low"]) if h else "—",
                later,
                label,
                percent(v["change_pct"]),
            )
        )
    out = (
        table(
            [
                "指数",
                "五分钟线",
                "首小时低点",
                "10:30 新低",
                "下一小时再破",
                "首次收复昨收 / 同期前排",
                "截止涨幅",
            ],
            rows,
        )
        if rows
        else "<p>指数档待核。</p>"
    )
    for at, snap in part.get("snapshots", {}).items():
        out += f"<h3>{at} 对照 {snap['slot']} 题材快照　·　{STATUS[snap['status']]}</h3>"
        out += (
            f"<p>报价齐全 {snap['ranked_groups']}/{snap['expected']} 组，正涨幅前两席　<strong>"
            + ranked(snap["leaders"])
            + "</strong></p>"
        )
        lines = []
        for r in sorted(snap["rows"], key=lambda x: -x["change_pct"]):
            delta = r.get("changes", {})
            label = "概念成分" if r["kind"] == "previous_session_full_concept" else "事前点名样本"
            if not r["prices_complete"]:
                label += " · 缺报价未排名"
            tags = (
                "、".join(
                    s["code"][:6] + (f" 第 {s['rank']}" if s["rank"] is not None else " 待核")
                    for s in r["memberships"]
                )
                or "—"
            )
            vol = (
                f"{r['amount_yi']:.2f} 亿 <small>覆盖 {r['amount_valid']} 只</small>"
                if r["amount_yi"] is not None
                else "待核"
            )
            counts = []
            for size in ("10", "20"):
                width = r["boards"].get(size)
                metric = f"{width['count']}/{width['verified']}" if width else "待核"
                if size in delta:
                    metric += (
                        f"<small>新增 {len(delta[size]['added'])}　退出 {len(delta[size]['removed'])}</small>"
                    )
                counts.append(metric)
            if "amount_pct" in delta:
                vol += f"<small>较前窗 {percent(delta['amount_pct'])}</small>"
            breadth = f"{r['up']}/{r['valid']}/{r['expected']}"
            if "up_delta" in delta:
                breadth += f"<small>较前次 {delta['up_delta']:+} 家</small>"
            lines.append(
                tr(
                    esc(r["name"]) + "<small>" + label + "</small>",
                    percent(r["change_pct"]),
                    breadth,
                    vol,
                    *counts,
                    esc(tags),
                )
            )
        out += (
            "<details><summary>展开各组量能、涨停扩散和断板股身位</summary>"
            + (
                f"<small>对照 {snap['comparison']['slot']}。新增与退出按两次涨停价名单比较，不能证明封单。缺少可比样本时不显示变化。</small>"
                if "comparison" in snap
                else "<small>相邻变化未计算。</small>"
            )
            + table(
                [
                    "事前题材",
                    "涨幅中位数",
                    "涨 / 有效 / 名单",
                    "邻窗新增成交额",
                    "10cm 涨停 / 核实",
                    "20cm 涨停 / 核实",
                    "组内涨幅排名",
                ],
                lines,
            )
            + "</details>"
        )
    if supplement := part.get("supplemental_groups"):
        out += f"<h3>盘中补核 · {esc(supplement['slot'])} 前夜点名样本</h3>"
        out += (
            f"<p>盘前未冻结名单，盘中按前夜分组原序核对，去重后 {supplement['unique_members']} 只。"
            "只取能唯一识别的连板梯队、首板与领涨行。数据仅代表已报价的点名股票，不排名，不判定共振。</p>"
        )
        out += table(
            ["复盘分组", "有效报价 / 识别数", "上涨家数", "涨幅中位数"],
            [
                tr(
                    esc(row["name"]),
                    f"{row['price_valid']}/{row['expected']}",
                    num(row["up"]),
                    percent(row["median_pct"]),
                )
                for row in supplement["rows"]
            ],
        )
    if part.get("rankings"):
        out += "<h3>盘后独立涨幅榜</h3>"
        for k, label in (("sector_industry", "行业"), ("sector_concept", "概念")):
            data = part["rankings"].get(k)
            if data:
                out += f"<p>{label}前两席　{ranked(data['leaders'])}<small>榜内涨幅超过 3%　{ranked(data['above_three'])}</small></p>"
            else:
                out += f"<p>{label}榜待核</p>"
    return out


def render(r):
    cards = "".join(f"<div>{label}<b>{value}</b></div>" for label, value in stats(r))
    gaps = "".join("<li>" + esc(t) + "</li>" for t in r["gaps"])
    notes = (
        '<details class="notes"><summary>有 '
        + str(len(r["gaps"]))
        + " 项待核，缺失未计作零</summary><ul>"
        + gaps
        + "</ul></details>"
        if gaps
        else ""
    )
    new = ""
    if r["mode"] == "live":
        source = "自动复核" if r["input_by"] == "launchd" else "手工观察"
        new = (
            f"<p>{source}　{esc(r['started_at'][11:19])} 至 {esc(r['finished_at'][11:19])}</p>"
            + "<p>最近五分钟　"
            + esc(live_text(r))
            + "</p>"
        )
        count = sum(
            bool(item.get("path", {}).get("opening_auction")) for item in r["stocks"].get("items", [])
        )
        if count:
            new += f'<p class="meta">{count} 只已单独核对 09:30 开盘成交。竞价量额计入均价一次，越线从 09:31 起看。</p>'
        backup = [
            esc(i["name"]) for i in r["stocks"].get("items", []) if i.get("path", {}).get("fallback_reason")
        ]
        if backup:
            new += f'<p class="meta">{"、".join(backup)}的 09:30 记录含多个成交价，已用备源核对完整分钟，未另加竞价量额。</p>'
    intro = "　·　".join([r["date"], r["cutoff"], MODE[r["mode"]], STATUS[r["status"]]])
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{intro} · 断板与指数</title>
<style>{STYLE}</style></head><body><main><header><div class="meta">鞠磊 0812　／　笔记 #1507　／　{intro}</div>
<h1>断板次日的分时路径与指数修复</h1>
<p>[事实] {r["lead"]} 连板　→　{r["prior"]} 收盘断板　→　{r["date"]} 截至 {r["cutoff"]} 的观察</p>
<div class="stats">{cards}</div>{new}{notes}</header>
<h2>断板次日 · 6% 分时路径</h2>
<p class="meta">仅统计已核样本。首破与再破看分钟最高价，回落看分钟收盘价。时间均为闭合时点。</p>
{stock_panel(r["stocks"], r["market"]["event_groups"])}
<h2>指数首小时与板块共振线索</h2>
<p class="meta">首次收复昨收用五分钟收盘从低于昨收到高于昨收近似。前排取此前最近的指定题材样本，按涨幅中位数排列，保留并列。组间有重叠。</p>
{indices_panel(r["market"], r["cutoff"])}
<h2>核验范围</h2>
<p>主板非 ST，至少两连板，断板日涨幅不超过 6%，含跌停。次日首次严格超过 6%，后续分钟收回到 6% 或以下，再看更晚分钟能否超过 6%。仅记录第一次路径。</p>
<p>量能依次比较首次越线量与上一相邻分钟、回落段均量与首次量、再次越线量与回落均量。均价按当日累计成交额除以成交股数，回落阶段逐分钟核对收盘位置。</p>
<p>[判断] 龙头身份及主线持续性仍需人工核实。样本排名不能代表全市场概念涨幅榜。</p>
<footer>来源　日历和盘后归档、同日分钟线、东方财富指数五分钟线、事前题材快照。<a href="report.json">查看本地数据与校验摘要</a></footer>
</main></body></html>"""
