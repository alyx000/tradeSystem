"""四模式仪表板。按日期展示实采、回放、费用和未核项。"""

from services.course_0408_report import STYLE, card, e, fmt, fold, identity, note, table

from . import MODES, statistics
from .metrics import link

STATES = {
    "complete": "已核",
    "partial": "部分覆盖",
    "missing_data": "证据不足",
    "source_failed": "来源未核",
    "not_run": "未调用",
    "unconfirmed": "计费待核",
    "skipped": "跳过",
}
BASIS = {"core": "事前核心", "limit": "昨日涨停", "amount": "成交额对照"}


def pct(v):
    return f"{v:+.2f}%" if v is not None else "未计算"


def ratio(n, d):
    return f"{n}/{d}" if n is not None and d else "未计算"


def _link(group):
    if not group:
        return "无可核对照"
    return f"{group['label']} · {group['leader_name']} {group['leader']}（{BASIS[group['basis']]}）"


def _sync(group):
    if not group:
        return "未核"
    return f"{fmt(group['sync'])} · {pct(group['leader_change'])} · 同组 {ratio(group['positive'], group['known'])}"


def _prepared(prepared, thresholds):
    if not prepared:
        return note("暂无已封存的事前名单。", True)
    plan = prepared["signal"]
    gates = (thresholds or {}).get("gates", {})
    lead = f"<h3>观察日 {e(prepared['trade_date'])}　·　信号日 {e(plan['date'])}</h3>"
    lead += note(
        "竞价与四模式名单已交叉核对。" if prepared["auction_sha256"] else "原竞价事前名单尚未匹配。",
        not prepared["auction_sha256"],
    )
    if thresholds:
        lead += f'<p class="sub">提醒核自 {e(thresholds["signal_day"])} 截止的 20 日归档 · 摘要 {e(thresholds["replay_sha256"][:12])}。弱转强只用实采验证提醒，缺口保留。</p>'
        stats = []
        for k, label in MODES.items():
            m = thresholds["metrics"].get(k) or {}
            stats.append(
                [
                    label,
                    m.get("after_count"),
                    m.get("dates"),
                    ratio(m.get("after_positive"), m.get("after_count")),
                    pct(m.get("after_median")),
                    gates.get(k),
                ]
            )
        lead += fold(
            "本次提醒依据",
            note("需 20 个有效样本、至少 5 个日期。09:42 后上涨过半且中位数为正。")
            + table("模式|有效样本|日期数|上涨|中位数|状态", stats),
        )
    rows = []
    details = ""
    for mode, title in MODES.items():
        items = plan["models"][mode]
        cov = plan.get("coverage", {}).get(mode, {})
        rows.append(
            [
                title,
                len(items),
                ratio(cov.get("evaluated"), cov.get("expected")),
                STATES.get(cov.get("status")),
                gates.get(mode, "待核"),
            ]
        )
        if not items:
            continue
        if mode == "mainline":
            head = "题材|昨日涨停|10% / 20%|前 30 占席|容量股|争议"
            body = [
                [
                    identity(i),
                    len(i["limits"]),
                    f"{fmt(i.get('n10'))} / {fmt(i.get('n20'))}",
                    i.get("top_count"),
                    len(i.get("capacity", [])),
                    len(i["uncertain"]),
                ]
                for i in items
            ]
        else:
            body = []
            head = "股票|前收|最高|最低|条件|细题材|同行业"
            for seed in items:
                code = seed["code"]
                group = link(code, plan, {}, set())
                detail = {
                    "weak": "偏好项 " + fmt(seed.get("preferred")),
                    "volume": "缩量再放量"
                    if seed.get("reexpand")
                    else "量 / 5 日均量 " + fmt(seed.get("ratio")),
                    "string": fmt(seed.get("length")) + " 连阳 · 量超前段 " + fmt(seed.get("over_max")),
                }[mode]
                body.append(
                    [
                        identity(seed),
                        seed["close"],
                        seed["high"],
                        seed["low"],
                        detail,
                        (group["theme"] or {}).get("label"),
                        (group["industry"] or {}).get("label"),
                    ]
                )
        data = table(head, body)
        details += (
            "<h3>弱转强名单</h3>" + data if mode == "weak" else fold(title + " · " + str(len(body)), data)
        )
    lead += table("模式|跟踪对象|主条件可核 / 应核|原样本|09:42 试算", rows)
    sub = plan.get("coverage", {}).get("reexpand") or {}
    value = ratio(sub.get("evaluated"), sub.get("expected"))
    state = STATES.get(sub.get("status"), "证据不足")
    lead += note(
        f"缩量再放量子条件可核 {value}（{state}）。命中项并入均量线跟踪，同一股票只计一次。"
        + ("未核部分不判断是否命中。" if sub.get("status") != "complete" else ""),
        sub.get("status") != "complete",
    )
    lead += '<p class="sub">主线逐题材跟踪，成分交叉不合计。盘前题材为可核成分，盘中优先同组事前核心。</p>'
    if plan.get("gaps"):
        details += fold("信号源缺口 · " + str(len(plan["gaps"])), note("　".join(plan["gaps"]), True))
    return lead + details


