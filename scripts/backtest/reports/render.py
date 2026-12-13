"""可离线读的中文研究报告。所有数据作为文本转义，页面不加载外部资源。"""

from __future__ import annotations

import json
from pathlib import Path

from .formatting import (
    SLOT,
    STATUS,
    card,
    cell,
    cohort,
    details,
    e,
    interval,
    notes,
    num,
    pct,
    region,
    signed,
    table,
)
from .sections import METRICS, execution, grid, number, portfolio, study


def _story(doc, data):
    s = doc["summary"]
    c = data["data_coverage"]
    st = data["study"]
    m = data["metrics"]
    title = (
        s["title"]
        + " · "
        + (
            "参数验证"
            if s["operation"] == "optimize"
            else "组合实验"
            if m["kind"] == "portfolio"
            else "信号研究"
        )
    )
    r = st["selected"]["metrics"]["t1"]
    which = cohort(doc["params"])
    fact = f"{which} 入选 {s['selected']} 人次。"
    if not s["signals"]:
        fact = "区间内无可核验的候选信号。"
    elif m["kind"] == "portfolio" and m["total_return"] is not None:
        fact += f"模拟组合区间收益 {pct(m['total_return'])}，最大回撤 {pct(m['max_drawdown'])}，期末仍持有 {m['open_positions']} 只。"
    elif m["kind"] == "portfolio":
        fact += (
            "估值中断，区间收益留空。"
            if m["status"] == "invalid"
            else "没有可核实成交，组合收益留空。"
        )
    elif r["n"]:
        fact += f"T+1 可统计 {r['n']} 人次，跨 {r['days']} 天，日等权反馈 {pct(r['mean'])}。"
    else:
        fact += "没有可统计的 T+1 反馈。"
    judgment = "缺口和样本选择都可能影响结果。不能从这段历史确认策略有效性。"
    if data.get("optimization"):
        x = data["optimization"]
        judgment = f"{len(x['trials'])} 组参数中有 {sum(t['valid_folds'] == len(x['folds']) for t in x['trials'])} 组覆盖全部滚动验证窗，按预设描述性条件找到 {len(x['stable_regions'])} 个相邻区间。仍需更长历史独立验证。"
    elif m["kind"] == "portfolio" and m["total_return"] is not None:
        judgment = (
            f"当前净值只反映 {m['days']} 个开放日内可核实的订单与收盘估值，未平仓部分仍有价格风险。"
            if m["open_positions"]
            else "这是指定成交假设下的历史实验，不代表生产交易规则。"
        )
    elif (
        r["n"]
        and s["strategies"] == ["board-break"]
        and doc["params"]["cohort"] == "pk"
        and not any(doc["params"][k] for k in ("stages", "include_partial", "index_ma"))
        and all(doc["params"][k] is None for k in ("min_amount_yi", "min_sector_pct"))
    ):
        target = f"Top{doc['params']['top_k']} − 同榜全体"
        v = next(
            (x["metrics"]["t1"] for x in st["contrasts"] if x["title"] == target), None
        )
        if v and v["n"]:
            suffix = (
                "区间跨过零，无法确认相对优势。"
                if v["ci"] and v["ci"][0] <= 0 <= v["ci"][1]
                else "日期太少，区间留空。"
                if not v["ci"]
                else "样本存在重叠，仍需独立验证。"
            )
            judgment = f"完整样本中，{target} 的 T+1 差值为 {100 * v['mean']:+.2f} 个百分点，共 {v['n']} 榜、{v['days']} 日。{suffix}"
    cards = [
        card(
            "已核验候选",
            num(c["verified_signals"]),
            f"完整 {c['complete_signals']} · 部分 {c['partial_signals']}",
        ),
        card(
            "T+1 信号反馈",
            pct(r["mean"]),
            f"{r['n']} 人次 · {r['days']} 天",
            signed(r["mean"]),
        ),
    ]
    if m["kind"] == "portfolio":
        cards += [
            card(
                "期末权益（元）",
                num(m["final_equity"]),
                f"初始 {num(m['initial_cash'])}",
            ),
            card(
                "成交 / 委托",
                f"{m['trades']} / {m['orders']}",
                f"显性费用 {num(m['fees'])} 元",
            ),
        ]
    elif s["strategies"] != ["board-break"]:
        cards += [
            card(
                "入选人次", num(s["selected"]), f"全体候选分布在 {c['signal_days']} 日"
            ),
            card(
                "已核验批次",
                num(c["verified_batches"]),
                f"覆盖 {c['securities']} 只证券",
            ),
        ]
    else:
        cards += [
            card(
                "完整榜单",
                num(c["ranked_batches"]),
                f"核验排名 {c['ranked_signals']} 人次",
            ),
            card(
                "正式观察",
                num(c["observations"]),
                f"可核正式名单 {c['formal_batches']} 批",
            ),
        ]
    extra = f"档案覆盖 · {STATUS[c['status']]}　{c['open_days']} 个开放日，{c['batches']} 批原档，{c['verified_batches']} 批通过核验，{c['unarchived']} 个日期时槽无归档。"
    if c.get("signal_source") == "signals.sqlite3":
        extra = "名单来自统一信号历史库 signals.sqlite3。" + extra
    elif c.get("signal_source") == "legacy_archives":
        extra = "名单来自指定目录的旧版原档。" + extra
    if m["kind"] == "portfolio":
        extra += f"　成交核验 · {STATUS[m['status']]}"
    hero = f'<div class="hero"><p class="fact">[事实] {e(fact)}</p><p class="judgment">[判断] {e(judgment)}</p><div class="cards">{"".join(cards)}</div><p class="note">{e(extra)}</p></div>'
    return title, fact, judgment, hero, extra


