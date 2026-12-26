"""0408 离线可展开证据页。所有来自归档的字串都按纯文本渲染。"""

import json
import os
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory

from services.board_break_intraday.store import encode, lock, sha
from services.course_0408 import require

LABELS = {"source_failed": "来源失败", "partial": "部分覆盖", "complete": "核验完成"}
STYLE = """
*{box-sizing:border-box}html{scroll-padding-top:18px}body{margin:0;background:#f1f5f6;color:#1c3441;font:15px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1220px;margin:auto;padding:28px 24px 64px}
header{padding:26px 30px;background:#123444;color:white;border-radius:16px}
header small{color:#aadbd3;letter-spacing:.04em}header p{color:#d7eceb}time{white-space:nowrap}
h1,h2,h3,p{margin:0}h1{font-size:clamp(22px,3vw,32px);margin:7px 0}h2{font-size:20px}h3{font-size:16px;margin:12px 0 6px}
p{margin:5px 0}article,section{padding:22px 24px;margin-top:16px;background:white;border:1px solid #dce6e9;border-radius:14px}
nav{display:flex;flex-wrap:wrap;gap:8px;margin:13px 0}a{color:#086b64}nav a{font-size:14px;background:#e4f1ee;color:#065c58;text-decoration:none;padding:5px 13px;border-radius:7px;font-weight:600}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-top:16px}
.stats div{border-radius:12px;border:1px solid #d5e2e5;background:white;padding:15px 18px}
.stats b{display:block;font-size:26px;color:#086b64;line-height:1.4}
small,.sub,.stats span{font-size:13px;color:#506774}.note{padding:10px 14px;background:#eff7f5;color:#135449;border-left:3px solid #159b8b;border-radius:5px;margin:10px 0}
.warn{color:#894818;background:#fcf3e6;border-color:#d28c3c}
details{margin-top:10px;border-top:1px solid #dce7e9}summary{cursor:pointer;color:#16625c;font-weight:600;padding:10px 0 0}
.scroll{overflow:auto;border:1px solid #dfe8eb;border-radius:9px;margin:12px 0;max-height:580px}
table{border-spacing:0;min-width:100%;font-size:14px;text-align:right;white-space:nowrap}
th,td{padding:9px 12px;border-bottom:1px solid #e8edef}th{position:sticky;top:0;background:#edf3f4;color:#345665;font-size:13px;z-index:1}th:first-child,td:first-child{text-align:left;font-weight:600}
tr:last-child td{border:0}tbody tr:hover td{background:#f1f8f6}.search{width:min(350px,100%);font:inherit;border:1px solid #b9ced3;border-radius:7px;color:#154653;padding:6px 12px}
footer{color:#4d6774;margin:24px 4px;font-size:13px}li{margin-bottom:5px}.wrap{overflow-wrap:anywhere}
@media(max-width:740px){main{padding:10px 9px 32px}article,section,header{padding:15px 13px}th,td{padding:7px 9px}.stats{gap:8px;grid-template-columns:repeat(2,1fr)}.stats div{padding:12px 10px}.stats b{font-size:23px}h2{font-size:18px}}
@media(max-width:480px){header small{letter-spacing:0;font-size:12px}header p{font-size:13px}h1 time{display:block;font-size:18px;color:#bcdfdc}.scroll{max-height:65vh}}
@media print{.scroll{max-height:none;overflow:visible}table{font-size:10px;white-space:normal}th,td{padding:4px}tr{break-inside:avoid}nav,.search{display:none}}
"""


def fmt(v):
    if v is None:
        return "未核"
    if type(v) is bool:
        return "是" if v else "否"
    return str(v)


def e(value):
    return escape(fmt(value))


def table(head, rows):
    header = "".join(f"<th>{e(k)}</th>" for k in head.split("|"))
    tr = "".join("<tr>" + "".join(f"<td>{e(v)}</td>" for v in r) + "</tr>" for r in rows)
    if not tr:
        return ""
    search = (
        '<input class="search" type="search" aria-label="筛选表格" placeholder="输入代码、名称或行业筛选本表">'
        if len(rows) > 12
        else ""
    )
    return f'{search}<div class="scroll" tabindex="0"><table><thead><tr>{header}</tr></thead><tbody>{tr}</tbody></table></div>'


def fold(label, body):
    return f"<details><summary>{e(label)}</summary>{body}</details>"


def note(text, warn=False):
    cls = "note warn" if warn else "note"
    return f'<p class="{cls}">{e(text)}</p>'


