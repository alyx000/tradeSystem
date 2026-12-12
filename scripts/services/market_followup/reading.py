"""把现有报告行解释为读者能直接核对的短句。仅用于两份本地 HTML。"""

from collections import Counter
from statistics import median


def move(x):
    if x == 0:
        return "持平"
    return ("涨" if x > 0 else "跌") + f" {abs(x):.2f}%"


def versus(x):
    if x == 0:
        return "相同"
    return ("高" if x > 0 else "低") + f" {abs(x):.2f} 个百分点"


def performance(values):
    up = sum(x > 0 for x in values)
    down = sum(x < 0 for x in values)
    return f"{up} 只上涨，{down} 只下跌，{len(values) - up - down} 只持平"


def first_seal(r):
    stock, group, t, _, before, after, later, _, label = r
    if not label:
        return "没有足够的可比时点或对照股，无法判断先后。"
    reason = {
        "被动跟随候选": "同组股票在它封板前就已走强，封板后没有继续同步走强。",
        "主动带动候选": "它封板后同组才明显走强，约半小时后仍能看到这一变化。",
        "同步共振": "封板前后同组都在走强，难以区分谁带动了谁。",
        "短暂跟随": "封板后同组一度走强，但半小时后没能维持。",
        "独立走强": "这只股票封板时，同组上涨家数和涨跌幅中位数都没有上升。",
        "分化待核": "同组表现没有形成明确的先后关系。",
    }.get(label, "先后关系待核对。")

    def delta(x):
        return ("增加" if x > 0 else "减少") + f" {abs(x)} 家" if x else "没有变化"

    return (
        f"{stock} 在 {t} 首次封板。{reason}"
        f"剔除它后，{group}上涨家数在封板前两次采样间{delta(before)}，"
        f"封板后比封板前最后一次采样{delta(after)}，约半小时后比封板前{delta(later)}。"
    )


def history_cell(text):
    """把有效/到期分母与表现分开读。"""
    if not isinstance(text, str) or " · " not in text:
        return text
    counts, days, *parts = text.split(" · ")
    if "/" not in counts:
        return text
    valid, due = counts.split("/", 1)
    if due == "0":
        return "还没有样本到期"
    if valid == "0":
        return f"已到期 {due} 次，行情均不完整"
    result = (
        "，".join(parts)
        .replace("中位 ", "涨跌幅中位数 ")
        .replace("上涨 ", "上涨占比 ")
        .replace("未计算", "样本不足，未计算表现")
    )
    return f"{result}。到期 {due} 次，有效 {valid} 次，覆盖 {days}。"


