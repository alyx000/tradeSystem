"""由同日证据重算公开盘面报告。私人交易信息仅在独立本地文件。"""

from contextlib import closing
from html import escape
from sqlite3 import Error as SQLiteError
from statistics import median

from db.connection import get_readonly_connection
from services import chip_distribution as chips
from services import etf_option_sentiment as options
from services import institution_survey as survey
from services import stock_ticks as ticks
from services.board_break_intraday.data import calendar
from services.intraday_summary.state import atomic_write_text

from .analysis import auction, breadth, breakdown, pct, profile, themes
from .capture import chain_complete, validate_chain, validate_hot, validate_tick
from .enrichment import enrich
from .sources import ROOT, daily, events, read, sample, seal, volume_rows

INVALID = (
    SQLiteError,
    OSError,
    RuntimeError,
    ValueError,
    KeyError,
    TypeError,
    IndexError,
    AttributeError,
    ArithmeticError,
)


def optional(gaps, name, fn, default=None):
    try:
        return fn()
    except INVALID:
        gaps.append(name + " 缺失或未通过核验")
        return default


def hot(root, day):
    raw = read(root / "market-followup" / day / "hot.json", day)
    validate_hot(raw, day)
    return {r["thscode"]: r for r in raw["items"]}


def option(root, day, code):
    chain = read(root / "market-followup" / day / f"{code}.chain.json", day)["chain"]
    validate_chain(chain, day, code)
    item = options.analyze_option_chain(chain)
    return dict(item, complete=chain_complete(chain, item))


def chip(root, day, code):
    item = chips.load_archived_stock_cyq(
        code, day, archive_root=root / "market-followup/cyq-180"
    )["item"]
    if item["ts_code"] != code or item["cyq"]["as_of_date"] != day:
        raise ValueError
    if item["meta"]["turnover_mode"] != "free" or item["meta"]["requested_end"] != day:
        raise ValueError("筹码口径不符")
    return dict(
        item["cyq"],
        fallback=item["meta"]["fallback_total_days"],
        missing=item["meta"]["missing_turnover_days"],
    )


def comparable_prior(root, previous, groups, prior_date):
    # 仅同一概念代码，取两日前夜名单和全时段有效行情的交集。
    old = read(root / "theme-intraday-breadth" / (previous + ".json"), previous)
    if (
        old.get("status") not in ("partial", "complete")
        or old.get("schema") != "theme-intraday-breadth-v1"
        or not prior_date
        or old.get("previous_date") != prior_date
        or groups.get("previous_date") != previous
    ):
        raise ValueError
    rows = []
    for key, g in groups.get("groups", {}).items():
        other = old["groups"].get(key)
        if (
            not other
            or not g["kind"] == other["kind"] == "previous_session_full_concept"
        ):
            continue
        a = profile(other, previous, old["previous_date"])
        b = profile(g, groups["trade_date"], previous)
        if len(a) != 24 or len(b) != 24 or a[-1][0][:5] != b[-1][0][:5]:
            continue
        common = a[-1][1].keys() & b[-1][1].keys()
        if len(common) < 2:
            continue
        observations = breadth(
            [(t, {c: values[c] for c in common}) for t, values in (a[-1], b[-1])]
        )
        rows.append([g["name"], len(common), *observations])
    return rows