def identity(item):
    return f"{item['name']}  {item['code']}"


def hit_text(group, criterion=lambda _: True):
    if not group or group["status"] == "source_failed":
        return None
    return sum(criterion(h) for h in group["hits"])


def card(name, val, detail):
    return f"<div><span>{e(name)}</span><b>{e(val)}</b><small>{e(detail)}</small></div>"


def cards(close):
    if not close or not close.get("volume"):
        return ""
    main = close["mainline"]
    top = main["top"]
    return (
        '<div class="stats">'
        + "".join(
            (
                card(
                    "放量分歧 · 待次日核",
                    hit_text(close["weak"]),
                    "假阴且无缺口 " + fmt(hit_text(close["weak"], lambda h: h["preferred"])),
                ),
                card(
                    "5/13 金叉并放量",
                    hit_text(close["volume"]),
                    "主线交集 " + fmt(hit_text(close["volume"], lambda h: h["mainline"] is True))
                    if main["sectors"] is not None
                    else "主线待核",
                ),
                card(
                    "前 30 最高行业家数",
                    f"{top['highest']} / 30" if top and top["highest"] else None,
                    "、".join(k for k, n in top["industry"].items() if n == top["highest"])
                    if top
                    else "行业待核",
                ),
                card(
                    "串阳后首阴",
                    hit_text(close["string"]),
                    "量超段内最大 " + fmt(hit_text(close["string"], lambda h: h["over_max"])),
                ),
            )
        )
        + "</div>"
    )


def highlights(close):
    if not close or not close.get("weak"):
        return ""

    def names(group, test):
        stocks = [s["name"] for s in group["hits"] if test(s)]
        if not stocks:
            return "已核样本未见" if group["evaluated"] else "未核"
        return "、".join(stocks[:6]) + (f"等 {len(stocks)} 只" if len(stocks) > 6 else "")

    lines = [
        ("放量分歧中假阴且无缺口", names(close["weak"], lambda s: s["preferred"])),
        (
            "主线金叉且量达 5 日均量的 1.5 倍",
            names(close["volume"], lambda s: s["mainline"] and s["strong"])
            if close["mainline"]["sectors"] is not None
            else "主线待核",
        ),
        ("首阴量超整段阳线最大量", names(close["string"], lambda s: s["over_max"])),
    ]
    return (
        '<div class="note">'
        + "".join(f"<p><b>{label}</b>　{e(value)}</p>" for label, value in lines)
        + "</div>"
    )


def group_info(title, group):
    text = f"{LABELS[group['status']]} · 可判定 {group['evaluated']} / {group['expected']}"
    return f"<h3>{e(title)}　<small>{e(text)}</small></h3>"


def mainline(main):
    top = main["top"]
    sectors = "、".join(main["sectors"] or []) or "未指定"
    concepts = "、".join(main["concepts"] or []) or "未指定"
    info = f"<h3>主线强度　<small>{LABELS[main['status']]}</small></h3>"
    info += f"<p>[判断] 同日归档行业为 {e(sectors)}，概念为 {e(concepts)}。</p>"
    if top:
        info += "<p>[事实] 成交额前 30 名中，已分类 " + str(top["classified"]) + " 只。"
        info += e("　".join(f"{k} {v}" for k, v in top["industry"].items())) + "</p>"
    else:
        info += note("前 30 排名或金额未核验。", True)
    if main["themes"]:
        rows = [
            (
                t["name"],
                t["top_count"],
                len(t["limits"]) if t["limits"] or not t["uncertain"] else None,
                t["at_least_ten"],
                t["over_ten"],
                t["n10"],
                t["n20"],
                t["mixed"],
                len(t["capacity"]) if t["limits"] or not t["uncertain"] else None,
                "、".join(t["uncertain"]) or "无",
            )
            for t in main["themes"]
        ]
        info += table("题材|前30中家数|已核涨停|≥10家|>10家|约10%|约20%|两类齐|超20亿|冲突待核", rows)
        info += '<p class="sub">前 30 中至少 22 只才超过 70%。题材重叠，不相加。涨停数按同日涨停名单和收盘涨停价交集，有冲突时仅为可核下限。</p>'
        info += fold(
            "查看涨停及成交容量对应代码",
            "".join(
                f'<p class="wrap"><b>{e(t["name"])}</b>　{e("、".join(t["limits"]) or "未见已核涨停")}。成交额超 20 亿　{e("、".join(t["capacity"]) or "未见")}</p>'
                for t in main["themes"]
            ),
        )
    return info


