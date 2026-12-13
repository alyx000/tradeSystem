"""Read-only observations on already selected stocks. Nothing here decides membership or delivery."""

import io
import math
import pickle
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from statistics import fmean
from typing import NamedTuple

from tools.tgb_wide_range_archive import checked_bytes
from tools.tgb_wide_range_evidence import number, repair_count


class Bar(NamedTuple):
    # All price ratios use price * factor. Divide by the observation day's factor for QFQ levels.
    high: float
    low: float
    close: float
    factor: float


def snapshot(run, market, codes, *, draft=False):
    """Only read the local collector's dated snapshot. A bad bar is a gap, never a zero."""
    if not codes:
        return {}
    import pandas as pd

    try:
        raw = checked_bytes(run, "daily.pkl", optional=True, draft=draft)
        if not raw:
            return {}
        frame = pd.read_pickle(io.BytesIO(raw))
        if not isinstance(frame, pd.DataFrame) or frame.trade_date.max() != market:
            return {}
        columns = ["ts_code", "trade_date", "high", "low", "close", "adj_factor"]
        rows = frame.loc[frame.ts_code.isin(codes), columns].sort_values(["ts_code", "trade_date"])
    except (OSError, ValueError, KeyError, AttributeError, TypeError, EOFError, pickle.UnpicklingError, ImportError):
        return {}
    data = defaultdict(dict)
    for code, day, high, low, close, factor in rows.itertuples(index=False, name=None):
        try:
            if date.fromisoformat(day).isoformat() != day:
                continue
            bar = Bar(float(high)*factor, float(low)*factor, float(close)*factor, factor)
            valid = all(math.isfinite(x) and x > 0 for x in bar) and bar.low <= bar.close <= bar.high
        except (TypeError, ValueError, OverflowError):
            valid = False
        data[code][day] = bar if valid and day not in data[code] else None
    return data


def fell(previous, current):
    return current.close <= previous.close * .97 or math.isclose(current.close, previous.close * .97, rel_tol=1e-12)


def recovered(previous, current):
    return current.close >= previous.close or math.isclose(current.close, previous.close, rel_tol=1e-12)


def latest_drop(days, bars):
    if len(bars) < 21 or None in bars:
        return "", "待核"
    for i in range(len(bars)-1, 0, -1):
        if fell(bars[i-1], bars[i]):
            if any(recovered(bars[i-1], b) for b in bars[i+1:i+4]):
                return days[i], "已修复"
            elapsed = len(bars)-1-i
            return days[i], f"等待修复{elapsed}日" if elapsed < 3 else "超过3日未修复"
    return "", "近20日无此下跌"


@dataclass(frozen=True)
class Observation:
    group: str = "C"
    reason: str = "日线待核"
    decline: str = ""
    latest: str = "待核"
    band: str = "待核"
    position: float | None = None
    touches: tuple | None = None
    lower: str = "待核"
    gap: float | None = None

    def status(self):
        if not self.decline:
            return self.latest
        state = "当日下跌，等待修复" if self.latest == "等待修复0日" else self.latest
        return f"{self.decline[5:]} {state}"

    def brief(self):
        position = self.band if self.position is None else f"{self.band} {self.position:.1%}"
        return f"{self.group}组" + (f"（{self.reason}）" if self.reason else "") + f" · {self.status()} · {position}"


def observe(series, market, row):
    days = sorted(d for d in series if d <= market)[-21:]
    bars = [series[d] for d in days]
    if not days or days[-1] != market or not bars[-1]:
        return Observation()
    last = bars[-1]
    close = last.close / last.factor
    if not math.isclose(number(row.get("close_qfq")) or 0, close, rel_tol=1e-9):
        return Observation(reason="收盘待核")
    decline, latest = latest_drop(days, bars)
    band, position, touches, lower = "待核", None, None, "待核"
    prior = bars[-16:-1]
    if len(prior) == 15 and None not in prior:
        lo, hi = min(b.low for b in prior), max(b.high for b in prior)
        if hi > lo:
            position = (last.close - lo) / (hi - lo)
            if position < 0 or position > 1:
                band = "向上突破箱体" if position > 1 else "向下跌破箱体"
            else:
                band = "接近下沿" if position <= .25 else "接近上沿" if position >= .75 else "箱体中部"
            margin = .05 * (hi - lo)
            touches = (sum(b.low <= lo + margin for b in prior), sum(b.high >= hi - margin for b in prior))
            lower = "下移" if min(b.low for b in bars[-5:]) < min(b.low for b in bars[-10:-5]) else "未下移"
    repairs = repair_count(row, market)
    anchor = number(row.get("anchor")) if repairs != "起点待核" else None
    gap = close / anchor - 1 if anchor and anchor > 0 else None
    group, reasons = "C", []
    if not isinstance(repairs, int):
        reasons.append(repairs)
    elif repairs < 2:
        reasons.append("堆量后不足2次")
    if gap is None and repairs != "起点待核":
        reasons.append("成本待核")
    elif gap is not None and gap < -1e-12:
        reasons.append("低于成本代理")
    if position is None or not 0 <= position <= 1:
        reasons.append("箱体待核" if position is None else band)
    if not reasons:
        if latest == "已修复":
            group = "A"
        elif latest.startswith("等待"):
            group = "B"
        else:
            reasons.append("最近修复未确认")
    return Observation(group, "、".join(reasons), decline, latest, band, position, touches, lower, gap)