def _points(proof):
    slots = proof.get("slots", {})
    n = proof.get("expected")
    if n is None:
        return note("弱转强早盘回执未核，缺采保留。", True)
    if not n:
        return note("原弱转强名单无候选。")
    stamps = ["09:15", "09:20", "09:21", "09:24"]
    headers = stamps + ["09:25 成交", "量额互证", "09:35", "09:40"]
    data = (
        [slots.get(k) for k in stamps]
        + [proof.get("final"), proof.get("confirmed")]
        + [proof.get("minute", {}).get(k) for k in ("0935", "0940")]
    )
    rows = [
        [
            slot,
            ratio(r.get("observed"), n),
            STATES.get(r["status"]),
            len(r["requests"]) if r.get("requests") else None,
            r["last_received"][11:23] if r.get("last_received") else None,
            "、".join(r.get("missing", [])) or "—",
        ]
        for slot, r in proof.get("receipts", {}).items()
    ]
    return table("|".join(headers), [[ratio(value, n) for value in data]]) + table(
        "时点|实收|核验|请求轮次|最后收到|缺失代码", rows
    )


def _details(mode, rows):
    if mode == "mainline":
        return table(
            "题材|上槽上涨|本槽上涨|中位数|两槽确认",
            [
                [
                    identity(r),
                    ratio(r["before"]["positive"], r["before"]["expected"]),
                    ratio(r["basket"]["positive"], r["basket"]["expected"]),
                    pct(r["basket"]["median"]),
                    r["condition"],
                ]
                for r in rows
            ],
        )
    body = []
    for r in rows:
        early = r.get("early", {})
        key = (
            f"竞价递升 {fmt(early.get('rising'))} · 两次均高于开盘 {fmt(early.get('continued'))}"
            if mode == "weak"
            else f"两槽过高 {fmt(r['over_both'])} · 前高 {fmt(r['threshold'])}"
        )
        body.append(
            [
                identity(r),
                r["condition"],
                pct(r["change"]),
                key,
                _link(r["theme"]),
                _sync(r["theme"]),
                _link(r["industry"]),
                _sync(r["industry"]),
                _link(r["broad"]),
                _sync(r["broad"]),
            ]
        )
    return table(
        "股票|条件|涨跌|量价核对|细题材与对照|同步 / 对照涨跌 / 同组上涨|行业与对照|行业同步|宽题材背景|宽题材同步",
        body,
    )