def closing(close):
    if not close or "weak" not in close:
        return note("；".join(close["gaps"]) if close else "仅核对早盘，未读取当日收盘。", True)
    weak, vol, string, expansion = (close[x] for x in ("weak", "volume", "string", "reexpand"))
    content = [group_info("放量分歧 · 下一开放日观察名单", weak)]
    content.append(
        '<p class="sub">连续两日涨停后放量收阴，未收跌停。下表是竞价前的形态，尚未确认弱转强。按代码排列。</p>'
    )
    content.append(
        table(
            "名称与代码|行业|主线|涨跌幅 %|前日一字|量 / 昨量|量 / 前五日均量|假阴|无缺口",
            [
                (
                    identity(x),
                    x["industry"],
                    x["mainline"],
                    x["change"],
                    x["one_word"],
                    x["ratio"],
                    x["vs_five"],
                    x["false_yin"],
                    x["no_gap"],
                )
                for x in weak["hits"]
            ],
        )
    )
    content.append(group_info("5/13 金叉并放量", vol))
    content.append(
        f"<p>成交量达到 5 日均量的 1.5 倍　{e(hit_text(vol, lambda h: h['strong']))}　"
        f"仅量能符合但连续性未通过　{len(vol['unconfirmed'])}（不计入）</p>"
    )

    def vol_table(rows):
        return table(
            "名称与代码|行业|主线|趋势|当日 / 5日量|5日均量|13日均量|达到1.5倍",
            [
                (
                    identity(x),
                    x["industry"],
                    x["mainline"],
                    x["trend"],
                    x["ratio"],
                    x["vma5"],
                    x["vma13"],
                    x["strong"],
                )
                for x in rows
            ],
        )

    matched = [x for x in vol["hits"] if x["mainline"] is True]
    content.append(vol_table(matched))
    if vol["hits"]:
        content.append(fold("全部金叉样本（含上表主线交集）", vol_table(vol["hits"])))
    content.append(group_info("金叉后缩量阴线、再放量收阳", expansion))
    if expansion["hits"]:
        content.append(
            table(
                "名称与代码|行业|主线|金叉日|金叉日趋势|今日量 / 较高均量",
                [
                    (
                        identity(x),
                        x["industry"],
                        x["mainline"],
                        x["start"],
                        x["trend"],
                        x["ratio"],
                    )
                    for x in expansion["hits"]
                ],
            )
        )
    else:
        content.append(
            '<p class="sub">已判定样本中未见符合三日条件的个股。</p>'
            if expansion["evaluated"]
            else note("资料不足，未判定。", True)
        )
    content.append(group_info("串阳首阴 · 保留缩量对照", string))
    pending = hit_text(
        string,
        lambda x: (
            x["over_max"]
            and x["trend"] in ("多头", None)
            and x["mainline"] is not False
            and (x["trend"] is None or x["mainline"] is None)
        ),
    )
    content.append(
        f"<p>量超昨阳　{e(hit_text(string, lambda x: x['over_last']))}　"
        f"量超段内最大　{e(hit_text(string, lambda x: x['over_max']))}　"
        f"其中主线且前日多头　{e(hit_text(string, lambda x: x['over_max'] and x['trend'] == '多头' and x['mainline'] is True))}　"
        f"叠加条件待核　{e(pending)}</p>"
    )
    content.append(
        table(
            "名称与代码|行业|主线|前日趋势|阳线数|段内最大涨幅 %|量 / 昨阳|量 / 段内最大|超全段",
            [
                (
                    identity(x),
                    x["industry"],
                    x["mainline"],
                    x["trend"],
                    x["length"],
                    x["max_pct"],
                    x["vs_last"],
                    x["vs_max"],
                    x["over_max"],
                )
                for x in string["hits"]
            ],
        )
    )
    content.append(mainline(close["mainline"]))
    reasons = [f"<p>{e(gap)}</p>" for gap in close["gaps"]]
    for label, group in [
        ("分歧", weak),
        ("均量线", vol),
        ("再放量", expansion),
        ("串阳", string),
    ]:
        reasons.extend(
            f"<p>{label} · {e(reason)}　{len(codes)} 只</p>" for reason, codes in group["unknown"].items()
        )
    if reasons:
        content.append(fold("查看本日缺口与未判定原因", "".join(reasons)))
    return "".join(content)


