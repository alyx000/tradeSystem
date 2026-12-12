"""净值、订单、信号和分组对照的离线视图。"""

from __future__ import annotations

from collections import defaultdict
from statistics import median

from .charts import intervals, series
from .formatting import (
    AXES,
    SLOT,
    STATUS,
    cell,
    details,
    heat,
    interval,
    level,
    notes,
    num,
    pct,
    region,
    ret,
    table,
)

METRICS = (
    ("initial_cash", "期初资金", "final_equity", "期末权益"),
    ("final_cash", "期末现金", "open_positions", "未平仓只数"),
    ("total_return", "区间收益", "annualized", "年化收益"),
    ("max_drawdown", "最大回撤", "calmar", "Calmar"),
    ("sharpe", "夏普比率", "sortino", "Sortino"),
    ("win_rate", "平仓胜率", "payoff", "盈亏比"),
    ("profit_factor", "Profit Factor", "max_losing_streak", "最长连亏"),
    ("avg_hold", "平均持有日", "round_trips", "完整平仓"),
    ("turnover", "双边换手", "utilization", "资金利用率"),
    ("benchmark_return", "上证指数", "excess", "相对超额"),
    ("orders", "委托数", "trades", "成交笔数"),
    ("partial_fills", "部分成交", "failure_rate", "未成交率"),
    ("fees", "显性费用", "slippage", "滑点估算"),
    ("commission", "佣金", "tax", "印花税"),
    ("transfer", "过户费", "pending", "越过期末的信号"),
)
PERCENT = {
    "total_return",
    "annualized",
    "max_drawdown",
    "win_rate",
    "turnover",
    "utilization",
    "benchmark_return",
    "excess",
    "failure_rate",
}


def number(m, key):
    return (pct if key in PERCENT else num)(m[key])


def portfolio(m, t, p):
    entry = (
        "下一开放日 09:32 至 09:42 累计量额差"
        if p["entry"] == "next-window"
        else "信号可用后第一根完整交易分钟"
    )
    stop = (
        f"收盘触及 {pct(p['stop_loss'], 1)} 后下个开放日尝试退出"
        if p["stop_loss"]
        else "未设止损"
    )
    basis = f"{entry}，模拟持有 {p['hold']} 个开放日，{stop}。按窗口均价计滑点和费用。"
    body = series(t["equity"], m["initial_cash"]) + series(
        t["equity"], m["initial_cash"], True
    )
    if not m["trades"]:
        body = '<p class="note">没有成交，区间表现不计。现金账在归档中保留。</p>'
    body += notes(m["warnings"]) if m["warnings"] else ""
    body += table(
        ["指标", "值", "指标", "值"],
        (
            [cell(x), cell(number(m, a)), cell(y), cell(number(m, b))]
            for a, x, b, y in METRICS
        ),
        "日末权益与完整平仓统计",
    )
    monthly = defaultdict(dict)
    for r in m["months"]:
        monthly[r["period"][:4]][int(r["period"][-2:])] = r["return"]
    if monthly:
        body += table(
            ["年份", *[f"{n} 月" for n in range(1, 13)]],
            (
                [cell(yr), *[heat(d.get(i)) for i in range(1, 13)]]
                for yr, d in monthly.items()
            ),
            "月度收益 · 仅为区间内交易日",
        )
        body += details(
            "月度、季度和年度起止与实际天数",
            table(
                ["周期", "起日", "止日", "开放日", "收益率"],
                (
                    [
                        cell(r["period"]),
                        cell(r["start"]),
                        cell(r["end"]),
                        cell(r["days"]),
                        ret(r["return"]),
                    ]
                    for key in ("months", "quarters", "years")
                    for r in m[key]
                ),
            ),
        )
    body += details(
        "逐日现金、应收与持仓估值",
        table(
            [
                "日期",
                "现金",
                "市值",
                "应收",
                "权益",
                "日收益",
                "回撤",
                "仓位",
                "可卖股数",
            ],
            (
                [
                    cell(r["day"]),
                    *[
                        cell(num(r[k]))
                        for k in ("cash", "market_value", "receivable", "nav")
                    ],
                    *[ret(r[k]) for k in ("return", "drawdown", "exposure")],
                    cell(num(r["sellable"])),
                ]
                for r in t["equity"]
            ),
            cls="long",
        ),
    )
    return region("nav", "组合净值与回撤", basis, body)


