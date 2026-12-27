"""只用突破当时的题材及逐日行情，分组独立判定。"""

from collections import Counter, defaultdict

import yaml

from analyzers import theme_launch
from backtest.data import history, rollup
from backtest.data.calendar import local
from backtest.data.daily import UNIVERSE
from backtest.data.sources import INVALID, cached
from backtest.strategies.selection import gate_at
from services.board_break_intraday.data import number
from utils.post_archive import read_archive

from .pattern import Bar, evaluate, pullback


class Gap(ValueError):
    """可对用户展示的固定缺口说明。"""


@cached
def envelope(m, day):
    try:
        raw = read_archive(m.root / "daily" / day / "post-market.yaml")["raw_data"]
    except yaml.YAMLError:
        raise Gap("题材归档损坏") from None
    if raw["date"] != day:
        raise Gap("题材日期错位")
    return raw


def themes(m, prior, day):
    before, current = envelope(m, prior), envelope(m, day)
    if not before or not current:
        raise Gap("缺突破日或上一交易日题材归档")
    try:
        prev = theme_launch.rankings(before["limit_cpt_list"], prior)
        top = theme_launch.rankings(current["limit_cpt_list"], day)
    except INVALID:
        raise Gap("题材榜单缺失或日期错位") from None
    if len(prev) != 10 or len(top) != 10:
        raise Gap("题材前十不完整")
    block = current.get("theme_launch") or {}
    if block.get("previous_date") != prior or block.get("trade_date") != day:
        raise Gap("突破日缺题材成分或日期错位")
    # 用相同证据复核题材榜、成员和涨停计数，量价筛选不消费板块成交额。
    ev = block["evidence"]
    if (
        block["schema"] not in (theme_launch.SCHEMA, theme_launch.LEGACY_SCHEMA)
        or ev["ranking"] != current["limit_cpt_list"]
        or ev["limit_up"] != current["limit_up"]
    ):
        raise Gap("突破日榜单与原始快照不一致")
    verified = theme_launch.calculate(day, prior, ev, schema=block["schema"])
    old = {r["code"]: r for r in block["rows"]}
    prior_codes = {r["code"] for r in prev}
    members = defaultdict(list)
    active, missing = [], []
    if len(verified["rows"]) != 10 or len(old) != 10:
        raise Gap("题材成分或计数无法核实")
    checked = 0
    for r in verified["rows"]:
        key = r["code"]
        if key not in prior_codes:
            continue
        if (
            not r["counts"]
            or key not in old
            or any(
                r.get(k) != old[key].get(k)
                for k in ("rank", "name", "member_count", "counts", "limit_stocks")
            )
        ):
            missing.append(r["name"])
            continue
        checked += 1
        count = r["counts"]["10+20"]
        if count < 10:
            continue
        names = theme_launch._members(ev["membership"], key, day)
        tag = dict(theme=r["name"], code=key, rank=r["rank"], count=count)
        active.append(tag)
        for code in names:
            if code.endswith((".SH", ".SZ")) and code[:2] in ("00", "30", "60", "68"):
                members[code].append(tag)
    if missing and not checked:
        raise Gap("连榜题材成分或涨停数全部未核实")
    return members, dict(active=active, checked=checked, missing=missing)


def positive(x):
    return number(x, positive=True)


@cached
def quotes(m, day):
    """仅在历史窗口确有需要时读取已核验的旧行情接续段。"""
    suspended = m._packet(day, "suspend_d")
    if not suspended:
        raise Gap("缺停牌依据")
    if rollup.PREVIOUS < day < rollup.DAY <= m.end:
        _, frame = history._frame(m, day, m.end)
        data = frame.to_dict("index")
        return data, {c: r["adj_factor"] for c, r in data.items()}, suspended[1]
    prices, factors = m._packet(day, "daily"), m._packet(day, "adj_factor")
    if not prices or not factors or min(prices[0], factors[0]) < local(day, "15:00"):
        raise Gap("缺收盘行情或复权因子")
    return prices[1], factors[1], suspended[1]