def calculate(root, day, previous, prior_date=None):
    gaps, sections = [], []
    data = daily(root, day, gaps)

    def add(title, columns, rows, note):
        sections.append(
            {"title": title, "columns": columns.split("|"), "rows": rows, "note": note}
        )
        if not rows:
            gaps.append(title + " 未计算")

    a = optional(gaps, "竞价", lambda: auction(data, day, previous, gaps), [])
    baseline = []
    src = data.get("course-opening-auction", {})
    selection = src.get("selection", {})
    codes = (
        {m["code"] for m in selection.get("members", [])}
        if selection.get("as_of_date") == previous
        else set()
    )
    for c, q in src.get("observations", {}).items():
        ref = src.get("independent_daily_reference", {}).get(c, {})
        if (
            c in codes
            and ref.get("code") == c
            and q.get("status") == "matched"
            and q.get("trade_date") == day == ref.get("trade_date")
            and c not in src.get("auction_source_conflicts", {})
            and c not in src.get("reference_conflicts", {})
            and ref.get("open") == q.get("price")
            and ref.get("pre_close") == q.get("pre_close")
        ):
            value = optional(
                gaps, c + " 竞价基准", lambda q=q: pct(q["price"], q["pre_close"])
            )
            if value is not None:
                baseline.append(value)
    for row in a:
        row.insert(3, round(row[2] - median(baseline), 2) if baseline else None)
    add(
        "竞价与全天反馈",
        "标的|身份|竞价 %|相对样本 pp|09:35|09:45|10:00|收盘",
        a,
        (
            f"事前名单中核验竞价的 {len(baseline)} 只为中位数基准。"
            if baseline
            else "基准未计算。"
        )
        + "竞价相对昨收，后四项为相对竞价的涨跌幅（%）。盘后回放，不代表当时可见的预期。",
    )
    stages, follow = optional(
        gaps, "题材", lambda: themes(data, day, previous, gaps), ([], [])
    )
    add(
        "题材日内变化",
        "范围|有效/名单|早盘|午前|末次|判断",
        stages,
        "各格为采样时间、上涨数、涨跌幅中位数。固定全时点有效成员。首末上涨占比变化至少10个百分点且中位数同向才标扩散或收缩。点名组不代表全板块。",
    )
    prior = optional(
        gaps,
        "跨日对照",
        lambda: comparable_prior(
            root, previous, data.get("theme-intraday-breadth", {}), prior_date
        ),
        [],
    )
    add(
        "跨日持续性",
        "同一概念|共同样本|" + previous + "|" + day,
        prior,
        "仅比较两个连续开放日同一时刻的末次采样，使用两日共同有效成员。名单变化或点名组不拼接。",
    )
    add(
        "首封前后，其他成员有没有跟上",
        "首封股|范围|首次封板|对照数|之前|之后|约半小时后",
        follow,
        "剔除首封股自身。前后各取11分钟内最近样本，半小时取25至35分钟内实测点。依次为时间、上涨数、中位涨幅。无法排除共同催化或大盘影响。",
    )
    pool, count = sample(data, previous, gaps)
    board = dict(events(data.get("course-board-events", {})))
    rows = []
    for code, name in pool.items():

        def one(code=code):
            p = ticks.load_archived_stock_ticks(
                code, day, archive_root=root / "stock-ticks"
            )["payload"]
            validate_tick(p, day, code)
            return breakdown(p, board.get(code, {}).get("events", []))

        line = optional(gaps, code + " 分笔", one)
        if line:
            rows.append([name + " " + code, *line])
    add(
        "分歧与回封",
        "标的|尾盘额占比 %|首次开板|下一次回封|区间万元|相对封板最低 %",
        rows,
        f"前夜核心优先，再取前夜组内有开板路径的沪深股。命中 {count} 只，选取 {len(pool)} 只，对账通过 {len(rows)} 只。尾盘为14:30起至收盘，占09:30起成交额。未回封时算至收盘。无核验事件留缺。",
    )
    current = optional(gaps, "热榜", lambda: hot(root, day), {})
    old = optional(gaps, "前日热榜", lambda: hot(root, previous), {})
    ranks = [
        [
            x["name"] + " " + c,
            old.get(c, {}).get("rank", "榜外" if old else None),
            x["rank"],
            old[c]["rank"] - x["rank"] if c in old else None,
        ]
        for c, x in sorted(current.items(), key=lambda kv: kv[1]["rank"])
    ]
    add(
        "人气变化",
        "同花顺热榜|上日|当日|上升名次",
        ranks,
        "Top30，榜外不补排名。两期都在榜才计算名次变化。",
    )
    rows = []
    for code in options.DEFAULT_UNDERLYINGS:
        item = optional(gaps, code + " 期权", lambda code=code: option(root, day, code))
        if item:
            rows.append(
                [
                    item["underlying_name"] + " " + code,
                    item["near_month"],
                    item["near_atm"]["atm_iv_pct"],
                    item["next_atm_iv_pct"],
                    item["term_spread_pp"],
                    item["skew"]["skew_25d_pp"],
                    item["near_pcr"]["volume_pcr"],
                    item["near_pcr"]["oi_pcr"],
                ]
            )
            if not item["complete"] or None in rows[-1]:
                gaps.append(code + " 期权指标不全")
    add(
        "期权风险定价",
        "ETF|近月|近月IV %|次月IV %|近减次 pp|25D偏度 pp|成交PCR|持仓PCR",
        rows,
        "新浪盘后快照，各合约为当日各自最近报价。偏度为认沽减认购，PCR 为近月认沽与认购之比。单日水平不定性风险高低。",
    )
    products = data.get("domestic-index-futures", {}).get("products", {})
    add(
        "期现对照",
        "期指合约|基差（点）",
        [
            [c, v]
            for key in ("IF", "IM")
            for c, v in products.get(key, {}).get("basis_points", {}).items()
        ],
        "同日合约价格减对应指数现货，各品种点数不可直接比较。",
    )

    def survey_rows():
        s = survey.load_archived_survey_scan(
            day, archive_root=root / "institution-survey"
        )["report"]
        if s["end_date"] != day or s["days"] != 7 or s["include_briefings"]:
            raise ValueError
        if not s["prev_window_complete"] or s["overview"]["sector_unmapped_companies"]:
            gaps.append("调研上期或行业映射不完整")
        return [
            [r["sector"], r["total_orgs"], r.get("delta_orgs")]
            for r in s["top_sectors"][:8]
        ]

    add(
        "机构调研",
        "申万二级|本期机构家次|环比增减",
        optional(gaps, "机构调研", survey_rows, []),
        "东财按公告日近7个自然日对照前7日，剔除纯说明会及路演。家次非去重机构数，不代表持仓。",
    )
    rows = []
    for r in optional(gaps, "堆量", lambda: volume_rows(root, day), [])[:5]:
        c = r["code"]
        item = optional(gaps, c + " 筹码", lambda c=c: chip(root, day, c))
        if item:
            before = optional(
                gaps, c + " 前日筹码", lambda c=c: chip(root, previous, c)
            )
            if any(x and (x["fallback"] or x["missing"]) for x in (item, before)):
                gaps.append(c + " 筹码换手率有降级或缺失，详见原始归档")
            rows.append(
                [
                    r["name"] + " " + c,
                    r["start_date"],
                    item["avg_cost"],
                    item["peak_price"],
                    before["concentration_70_pct"] if before else None,
                    item["concentration_70_pct"],
                    item["profit_ratio_pct"],
                    "换手不足" if item["window_turnover_warning"] else "—",
                ]
            )
    add(
        "堆量与筹码估算",
        "标的|堆量起日|均价|筹码峰|上日70%集中度|当日70%集中度|获利 %|提示",
        rows,
        "当日结束的堆量候选取源文件前5只。180自然日、前复权、优先自由流通换手模型估算，集中度单位为%，数值越小越集中。",
    )
    return {
        "trade_date": day,
        "previous": previous,
        "sections": sections,
        "gaps": gaps,
        "status": "source_failed"
        if not any(s["rows"] for s in sections)
        else "partial"
        if gaps
        else "complete",
    }


