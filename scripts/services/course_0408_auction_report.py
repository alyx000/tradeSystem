"""弱转强监控的本地证据页。回放与实采各有独立列和分母。"""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from services.board_break_intraday import store
from services.course_0408_auction import DIRECTORY, require
from services.course_0408_observe import SLOTS
from services.course_0408_report import (
    LABELS,
    STYLE,
    card,
    e,
    fold,
    identity,
    note,
    table,
)
from services.volume_record.service import atomic_write

LABEL = {"replay": "历史回放", "prepare": "事前名单", "morning": "早盘复核", "close": "盘后核验"}
EXTRA = """
header p{color:#c6e9e3}.stats b{font-size:25px}.bars{min-width:660px;font-size:14px;display:grid;grid-template-columns:1.4fr 1fr 1.6fr 1.6fr}
.bars>div{padding:9px 12px;border-bottom:1px solid #dfe9ec}
.bars>div:nth-child(-n+4){background:#edf3f4;color:#264d5e;font-weight:600}
.bars>div:nth-child(4n+1){font-weight:600}
.meter{display:flex;align-items:center;gap:10px}.meter span:first-child{min-width:51px}
.rail{position:relative;width:85px;height:6px;border-radius:5px;background:#e1ebed;overflow:hidden}
.rail b{display:block;height:100%;background:#008a7c}.off .rail b{background:#8199a4}
header a{color:#ddf9f3}small{line-height:1.4}.panels a{padding:14px 0;display:block;font-weight:600;text-decoration:none}
.panels a:hover{text-decoration:underline}.panels a~a{border-top:1px solid #e1ebed}
.panels span{display:block;font-weight:400;color:#415f6b}.panels .sub{margin:5px 0 10px}
.summary-link{float:right;font-size:14px}tr[hidden]{display:none}
@media(max-width:600px){.stats b{font-size:20px}.stats span{font-size:12px}}
"""
SCRIPT = """
document.querySelectorAll('.search').forEach(el=>el.addEventListener('input',()=>{
 const key=el.value.trim().toLowerCase();
 for(const tr of el.nextElementSibling.querySelectorAll('tbody tr'))tr.hidden=!tr.textContent.toLowerCase().includes(key);
}));
function jump(){const p=document.getElementById(location.hash.slice(1));if(p&&p.tagName==='DETAILS')p.open=true}
window.addEventListener('hashchange',jump);jump();
"""


def start(title):
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{e(title)}</title><style>{STYLE}{EXTRA}</style></head><body><main>"
    )


def end():
    return (
        "<footer>鞠磊 0408 · 老师笔记 #1505 · 本地研究 · 未触发推送、关注池或计划变更</footer>"
        f"</main><script>{SCRIPT}</script></body></html>"
    )


def pair(rows, field):
    values = [r["prices"][field] for r in rows if r["prices"][field] is not None]
    return sum(values), len(values)


def ratio(a, b):
    return f"{a}/{b}" if b else "未核"