def _weak_check(items):
    if not items:
        return ""
    times = ("09:15", "09:20", "09:21", "09:24", "09:25", "09:35", "09:40")
    rows, conflicts, boundaries = [], [], []
    for item in items:
        name = identity(item)
        rows.append(
            [
                name,
                item.get("condition"),
                item.get("verdict"),
                item["cross_checked"],
                *[item["prices"].get(t) for t in times],
                item.get("price_0942"),
                item.get("price_0952"),
            ]
        )
        for c in item["conflicts"]:
            conflicts.append([name, c["slot"], c["original"], c["minute"]])
            ticks = c.get("ticks")
            if ticks:
                pair = [
                    f"{t}　{p}" for t, p in zip(ticks.get("times", []), ticks.get("prices", []), strict=True)
                ]
                boundaries.append(
                    [
                        name,
                        c["slot"],
                        *(pair or [None, None]),
                        ticks.get("aligned"),
                        STATES[ticks["status"]],
                        ticks.get("archived_at"),
                    ]
                )
    body = "<h3>弱转强逐只核对 · 09:42</h3>"
    body += '<p class="sub">规则要求后三次竞价严格递升，09:35、09:40 和 09:42 都高于开盘。Astra 单独判断开盘修复与承接，意见不改变提醒。</p>'
    body += table("股票|规则满足|Astra 判断|量额互证|" + "|".join(times) + "|09:42|09:52 后续", rows)
    if conflicts:
        body += note("分钟价冲突。下列时点保留两边报价，规则留缺，不送审。", True)
        body += table("股票|时点|断板原批次|09:42 分钟复核", conflicts)
    if boundaries:
        body += '<p class="sub">腾讯 3 秒分笔仅作事后核对。整分前 3 秒对照 09:42 分钟复核，整分时刻对照断板原批次。两价相符也不追补早盘意见。</p>'
        body += table("股票|时点|整分前 3 秒|整分时刻|两价均相符|分笔核验|归档时间", boundaries)
    return body


def _alert_check(check):
    if not check or check["status"] == "pending" or check.get("modes") == {}:
        return ""
    if not check.get("modes"):
        return note("缺 09:42 或 09:52 实采，提醒持续性未核。", True)
    rows = []
    if not check["after_close"]:
        for mode, groups in check["modes"].items():
            rows.append([MODES[mode], *[groups[k]["count"] for k in ("all", "kept", "dropped", "unknown")]])
        return table("模式|09:42 提醒|09:52 仍满足|不再满足|待核", rows)
    for mode, groups in check["modes"].items():
        for k, label in (
            ("all", "原提醒全部"),
            ("kept", "仍满足"),
            ("dropped", "不再满足"),
            ("unknown", "未核"),
        ):
            result = groups[k]
            rows.append(
                [
                    MODES[mode],
                    label,
                    result["count"],
                    result["known"],
                    ratio(result["positive"], result["known"]),
                    pct(result["median"]),
                ]
            )
    return (
        "<h3>多等十分钟的对照 · 09:52 至收盘</h3>"
        '<p class="sub">只看 09:42 已提醒的对象，按 09:52 条件分组，统一从 09:52 实采价起算。原组包含下面三组。单日对照不调整提醒条件。</p>'
        + table("模式|09:52 状态|原样本|可核|上涨|中位数", rows)
    )


def _live(slots, detail=None, alerts_check=None):
    if not slots:
        return note("待首个实采回执。09:32 留作对照，09:42 开始核对两个时点。历史补取单独列示。")
    latest = list(slots.values())[-1]
    first = [p for s in slots.values() for p in s["first"]]
    alerts = [p for s in slots.values() for p in s["alerts"]]
    title = f"<h3>{e(latest['trade_date'])}　{e(latest['slot'])} · 已存 {len(slots)} 槽</h3>"
    title += note(f"本地提醒 {len(alerts)} 项，首次满足条件 {len(first)} 项。只在本页留痕。")
    title += _alert_check(alerts_check)
    current = latest["proof"]["current"]
    count = (
        ratio(current.get("valid"), current.get("original")) if current.get("valid") is not None else "未核"
    )
    title += (
        f'<p class="sub">当前有效报价{e(count)}。只认计划时点至实际采样之间的当日报价。未核不计入未满足。</p>'
    )
    title += "<h3>竞价实采覆盖</h3>" + _points(latest["proof"]["auction"])
    title += _weak_check(detail)
    head = []
    for k, v in latest["coverage"].items():
        head.append(
            [
                MODES[k],
                v["expected"],
                v["known"],
                v["confirmed"] if v["known"] else None,
                v.get("theme", {}).get("known"),
                v.get("theme", {}).get("core"),
                v.get("industry", {}).get("known"),
            ]
        )
    title += table("模式|应核|可判|满足|细题材可判|其中事前核心|行业可判", head)
    if first:
        matches = table(
            "首次时点|模式|对象|处置", [[p["slot"], MODES[p["mode"]], identity(p), p["gate"]] for p in first]
        )
        title += (
            fold(f"首次满足条件 · {len(first)} 项，含本地提醒 {len(alerts)} 项", matches)
            if len(first) > 12
            else matches
        )
    title += '<p class="sub">同步看个股、对照股和组内其他成员。事前核心、昨日涨停和成交额对照分别标示。宽题材只作背景。</p>'
    for k, rows in latest["matrix"].items():
        if rows:
            title += fold(MODES[k] + " · 本槽明细", _details(k, rows))
    proof_rows = []
    for slot, obj in slots.items():
        source = obj["proof"]["current"]
        proof_rows.append(
            [
                slot,
                source["captured_at"][11:19] if source.get("captured_at") else None,
                ratio(source.get("valid"), source.get("original")),
                *[ratio(obj["coverage"][k]["known"], obj["coverage"][k]["expected"]) for k in MODES],
                len(obj["first"]) if any(row["known"] for row in obj["coverage"].values()) else None,
                len(obj["alerts"]),
                STATES[obj["status"]],
            ]
        )
    return title + fold(
        "逐时点覆盖与提醒",
        table(
            "计划|实际采样|有效报价 / 原始|弱转强可判|均量线可判|主线可判|串阳可判|已见首次满足|本地提醒|状态",
            proof_rows,
        ),
    )