def cell(v):
    if isinstance(v, (list, tuple)):
        return f"{v[0]} · {v[1]}家 · {v[2]:+.2f}%"
    return "未计算" if v is None else str(v)


def table(sec, expanded=False):
    head = "".join("<th>" + escape(str(x)) + "</th>" for x in sec["columns"])
    body = "".join(
        "<tr>" + "".join("<td>" + escape(cell(v)) + "</td>" for v in row) + "</tr>"
        for row in sec["rows"]
    )
    content = (
        (
            '<div style="overflow-x:auto"><table><thead><tr>'
            + head
            + "</tr></thead><tbody>"
            + body
            + "</tbody></table></div>"
        )
        if body
        else "<p>未计算</p>"
    )
    return (
        "<details"
        + (" open" if expanded else "")
        + "><summary>"
        + escape(sec["title"])
        + "</summary><p>"
        + escape(sec["note"])
        + "</p>"
        + content
        + "</details>"
    )


def coverage(rows):
    return f"{sum(r[3] is not None for r in rows)}/{len(rows)}" if rows else "未计算"


def overview(report):
    return "".join(
        "<p>[判断] " + escape(line) + "</p>" for line in report.get("insights", [])
    )


def compact(report):
    # 正式复盘只展示三项核心问题，完整明细在本机单独查看。
    day = escape(report["trade_date"])
    auction_rows, stages, _, follow = report["sections"][:4]
    parts = []
    for sec in (auction_rows, stages, follow):
        rows = sec["rows"]
        lines = []
        if sec is auction_rows:
            lines = [
                f"{r[0]}　竞价 {r[2]:+.2f}% · 对竞价 10点 {r[6]:+.2f}% / 收盘 {r[7]:+.2f}%"
                for r in rows[:7]
            ]
        elif sec is stages:
            lines = [
                f"{r[0]}　{r[1]} 只 · 上涨 {r[2][1]} → {r[4][1]} 家 · [判断] {cell(r[5])}"
                for r in rows[:6]
            ]
        else:
            lines = [
                f"{r[0]}　{r[1]} · {r[2]} 首封，剔除自身后 {r[3]} 只中上涨 {r[4][1]} → {r[5][1]} 家"
                for r in rows
                if r[3] is not None
            ][:6]
        parts.append(
            "<p><strong>"
            + escape(sec["title"])
            + "</strong> · "
            + (f"{len(lines)}/{len(rows)} 条" if rows else "无可用样本")
            + "</p><p>"
            + ("<br>".join(map(escape, lines)) or "未计算")
            + "</p>"
        )
    return (
        f'<details class="evidence" data-market-followup="{day}" data-as-of="{day}" data-items="3" data-evidence-kind="market-followup"><summary>盘面跟踪 3 项 · {day} · 首封前后可比 {coverage(follow["rows"])} · {report["status"]}</summary>'
        + overview(report)
        + "".join(parts)
        + "<p>来源为事前名单、竞价与分钟交集、封板事件和同日题材采样。首封前后各11分钟内取最近样本，不推断因果。首末上涨占比变化至少10个百分点且中位数同向才标扩散或收缩。</p></details>"
    )