def summary(views):
    groups = Counter(v.group for v in views.values())
    states = Counter("等待修复" if v.latest.startswith("等待") else v.latest for v in views.values())
    counts = "，".join(f"{s} {states[s]}只" for s in ("已修复", "等待修复", "超过3日未修复"))
    for status in ("近20日无此下跌", "待核"):
        if states[status]:
            counts += f"，{status} {states[status]}只"
    return (f"最近一次跌幅≥3%后，{counts}。\n\n"
            f"[判断] A 结构证据较充分 {groups['A']}只｜B 满足结构条件、等待修复 {groups['B']}只｜C 证据不足或结构存疑 {groups['C']}只。"
            "A、B 均要求堆量后修复至少2次，收盘守住成本代理且在箱体内。分组不影响入选。")


def details(views, current):
    lines = ["## 逐股结构观察", "", "[事实] " + summary(views), "",
             "满足上述条件后，最近一次已修复归 A，仍在三根观察期归 B，其余归 C。成本代理不能证明实际持仓成本。",
             "", "近20根内最后一次跌幅≥3%后，随后1～3根收盘收复跌前收盘即为修复。"
             "前15根不含当日，按箱宽两端各5%统计触及根数。低点比较含当日近5根与此前5根。", "",
             "|股票|[判断] 分组及原因|[事实] 最近下跌与修复|箱体位置|下沿/上沿触及|低点|收盘相对成本代理|",
             "|---|---|---|---|---|---|---|"]
    for code, v in views.items():
        pos = f"{v.band} {v.position:.1%}" if v.position is not None else "待核"
        touches = "%d/%d" % v.touches if v.touches else "待核"
        cost = f"{v.gap:+.2%}" if v.gap is not None else "待核"
        lines.append(f"|{current[code]['name']} {code}|{v.group} {v.reason}|{v.status()}|"
                     f"{pos}|{touches}|{v.lower}|{cost}|")
    return "\n".join(lines)


def outcome(bars, horizon):
    window = bars[:horizon+1]
    if None in window:
        return "缺数"
    if len(window) <= horizon:
        return "待观察"
    start = peak = window[0].close
    drawdown = 0
    for b in window[1:]:
        peak = max(peak, b.close)
        drawdown = min(drawdown, b.close/peak - 1)
    return ((window[-1].close/start - 1)*100, (max(b.high for b in window[1:])/start - 1)*100, drawdown*100)


def recovery(bars):
    """Require the same three-session follow-up for early recoveries and failures."""
    if not bars or bars[0] is None:
        return "缺数"
    for i in range(1, 6):
        if len(bars) <= i:
            return "待观察"
        if not bars[i-1] or not bars[i]:
            return "缺数"
        if fell(bars[i-1], bars[i]):
            follow = bars[i+1:i+4]
            if None in follow:
                return "缺数"
            if len(follow) < 3:
                return "待观察"
            return "已修复" if any(recovered(bars[i-1], b) for b in follow) else "未修复"
    return "无下跌触发"


def tracking(days, cohorts, data):
    """Cohorts contain the original day's label and close. T+n always uses the SSE calendar."""
    if not days or not cohorts:
        return "## 入选后跟踪\n\n[事实] 开放日历或同口径归档待核，未计算。"
    groups = defaultdict(list)
    missing = [day for day in days if day not in cohorts]
    for index, day in enumerate(days):
        for code, (view, close) in cohorts.get(day, {}).items():
            series = data.get(code, {})
            bars = [series.get(d) for d in days[index:index+9]]
            if not bars[0] or not math.isclose(bars[0].close / bars[0].factor, close, rel_tol=1e-9):
                bars[0] = None
            results = ([outcome(bars, h) for h in (1, 3, 5)], recovery(bars))
            label = "分组待核" if view.latest == "待核" or view.position is None else view.group + "组"
            for key in ("全部", label, "位置待核" if view.position is None else view.band):
                groups[key].append(results)
    lines = ["## 入选后跟踪", "",
             f"[事实] 截至 {days[-1]}，近20个开放日可核日历 {len(days)} 日，"
             f"同口径名单 {len(cohorts)} 日（{min(cohorts)} 至 {max(cohorts)}）。"
             "每只股票每个入选行情日计一次，连续入选会重复观察，同日复用不重复计。"]
    if missing:
        lines.append("缺少同版名单，未计样本日期为 " + "、".join(missing) + "。")
    lines += ["按当日归档冻结分组和位置。各期列依次为有效/待观察/缺数，平均收盘涨跌、平均最高涨幅、平均收盘最大回撤。"
              "最高涨幅按期内最高价相对入选收盘计算，回撤从入选收盘起按逐日收盘峰值计算。缺行情不顺延。",
              "修复率看入选后5个开放日内首次跌幅≥3%，随后3个开放日内收复跌前收盘。只计满3日且行情完整的触发，"
              "另列待观察/缺数/无下跌触发。样本可能重叠，仅作描述。", "",
              "|观察组|样本|T+1|T+3|T+5|修复率（已修复/已决）|待观察/缺数/无触发|",
              "|---|---:|---|---|---|---|---|"]
    for key in dict.fromkeys(["全部", "A组", "B组", "C组", "接近下沿", "箱体中部", "接近上沿", *groups]):
        samples = groups[key]
        cells = [key, str(len(samples))]
        for i in range(3):
            values = [r[i] for r, _ in samples]
            valid = [v for v in values if isinstance(v, tuple)]
            means = "、".join(f"{fmean(x):+.2f}%" for x in zip(*valid)) or "未计算"
            cells.append(f"{len(valid)}/{values.count('待观察')}/{values.count('缺数')} {means}")
        counts = Counter(state for _, state in samples)
        hits = counts["已修复"]
        total = hits + counts["未修复"]
        cells.append(f"{hits/total:.1%}（{hits}/{total}）" if total else "未计算")
        cells.append(f"{counts['待观察']}/{counts['缺数']}/{counts['无下跌触发']}")
        lines.append("|" + "|".join(cells) + "|")
    return "\n".join(lines)