def _reviews(view):
    budget = view.get("budget")
    content = ""
    if budget:
        content += note(
            f"{budget['month']} · 原六组、0408 和 0323 共用 ${budget['cap'] / 1e6:.0f}。按用量估算 ${budget['metered'] / 1e6:.6f}，"
            f"其中 0408 ${budget['course']['metered'] / 1e6:.6f}。待确认预留 ${budget['reserved'] / 1e6:.6f}。"
        )
    content += '<p class="sub">[判断] 仅以匿名相对量价或计数复核。原名单不变。证据序号由本机复算。缺证、未抽取与模型意见分列。</p>'
    if not view["reviews"]:
        return content + note("未见 0408 计费回执。", True)
    comp = view.get("comparison")
    if comp:
        content += "<h3>正式复核的后续表现</h3>" + table(
            "模式|判断|可核 / 到期|上涨|中位数|比较时段",
            [
                [
                    MODES[r["kind"]],
                    r["opinion"],
                    ratio(r["known"], r["total"]),
                    ratio(r["positive"], r["known"]),
                    pct(r["median"]),
                    "意见后 09:52 至收盘" if r["kind"] == "weak" else "信号日收盘至次日收盘",
                ]
                for r in comp
            ],
        )
        content += '<p class="sub">仅看当前统计区间的已到期正式意见，抽样结果仅供对照。未核对象保留在分母说明中。</p>'
    else:
        content += '<p class="sub">当前区间暂无到期的正式复核对照。历史联调不计入后续表现。</p>'
    for i, b in enumerate(view["reviews"][:10]):
        totals = []
        items = []
        for r in b["rows"]:
            name = MODES[r["kind"]]
            fees = r.get("usage", {}).get("micro_usd")
            totals.append(
                [
                    name,
                    r["signal_date"],
                    STATES[r["source_status"]],
                    r["total"],
                    r["eligible"],
                    r["selected"],
                    len(r["opinions"]),
                    STATES[r["status"]],
                    f"${fees / 1e6:.6f}" if fees is not None else r["reason"],
                ]
            )
            answers = {a["id"]: a for a in r["opinions"]}
            rejected = {obj["id"]: obj["issue"] for obj in r.get("rejected", [])}
            for entry in r["items"]:
                a = answers.get(entry["id"], {})
                items.append(
                    [
                        name,
                        identity(entry),
                        a.get("verdict"),
                        a.get("reason", rejected.get(entry["id"], r["reason"])),
                        a.get("witness"),
                    ]
                )
        kind = {"sample": "历史联调 · 每项取一例", "morning": "早盘实采", "close": "盘后初筛"}[b["mode"]]
        body = table("模式|信号日|来源|初筛|证据齐|抽取|已核|复核|费用估算或缺口", totals)
        body += table("模式|本地对象|复核|依据|证据值", items)
        label = f"{b['date']} · {kind} · {STATES[b['status']]}"
        content += f"<h3>{e(label)}</h3>" + body if i == 0 else fold(label, body)
    return (
        content
        + '<p class="sub">证据值依次表示竞价最高点序号、均量线样本最大量序号、题材两类涨停合计、阳线段最高价序号。序号从 1 开始。</p>'
    )