def highlights(sections):
    lines = []
    matched = [r for r in sections[0]["rows"] if r[1] == "核心"]
    if matched:
        stronger = sum(r[7] > 0 for r in matched)
        weaker = sum(r[7] < 0 for r in matched)
        lines.append(
            f"相对竞价，{len(matched)} 只事前核心收盘走高 {stronger} 只、持平 {len(matched) - stronger - weaker} 只、走低 {weaker} 只。"
        )
    for name, n, a, b in sections[2]["rows"][:3]:
        lines.append(
            f"{name}两日共同样本 {n} 只，{b[0][:5]} 上涨家数 {a[1]} → {b[1]}，中位涨幅 {a[2]:+.2f}% → {b[2]:+.2f}%。"
        )
    pairs = [r for r in sections[3]["rows"] if r[3] is not None and r[6] is not None]
    if pairs:
        more = [r for r in pairs if r[5][1] > r[4][1] and r[5][2] > r[4][2]]
        held = sum(r[6][1] > r[4][1] and r[6][2] > r[4][2] for r in more)
        lines.append(
            f"{len(pairs)} 条首封与题材配对有三个采样点。剔除首封股后，{len(more)} 条的上涨数和中位涨幅同步增加，其中 {held} 条约半小时后仍高于首封前。配对可能重叠，不代表因果。"
        )
    return "".join("<p>" + escape(line) + "</p>" for line in lines)


def render(report):
    day = escape(report["trade_date"])
    sections = report["sections"]
    note = escape("；".join(report["gaps"]))
    return (
        '<div data-market-followup="'
        + day
        + '"><h3>竞价、题材跟随与风险定价 · '
        + day
        + "</h3><p>[事实] "
        + escape(report["status"])
        + " · "
        + (
            str(len(sections[0]["rows"])) + " 只竞价回放"
            if sections[0]["rows"]
            else "竞价未计算"
        )
        + " · "
        + (
            str(len(sections[1]["rows"])) + " 组题材"
            if sections[1]["rows"]
            else "题材未计算"
        )
        + " · 首封前后可比 "
        + coverage(sections[3]["rows"])
        + "</p>"
        + overview(report)
        + highlights(sections)
        + "".join(table(s, i < 2) for i, s in enumerate(sections))
        + (
            "<details><summary>覆盖缺口</summary><p>" + note + "</p></details>"
            if note
            else ""
        )
        + "</div>"
    )


def review_fragment(day, db_path, root=ROOT):
    if not (root / "market-followup" / day / "receipt.json").exists():
        return "", "尚无采集回执，未计算"
    try:
        with closing(get_readonly_connection(db_path)) as conn:
            cal = calendar(conn, day)
        if not cal["is_open"]:
            return "", "非开放日"
        receipt = read(root / "market-followup" / day / "receipt.json", day)
        if (
            receipt["schema"] != "market-followup-v1"
            or receipt["previous"] != cal["previous"]
            or receipt["status"] not in ("partial", "complete")
        ):
            return "", "采集失败或回执日期不符，未计算"
        report = calculate(root, day, cal["previous"], cal["history"][-2])
        enrich(report, root, cal, db_path, hot, chip, option)
        if receipt["status"] == "partial" and report["status"] == "complete":
            report["status"] = "partial"
        gap = report["status"] if report["status"] != "complete" else ""
        return compact(report), gap
    except INVALID:
        return "", "盘面跟踪未通过核验"


def page(title, body):
    return (
        """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
    <title>"""
        + escape(title)
        + """</title><style>
    body{max-width:1100px;margin:auto;padding:18px;color:#163144;background:#f6f8fa;font:15px/1.65 system-ui}
    details{background:white;padding:16px;border:1px solid #dae3e7;border-radius:12px;margin:12px 0}
    summary{font-weight:650;cursor:pointer;color:#125960}p{color:#526778}table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
    td,th{text-align:right;white-space:nowrap;padding:9px;border-bottom:1px solid #e5ebee}th{background:#eef6f5}
    td{max-width:32em;white-space:normal;overflow-wrap:break-word;min-width:5em}td:first-child{min-width:8em}th{white-space:nowrap}
    td:first-child,th:first-child{text-align:left}h3{font-size:22px}</style><body>"""
        + body
        + "</body></html>"
    )


def build(root, day, cal, actor):
    report = calculate(root, day, cal["previous"], cal["history"][-2])
    enrich(report, root, cal, None, hot, chip, option)
    base = root / "market-followup" / day
    seal(base / "analysis.json", report, actor)
    atomic_write_text(base / "index.html", page(day + " 盘面跟踪", render(report)))
    print("build", day, report["status"], base / "index.html")
    return report["status"]
