"""本地验收和反馈。人工意见保存在独立回执中，不改变原始复核。"""

from __future__ import annotations

from html import escape

from services.shape_pilot import evidence, pilot, review, sources
from tools.tgb_wide_range_archive import atomic_write

STATUS = {
    "complete": "已核",
    "partial": "部分覆盖",
    "missing_data": "资料不足",
    "source_failed": "核验失败",
    "not_run": "未调用",
    "unconfirmed": "费用待核",
}
DECISIONS = {"agree": "认可", "disagree": "不认可"}


def stats(batches, mode="scheduled"):
    candidates = [r for b in batches if b["mode"] == mode for r in b["rows"]]
    rows = [r for r in candidates if not r.get("sample_skip")]
    done = [r for r in rows if r["status"] == "complete"]
    opinions = [r["human"] for r in done if r.get("human") in DECISIONS]
    reject = sum(r["verdict"] == "不成立" for r in done)
    unsure = sum(r["verdict"] == "存疑" for r in done)

    def pct(k, n):
        return round(100 * k / n, 1) if n else None

    return {
        "candidates": len(candidates),
        "selected": len(rows),
        "attempted": sum("hold" in r for r in rows),
        "completed": len(done),
        "uncertain": unsure,
        "rejected": reject,
        "rejection_rate": pct(reject, len(done)),
        "dispute_rate": pct(reject + unsure, len(done)),
        "human_total": len(opinions),
        "human_agreed": opinions.count("agree"),
        "human_rate": pct(opinions.count("agree"), len(opinions)),
    }


def annotated(root):
    batches = pilot.load_batches(root)
    for b in batches:
        path = root / b["mode"] / b["date"] / "feedback.json"
        if path.is_file():
            notes = pilot.read(path)
            sources.require(notes["batch"] == pilot.checksum(b))
            for row in b["rows"]:
                item = notes["items"].get(row["kind"] + "/" + row["code"])
                if item:
                    row["human"] = item["decision"]
    return batches


def feedback(root, day, kind, code, decision):
    with pilot.locked(root):
        folder = root / "scheduled" / day
        batch = pilot.read(folder / "report.json")
        sources.require(batch["mode"] == "scheduled" and batch["date"] == day and decision in DECISIONS)
        selected = [r for r in batch["rows"] if r["code"] == code and r["kind"] == kind]
        sources.require(len(selected) == 1 and selected[0]["status"] == "complete")
        path = folder / "feedback.json"
        notes = pilot.read(path) if path.is_file() else {"batch": pilot.checksum(batch), "items": {}}
        sources.require(notes["batch"] == pilot.checksum(batch))
        key = kind + "/" + code
        if key in notes["items"]:
            sources.require(notes["items"][key]["decision"] == decision)
        else:
            notes["items"][key] = {
                "input_by": "USER",
                "time": pilot.now().isoformat(),
                "decision": decision,
            }
            pilot.save(path, notes)


def summary(batches, course=(), course_0323=()):
    month = pilot.now().strftime("%Y-%m")
    trials = [b for b in batches if b["mode"] == "scheduled"]
    all_charges = [*batches, *course, *course_0323]
    fees = pilot.budget(all_charges, month)
    costs = {m: pilot.budget(all_charges, m) for m in sorted({b["run_day"][:7] for b in all_charges})}
    last = max((b["ordinal"] for b in trials), default=None)
    by_kind = {}
    for kind in sources.LABELS:
        scoped = [dict(b, rows=[r for r in b["rows"] if r["kind"] == kind]) for b in trials]
        key = sources.group_for(kind)
        states = [b["sources"].get(key, {}).get("status") for b in trials]
        covered = sum(state in sources.VALID for state in states)
        by_kind[kind] = dict(
            stats(scoped),
            source_days=covered,
            partial_days=states.count("partial"),
            unavailable_days=len(trials) - covered,
        )
        if not covered:
            for field in ("candidates", "selected", "uncertain", "rejected"):
                by_kind[kind][field] = None
    return dict(
        **stats(trials),
        days=len(trials),
        month=month,
        monthly_usd={m: {k: amount / 1e6 for k, amount in totals.items()} for m, totals in costs.items()},
        by_kind=by_kind,
        last_ordinal=last,
        unarchived_days=last - len(trials) if last is not None else None,
        incomplete_days=[b["date"] for b in trials if b["status"] != "complete"],
        metered_usd=fees["metered"] / 1e6,
        reserved_usd=fees["reserved"] / 1e6,
        course_0408_usd={k: v / 1e6 for k, v in pilot.budget(course, month).items()},
        course_0323_usd={k: v / 1e6 for k, v in pilot.budget(course_0323, month).items()},
        monthly_limit_usd=review.MONTHLY_MICRO_USD / 1e6,
    )