def above_open(rows):
    """每个时点只与同一股票的当日开盘价配对。"""

    def fraction(key):
        valid = [r for r in rows if r["open"] is not None and r[key] is not None]
        if not valid:
            return "未核"
        return f"{sum(r[key] > r['open'] for r in valid)}/{len(valid)}"

    return "，".join(
        f"{label} 高于开盘价 {fraction(key)}"
        for key, label in (("price_0935", "09:35"), ("price_0940", "09:40"))
    )


def review(panel, morning=False):
    weak = panel["weak"]
    body = f"<h3>{e(panel['previous'])} 分歧名单 · 次日实采复核</h3>"
    if weak:
        c = weak["coverage"]
        body += f"<p>前一日 {c['expected']} 只，竞价四槽齐全 {c['four']} 只，可核开盘 {c['open']} 只。</p>"
        if weak["rows"]:
            body += note(above_open(weak["rows"]) + "。分母只计当时价格和开盘价均可核的股票。")
            if not c["rising_known"]:
                body += note("没有样本可核对竞价是否连续抬升。开盘后的价格变化不能代替竞价证据。", True)

        def slot(x, k):
            v = x["slots"].get(k)
            return f"{v['price']} / {v['unmatched']:+}" if v else "—"

        body += table(
            "名称与代码|开盘价|开盘 %|09:32|09:35|09:40|入竞价名单|09:15|09:20|09:21|09:24|三点递增|早盘取得终值"
            + ("" if morning else "|盘后取得终值"),
            [
                (
                    identity(x),
                    x["open"],
                    x["open_pct"],
                    x["price_0932"],
                    x["price_0935"],
                    x["price_0940"],
                    x["listed"],
                    *(slot(x, k) for k in ("09:15", "09:20", "09:21", "09:24")),
                    x["rising"],
                    x["final_am"],
                    *(() if morning else (x["final_pm"],)),
                )
                for x in weak["rows"]
            ],
        )
        body += '<p class="sub">开盘涨幅取 09:32 快照中的开盘价与参考昨收。09:32、09:35、09:40 分列当时价格。竞价槽为虚拟价格 / 未匹配手数，正为买方，负为卖方。横线表示缺采。三点递增要求 09:20、09:21、09:24 的价格严格递增。</p>'
        if weak["gaps"]:
            body += note("、".join(weak["gaps"]), True)
    else:
        body += note("前一开放日分歧样本未能核验。", True)
    if panel["parent_status"] != "complete":
        body += '<p class="sub">前一开放日覆盖不全，仅复核已明确的样本。</p>'
    for key, label in (("volume", "均量线金叉"), ("string", "串阳首阴")):
        rows = panel.get(key)
        if rows:
            valid = [x["result"] for x in rows if x["result"]]
            title = f"昨日{label} · 可核 {len(valid)}/{len(rows)}"
            if valid:
                title += f"，缩量阴线 {sum(v['shrink_yin'] for v in valid)}，收过前高 {sum(v['over_high'] for v in valid)}"
            body += fold(
                title,
                table(
                    "名称与代码|前日主线|收盘|量 / 昨量|缩量阴|收过前高|收破前低",
                    [
                        (
                            identity(x),
                            x["mainline"],
                            *(
                                (x["result"] or {}).get(k)
                                for k in (
                                    "close",
                                    "vol_ratio",
                                    "shrink_yin",
                                    "over_high",
                                    "under_low",
                                )
                            ),
                        )
                        for x in rows
                    ],
                ),
            )
    if panel.get("themes"):
        body += fold(
            "前日各题材已核涨停股 · 固定样本反馈",
            table(
                "题材|前日样本|今日可核|上涨|可核涨停价|其中收在涨停价",
                [
                    (
                        t["name"],
                        t["expected"],
                        t["evaluated"],
                        t["positive"],
                        t["verified"],
                        t["repeated"],
                    )
                    for t in panel["themes"]
                ],
            ),
        )
    return body


