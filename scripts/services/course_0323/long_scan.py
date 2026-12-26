"""完成月、月内和可见季报相互独立。量价、行业、公告版本缺口按股票单列。"""

from bisect import bisect_right
from collections import Counter, defaultdict

from services.selection_risk import SelectionRisk
from services.course_model_scanner import _canonical_json_sha256
from services.monthly_pattern.market import SourceCoverageError

from . import financial_feed as ff
from . import long_rules as r
from . import long_sources as ls
from . import rules, sources
from .weekly_sources import BAD_INPUT

EXCEPTIONS = (*BAD_INPUT, SourceCoverageError)


def _identity(market, sw):
    ranked = sorted(market, key=lambda c: (-market[c]["amount"], c))
    rows = {}
    seats = Counter()
    for rank, c in enumerate(ranked, 1):
        info = sw.get(c)
        info = info if isinstance(info, dict) else {}
        name = info.get("name")
        industry = info.get("sw_l2")
        group = industry.strip() if isinstance(industry, str) else ""
        if group in ("未知", "UNCLASSIFIED"):
            group = ""
        rows[c] = {
            "code": c,
            "name": name.strip() if isinstance(name, str) else "",
            "industry": group or "未分类",
            "rank": rank,
        }
        if rank <= 100 and group:
            seats[group] += 1
    for x in rows.values():
        x["top100_peers"] = seats[x["industry"]] if x["industry"] != "未分类" else None
    return rows


def _state(count, gaps):
    return "source_failed" if not count else "partial" if gaps else "complete"


def _months(day, identities, groups, ends, mt, gaps):
    checked, early, hits, preview = [], [], [], []
    aligned = restarted = 0
    for code, info in identities.items():
        bars = groups.get(code, [])
        try:
            history = ls.window(bars, ends, r.MONTHS)
            m = r.monthly(history)
            checked.append(code)
            aligned += int(m["aligned"])
            restarted += int(bool(m["dead"]))
            if m["hit"]:
                hits.append({**info, **m, "history": history})
        except BAD_INPUT:
            pass
        try:
            watch = r.monthly(ls.window(bars, ends, r.MONTHS - 1) + [mt[code]])
            early.append(code)
            if watch["hit"]:
                preview.append({**info, **watch})
        except BAD_INPUT:
            continue
    n = len(identities)
    if len(checked) < n:
        gaps.append(f"{n - len(checked)} 只未取得连续 {r.MONTHS} 个有效完成月")
    if len(early) < n:
        gaps.append(f"{n - len(early)} 只缺月内逐日行情或前序月份")
    return {
        "status": _state(len(checked) + len(early), gaps),
        "gaps": gaps,
        "date": day,
        "total": n,
        "through": ends[-1] if ends else None,
        "evaluated": len(checked),
        "eligible": checked,
        "preview_evaluated": len(early),
        "preview_eligible": early,
        "aligned": aligned if checked else None,
        "restarted": restarted if checked else None,
        "hits": hits if checked else None,
        "preview_hits": preview if early else None,
        "expanded": sum(x["expanded"] for x in hits) if checked else None,
        "missing": sorted(identities.keys() - set(checked)),
        "preview_missing": sorted(identities.keys() - set(early)),
    }