def _history(obj):
    if not obj:
        return note("暂无历史回放。")
    data = obj["report"]
    agg = data.get("aggregate")
    if not agg:
        return note("未核到有效信号日。", True)
    text = f"<h3>截至 {e(obj['trade_date'])}　·　核到 {data['observed']}/{data['days']} 个观察日</h3>"
    sources = [s.get("source") for s in data["sessions"] if "coverage" in s]
    excluded = sum(bool(r["flags"].get("selection_excluded")) for r in data.get("events", []))
    text += note(
        f"09:42 实采 {sources.count('live')} 日，历史重建 {sources.count('replay')} 日，"
        f"有事前名单但缺实采 {sources.count('missing_live')} 日。样本可能集中在少数日期，主线按题材日单列。"
    )
    if excluded:
        text += note(
            f"09:42 风险过滤 {excluded} 项。按模式和观察日分别计数，保留原信号的收盘反馈，"
            "不判为条件未满足，不计入提醒样本。"
        )
    rows = []
    for k in MODES:
        v = agg[k]
        m = v["groups"].get("condition", {}).get("yes", {})
        rows.append(
            [
                MODES[k],
                m.get("total"),
                m.get("dates"),
                ratio(m.get("after_positive"), m.get("after_count")),
                pct(m.get("after_median")),
                v["groups"].get("condition", {}).get("unknown", {}).get("total"),
            ]
        )
    text += table("模式|满足|有效日期|09:42 后上涨|后续中位数|条件未核", rows)
    labels = {"replay": "历史重建", "live": "实采", "missing_live": "缺实采"}
    split = []
    for source, groups in data["by_source"].items():
        for k, v in groups.items():
            m = v["groups"].get("condition", {}).get("yes", {})
            split.append(
                [
                    labels[source],
                    MODES[k],
                    m.get("total"),
                    m.get("dates"),
                    ratio(m.get("after_positive"), m.get("after_count")),
                    pct(m.get("after_median")),
                ]
            )
    text += fold("分开核对实采与重建", table("来源|模式|满足|有效日期|09:42 后上涨|后续中位数", split))
    text += '<h3>从盘后信号日起算</h3><p class="sub">持续为各开放日收盘均高于信号日收盘。失守按期间收盘跌破信号日最低价统计。题材按固定涨停组的中位涨跌幅转为非正计。</p>'
    rows = []
    details = ""
    for k in MODES:
        v = agg[k]
        for n in ("1", "3", "5"):
            m = v["horizons"][n]
            rows.append(
                [
                    MODES[k],
                    "T+" + n,
                    ratio(m["known"], m["total"]),
                    ratio(m["positive"], m["known"]),
                    pct(m["median"]),
                    m["held"],
                    m["broke"],
                    m["missing"],
                    m["pending"],
                ]
            )
        body = []
        for flag, f in v["groups"].items():
            for tag, label in (("yes", "满足"), ("no", "未满足"), ("unknown", "未知")):
                r = f[tag]
                body.append(
                    [
                        statistics.LABELS[flag],
                        label,
                        r["total"],
                        ratio(r["positive"], r["known"]),
                        pct(r["median"]),
                        r["broke"],
                        ratio(r["after_positive"], r["after_count"]),
                        pct(r["after_median"]),
                    ]
                )
        gaps = v["horizons"]["1"]["missing_reasons"]
        extra = (
            note("次日未核　" + "　".join(f"{name} {n}" for name, n in gaps.items()), True) if gaps else ""
        )
        details += fold(
            MODES[k] + " · 次日分组和失守",
            extra + table("条件|分组|样本|次日上涨|中位数|失守|09:42 后上涨|后续中位数", body),
        )
    text += table("模式|区间|可核|上涨|中位数|持续|失守|缺证|未到期", rows)
    daily = []
    for row in data["sessions"]:
        cov = row.get("coverage", {})
        daily.append(
            [
                row["day"],
                row["signal_day"],
                labels.get(row.get("source")),
                STATES[row["status"]],
                *[ratio(cov.get(k, {}).get("known"), cov.get(k, {}).get("expected")) for k in MODES],
            ]
        )
    return (
        text
        + details
        + fold("逐日条件覆盖", table("观察日|信号日|来源|状态|弱转强|均量线|主线|串阳首阴", daily))
    )


