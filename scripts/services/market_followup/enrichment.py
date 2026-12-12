"""整合盘面观察与历史回看。这里只接触公开行情。"""

from contextlib import closing

from db.connection import get_readonly_connection
from services.board_break_intraday.data import calendar

from . import crosscheck, studies
from .history import BAD, adjustment_factors, history


def insights(today):
    out = []
    for key, title in (
        ("auction", "竞价"),
        ("phase", "概念阶段"),
        ("leadership", "首封配对"),
    ):
        rows = today.get(key, [])
        index = 6 if key == "auction" else -1
        counts = {}
        for row in rows:
            label = row[index]
            if label:
                counts[label] = counts.get(label, 0) + 1
        if rows:
            text = "、".join(f"{k} {v}" for k, v in counts.items())
            out.append(
                f"{title}可判定 {sum(counts.values())}/{len(rows)}"
                + ("，" + text if text else "")
                + "。"
            )
    return out


def enrich(report, root, cal, db_path, hot, chip, option):
    days = [*cal["history"], report["trade_date"]]
    gaps = report["gaps"]

    def collect(name, fn, default):
        try:
            return fn()
        except BAD:
            gaps.append(name + " 缺失或未通过核验")
            return default

    def add(title, cols, rows, note):
        report["sections"].append(
            {"title": title, "columns": cols.split("|"), "rows": rows, "note": note}
        )
        if not rows:
            gaps.append(title + " 未计算")

    hots = {}
    for d in days:
        try:
            hots[d] = hot(root, d)
        except BAD:
            continue
    with closing(get_readonly_connection(db_path)) as conn:
        conn.execute("BEGIN")
        warmup = collect(
            "历史基准日历", lambda: calendar(conn, days[0])["history"][-10:], []
        )
        frames = history(conn, warmup[-2:] + days)
        factors = collect(
            "筹码复权", lambda: adjustment_factors(conn, warmup[-1:] + days), {}
        )
        survey = collect(
            "调研交叉",
            lambda: crosscheck.institutions(root, conn, days, frames, gaps),
            [],
        )
    today, stats, records, sources = collect(
        "历史回验",
        lambda: studies.evaluate(root, frames, warmup + days, hots, chip, factors),
        ({}, [], [], {}),
    )
    available = sum(d in frames for d in days)
    if available != len(days):
        gaps.append(f"盘后归档 {available}/{len(days)} 日")
    for key, title in (
        ("course-opening-auction", "竞价"),
        ("course-core-minutes", "分钟"),
        ("course-board-events", "事件"),
        ("theme-intraday-breadth", "题材"),
    ):
        n = len(sources.get(key, []))
        if n < len(days) - 1:
            gaps.append(f"历史{title}可读档 {n}/{len(days) - 1} 日，含部分覆盖")
    for key, invalid in sources.items():
        if key.endswith("-invalid"):
            gaps.append(key + " 核验失败 " + "、".join(invalid))
    if any(
        not f.get("price_status") or f["price_status"] == "partial"
        for f in frames.values()
    ):
        gaps.append("部分历史个股涨跌覆盖不全，回看仅纳入逐日有效行情")
    report.update(
        method="market-studies-v2",
        observations=records,
        history_sources=sources,
        daily_sources={
            d: {
                "sha256": f["sha"],
                "prices": f["price_status"],
                "same_day": f["same_day"],
            }
            for d, f in frames.items()
        },
        insights=insights(today),
    )
    for key, label, col in (
        ("auction", "竞价基准", 6),
        ("phase", "阶段", -1),
        ("leadership", "带动性", -1),
        ("chips", "筹码迁移", -1),
        ("tape", "分笔形态", 1),
    ):
        rows = today.get(key, [])
        ok = sum(r[col] is not None for r in rows)
        if ok < len(rows):
            gaps.append(f"{label}可判定 {ok}/{len(rows)}")
    add(
        "竞价相对历史基准",
        "标的|分组|历史覆盖|竞价 %|基准 %|偏差 pp|[判断]|10点 %|收盘 %",
        today.get("auction", []),
        "前10个开放日同板型、同昨涨停状态的逐日中位数再取中位，至少3日15只次。偏差达到正负1个百分点才标高低。后两项相对竞价，仅用于回看。",
    )
    add(
        "此前同类竞价之后的表现",
        "[判断]|只次|分钟齐全|有效天数|10点走高 %|中位 %|收盘走高 %|中位 %",
        today.get("continuation", []),
        "不含当天。逐日只用此前最多10日建立基准。10点和收盘分别与竞价比较，至少5只次且覆盖3日才算比例。",
    )
    add(
        "首封先后关系",
        "标的|范围|首封|对照数|之前 Δ家|之后 Δ家|半小时 Δ家|时点、上涨家数及中位涨幅|[判断]",
        today.get("leadership", []),
        "比较首封前两次、首封后及约半小时四个时点，剔除自身后至少3只。上涨占比增5个百分点且中位涨幅增0.15个百分点为扩散。之前为相邻前两次之差，之后和半小时相对首封前。先后关系不能证明因果。",
    )
    add(
        "五分钟量价形态",
        "标的|[判断]|起点|窗内涨跌 %|依据",
        today.get("tape", []),
        "每种取首次。跌至少1.5%后下一窗收复一半，或涨至少1%后缩量至六成以内回踩不超1.5%，或成交达前三窗中位两倍而涨跌不超0.3%。按同半日连续窗口比较。",
    )
    add(
        "题材阶段",
        "概念|前两日 %|上日 %|当日 %|净额 亿|上日判断|当日判断",
        today.get("phase", []),
        "当日题材榜中有完整成分的概念。按同花顺同代码连续三日涨跌与净额分类。阶段是观察标签，未进入榜单不能据此判为退潮。",
    )
    add(
        "题材内前排变化",
        "概念|口径|上日|当日|容量可判定/成分（昨→今）|[判断]",
        today.get("positions", []),
        "分别看最高连板、最早首封、已覆盖上涨股最高成交额和热榜最前。容量可判定指有涨跌幅且上涨时有成交额。并列全列，成分变动影响可比性时留缺。",
    )
    add(
        "人气和价格",
        "标的|过去6日名次|当日涨跌 %|[判断]",
        studies.popularity(frames, days, hots),
        "只观察当日热榜前30。反向只比较连续两日都在榜的对象。",
    )
    add(
        "堆量样本近三日筹码对照",
        "标的|连续样本|70%集中度 %|同基准筹码峰|[判断]",
        today.get("chips", []),
        "截止当日三次独立估算。各日筹码峰乘该日因子再除以末日因子。缺因子、换手降级或窗口换手不足均不判断。",
    )
    add(
        "调研与研报、业绩、资金",
        "标的|行业|家次|行业变化|前5日券商|近5日券商|报告期|公告日|归母同比 %|成交额日差 亿|融资净买入 日期及万元|最近机构榜 日期及净额 万|[判断]",
        survey,
        "调研前十。研报按股票及机构去重，归母变化除以上年同期绝对值。融资取当日或上个开放日已披露的买入减偿还。近5日机构榜只取最近上榜日金额无冲突的记录，未上榜不补零。成交额不等于净流入。",
    )
    add(
        "跨市场背离",
        "对象|事实日|指数或IF|对照|[判断]",
        collect("背离", lambda: crosscheck.risk(root, frames, days, gaps), []),
        "期现比较小盘减大盘的现货涨幅差与同期基差率差。融资和ETF按各自披露日对照，份额与价格反向不代表资金意图。",
    )
    note = "分位为此前20个开放日中不超过当日值的有效日占比，至少10日。"
    add(
        "指数涨跌与市场广度分位",
        "指标|当日 %|历史天数|分位 %",
        crosscheck.index_ranks(frames, days),
        note,
    )
    add(
        "期权波动率分位",
        "ETF|现货 %|近月IV %|同月日差 pp|历史天数|分位 %|[判断]",
        collect(
            "期权分位", lambda: crosscheck.option_context(root, days, option, gaps), []
        ),
        note
        + "只用已核验全链。日差要求相邻日且同到期月，IV变化至少1个百分点才标同向变化。",
    )
    for split, title in ((False, "历史回看"), (True, "按当日市场环境拆分")):
        add(
            title,
            "观察模式|环境|总只次|后1日|后3日|后5日",
            [r for r in stats if (r[1] != "全部") == split],
            f"{days[1]} 至 {days[-1]}。每个模式同日同股去重。各格为有效/到期只次、有效信号天数及从信号日收盘起的累计涨跌。至少5只次且3日才算中位及上涨率。资料可能事后归档，含重叠窗口，不代表可交易收益。",
        )
    if report["status"] == "complete" and gaps:
        report["status"] = "partial"
