"""所有阈值均为影子观察参数，不参与原筛选和交易计划。"""

from collections import defaultdict
from statistics import median

from services.board_break_intraday.data import number

from .analysis import minutes, pct


def classify(values, n):
    """依次为首封前两次、前一次、后一次、约半小时的其余成员表现。"""
    if n < 3 or len(values) != 4 or any(v is None for v in values):
        return None
    earlier, before, after, later = values

    def expands(a, b):
        return (b[0] - a[0]) / n >= 0.05 and b[1] - a[1] >= 0.15

    pre = expands(earlier, before)
    post = expands(before, after)
    if pre and post:
        return "同步共振"
    if pre:
        return "被动跟随候选"
    if post:
        return "主动带动候选" if expands(before, later) else "短暂跟随"
    if after[0] <= before[0] and after[1] <= before[1] and not expands(before, later):
        return "独立走强"
    return "分化待核"


def expectation(samples, opening):
    """按日先取中位数，防止单日大量同板样本主导预期。"""
    usable = [v for v in samples.values() if v]
    if len(usable) < 3 or sum(map(len, usable)) < 15:
        return None
    med = round(median(median(v) for v in usable), 2)
    surprise = round(opening - med, 2)
    return (
        med,
        surprise,
        ("高于预期" if surprise >= 1 else "低于预期" if surprise <= -1 else "预期内"),
    )


def lifecycle(points):
    if len(points) != 3 or any(p is None or None in p for p in points):
        return None
    (a, _), (b, bflow), (c, flow) = points
    if b < 0 and c < 0 and b + c <= -2 and flow < 0:
        return "退潮"
    if b <= -1 and c >= 1 and flow > 0:
        return "修复"
    if b >= 1 and (c <= 0 or flow < 0):
        return "分歧"
    if b >= 1 and c > b and flow > bflow > 0:
        return "加速"
    if c >= 1 and flow > 0 and max(a, b) < 1:
        return "启动"
    if b > 0 and c > 0 and flow > 0:
        return "延续"
    if abs(c) < 1 and bflow > 0 and flow > 0:
        return "潜伏观察"
    return "待确认"


def tape_patterns(ticks):
    """以固定五分钟区间收盘价和区间金额比较，只比较同一半日相邻区间。"""
    windows = defaultdict(list)
    for tick in ticks:
        m = minutes(tick["time"])
        for start in (570, 780):
            if start <= m < start + 120:
                windows[(start, int((m - start) // 5))].append(tick)
    bars = {}
    for k, rows in windows.items():
        if len(rows) < 2:
            continue
        bars[k] = (
            number(rows[0]["price"], positive=True),
            number(rows[-1]["price"], positive=True),
            sum(number(t["amount"]) for t in rows),
        )
    bars = {k: v for k, v in bars.items() if v[2] > 0}
    if not any((s, i - 1) in bars for s, i in bars):
        return None
    out = {}
    for (s, i), (o, c, amount) in sorted(bars.items()):
        if amount <= 0:
            continue
        at = f"{(s + i * 5) // 60:02d}:{(s + i * 5) % 60:02d}"
        last = bars.get((s, i - 1))
        next_bar = bars.get((s, i + 1))
        move = pct(c, o)
        if move <= -1.5 and next_bar and next_bar[1] >= c + (o - c) / 2:
            out.setdefault(
                "急跌后承接", (at, move, f"下一窗回升 {pct(next_bar[1], c):+.2f}%")
            )
        if (
            last
            and last[2] > 0
            and pct(last[1], last[0]) >= 1
            and -1.5 <= move < 0
            and amount <= last[2] * 0.6
        ):
            out.setdefault(
                "缩量回踩", (at, move, f"金额为前窗 {100 * amount / last[2]:.0f}%")
            )
        prev = [bars.get((s, i - j)) for j in range(1, 4)]
        if all(prev):
            base = median(x[2] for x in prev)
            if base > 0 and amount >= base * 2 and abs(move) <= 0.3:
                out.setdefault(
                    "放量滞涨", (at, move, f"金额为前三窗中位 {amount / base:.1f} 倍")
                )
    return out


def percentile(history, current):
    if len(history) < 10 or current is None:
        return None
    return round(100 * sum(x <= current for x in history) / len(history), 1)