def _close(obj):
    if not obj:
        return note("等待首个观察日收盘后核验。")
    data = obj["feedback"]
    text = note(
        f"{obj['trade_date']}　采样 {len(data['sampled'])} 槽，缺 {len(data['missing'])} 槽。"
        + " ".join(data["missing"]),
        bool(data["missing"]),
    )
    text += _alert_check(data.get("alert_check"))
    text += table(
        "时点|模式|对象|处置|该槽至收盘",
        [[r["slot"], MODES[r["mode"]], identity(r), r["gate"], pct(r["after"])] for r in data["first"]],
    )
    return text + fold(
        "原名单逐项收盘验证",
        table(
            "模式|对象|09:42 条件|前收至收盘|09:42 至收盘|缺口",
            [
                [
                    MODES[r["mode"]],
                    identity(r),
                    "09:42 风险剔除" if r["flags"].get("selection_excluded") else r["flags"]["condition"],
                    pct(r["outcomes"]["1"].get("ret")),
                    pct(r["outcomes"]["1"].get("after")),
                    r["outcomes"]["1"].get("reason", "—"),
                ]
                for r in data["events"]
            ],
        ),
    )


def render(view):
    prep = view.get("prepared")
    cards = ""
    if prep:
        for k, label in MODES.items():
            count = len(prep["signal"]["models"][k])
            cards += card(label, count, "跟踪题材" if k == "mainline" else "跟踪股票")
    sections = [
        (
            "live",
            "盘中实采与本地提醒",
            _live(view["slots"], view.get("auction_detail"), view.get("alert_check")),
        ),
        ("astra", "Astra 复核", _reviews(view)),
        ("prepared", "事前名单", _prepared(prep, view.get("thresholds"))),
        ("history", "历史效果与失败样本", _history(view.get("replay"))),
        ("close", "实采盘后核验", _close(view.get("close"))),
    ]
    nav = "".join(f'<a href="#{link}">{title}</a>' for link, title, _ in sections)
    content = "".join(
        f'<section id="{link}"><h2>{title}</h2>{body}</section>' for link, title, body in sections
    )
    warnings = "".join(note(g, True) for g in view["gaps"])
    asof = prep["trade_date"] if prep else "待准备"
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>0408 · 四模式观察</title><style>{STYLE}
header h1{{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap}}
header time{{font-size:16px;color:#b3e4de}}details[open] summary{{padding-bottom:6px}}
@media(max-width:720px){{
.scroll th:first-child,.scroll td:first-child{{position:sticky;left:0;z-index:1;background:#f6f9fa;box-shadow:1px 0 #e0e9e9}}
.scroll th:first-child{{z-index:2;background:#edf3f4}}.scroll td:first-child{{min-width:68px;max-width:132px;white-space:normal;overflow-wrap:break-word}}
}}
</style></head><body><main>
<header><small>鞠磊 0408　/　本地研究　/　上海时间 {e(view["at"][:19].replace("T", " "))}</small>
<h1>四模式观察 <time>名单观察日　{e(asof)}</time></h1>
<p>盘中条件、独立复核和盘后反馈分开记录。缺采保持未知。</p></header>
{warnings}<div class="stats">{cards}</div><nav>{nav}<a href="../auction/index.html">竞价原件</a></nav>
{content}<footer>仅用于样本研究。未改关注池和交易计划。四模式、六组试点与 0323 形态复核合用本机月度限额。</footer>
</main><script>
for(const box of document.querySelectorAll('.search'))box.addEventListener('input',()=>{{
const q=box.value.trim().toLowerCase();
for(const row of box.nextElementSibling.querySelectorAll('tbody tr'))row.hidden=!row.textContent.toLowerCase().includes(q)
}})
</script></body></html>"""