def string_history(items):
    """只在本段回放内连接首阴日与严格下一开放日，末日后续留空。"""
    hits, rows = [], []
    days = 0
    for i, s in enumerate(items):
        group = (s["close"] or {}).get("string")
        if not group or group["status"] == "source_failed":
            continue
        days += 1
        hits.extend(group["hits"])
        following = items[i + 1] if i + 1 < len(items) else None
        observation = "区间外" if not following else None
        paired = {}
        if following and following["review"]["previous"] == s["date"]:
            observation = following["date"]
            paired = {r["code"]: r["result"] for r in following["review"].get("string") or []}
        for h in group["hits"]:
            if not h["over_max"]:
                continue
            info = paired.get(h["code"]) or {}
            rows.append(
                (
                    s["date"],
                    identity(h),
                    h["length"],
                    h["vs_max"],
                    h["trend"],
                    h["industry"],
                    h["mainline"],
                    observation,
                    info.get("over_high"),
                    info.get("under_low"),
                )
            )
    if not days:
        return ""
    title = (
        f"串阳首阴 · {days} 日已核 {len(hits)} 个股日，量超昨阳 {sum(h['over_last'] for h in hits)}，"
        f"量超段内最大 {len(rows)}"
    )
    if not rows:
        return f'<p class="sub">{title}</p>'
    pending = sum(h["over_max"] and h["mainline"] is None for h in hits)
    return fold(
        title,
        f'<p class="sub">下表只列首阴成交量超过整段阳线最大量的股票。主线归属待核 {pending} 个股日。'
        "次日收盘与首阴日最高、最低价分别比较。末日的下一开放日不在本次区间内。</p>"
        + table(
            "首阴日|名称与代码|阳线数|量 / 段内最大|前日趋势|行业|主线|次日|收过前高|收破前低",
            sorted(rows, key=lambda r: r[0], reverse=True),
        ),
    )


def history(items):
    def fraction(group):
        if not group or group["status"] == "source_failed":
            return "未核"
        return f"{hit_text(group)} / {group['evaluated']}"

    rows = []
    for s in reversed(items):
        close = s["close"] or {}
        cov = (s["review"]["weak"] or {}).get("coverage", {})
        theme = (close.get("mainline") or {}).get("top") or {}
        rows.append(
            (
                s["date"],
                fraction(close.get("weak")),
                fraction(close.get("volume")),
                fraction(close.get("string")),
                hit_text(close.get("string"), lambda h: h["over_max"]),
                theme.get("highest"),
                *(
                    cov.get(k)
                    for k in (
                        "expected",
                        "listed",
                        "four",
                        "open",
                        "price_0935",
                        "price_0940",
                    )
                ),
                LABELS[s["status"]],
            )
        )
    return table(
        "日期|分歧 / 可核|金叉 / 可核|首阴 / 可核|量超段内最大|前30最高家数|昨分歧|入竞价|四槽齐|开盘可核|09:35|09:40|状态",
        rows,
    )