def summary(batches, stage):
    if stage == "prepare":
        p = batches[0]
        ready = sum(
            len(r.get("benchmark", {})) == 5 and r["benchmark"].keys() == r["prior_opens"].keys()
            for r in p["candidates"]
        )
        return {
            "status": "partial"
            if p["status"] == "complete" and ready < len(p["candidates"])
            else p["status"],
            "selection_status": p["status"],
            "date": p["trade_date"],
            "prior": p["previous"],
            "count": len(p["candidates"]),
            "benchmark_five": ready,
        }
    rows = [r for b in batches for r in b["rows"]]
    available = [b for b in batches if b["packet"]]
    known = [r for r in rows if r["live"]["listed"] is not None]
    status = (
        "source_failed"
        if not available
        else "partial"
        if any(b["status"] != "complete" for b in batches)
        else "complete"
    )
    return {
        "status": status,
        "date": batches[-1]["trade_date"],
        "days": len(batches),
        "available_days": len(available),
        "count": len(rows) if available else None,
        "registered": sum(r["live"]["listed"] is True for r in known)
        if known or (available and not rows)
        else None,
        "roster_known": len(known),
        "live_four": sum(len(r["live"]["slots"]) == 4 for r in rows),
        "restored_four": sum(len((r["auction"] or {}).get("checkpoints", {})) == 4 for r in rows),
        "ten_minutes": sum((r["auction"] or {}).get("minute_count") == 10 for r in rows),
        "trade": sum(r["trade"] is not None for r in rows),
        "cross_checked": sum(bool((r["trade"] or {}).get("cross_checked")) for r in rows),
        "early_verified": sum(
            bool((r.get("evidence") or {}).get("early_print") and r["trade"]) for r in rows
        ),
        "terminal_blocked": sum(bool((r.get("evidence") or {}).get("terminal_block")) for r in rows),
        "minute_conflicts": sum(bool(r["intraday"].get("conflicts")) for r in rows),
        "five": sum(r["ratios"]["vs_five"] is not None for r in rows),
        "price_0935": sum(r["intraday"]["price_0935"] is not None for r in rows),
        "price_0940": sum(r["intraday"]["price_0940"] is not None for r in rows),
        "closing": pair(rows, "close_above_open")[1],
        "peer_known": sum(r["peer"]["synchronous"] is not None for r in rows),
    }


def _metric(a, b, off=False):
    bar = f'<span class="rail"><b style="width:{100 * a / b:.2f}%"></b></span>' if b else ""
    return f'<div class="meter{" off" if off else ""}"><span>{ratio(a, b)}</span>{bar}</div>'


def compare(rows, stage):
    key = "reconstructed" if stage == "replay" else "recorded"
    tests = [
        ("假阴且无缺口", lambda r: r["preferred"]),
        ("三点价格递增", lambda r: r[key]["rising"]),
        ("未匹配量向买方变化", lambda r: r[key]["improving"]),
        ("竞价量超前五日均量", lambda r: r["ratios"]["above_mean"]),
        ("高于参考昨收开盘", lambda r: r["prices"]["open_above_previous"]),
        ("开盘修复昨日阴线实体", lambda r: r["prices"]["body_repaired"]),
        ("同题材核心同步上涨", lambda r: r["peer"]["synchronous"]),
        ("两次均高于开盘价", lambda r: r["prices"]["continued"]),
    ]
    chunks = [
        (
            '<div class="scroll" tabindex="0"><div class="bars"><div>条件</div><div>出现 / 可核</div>'
            "<div>09:40 高于开盘</div><div>收盘高于开盘</div>"
        )
    ]
    for label, test in tests:
        yes = [r for r in rows if test(r) is True]
        no = [r for r in rows if test(r) is False]
        chunks.append(f"<div>{label}</div><div>{ratio(len(yes), len(yes) + len(no))}</div>")
        for field in ("over_0940", "close_above_open"):
            if (label == "两次均高于开盘价" and field == "over_0940") or (
                stage == "morning" and field == "close_above_open"
            ):
                chunks.append("<div>—</div>")
            else:
                chunks.append(
                    "<div>" + _metric(*pair(yes, field)) + _metric(*pair(no, field), off=True) + "</div>"
                )
    chunks.append("</div></div>")
    return "".join(chunks)


def _point(slot):
    if not slot:
        return None
    return f"{slot['time']}　{slot['price']} / {slot['matched']} / {slot['unmatched']:+}"