def _html_row(row, sample=False):
    v = row.get("verdict", STATUS[row["status"]])
    style = {"成立": "yes", "不成立": "no", "存疑": "warn"}.get(v, "")
    when = row.get("witness_date")
    proof = f"{evidence.PROOFS[row['kind']]} {when}" if when else ""
    chart = f'<a href="{escape(row["chart"])}">查看量价图</a>' if row.get("chart") else ""
    if row.get("suspensions"):
        proof += f" · 已核停牌 {len(row['suspensions'])} 日"
    if row.get("missing_dates"):
        proof += " · 缺日线 " + "、".join(row["missing_dates"])
    extra = row.get("change", "")
    if row["kind"] == "string_yang":
        extra = f"连阳 {row['yang_count']} 根"
    elif row["kind"] == "board_break":
        extra = f"前段 {row['height']} 板 · " + ("反包后再断板" if row["repeat"] else "连续板断板")
    elif row["kind"] == "ma_pullback":
        extra = f"第 {row['age']} 日首次触及 MA4" if "age" in row else "回踩待核"
    elif "repairs" in row:
        extra += f" · 堆量后修复 {row['repairs']} 次"
    elif row.get("limit"):
        extra = "涨停 " + str(row["limit"])
    elif row.get("branch"):
        extra = "三阳" if row["branch"] == "rising_yang" else "第三根阴线高低点上移"
    feedback = "仅正式批次" if sample else DECISIONS.get(row.get("human"), "未标注" if when else "—")
    return (
        f"<tr><td><b>{escape(str(row.get('name') or '名称待核'))}</b><small>{escape(row['code'])}</small>{chart}</td>"
        f"<td>{sources.LABELS[row['kind']]}<small>{escape(extra)} 锚点 {escape(str(row.get('anchor') or '待核'))}</small></td>"
        f'<td class="{style}">{v}</td><td>{escape(row["reason"])}<small>{escape(proof)}</small></td>'
        f"<td>{feedback}</td></tr>"
    )


def _section(b, expanded):
    sample = b["mode"] == "sample"
    if sample:
        label = "、".join(sources.GROUPS[key] for key in sources.GROUPS if key in b["sources"])
        title = f"历史样本 · {label}"
    else:
        title = f"试点第 {b.get('ordinal', '—')} 个开放日"
    counts = stats([b], b["mode"])
    parts = []
    for key, item in b["sources"].items():
        info = item.get("reason") or f"选中 {item['selected']} · 待核 {item['unknown']}"
        if item.get("filtered"):
            names = {
                "unconfirmed_close": "突破收盘未确认",
                "earlier_touch": "此前已触线",
                "no_touch": "尚未触线",
            }
            info += " · " + "，".join(f"{names[k]} {v}" for k, v in item["filtered"].items())
        parts.append(f"{sources.GROUPS[key]} {STATUS[item['status']]} · {escape(info)}")
    rows = sorted(
        b["rows"], key=lambda r: ({"不成立": 0, "存疑": 1, "成立": 2}.get(r.get("verdict"), 3), r["code"])
    )
    fees = pilot.budget([b], b["run_day"][:7])
    note = f"本批估算 ${fees['metered'] / 1e6:.4f} · 待核 ${fees['reserved'] / 1e6:.4f}"
    if sample:
        rows = [r for r in rows if not r.get("sample_skip")]
        note += f"。共 {counts['candidates']} 个候选，抽取 {counts['selected']} 个样本，不计入试点统计。"
    table = (
        (
            "<table><thead><tr><th>股票</th><th>原筛选</th><th>Astra 判断</th>"
            "<th>理由与本地核验</th><th>人工反馈</th></tr></thead><tbody>"
            + "".join(_html_row(row, sample) for row in rows)
            + "</tbody></table>"
        )
        if rows
        else "<p>无可展示的候选，覆盖见上方。</p>"
    )
    result = (
        f"已核 {counts['completed']}/{len(rows)}"
        if rows
        else ("无候选" if b["status"] == "complete" else "可核候选不足")
    )
    coverage = "" if b["status"] == "complete" else f"{STATUS[b['status']]} · "
    return (
        f"<details {'open' if expanded else ''}><summary>{b['date']}　{title}　"
        f"{coverage}{result}</summary>"
        f"<p>{note}</p><p>对照 {b['previous']}　{'　/　'.join(parts)}</p>{table}</details>"
    )