def _finances(day, identities, groups, ends, prices, data, comparable, gaps):
    peers = defaultdict(list)
    missing = {}
    reported = Counter()
    checked = []
    hits = []
    versions = {}
    n = len(identities)
    price_count = fin_count = stable = low = turn = 0
    for code, info in identities.items():
        reasons = []
        facts = data.get(code, {})
        try:
            price = prices[code]
            bars = ls.window(groups[code], ends, r.POSITION_MONTHS)
            place = r.position(bars, price["close"], price["factor"])
            price_count += 1
        except BAD_INPUT:
            reasons.append("区间月收盘或当日因子缺失")
        try:
            fin = r.earnings(facts, day)
            fin_count += 1
            reported[fin["period"]] += 1
            if info["industry"] != "未分类":
                peers[(info["industry"], fin["years"][-1])].append(fin["margins"][-1])
        except ValueError as exc:
            reasons.append(str(exc))
        if reasons:
            missing[code] = reasons
            continue
        checked.append(code)
        head = facts[fin["period"]]
        versions[code] = [
            fin["period"],
            head["ann"],
            head["visible"],
            _canonical_json_sha256({p: facts[p]["sha256"] for p in fin["used"]}),
        ]
        stable += int(fin["stable"])
        low += int(place["pct"] <= r.LOW_PCT)
        turn += int(bool(fin["turn"]))
        if r.low_hit(fin, place["pct"]):
            evidence = {p: facts[p] for p in fin["used"]}
            hits.append(
                {
                    **info,
                    **fin,
                    "position": place,
                    "evidence": evidence,
                    "last_visible": max(x["visible"] for x in evidence.values()),
                }
            )
    for values in peers.values():
        values.sort()
    for x in hits:
        group = peers[(x["industry"], x["years"][-1])]
        x["peer_count"] = len(group) or None
        x["peer_pct"] = 100 * bisect_right(group, x["margins"][-1]) / len(group) if len(group) >= 2 else None
    if missing:
        gaps.append(f"{len(missing)} 只价格或财报资料待核，逐股原因见数据回执")
    return {
        "date": day,
        "status": _state(len(checked), gaps),
        "gaps": gaps,
        "total": n,
        "evaluated": len(checked),
        "eligible": checked,
        "missing": missing,
        "comparable": comparable and bool(checked),
        "versions": versions,
        "reported": dict(reported),
        "price_count": price_count,
        "financial_count": fin_count,
        "stable": stable if checked else None,
        "low": low if checked else None,
        "turn": turn if checked else None,
        "hits": hits if checked else None,
    }


def run(conn, root, day, previous, *, provider_factory=None, archived=None, previous_refresh=None):
    evidence = {"refresh": archived}
    current, evidence["market"] = sources.daily(root, day)
    prior, evidence["prior"] = sources.daily(root, previous)
    if not rules.exchange_coverage(current, prior):
        raise ValueError("当日市场覆盖不足")
    try:
        sw, evidence["industry"] = sources.industries(root, day)
    except BAD_INPUT:
        sw = {}
    identities = _identity(current, sw)
    common = []
    unclassified = sum(x["industry"] == "未分类" for x in identities.values())
    if unclassified:
        common.append(f"{unclassified} 只缺同日申万二级，所属行业待核")
    if provider_factory:
        evidence["refresh"] = ff.refresh(day, identities, provider_factory)
    monthly_gaps = []
    try:
        grouped, ends, evidence["completed"] = ls.completed(conn, day, identities)
    except EXCEPTIONS as exc:
        monthly_gaps.append(f"上月末或历史月线未通过日期、覆盖及认证核验（{type(exc).__name__}）")
        grouped, ends = {}, []
    try:
        mt, prices, evidence["month_to_date"] = ls.current(conn, root, day, current)
    except BAD_INPUT as exc:
        common.append(f"当月逐日数据或当日复权因子待核（{type(exc).__name__}）")
        mt, prices = {}, {}
    monthly = _months(day, identities, grouped, ends, mt, [*common, *monthly_gaps])
    if not ends:
        try:
            grouped, ends, evidence["price_history"] = ls.price_history(conn, root, day, identities)
        except EXCEPTIONS as exc:
            common.append(f"36 个月收盘区间待核（{type(exc).__name__}）")
    snap = evidence["refresh"]
    try:
        data, evidence["financial"] = ff.local(conn, day, identities)
        if provider_factory:
            ff.link(snap, data, previous_refresh, day, codes=identities)
        ff.overlay(data, snap, day)
    except BAD_INPUT as exc:
        data = {}
        common.append(f"财报日期、版本或摘要校验失败（{type(exc).__name__}）")
    comparable = not snap or snap.get("usable", snap["status"] == "complete")
    if not comparable:
        common.append("当日财报增量未核全，仅列有来源的参考样本，暂停变化提醒")
    elif snap and snap.get("unresolved"):
        common.append(f"财报增量有 {len(snap['unresolved'])} 只缺期或公告版本待核，不用旧季报替代")
    fin = _finances(day, identities, grouped, ends, prices, data, comparable, common)
    risk = SelectionRisk(day)
    for block in (monthly, fin):
        for key in ("hits", "preview_hits"):
            if block.get(key):
                block[key] = risk.keep(block[key])
    if monthly.get("hits") is not None:
        monthly["expanded"] = sum(x["expanded"] for x in monthly["hits"])
    evidence["selection_risk"] = risk.audit
    return monthly, fin, evidence