def details(batch, stage):
    if not batch["packet"]:
        return note("、".join(batch["gaps"]), True)
    p = batch["packet"]
    rows = batch["rows"]
    parts = [
        (
            f"<p>信号日 {e(p['previous'])}　分歧可判定 {p['evaluated']}/{p['expected']} 只。"
            f"本批记录于 {e(batch['recorded_at'][:19].replace('T', ' '))}。</p>"
        )
    ]
    if not rows:
        return parts[0] + note("可判定范围内没有放量分歧样本。")
    parts.append(
        table(
            "股票|原名单|原实采齐几槽|开盘|开盘 %|09:32|09:35|09:40|收盘|收盘相对开盘 %|核心同涨",
            [
                (
                    identity(r),
                    r["live"]["listed"],
                    len(r["live"]["slots"]) if r["live"]["listed"] is not None else None,
                    r["opening"],
                    round((r["opening"] / r["reference"] - 1) * 100, 3)
                    if r["opening"] and r.get("reference")
                    else None,
                    r["live"]["price_0932"],
                    r["intraday"]["price_0935"],
                    r["intraday"]["price_0940"],
                    r["close"],
                    r["prices"]["closing_return"],
                    r["peer"]["synchronous"],
                )
                for r in rows
            ],
        )
    )
    for title, src in (("原四槽实采", "live"), ("按日序列重建", "auction")):
        if stage == "morning" and src == "auction":
            continue

        def line(r, src=src):
            slots = r["live"]["slots"] if src == "live" else (r["auction"] or {}).get("checkpoints", {})
            v = r["recorded" if src == "live" else "reconstructed"]
            return (identity(r), *(_point(slots.get(k)) for k in SLOTS), v["rising"], v["net_delta"])

        parts.append(
            fold(
                title + " · 时间、价格、匹配手数、带方向未匹配手数",
                table("股票|09:15|09:20|09:21|09:24|三点递增|净买量变化（手）", [line(r) for r in rows]),
            )
        )
    parts.append(
        fold(
            "09:25 成交与量能对照",
            table(
                "股票|09:32 原终值|核价|手数|双源量额|量（股）|额（元）|占昨量 %|前五日可核|相对五日均量|09:42 分笔核对时间|按日序列取得时间",
                [
                    (
                        identity(r),
                        r["live"]["final_am"],
                        *(
                            (r["trade"] or {}).get(k)
                            for k in ("price", "lots", "cross_checked", "volume_shares", "amount_cny")
                        ),
                        r["ratios"]["vs_previous_pct"],
                        len(r["history"]),
                        r["ratios"]["vs_five"],
                        ((r.get("evidence") or {}).get("early_print") or {}).get("received_at"),
                        (r["auction"] or {}).get("received_at"),
                    )
                    for r in rows
                ],
            ),
        )
    )
    parts.append(
        fold(
            "逐股来源与缺口",
            table(
                "股票|同题材核心|补取分钟的取得时间|价格冲突时点|缺口",
                [
                    (
                        identity(r),
                        "、".join(r["peer"]["codes"]) or None,
                        (r["minute"] or {}).get("received_at"),
                        "、".join(r["intraday"].get("conflicts", [])) or "—",
                        "、".join(r["gaps"]) or "无",
                    )
                    for r in rows
                ],
            ),
        )
    )
    if batch.get("gaps"):
        parts.append(note("、".join(batch["gaps"]), True))
    return "".join(parts)