def order_reason(reason):
    if not reason:
        return None
    if "not enough money" in reason:
        return "预算不足，按可用资金撮合"
    if "volume" in reason:
        return "触及窗口成交量参与上限"
    return reason


def execution(t, p):
    names = {s["signal_id"]: s["name"] for s in t["signals"]}
    assign = (
        "同一窗口等权"
        if p["allocation"] == "equal"
        else "每笔初始资金的 " + pct(p["weight"], 1)
    )
    subtitle = f"{assign}，开仓预算上限 {pct(p['max_exposure'], 1)}，参与率 {pct(p['participation'], 2)}，单边滑点 {p['slippage_bps']:g} 基点。同窗先冻结委托，同日卖出款不再开仓。"

    def name(r):
        return cell(names.get(r["signal_id"], "") + " " + r["code"])

    def side(r):
        return cell(
            "买入"
            if r["side"] == "buy"
            else {"stop": "止损退出", "hold": "到期退出"}.get(r["trigger"], "卖出")
        )

    body = table(
        [
            "证券",
            "成交时间",
            "方向",
            "数量",
            "成交价",
            "金额",
            "费用",
            "滑点",
            "已实现盈亏",
            "持有日",
        ],
        (
            [
                name(r),
                cell(r["at"][5:19].replace("T", " ")),
                side(r),
                *[
                    cell(num(r[k]))
                    for k in (
                        "qty",
                        "price",
                        "amount",
                        "cost",
                        "slippage",
                        "realized",
                        "hold",
                    )
                ],
            ]
            for r in t["trades"]
        ),
        cls="long",
    )
    body += details(
        "全部委托及未成交原因",
        table(
            [
                "证券",
                "方向",
                "实际可用",
                "窗口开始",
                "委托时钟",
                "下单股数",
                "成交股数",
                "状态",
                "原因",
            ],
            (
                [
                    name(r),
                    side(r),
                    *[
                        cell(r[k][:19].replace("T", " ") if r[k] else None)
                        for k in ("available_at", "window_start", "at")
                    ],
                    cell(r["qty"]),
                    cell(r["filled"]),
                    cell(
                        "部分成交"
                        if r["status"] == "partial"
                        else STATUS.get(r["status"], r["status"])
                    ),
                    cell(order_reason(r["reason"]), kind="full", title=r["reason"]),
                ]
                for r in t["orders"]
            ),
            cls="long",
        ),
    )
    if t["positions"]:
        body += details(
            "期末仍持有的证券",
            table(
                ["证券", "入场日", "股数", "含费成本", "收盘价", "待退出"],
                (
                    [
                        name(r),
                        cell(r["entry_day"]),
                        cell(r["qty"]),
                        cell(num(r["basis"])),
                        cell(num(r["mark"])),
                        cell(r["exit_pending"]),
                    ]
                    for r in t["positions"]
                ),
            ),
        )
    if t["rights"]:
        body += details(
            "持仓权益明细",
            table(
                ["代码", "除权日", "登记股数", "变动后股数", "应收", "到账日"],
                (
                    [
                        cell(r[k])
                        for k in (
                            "code",
                            "ex_day",
                            "old_qty",
                            "new_qty",
                            "receivable",
                            "pay_day",
                        )
                    ]
                    for r in t["rights"]
                ),
            ),
        )
    return region("fills", "模拟成交与委托", subtitle, body)


def _estimates(records, title="", *, format_value=pct):
    return table(
        ["指标或组别", "日等权均值", "有效数", "日期数", "95% 区间"],
        (
            [
                cell(k),
                cell(format_value(v["mean"])),
                cell(v["n"]),
                cell(v["days"]),
                cell(interval(v, format_value)),
            ]
            for k, v in records
        ),
        title,
        cls="long",
    )