def _coverage(doc, data):
    c = data["data_coverage"]
    b = data["batches"]
    roles = c["roles"]
    overview = f"共保留 {c['population']} 条原始人次记录，候选 {roles.get('candidate', 0)}、排除 {roles.get('excluded', 0)}、待核 {roles.get('unverified', 0)}。核验对局 {c['verified_matches']} / {c['matches']} 场。"
    if "board-break" in doc["strategy_versions"]:
        overview += f" 09:35 与 09:40 可对照 {c['opening_compared']} 根分钟线，变化 {num(c['changes'])} 根，对照未核全 {c['missing_comparisons']} 批。"
    body = notes(c["notes"])
    body += table(
        ["原档状态", "批次数"],
        ([cell(STATUS.get(k, k)), cell(n)] for k, n in c["status_counts"].items()),
    )
    body += details(
        "各反馈窗的完整数、未到期与其余缺口",
        table(
            ["指标", "有效人次", "超出区间", "其余不可算"],
            (
                [
                    cell(label),
                    cell(c["outcomes"][k]["valid"]),
                    cell(c["outcomes"][k]["censored"]),
                    cell(c["outcomes"][k]["unavailable"]),
                ]
                for k, label in data["study"]["metrics"].items()
            ),
        ),
    )
    body += details(
        "逐日查看时点覆盖与候选数",
        table(
            ["日期", "策略", "时段", "归档", "核验批次", "核验候选"],
            (
                [
                    cell(v["day"]),
                    cell(v["strategy"]),
                    cell(SLOT.get(v["stage"], v["stage"])),
                    cell(STATUS.get(v["state"], v["state"])),
                    cell(v["verified"]),
                    cell(v["candidates"]),
                ]
                for v in c["by_slot"]
            ),
            cls="long",
        ),
    )
    body += details(
        "逐批次查看延迟、模型、行业与历史发送回执",
        table(
            [
                "日期",
                "时段",
                "业务核验",
                "可用时刻",
                "延迟秒",
                "用时秒",
                "模型",
                "模型完成",
                "排名数",
                "行业",
                "原回执类型",
                "回执状态",
                "缺口",
            ],
            (
                [
                    cell(r["day"]),
                    cell(SLOT.get(r["stage"], r["stage"])),
                    cell("通过" if r["verified"] else "未通过"),
                    cell((r.get("available_at") or "")[11:23] or None),
                    cell(num(r.get("delay_s"))),
                    cell(num(r.get("elapsed_s"))),
                    cell(r.get("model")),
                    cell((r.get("model_end") or "")[11:23] or None),
                    cell(r.get("ranks")),
                    cell(r.get("sector_status")),
                    cell((r.get("delivery") or {}).get("message_kind")),
                    cell((r.get("delivery") or {}).get("status")),
                    cell(
                        r.get("reason")
                        or "、".join(map(str, r.get("source_gaps", [])))
                        or None,
                        kind="full",
                    ),
                ]
                for r in b
            ),
            cls="long",
        ),
    )
    for k, title in (
        ("execution_gaps", "成交证据缺口"),
        ("data_gaps", "市场来源与预热缺口"),
    ):
        if c[k]:
            body += details(
                f"{title} · {len(c[k])} 条",
                table(
                    ["项目", "原因"],
                    ([cell(key), cell(v, kind="full")] for key, v in c[k].items()),
                    cls="long",
                ),
            )
    body += details(
        "参数、规则版本与复现凭据",
        "<pre>"
        + e(
            json.dumps(
                {
                    "config": data["config"],
                    **{
                        k: doc[k]
                        for k in (
                            "code",
                            "input_sha256",
                            "result_sha256",
                            "frameworks",
                            "strategy_versions",
                            "execution",
                        )
                    },
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        + "</pre>",
    )
    return region("coverage", "证据与覆盖", overview, body)


def _markdown(doc, data, title, fact, judgment, extra):
    m, st = data["metrics"], data["study"]
    lines = [
        f"# {title}",
        "",
        " 至 ".join(doc["interval"]) + " · " + doc["run_id"],
        "",
        "[事实] " + fact,
        "",
        "[判断] " + judgment,
        "",
        extra,
        "",
    ]
    if m["kind"] == "portfolio":
        lines.extend(["## 组合实验", "", "|指标|值|指标|值|", "|---|---:|---|---:|"])
        for a, x, b, y in METRICS:
            lines.append(f"|{x}|{number(m, a)}|{y}|{number(m, b)}|")
        lines += ["", *[f"- {w}" for w in m["warnings"]], ""]
    lines += [
        "## 信号研究",
        "",
        "本次入选按日内人次等权，再跨日期等权。未扣费用，不能当作组合净值。",
        "",
        "|反馈|人次|天数|均值|95% 日期簇区间|",
        "|---|---:|---:|---:|---|",
    ]
    for k, v in st["metrics"].items():
        r = st["selected"]["metrics"][k]
        lines.append(f"|{v}|{r['n']}|{r['days']}|{pct(r['mean'])}|{interval(r)}|")
    lines += [
        "",
        "### 全量分组反馈",
        "",
        "|分组|总人次|T+1 人次|T+1 日数|T+1|T+3|T+5|",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for g in st["groups"]:
        r = g["metrics"]
        lines.append(
            f"|{g['title']}|{g['count']}|{r['t1']['n']}|{r['t1']['days']}|{pct(r['t1']['mean'])}|{pct(r['t3']['mean'])}|{pct(r['t5']['mean'])}|"
        )
    if "board-break" in doc["strategy_versions"]:
        lines += [
            "",
            "### 同榜 T+1 差值",
            "",
            "|对照|全榜齐备数|日数|均值|区间|",
            "|---|---:|---:|---:|---|",
        ]
        for g in st["contrasts"]:
            r = g["metrics"]["t1"]
            lines.append(
                f"|{g['title']}|{r['n']}|{r['days']}|{pct(r['mean'])}|{interval(r)}|"
            )
    opt = data.get("optimization")
    if opt:
        lines += [
            "",
            "## 参数验证",
            "",
            f"{len(opt['folds'])} 个滚动验证窗，{len(opt['stable_regions'])} 个相邻稳定区间。",
            "",
            *[f"- {x}" for x in opt["warnings"]],
            "",
        ]
    lines += [
        "",
        "## 核验",
        "",
        "- 逐批核验见 [batches.json](batches.json)，价格和反馈缺口见 [data_coverage.json](data_coverage.json)。",
        "- 实验参数与指纹见 [manifest.json](manifest.json)。图表与逐笔记录见 [本地报告](report.html)。",
        "- 横线表示缺失或不适用。确认区间无成交时仅保留现金账。退出与仓位均为实验假设。",
        "",
    ]
    return "\n".join(lines)


def render(doc, data, tables):
    title, fact, judgment, hero, extra = _story(doc, data)
    md = _markdown(doc, data, title, fact, judgment, extra)
    m = data["metrics"]
    sections = []
    if m["kind"] == "portfolio":
        sections.append(("nav", "组合净值", portfolio(m, tables, doc["params"])))
    if data.get("optimization"):
        sections.append(("grid", "样本外验证", grid(data["optimization"])))
    sections.append(("signals", "信号研究", study(data["study"], tables)))
    if m["kind"] == "portfolio":
        sections.append(("fills", "模拟成交", execution(tables, doc["params"])))
    sections.append(("coverage", "证据与覆盖", _coverage(doc, data)))
    links = "".join(f'<a href="#{k}">{name}</a>' for k, name, _ in sections)
    css = Path(__file__).with_name("style.css").read_text(encoding="utf-8")
    status = STATUS.get(doc["summary"]["status"], "待核")
    content = "".join(s for _, _, s in sections)
    html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{e(title)} · {e(doc["interval"][-1])}</title><style>{css}</style></head>
<body id="top"><header><div class="mast"><div class="kicker"><span><i class="mark"></i>TradeSystem　/　本地回测</span><span>{status}　·　仅供研究</span></div>
<h1>{e(title)}</h1><p>{e("　至　".join(doc["interval"]))}　 /　上海时间　 /　{e(doc["engine"])}　 /　实验假设</p></div></header>
<nav aria-label="页内导航"><div class="nav"><a href="#top">结论</a>{links}</div></nav>
<main>{hero}{content}<footer>横线表示不可计算或不适用。复核请以同目录清单和逐笔文件为准。<br>实验编号　{e(doc["run_id"])}　｜　生成于 {e(doc["created_at"][:19])}<br>结果 SHA-256　{e(doc["result_sha256"])}</footer></main>
</body></html>"""
    return md, html