def html(batches, stage):
    sums = summary(batches, stage)
    latest = batches[-1]
    title = "弱转强竞价 · " + LABEL[stage]
    span = sums["date"] if len(batches) == 1 else batches[0]["trade_date"] + " 至 " + sums["date"]
    parts = [
        start(title),
        (
            '<header><a class="summary-link" href="../../../../index.html">监控首页</a>'
            f"<small>0408 · 放量分歧次日跟踪　/　{LABELS[sums['status']]}</small>"
            f"<h1>{title}</h1><p>{e(span)}　·　上海时间　·　仅本地</p></header>"
        ),
    ]
    if stage == "prepare":
        p = latest
        parts.append(
            note(
                f"{p['previous']} 盘后筛出 {sums['count']} 只，已核齐前五日竞价手数 {sums['benchmark_five']} 只。"
            )
        )
        parts.append(
            note("这是事前名单。是否进入当日正式采集、能否取得四槽报价，需要等到观察日核对回执。", True)
        )
        parts.append("<article><h2>待观察的放量分歧</h2>")
        parts.append(
            table(
                "股票|前日开盘|前日收盘|量 / 昨量|量 / 前五日均量|假阴无缺口|前五日竞价可核",
                [
                    (
                        identity(h),
                        h["open"],
                        h["close"],
                        h["ratio"],
                        h["vs_five"],
                        h["preferred"],
                        len(h.get("benchmark", {})),
                    )
                    for h in p["candidates"]
                ],
            )
        )
        parts.append(
            f'<p class="sub">信号日可判定 {p["evaluated"]}/{p["expected"]} 只。选样于 {e(p["prepared_at"])} 封存。'
            "前两日连续涨停，随后放量收阴且未收跌停。假阴与区间无缺口单列。</p>"
        )
        unknown = [f"{k} {n} 只" for k, n in p.get("unknown", {}).items() if n]
        if unknown:
            parts.append(note("未纳入判定的原因包括" + "、".join(unknown) + "。"))
        parts.append("</article>")
        return "".join(parts) + end()
    rows = [r for b in batches for r in b["rows"]]
    total = len(rows)
    unit = "个股日" if len(batches) > 1 else "只"
    retrospective = stage == "replay"
    first = "重建四个时点" if retrospective else "四槽实采"
    mode = "reconstructed" if retrospective else "recorded"
    rising = [r[mode]["rising"] for r in rows if r[mode]["rising"] is not None]
    parts.append(
        '<div class="stats">'
        + card("前日分歧样本", sums["count"], f"{unit} · 名单可核 {sums['available_days']}/{len(batches)} 日")
        + card(
            first,
            ratio(sums["restored_four" if retrospective else "live_four"], total),
            f"原四槽实采 {sums['live_four']} 个" if retrospective else "按各槽当时的回执",
        )
        + card("09:25 成交可核价", ratio(sums["trade"], total), f"双源校验量额 {sums['cross_checked']} 个")
        + card("竞价三点递增", ratio(sum(rising), len(rising)), "09:20 · 09:21 · 09:24")
        + "</div>"
    )
    if retrospective:
        parts.append(
            note(
                "历史回放采用事后查询的逐次竞价数据，取每个目标分钟第 15 秒前（含）最后一次报价。原四槽实采只计当时收到并验过时点的记录。",
                True,
            )
        )
    else:
        parts.append(note("只用当时收到的虚拟报价判断递增。缺少竞价记录时保留未知，盘后信息不回填到实采列。"))
    if not rows:
        parts.extend(note("、".join(b["gaps"]) or "已核样本内无候选", True) for b in batches)
        return "".join(parts) + end()
    if len(batches) > 1:
        largest = max(batches, key=lambda b: len(b["rows"]))
        n = len(largest["rows"])
        if n * 4 >= total:
            parts.append(
                note(
                    f"样本集中在 {largest['trade_date']}，当天占 {n}/{total}（{n / total:.1%}）。"
                    "下表按股日统计，单日行情对结果影响较大。",
                    True,
                )
            )
    parts.append(
        note(
            f"[事实] 09:35 可核 {sums['price_0935']} 个，09:40 可核 {sums['price_0940']} 个。"
            f"两个时点均高于开盘价的有 {ratio(*pair(rows, 'continued'))}。"
            f"前五日竞价手数可比 {sums['five']} 个，同题材核心联动可核 {sums['peer_known']} 个。"
            f"原竞价名单能核对 {sums['roster_known']} 个，其中入选 {ratio(sums['registered'], sums['roster_known'])}。"
        )
    )
    if sums["minute_conflicts"] or sums["terminal_blocked"]:
        parts.append(
            note(
                f"闭合分钟有 {sums['minute_conflicts']} 个样本价格冲突。"
                f"竞价终值有 {sums['terminal_blocked']} 个样本未通过核验。对应指标留空，逐日可查。",
                True,
            )
        )
    if stage != "morning":
        parts.append(
            '<article><h2>各条件与后续表现</h2><p class="sub">同一格内，绿色上条表示条件出现，灰色下条表示条件未出现。'
            "每项只用该条件与结果均可核验的样本。分数为其中高于开盘价的个数 / 可核个数。样本重叠，不相加。</p>"
        )
        parts.append(compare(rows, stage))
        parts.append(
            '<p class="sub">同一股票在不同信号日分别计数。最后一行已用到 09:40 价格，只比较后续收盘。分组为描述统计，未扣交易成本，不能推断因果或收益。</p></article>'
        )
    parts.append(
        '<article><h2>逐股监控</h2><p class="sub">按观察日期倒序和代码排列。成交手数与精确股数分开。缺少校验的数字标为未核。</p>'
    )
    items = []
    for b in reversed(batches):
        for r in b["rows"]:
            v = r[mode]
            items.append(
                (
                    b["trade_date"][5:],
                    identity(r),
                    r["preferred"],
                    v["rising"],
                    v["net_delta"],
                    r["ratios"]["vs_five"],
                    r["opening"],
                    r["prices"]["body_repaired"],
                    r["intraday"]["price_0935"],
                    r["intraday"]["price_0940"],
                    r["prices"]["continued"],
                    r["prices"]["closing_return"] if stage != "morning" else r["peer"]["synchronous"],
                )
            )
    parts.append(
        table(
            "观察日|股票|假阴无缺口|三点递增|净买变化（手）|竞价 / 前五日|开盘|修复实体|09:35|09:40|均高于开盘|"
            + ("收盘较开盘 %" if stage != "morning" else "核心同涨"),
            items,
        )
    )
    parts.append(
        "</article><article><h2>按日查证</h2><nav>"
        + "".join(f'<a href="#d{b["trade_date"]}">{b["trade_date"][5:]}</a>' for b in reversed(batches))
        + "</nav>"
    )
    for i, b in enumerate(reversed(batches)):
        n = len(b["rows"]) if b["packet"] else "未核"
        parts.append(
            f'<details id="d{b["trade_date"]}" {"open" if i == 0 else ""}><summary>{b["trade_date"]}　{n} · {LABELS[b["status"]]}</summary>{details(b, stage)}</details>'
        )
    parts.append("""</article><article><h2>证据与口径</h2>
<p>前一开放日以连续两板后的放量收阴为观察条件，保留假阴与区间无缺口标记。候选在收盘后形成。日内开盘及参考昨收优先取 09:32 实采，历史可对照观察日日线。价格冲突留缺。</p>
<p>三点递增要求 09:20、09:21、09:24 的虚拟价格严格上升。净买变化为 09:24 带方向的未匹配手数减去 09:20 同口径手数。买方为正，卖方为负。未匹配量不代表成交或资金净流入。</p>
<p>通达信按日查询 09:25 唯一成交，与独立开盘价核对。腾讯同日首条另核量额。无独立量额时只用核价后的原始手数。竞价量分别对比昨日全日成交手数和前五个开放日 09:25 平均手数，缺日不移窗。</p>
<p>开盘达到前一日阴线的开盘价视为修复实体，参考昨收不连续则留缺。同题材核心按前夜有据的细题材、当日事前核心名单，核对双方 09:32 是否均高于各自昨收。没有可核核心不计入分母。</p>
<p>优先复用已核断板分钟。缺项另查 09:31 至 09:40 十根未复权分钟，保留实际取得时间。09:42 缺成交时另核当日分笔，须与同一连接的当日分钟、独立开盘价和腾讯同日量额相符。收盘较开盘为当日收盘与开盘价的相对变动。盘后取得的结果无法证明早盘已经收到。</p></article>""")
    return "".join(parts) + end()