def html(result):
    sessions = result["sessions"]
    last = sessions[-1]
    label = "早盘复核" if result["morning"] else "盘后扫描"
    title = f"鞠磊 0408 · {label}"
    day = e(result["date"])
    scope = f"早盘记录截至 {e(result['as_of'][11:19])}" if result["morning"] else f"{len(sessions)} 个观察日"
    parts = [
        (
            '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title} {day}</title>'
            f"<style>{STYLE}</style></head><body><main><header><small>2023 年 4 月 8 日线下课　/　笔记 #1505　/　"
            f'{LABELS[result["status"]]}</small><h1>{title} <time datetime="{day}">{day}</time></h1>'
            f"<p>本地回放 · {scope} · 无推送</p></header>"
        ),
        cards(last["close"]),
        highlights(last["close"]),
    ]
    if result["status"] != "complete":
        parts.append(
            note(
                "部分资料未核全。数字只统计可判定样本，缺采和未入名单均不代表信号未出现。",
                True,
            )
        )
    if len(sessions) > 1:
        cov = [x["review"]["weak"]["coverage"] for x in sessions if x["review"]["weak"]]
        total = sum(x["expected"] for x in cov)
        parts.append("<article><h2>逐日回放</h2>")
        if total:
            known = sum(x["roster_known"] for x in cov)
            entered = sum(x["listed"] for x in cov if x["listed"] is not None)
            selected = f"名单可核 {known} 个，其中 {entered} 个入选" if known else "竞价名单全部待核"
            parts.append(
                note(
                    f"前日放量分歧共 {total} 个已核股日。{selected}。"
                    f"可核开盘价 {sum(x['open'] for x in cov)} 个，可核 09:35 价格 {sum(x['price_0935'] for x in cov)} 个，"
                    f"可核 09:40 价格 {sum(x['price_0940'] for x in cov)} 个。"
                )
            )
        counts = [s["close"]["volume"]["evaluated"] for s in sessions if (s["close"] or {}).get("volume")]
        if counts and min(counts) != max(counts):
            parts.append(
                f'<p class="sub">均量线每日可核 {min(counts)} 至 {max(counts)} 只。连续行情、复权因子或昨收未通过校验的样本已排除。覆盖变化时不要直接比较命中家数。</p>'
            )
        parts.append(string_history(sessions))
        parts.append(history(sessions))
        parts.append(
            '<p class="sub">左侧为当日盘后结果，右侧从“昨分歧”开始核对严格前一开放日的样本。缺口按日保留。</p></article>'
        )
    parts.append(
        "<nav>"
        + "".join(f'<a href="#d{x["date"]}">{x["date"][5:]}</a>' for x in reversed(sessions))
        + '<a href="#rules">口径与来源</a></nav>'
    )
    for i, s in enumerate(reversed(sessions)):
        body = (closing(s["close"]) if s["close"] else "") + review(s["review"], result["morning"])
        title = f"{s['date']}　{LABELS[s['status']]}"
        details = fold(title, body) if i else f"<h2>{e(title)}</h2>" + body
        parts.append(f'<article id="d{s["date"]}">{details}</article>')
    parts.append("""<article id="rules"><h2>口径与来源</h2>
<p>[事实] 按本地 SSE 开放日取沪深非 ST 有行情股票。日线来自同日宽幅震荡封存档，涨跌停价取同日堆量归档。核对同日题材快照、成交额前 30 与串阳报告。候选按代码列示，不作收益排序。</p>
<p>[判断] 连续两日收涨停，随后放量收阴且未跌停为分歧子集。收盘高于参考昨收为假阴，前后两日区间相交为无缺口。竞价抬升只是一种可观测现象，不能单独确认强于预期。</p>
<p>采用成交量，5 日均量从不高于到高于 13 日均量，且当日量超过两者。1.5 倍仅作分组。三日观察按金叉、次日缩量阴线、第三日放量超过昨日和两条均量线且收阳。趋势看复权收盘 MA5、MA10、MA20。连续性未通过的原始放量仅放在待核数量中。</p>
<p>串阳取至少 5 根连续阳线的完整段，无涨停，单日涨幅最大 7%，首阴分别对照昨量与段内最大量。行业沿用同日申万二级，概念只认有同日成分证据的分支。日内题材可交叉，同一方向按代码去重。</p>
<p>竞价只认分槽时内已收到的记录。终值按实际取得时段区分；盘后补档无法替代实时记录。09:32 核对全市场快照，09:35、09:40 只读原断板复核批次的最后闭合分钟。回放不代表当时已经提醒。</p>
</article><footer>研究用本地快照 · 不构成买卖建议　｜　同目录 report.json 保存逐股结果与缺口。</footer></main>
<script>
document.querySelectorAll('.search').forEach(box=>box.addEventListener('input',()=>{
 const key=box.value.trim().toLowerCase();
 box.nextElementSibling.querySelectorAll('tbody tr').forEach(row=>row.hidden=!row.textContent.toLowerCase().includes(key));
}));
function openDay(){const el=document.getElementById(location.hash.slice(1));if(el&&el.firstElementChild.tagName==='DETAILS')el.firstElementChild.open=true}
window.addEventListener('hashchange',openDay);openDay();
</script></body></html>""")
    return "".join(parts)


def save(result, folder, actor):
    """不可覆盖的同内容批次。先把两个文件准备好，再原子发布整个目录。"""
    require(actor == "USER", "本地保存必须明确请求者 USER")
    data = encode({"report": result, "input_by": actor})
    page = html(result).encode()
    mode = "morning" if result["morning"] else "close"
    parent = Path(folder) / "course-models/0408/replay" / result["date"]
    hashes = {"report.json": sha(data), "index.html": sha(page)}
    batch = f"{mode}-{len(result['sessions'])}d-{sha(encode(hashes))[:16]}"
    dest = parent / batch
    with lock(parent, batch):
        if not dest.exists():
            with TemporaryDirectory(dir=parent, prefix=".staging-") as tmp:
                for name, buf in [
                    ("report.json", data),
                    ("index.html", page),
                    ("manifest.json", encode(hashes)),
                ]:
                    (Path(tmp) / name).write_bytes(buf)
                os.rename(tmp, dest)
        require(
            json.loads((dest / "manifest.json").read_bytes()) == hashes
            and all(sha((dest / k).read_bytes()) == v for k, v in hashes.items()),
            "本地归档摘要冲突，保留原件",
        )
    return dest / "index.html"