def summary(title, rows):
    if not rows:
        return "缺少可核验的样本，未计算。"
    n = len(rows)
    first = rows[0]
    if title == "竞价与全天反馈":
        core = [r for r in rows if r[1] == "核心"]
        subset = core or rows
        low = min(subset, key=lambda r: r[7])
        return (
            f"{len(subset)} 只{'事前核心股' if core else '样本股'}有完整分钟行情。与竞价相比，收盘时 {performance([r[7] for r in subset])}。"
            f"其中，{low[0]} 竞价比昨收{move(low[2])}，收盘比竞价{move(low[7])}。"
        )
    if title == "竞价相对历史基准":
        valid = [r for r in rows if r[6]]
        if not valid:
            return f"{n} 只股票都缺少足够的同类历史样本，无法判断竞价高低。"
        c = Counter(r[6] for r in valid)
        return (
            f"{n} 只中有 {len(valid)} 只可比。与同类股票过去的竞价表现相比，"
            f"{c['高于预期']} 只偏高，{c['低于预期']} 只偏低，{c['预期内']} 只接近基准。"
        )
    if title == "此前同类竞价之后的表现":
        valid = [r for r in rows if r[6] is not None]
        if valid:
            return " ".join(
                f"竞价{r[0]}的 {r[2]} 次有效观察中，{r[6]}% 收盘高于竞价。"
                for r in valid
            )
        return "各组样本都不足以比较。每组至少需要 5 次完整观察，且分布在 3 个或更多交易日。"
    if title == "题材日内变化":
        r = next((r for r in rows if "（概念）" in r[0]), first)
        return f"{r[0]}在 {r[2][0][:5]} 有 {r[2][1]} 只上涨，到 {r[4][0][:5]} 有 {r[4][1]} 只上涨。同期涨跌幅中位数从 {r[2][2]:+.2f}% 变为 {r[4][2]:+.2f}%。"
    if title == "跨日持续性":
        name, count, old, new = first
        return f"{name}两天都能跟踪的 {count} 只股票中，{new[0][:5]} 上涨的从上个交易日的 {old[1]} 只变为当天的 {new[1]} 只。"
    if title.startswith("首封前后"):
        valid = [r for r in rows if r[3] is not None and r[6] is not None]
        if not valid:
            return "缺少封板前、封板后或约半小时后的对照，无法判断是否持续。"
        more = [r for r in valid if r[5][1] > r[4][1] and r[5][2] > r[4][2]]
        held = sum(r[6][1] > r[4][1] and r[6][2] > r[4][2] for r in more)
        return (
            f"{n} 组配对中有 {len(valid)} 组能比较三个时点。封板后，{len(more)} 组的上涨家数和涨跌幅中位数都提高了，"
            f"其中 {held} 组在约半小时后仍高于封板前。"
        )
    if title == "首封先后关系":
        valid = [r for r in rows if r[-1]]
        return f"{n} 组配对中，{len(valid)} 组能比较四个时点。" + (
            first_seal(valid[0]) if valid else "其余信息不足，不能判断先后。"
        )
    if title == "分歧与回封":
        breaks = [r for r in rows if r[2]]
        if not breaks:
            return "没有核验到开板时间。只展示已取得的尾盘成交占比。"
        return f"在 {n} 只分笔样本中，有 {len(breaks)} 只出现过开板，其中 {sum(bool(r[3]) for r in breaks)} 只之后再次封板。"
    if title == "五分钟量价形态":
        valid = [r for r in rows if isinstance(r[3], (float, int))]
        if valid:
            examples = {}
            for r in valid:
                proof = (
                    r[4]
                    .replace("下一窗回升 +", "随后五分钟回升 ")
                    .replace("前窗", "前五分钟")
                    .replace("前三窗", "前三个五分钟")
                )
                examples.setdefault(
                    r[1], f"{r[0]} 从 {r[2]} 开始的五分钟内{move(r[3])}，{proof}。"
                )
            return " ".join(examples.values())
        return (
            "有可比窗口的样本中未发现这三类形态。"
            if any(r[1] for r in rows)
            else "缺少连续可比的分笔成交窗口，无法判断。"
        )
    if title == "题材阶段":
        valid = [r for r in rows if r[-1]]
        if valid:
            label, count = Counter(r[-1] for r in valid).most_common(1)[0]
            r = next(r for r in valid if r[-1] == label)
            flow = (
                f"净流{'入' if r[4] > 0 else '出'} {abs(r[4]):g} 亿元"
                if r[4]
                else "净额为零"
            )
            lead = (
                f"[判断] {n} 个概念中，{count} 个出现分歧。它们上个交易日涨幅至少为 1%，当天则停止上涨或出现资金净流出。"
                if label == "分歧"
                else f"[判断] {n} 个概念里，{count} 个被归为“{label}”。"
            )
            return (
                lead
                + f"例如，{r[0]} 上个交易日{move(r[2])}，当天{move(r[3])}，资金{flow}。"
            )
    if title == "题材内前排变化":
        valid = [r for r in rows if r[-1]]
        changed = [r for r in valid if r[-1] in ("部分更替", "全部更替")]
        text = (
            f"{len(valid)} 项可以跨日比较，有 {len(changed)} 项的领先股票发生了变化。"
        )
        if changed:
            name, role, old, new, _, _ = changed[0]
            text += f"在{name}中，{ROLES.get(role, role)}从 {old} 变为 {new}。"
        return text
    if title == "人气变化":
        entrants = [r[0] for r in rows if r[1] == "榜外"]
        return (
            f"当天热榜前 {n} 名中，有 {sum(r[1] == '榜外' for r in rows)} 只上个交易日不在榜。"
            + (
                "新上榜的有"
                + "、".join(entrants[:3])
                + ("等。" if len(entrants) > 3 else "。")
                if entrants
                else ""
            )
            if any(r[1] is not None for r in rows)
            else "上个交易日热榜缺失，只展示当天排名。"
        )
    if title == "人气和价格":
        valid = [r for r in rows if r[-1] is not None]
        return (
            f"连续两天都在榜且有行情的 {len(valid)} 只股票中，{sum(r[-1] == '人气升、价格跌' for r in valid)} 只排名上升但股价下跌，{sum(r[-1] == '人气降、价格涨' for r in valid)} 只排名下降但股价上涨。"
            if valid
            else "没有可连续比较的排名和行情。"
        )
    if title == "堆量与筹码估算":
        return (
            f"模型估算，{first[0]} 的平均持仓成本为 {first[2]:.2f} 元，筹码最集中的价位约为 {first[3]:.2f} 元。"
            if None not in first[2:4]
            else "估算结果不完整，缺失价格不作推断。"
        )
    if title == "堆量样本近三日筹码对照":
        valid = [r for r in rows if r[-1]]
        if valid:
            r = valid[0]
            direction = {
                "连续收敛": "连续缩窄",
                "连续发散": "连续变宽",
                "震荡": "没有连续朝同一方向变化",
            }
            path = " → ".join(x + "%" for x in r[2].split(" → "))
            return f"{r[0]} 的 70% 筹码集中度为 {path}。按模型估算，主要持仓成本区间{direction[r[4].split('·')[0]]}。数值越小，筹码越集中。"
    if title == "机构调研":
        name, count, delta = first
        text = f"{name}近 7 天有 {count} 家次机构参与调研"
        return text + (
            "，缺少上期对照。"
            if delta is None
            else f"，比前 7 天{'多' if delta > 0 else '少'} {abs(delta)} 家次。"
            if delta
            else "，与前 7 天持平。"
        )
    if title == "调研与研报、业绩、资金":
        valid = [r for r in rows if r[-1]]
        if valid:
            count = sum(r[-1] == "研报扩围、盈利增长、放量" for r in valid)
            prefix = f"调研前 {n} 家公司中，{len(valid)} 家能核对研报、业绩和成交额。"
            return (
                prefix
                + (f"其中 {count} 家" if count else "其中没有一家")
                + "同时出现研报券商增加、归母净利润同比改善和成交额较上日增加。"
            )
    if title == "跨市场背离":
        return (
            " ".join(
                f"上证指数 {r[2]}，全市场{r[3].replace('上涨 ', '上涨股票占 ')}。"
                if r[0] == "上证 / 全市场"
                else f"{r[0]} 两份期指合约的基差率分别为 {r[2]} 和 {r[3]}，大小盘强弱顺序与现货涨跌幅相反。"
                if r[4] == "期现风格背离"
                else f"{r[0]} 在 {r[1]} 的两项变化方向相反（{r[2]}、{r[3]}）。"
                for r in rows
                if r[0] == "上证 / 全市场" or r[4] and "背离" in r[4]
            )
            or "不同市场按各自披露日比较，详见明细。"
        )
    if title == "指数涨跌与市场广度分位":
        valid = [r for r in rows if r[3] is not None]
        if valid:
            r = valid[0]
            return f"{r[0]}当天为 {r[1]:+.2f}%。此前 {r[2]} 个有效交易日中，有 {r[3]}% 的读数不高于当天。"
    if title == "期现对照":
        return (
            f"{first[0]} 收盘比对应指数{'高' if first[1] > 0 else '低'} {abs(first[1]):.2f} 点。其余合约按月份列在下方。"
            if first[1]
            else "正数表示期货高于现货，负数表示低于现货。"
        )
    if title == "期权风险定价":
        return (
            " ".join(
                f"{r[0]} 近月隐含波动率 {r[2]:.2f}%，次月 {r[3]:.2f}%。"
                for r in rows[:2]
                if None not in r[2:4]
            )
            or "部分合约缺少报价，暂时无法比较两个月份。"
        )
    if title == "期权波动率分位":
        count = sum(r[5] is not None for r in rows)
        return (
            f"{n} 只 ETF 中有 {count} 只可以比较历史水平。缺少 10 个有效历史交易日的标的暂不判断高低。"
            if count
            else f"{n} 只 ETF 都不足 10 个有效历史交易日。现在能看当天报价，还无法判断波动率处在历史高位还是低位。"
        )
    if title in ("历史回看", "按当日市场环境拆分"):
        usable = [r for r in rows if any("中位" in x for x in r[3:])]
        if not usable:
            return "已到期且行情完整的样本还不够，暂不计算上涨比例。"
        r = usable[0]
        h, cell = next(
            (h, x) for h, x in zip((1, 3, 5), r[3:], strict=True) if "中位" in x
        )
        mode = (
            r[0]
            .replace("上涨容量前排", "题材内上涨股中成交额最大")
            .replace("高度前排", "题材内连板数最高")
        )
        context = "所有市场环境" if r[1] == "全部" else r[1]
        return f"{n} 组中有 {len(usable)} 组样本足够，能统计至少一个期限。例如，在“{context}”下出现“{mode}”后，第 {h} 个交易日收盘时，{history_cell(cell)}"
    if title == "持仓与前夜题材":
        if any(r[2] == "未计算" for r in rows):
            return f"当天 {n} 条持仓记录，前夜题材未计算。"
        return f"当天 {n} 条持仓记录中，{sum(r[2] != '未匹配' for r in rows)} 条能在前夜题材名单中找到。名单之外的股票仍需单独核对。"
    if title == "持仓理由与变化":
        flagged = [r for r in rows if r[-1].startswith("需复核")]
        return (
            " ".join(
                f"{r[0]}需要核对原判断。{r[-1].removeprefix('需复核 · ')}。"
                for r in flagged
            )
            if flagged
            else "暂未发现可核验的提醒。请对照入场理由和失效条件，缺数据的持仓仍需人工核对。"
        )
    if title == "交易模式回看":
        return f"有 {sum(r[1] for r in rows)} 笔交易思路已完整结束，其中 {sum(r[2] for r in rows)} 笔盈利。每笔从首次买入统计到持股归零。"
    if title == "交易模式、入场环境和位置":
        valid = [r for r in rows if r[0] == "事前位置" and r[1] != "未归组"]
        return (
            " ".join(f"{r[1]}共 {r[2]} 笔，盈利 {r[3]} 笔。" for r in valid)
            or "入场前没有足够的位置记录，暂时无法区分核心和后排。"
        )
    if title == "卖出后回看":
        values = [r[3] for r in rows if isinstance(r[3], (float, int))]
        return (
            f"{len(values)} 条可以回看次日收盘。相对卖出均价，{sum(v > 0 for v in values)} 条走高，{sum(v < 0 for v in values)} 条走低，涨跌幅中位数为 {median(values):+.2f}%。"
            if values
            else "暂无已到期且行情完整的次日记录。"
        )
    return "当前证据不足，未计算。"


ROLES = {
    "高度": "连板数最高的股票",
    "先锋": "最早封板的股票",
    "上涨容量": "上涨股中成交额最大的股票",
    "人气": "热榜排名最高的股票",
}