def portal(folder):
    """各入口按观察日排列，只链接完整发布的批次。"""
    with store.lock(folder, "portal"):
        parts = [
            start("0408 弱转强竞价监控"),
            '<header><small>课程研究 / 0408</small><h1>弱转强竞价监控</h1><p>上海时间 · 本地归档</p></header><article class="panels">',
        ]
        for mode in ("prepare", "morning", "close", "replay"):
            paths = sorted(
                (folder / "views" / mode).glob("*/*/index.html"),
                key=lambda p: (p.parent.parent.name, p.stat().st_mtime_ns),
                reverse=True,
            )
            if not paths:
                if mode in ("morning", "close"):
                    parts.append(f'<p class="sub">{LABEL[mode]}　·　尚无正式回执</p>')
                continue
            path = paths[0]
            manifest = json.loads(path.with_name("manifest.json").read_text())
            require(store.sha(path.read_bytes()) == manifest["index.html"], "页面校验失败")
            record = path.with_name("report.json").read_bytes()
            require(store.sha(record) == manifest["report.json"], "报告校验失败")
            obj = json.loads(record)
            s = obj["summary"]
            require(obj["stage"] == mode and s["date"] == path.parent.parent.name, "报告日期或类型不符")
            size = s["count"]
            if mode == "prepare":
                names = [r["name"] for r in obj["sessions"][0]["candidates"]]
                detail = f"{size} 只候选，前五日竞价基准齐全 {s['benchmark_five']} 只。" + "、".join(
                    names[:12]
                )
                if len(names) > 12:
                    detail += "等"
            elif not size:
                detail = "可判定范围内无候选" if size == 0 else "未取得可核名单"
            elif mode == "replay":
                detail = f"{s['days']} 个开放日 · {size} 个股日 · 重建四个时点 {s['restored_four']} 个 · 09:25 成交核价 {s['trade']} 个"
            else:
                detail = f"{size} 只跟踪 · 原四槽实采 {s['live_four']} 只 · 09:25 成交核价 {s['trade']} 只 · 09:40 价格可核 {s['price_0940']} 只"
            parts.append(
                f'<a href="{e(path.relative_to(folder).as_posix())}">{LABEL[mode]}　·　{e(s["date"])}　·　{LABELS[s["status"]]}　›<span>{e(detail)}</span></a>'
            )
        parts.append(
            "</article>"
            + note("按观察日展示最近一份归档。事前名单与实际收到的竞价数据分开，历史补取仅用于回放。")
            + end()
        )
        atomic_write(folder / "index.html", "".join(parts))


def save(root, batches, stage, actor):
    require(actor in {"USER", "launchd"}, "请注明实际请求者")
    page = html(batches, stage).encode()
    json_bytes = store.encode(
        {"input_by": actor, "stage": stage, "summary": summary(batches, stage), "sessions": batches}
    )
    manifest = {"index.html": store.sha(page), "report.json": store.sha(json_bytes)}
    folder = Path(root) / DIRECTORY
    parent = folder / "views" / stage / batches[-1]["trade_date"]
    batch = store.sha(store.encode(manifest))[:16]
    final = parent / batch
    with store.lock(parent, batch):
        if not final.exists():
            with TemporaryDirectory(dir=parent, prefix=".tmp-") as tmp:
                for name, body in (
                    ("report.json", json_bytes),
                    ("index.html", page),
                    ("manifest.json", store.encode(manifest)),
                ):
                    (Path(tmp) / name).write_bytes(body)
                os.rename(tmp, final)
        require(
            json.loads((final / "manifest.json").read_text()) == manifest
            and all(store.sha((final / k).read_bytes()) == v for k, v in manifest.items()),
            "报告校验冲突，保留原件",
        )
    portal(folder)
    return final / "index.html"