def bar(m, day, code, *, limit=False):
    batch = quotes(m, day)
    if not batch or code in batch[2]:
        return None
    try:
        raw = batch[0][code]
        factor = positive(batch[1][code])
        o, h, low, c, vol = (
            positive(raw[k]) for k in ("open", "high", "low", "close", "vol")
        )
        if not low <= min(o, c) <= max(o, c) <= h:
            return None
        prev = positive(raw["pre_close"]) if day >= rollup.DAY else None
        gain = round((c / prev - 1) * 100, 5) / 100 if prev else None
        up = None
        if limit:
            limits = m._packet(day, "stk_limit")
            if limits and code in limits[1]:
                price = limits[1][code][0]
                if price is not None and h <= positive(price) < 99999:
                    up = float(price) * factor
        return Bar(o * factor, h * factor, low * factor, c * factor, vol, gain, up)
    except INVALID:
        return None


def continuous(m, days, code, *, limit=False):
    """校验昨收与复权衔接。断档后的第一天不与更早行情作比较。"""
    out = []
    for day in days:
        current = bar(m, day, code, limit=limit)
        if current and out and out[-1] and day >= rollup.DAY:
            prices, factors, _ = quotes(m, day)
            if (
                abs(
                    out[-1].close / float(factors[code])
                    - float(prices[code]["pre_close"])
                )
                > 0.02000001
            ):
                current = None
        out.append(current)
    return out


def identify(m, days):
    eligible, gates, risk = [], [], {}
    for d in days:
        identities = history._universe_names(m, d)
        if not identities or not quotes(m, d):
            raise Gap(d + " 行情、复权、停牌或证券身份缺失")
        gate, audit = gate_at(m, d, local(d, "20:00"))
        risk[d] = audit
        eligible.append((m._packet(d, UNIVERSE)[1], identities[1], quotes(m, d)[2]))
        gates.append(gate)
    return eligible, gates, risk


def scan(m, axis, leg):
    days = axis[-(60 + leg) :]
    anchor = days[59]
    members, board = themes(m, days[58], anchor)
    eligible, gates, risk = identify(m, days[59:])
    errors, skips, chosen = Counter(), Counter(), []
    for code, tags in sorted(members.items()):
        if any(code not in listed for listed, _, _ in eligible):
            errors["证券身份缺失"] += 1
            continue
        if any(code not in names or code in halted for _, names, halted in eligible):
            skips["停牌、ST 或不在上市范围"] += 1
            continue
        if any(g.excludes(code) for g in gates):
            skips["已知选股风险"] += 1
            continue
        tail = continuous(m, days[59:], code, limit=True)
        try:
            if not pullback(tail):
                continue
            # 先核对五阳，避免为已排除的票展开长窗口。
            last = continuous(m, days[55:60], code, limit=True)
            if any(k and k.close <= k.open for k in last):
                continue
            bars = continuous(m, days, code, limit=True)
            match = evaluate(bars, leg)
        except ValueError as exc:
            errors[str(exc)] += 1
            continue
        if match:
            chosen.append(
                dict(
                    code=code,
                    name=eligible[-1][1][code],
                    themes=tags,
                    breakout=anchor,
                    pivots=[days[i] for i in match.pop("pivots")],
                    base_close=bars[-1].close,
                    **match,
                )
            )
    gaps = [f"{k} {v} 只" for k, v in errors.items()]
    if board["missing"]:
        gaps.append(f"连榜题材 {len(board['missing'])} 个未核实")
    if any(a["status"] != "ok" for a in risk.values()):
        # 历史风险索引会注明滚动窗口的局限，保留审计，单列新增来源异常。
        for d, g in zip(days[59:], gates):
            if (
                g.audit.get("error")
                or g.audit.get("stale")
                or g.audit.get("errors")
                or g.audit.get("unresolved")
                or risk[d]["kaipanla_status"] != "complete"
            ):
                gaps.append(d + " 风险资料未核全")
    if (members and sum(errors.values()) == len(members)) or (
        board["missing"] and not members
    ):
        raise Gap("候选范围未能核实，不能判为空名单")
    return dict(
        status="partial" if gaps else "complete",
        rows=chosen,
        gaps=gaps,
        board=board,
        risk=risk,
        skipped=dict(skips),
        universe=len(members),
        unknown=sum(errors.values()),
        breakout=anchor,
        count=len(chosen),
    )