def _matrix(groups, metrics):
    return table(
        ["分组", "总人次", *metrics.values()],
        (
            [
                cell(g["title"]),
                cell(g["count"]),
                *[
                    heat(
                        v["mean"],
                        f"{pct(v['mean'])} · {v['n']}" if v["n"] else None,
                        f"{v['days']} 日，95% 区间 {interval(v)}",
                    )
                    for v in (g["metrics"][key] for key in metrics)
                ],
            ]
            for g in groups
        ),
        cls="long",
    )


def study(s, t):
    groups = s["groups"]
    focus = s["selected"]
    metrics = s["metrics"]
    body = _estimates(
        [(v, focus["metrics"][k]) for k, v in metrics.items()],
        f"本次入选 {focus['count']} 人次 · 不扣成本",
    )
    body += '<p class="note">分钟从实际可用后第一根完整交易分钟的开盘价计算。收盘和跨日反馈以原信号截止价为参照，跨日按同一时点复权因子换算。高开对照次日参考昨收，涨停按次日实际收盘，MFE 和 MAE 取后五个完整开放日的最高与最低相对变化。</p>'
    selected = {
        "ranked",
        "pk1",
        "pk3",
        "pk5",
        "observed",
        "rejected",
        "mechanical1",
        "open-review-5m",
        "open-review",
        "tail",
        "all",
    }
    points = [
        (g["title"], g["metrics"]["t1"])
        for g in groups
        if g["key"] in selected
        or g["key"].startswith(("daily-leaders", "trend-leader", "emotion-leader"))
    ]
    if any(r["n"] for _, r in points):
        body += "<h3>T+1 反馈分布</h3>" + intervals("T+1 信号反馈", points)
        body += '<p class="note">实心点与横线为均值和 95% 日期簇自助区间。空心点只有均值。样本构成不同，另见同榜对照。</p>'
    body += "<h3>全量分组 · 均值与有效人次</h3>" + _matrix(
        groups, {k: metrics[k] for k in ("m1", "close", "t1", "t3", "t5")}
    )
    body += details("展开全部 15 个指标及分母", _matrix(groups, metrics))
    body += details(
        "逐项核对每组的日期数和置信区间",
        "".join(
            details(
                g["title"],
                _estimates([(v, g["metrics"][k]) for k, v in metrics.items()]),
            )
            for g in groups
        ),
    )
    body += details(
        "逐股信号、版本、时刻与反馈",
        table(
            [
                "证券",
                "事实日",
                "时段",
                "可用时刻",
                "原名次",
                "机械名次",
                "原 AI",
                "正式观察",
                "T+1",
                "完整度",
                "版本",
            ],
            (
                [
                    cell(r["name"] + " " + r["code"]),
                    cell(r["day"]),
                    cell(SLOT.get(r["stage"], r["stage"])),
                    cell(r["available_at"][:19].replace("T", " ")),
                    cell(r["rank"]),
                    cell(r["mechanical_rank"]),
                    cell(r["ai"]),
                    cell({True: "是", False: "否", None: None}[r["observed"]]),
                    ret(v["t1"]),
                    cell(STATUS.get(r["status"])),
                    cell(r["version"]),
                ]
                for r, v in zip(t["signals"], t["labels"], strict=True)
            ),
            cls="long",
        ),
    )
    text = region(
        "signals",
        "信号研究",
        "先对同日人次等权，再在日期之间等权。至少五日才按日期整簇重采样 1,000 次。分组全表以原候选为分母，部分批次单列。",
        body,
    )
    if not any(g["key"] == "board-break" for g in groups):
        return text
    rows = [(r["title"], r["metrics"]["t1"]) for r in s["contrasts"]]
    body = intervals("同榜 T+1 平均差", rows)
    body += _estimates(rows, "T+1 差值 · 有效数按同榜批次计")
    pair_names = {
        "0935-0940": "09:35 − 09:40",
        "0935-tail": "09:35 − 14:50",
        "0940-tail": "09:40 − 14:50",
    }
    pairs = [(pair_names[k], v["t1"]) for k, v in s["pairs"].items()]
    body += _estimates(pairs, "时段差值 · 有效数按同日同股配对计")
    body += '<p class="note">09:35 与 09:40 还需共用父批次。早晚无同日同股配对时不作差。行业优先对纯量价仅采用全榜行业证据完整的批次。正式名单外包含未通过父名单门槛及证据不足的对象，明确不纳入另列。</p>'
    body += _estimates(
        [(v, s["rank_ic"][k]) for k, v in metrics.items()],
        "排名与后续反馈的 Spearman 相关 · 越靠前取值越大",
        format_value=lambda v: "—" if v is None else f"{v:.3f}",
    )
    body += details(
        "所有同榜及时段差值的 15 项统计",
        "".join(
            details(label, _estimates([(v, scores[k]) for k, v in metrics.items()]))
            for label, scores in [
                *((r["title"], r["metrics"]) for r in s["contrasts"]),
                *((pair_names[k], v) for k, v in s["pairs"].items()),
            ]
        ),
    )
    return text + region(
        "paired",
        "断板反包 · 同榜与同股对照",
        "只在全榜成员均有该项反馈时计算组差，批次内等权，日内先平均再跨日等权。边界并列全部纳入，榜单未完成不取局部名次。",
        body,
    )