def render(batches, course=(), course_0323=()):
    s = summary(batches, course, course_0323)

    def rate(field, empty="未计算"):
        return f"{s[field]}%" if s[field] is not None else empty

    covered = any(item["source_days"] for item in s["by_kind"].values())
    known = f"{s['completed']} / {s['selected']}" if covered else "来源未核"
    cards = [
        ("正式已复核", known if s["days"] else "尚未开始"),
        ("否决率", rate("rejection_rate")),
        ("分歧率", rate("dispute_rate")),
        (f"人工认可率 · 已评 {s['human_total']}", rate("human_rate", "未标注")),
    ]
    tiles = "".join(f"<div>{k}<strong>{v}</strong></div>" for k, v in cards)
    breakdown = ""
    if s["days"]:
        groups = []
        for kind, item in s["by_kind"].items():
            if not item["source_days"]:
                groups.append(f"{sources.LABELS[kind]}　来源未核")
                continue
            groups.append(
                f"{sources.LABELS[kind]}　来源可用 {item['source_days']}/{s['days']} 日"
                f"（部分覆盖 {item['partial_days']} 日）　已核 {item['completed']}/{item['selected']}，"
                f"不成立 {item['rejected']}，存疑 {item['uncertain']}"
            )
        breakdown = (
            f"<p>已到第 {s['last_ordinal']} / {pilot.TRIAL_DAYS} 个开放日，"
            f"缺 {s['unarchived_days']} 个批次，已存批次中 {len(s['incomplete_days'])} 个有缺口。数量仅含已识别候选。</p>"
            + "<p>"
            + "<br>".join(groups)
            + "</p>"
        )
    sections = "".join(
        _section(b, i == 0) for i, b in enumerate(sorted(batches, key=lambda b: b["date"], reverse=True))
    )
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
    <title>形态复核 · 本地试点</title>
    <style>
    *{{box-sizing:border-box}}body{{max-width:1140px;margin:24px auto;padding:0 20px;background:#f6f7f9;
    color:#172b42;font:15px/1.65 system-ui,sans-serif;font-variant-numeric:tabular-nums}}
    h1{{margin:4px 0;font-size:26px}}header,p,small{{color:#50647b}}header,small{{display:block;font-size:13px}}
    a{{font-size:13px;color:#285996;text-underline-offset:3px}}
    main{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:16px 0}}
    div,details{{border-radius:12px;background:white;padding:14px 18px}}strong{{display:block;font-size:22px}}
    details{{margin:12px 0}}summary{{font-size:16px;cursor:pointer;font-weight:600}}
    table{{width:100%;border-collapse:collapse}}td,th{{text-align:left;padding:10px 6px;border-top:1px solid #dce4eb}}
    th{{font-size:13px;color:#50647b}}.yes{{color:#00664d}}.warn{{color:#985100}}.no{{color:#a73533}}
    @media(max-width:700px){{body{{padding:0 10px}}main{{grid-template-columns:1fr 1fr;gap:6px}}
    div,details{{padding:12px}}thead{{display:none}}tr{{display:grid;grid-template-columns:1fr 1.55fr;
    border-top:1px solid #dce4eb;padding:8px 0}}td{{padding:3px;border:0}}td:last-child{{grid-column:1/-1}}
    td:last-child:before{{content:'人工反馈　'}}}}
    </style><header>本地研究　/　GPT-6.3 Astra　/　{s["days"]!s} 个正式批次</header>
    <h1>盘后形态复核</h1>
    <p>二波 · 宽幅震荡 · 堆量与缩量 · 串阳首阴 · 断板反包观察 · 均线突破后首次回踩</p>
    <p>[事实] {s["month"]} 六组、0408 和 0323 合计估算 ${s["metered_usd"]:.6f}，待确认预留 ${s["reserved_usd"]:.6f}，
    合计上限 ${s["monthly_limit_usd"]:.0f}。其中 0408 估算 ${s["course_0408_usd"]["metered"]:.6f}，0323 估算 ${s["course_0323_usd"]["metered"]:.6f}。
    含当月样本调用。下列试点统计只计原六组。</p>
    <main>{tiles}</main>{breakdown}
    <p>[判断] 原名单全部保留。否决率只计不成立，分歧率合计不成立与存疑，两者分母均为已核结果。
    人工认可率只统计已反馈项。日期表示模型指出并由本机复算的证据日。结果仅用于形态研究。</p>
    {sections}</html>"""


def publish(root, current=None):
    with pilot.locked(root):
        batches = annotated(root)
        updated = 0
        for batch in batches:
            if current and batch["date"] == current["date"]:
                updated += evidence.write_pages(root, batch, current)
            for row in batch["rows"]:
                if row["status"] == "complete":
                    link = evidence.link(batch, row)
                    if (root / link).is_file():
                        row["chart"] = link
        course = pilot.course_batches(root)
        course_0323 = pilot.batches_0323(root)
        atomic_write(root / "index.html", render(batches, course, course_0323).encode())
        return dict(summary(batches, course, course_0323), charts_updated=updated)