def trial_name(params):
    return " · ".join(f"{AXES[k]} {level(k, v)}" for k, v in params.items())


def _folds(extra):
    trials = extra["trials"]
    rows = []
    for idx, w in enumerate([extra["fixed"], *extra["folds"]]):
        pick = w["selected"]
        info = w["chosen_oos"] or {}
        rows.append(
            [
                cell(f"滚动 {idx}" if idx else "固定留出"),
                cell(w["train_start"] + " / " + w["train_end"]),
                cell(w["test_start"] + " / " + w["test_end"]),
                cell(
                    trial_name(trials[pick]["params"])
                    if pick is not None
                    else "无合格配置",
                    kind="full",
                ),
                ret(info.get("eligible_return")),
                cell(STATUS.get(info.get("ineligible"))),
                cell(info.get("round_trips")),
            ]
        )
    return table(
        ["窗口", "训练", "验证", "仅训练期选出", "验证收益", "不可计分原因", "平仓"],
        rows,
    )


def grid(extra):
    axes = extra["grid"]["axes"]
    trials = extra["trials"]
    valid = sum(t["valid_folds"] == len(extra["folds"]) for t in trials)
    body = _folds(extra)
    body += notes(extra["warnings"])
    body += details(
        "逐组核对无效参数和重复规则",
        table(
            ["序号", "参数", "未生效的参数", "等价于序号"],
            (
                [
                    cell(t["trial"]),
                    cell(trial_name(t["params"])),
                    cell("、".join(AXES[k] for k in t["inactive_axes"]) or None),
                    cell(t["equivalent_to"]),
                ]
                for t in trials
            ),
            cls="long",
        ),
    )
    body += "<h3>参数敏感性 · 滚动验证均值的中位数</h3>"
    if len(axes) >= 2:
        a, b = sorted(axes, key=lambda k: {"hold": 0, "top_k": 1}.get(k, 2))[:2]

        def box(v, w):
            group = [r for r in trials if r["params"][a] == v and r["params"][b] == w]
            scores = [
                r["oos_mean"]
                for r in group
                if r["oos_mean"] is not None
                and r["equivalent_to"] is None
                and not set(r["inactive_axes"]) & {a, b}
            ]
            value = median(scores) if scores else None
            return heat(value, f"{pct(value)} · {len(scores)}/{len(group)}")

        body += table(
            [AXES[a], *[f"{AXES[b]} {level(b, w)}" for w in axes[b]]],
            ([cell(level(a, v)), *[box(v, w) for w in axes[b]]] for v in axes[a]),
        )
    body += '<p class="note">每格展示去重后且两个参数有效的有结果组合数与原总数。先对每组可计分的验证窗取均值，再对其余参数取中位数。空格代表缺少可比收益，单窗有值也不等于稳定。</p>'
    body += table(
        ["参数", "取值", "有效 / 总组合", "中位数", "最低", "最高"],
        (
            [
                cell(AXES[k]),
                cell(level(k, r["value"])),
                cell(f"{r['n']} / {r['total']}"),
                heat(r["median"]),
                ret(r["low"]),
                ret(r["high"]),
            ]
            for k, group in extra["sensitivity"].items()
            for r in group
        ),
    )
    stable = extra["stable_regions"]
    body += f"<p>稳定相邻区间共 {len(stable)} 组。每侧须在至少两个验证窗均有可比结果，累计至少 10 次平仓，各窗收益为正、平均同窗超额非负，邻近配置均值之差不超过 1 个百分点。</p>"
    if stable:
        body += table(
            ["参数", "左端", "右端", "配置序号"],
            (
                [
                    cell(AXES[r["axis"]]),
                    cell(level(r["axis"], r["low"])),
                    cell(level(r["axis"], r["high"])),
                    cell(r["trials"]),
                ]
                for r in stable
            ),
        )
    body += details(
        "逐组查看固定与滚动样本外结果",
        table(
            [
                "序号",
                "参数组合",
                "固定留出",
                "滚动有效窗",
                "滚动平均",
                "最弱窗口",
                "配对有效窗",
                "同窗超额",
                "完整平仓",
                "显性费用",
            ],
            (
                [
                    cell(r["trial"]),
                    cell(trial_name(r["params"])),
                    ret(extra["fixed"]["validation"][r["trial"]]["eligible_return"]),
                    cell(r["valid_folds"]),
                    ret(r["oos_mean"]),
                    ret(r["oos_min"]),
                    cell(r.get("paired_folds")),
                    ret(r["oos_excess"]),
                    cell(r["round_trips"]),
                    cell(num(r["fees"])),
                ]
                for r in trials
            ),
            cls="long",
        ),
    )
    body += details(
        "逐窗查看剔除数、入选数与缺口",
        table(
            [
                "分窗",
                "序号",
                "跨界剔除人次",
                "入选",
                "完整平仓",
                "信号反馈",
                "组合收益",
                "同窗基准",
                "不可计分原因",
            ],
            (
                [
                    cell(f"滚动 {i}" if i else "固定留出"),
                    cell(r["trial"]),
                    cell(r["purged"]),
                    cell(r["selected"]),
                    cell(r["round_trips"]),
                    ret(r["signal_return"]),
                    ret(r["eligible_return"]),
                    ret(r["baseline"]),
                    cell(STATUS.get(r["ineligible"])),
                ]
                for i, w in enumerate([extra["fixed"], *extra["folds"]])
                for r in w["validation"]
            ),
            cls="long",
        ),
    )
    body += details(
        "固定留出期的市场环境分组 · 独立信号均值与日数",
        table(
            [
                "序号",
                "上涨不足半数",
                "上涨至少半数",
                "成交低于 2 万亿",
                "成交至少 2 万亿",
            ],
            (
                [
                    cell(r["trial"]),
                    *[
                        cell(f"{pct(v['mean'])} · {v['days']}")
                        for v in (
                            r["regimes"][k]
                            for k in (
                                "breadth_low",
                                "breadth_high",
                                "amount_low",
                                "amount_high",
                            )
                        )
                    ],
                ]
                for r in trials
            ),
            cls="long",
        ),
    )
    return region(
        "grid",
        "参数网格与样本外验证",
        f"{len(trials)} 组参数，{len(extra['folds'])} 个滚动验证窗，{valid} 组在全部验证窗可计分。末尾未覆盖 {extra['uncovered_tail_days']} 日。页面的组合净值仅对应输入配置。",
        body,
    )
