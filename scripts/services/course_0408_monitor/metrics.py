"""同题材与同行业分列。板块涨跌剔除候选自己及被对照的领涨股。"""

from statistics import median

from services.course_0408_auction import INVALID
from services.intraday_events.evidence import number


def _valid(q):
    try:
        return all(number(q[k], positive=True) > 0 for k in ("open", "price", "pre_close"))
    except INVALID:
        return False


def change(q):
    return round((q["price"] / q["pre_close"] - 1) * 100, 4) if _valid(q) else None


def score_group(code, label, group, stocks, quotes, cores):
    members = set(group) - {code}
    if not members:
        return None
    # 已冻结核心优先，同一层先看昨日板数，再看昨日成交额。绝不以今天表现选比较对象。
    leader = min(members, key=lambda c: (c not in cores, -stocks[c]["height"], -stocks[c]["amount"], c))
    basis = "core" if leader in cores else "limit" if stocks[leader]["height"] else "amount"
    peers = members - {leader}
    values = [change(quotes.get(c)) for c in sorted(peers) if _valid(quotes.get(c))]
    valid = len(values)
    pos = sum(p > 0 for p in values) if values else None
    mid = round(median(values), 4) if valid else None
    q = quotes.get(code)
    p = quotes.get(leader)
    sync = None
    enough = valid >= 3 and valid * 5 >= len(peers) * 4
    if enough and _valid(q) and _valid(p):
        if (
            q["price"] <= q["pre_close"]
            or p["price"] <= p["pre_close"]
            or (pos + len(peers) - valid) * 2 <= len(peers)
        ):
            sync = False
        elif pos * 2 > len(peers) and mid > 0:
            sync = True
    return {
        "label": label.split(":", 1)[1],
        "leader": leader,
        "leader_name": stocks[leader]["name"],
        "basis": basis,
        "leader_change": change(p),
        "expected": len(peers),
        "known": valid,
        "positive": pos,
        "median": mid,
        "sync": sync,
        "core_sync": sync if basis == "core" else None,
    }


def link(code, signal, quotes, cores):
    result = {}
    groups = signal["groups"]
    for kind in ("theme", "industry", "broad"):
        # 主对照组固定取含核心者优先、其后成分最少者；不根据盘中涨幅更换。
        labels = [k for k, v in groups.items() if k.startswith(kind + ":") and code in v and len(v) > 1]
        if not labels:
            result[kind] = None
            continue
        label = min(labels, key=lambda k: (not ((set(groups[k]) - {code}) & cores), len(groups[k]), k))
        result[kind] = score_group(code, label, groups[label], signal["catalog"], quotes, cores)
        result[kind]["available_groups"] = len(labels)
    return result


def theme(row, quotes):
    codes = row["limits"]
    valid = {c: change(quotes[c]) for c in codes if _valid(quotes.get(c))}
    up = sum(p > 0 for p in valid.values()) if valid else None
    majority = None
    # 同一批昨涨停。缺失足以改变结论时，不判为弱。
    if valid and len(valid) * 5 >= len(codes) * 4:
        if 2 * up > len(codes):
            majority = True
        elif 2 * (up + len(codes) - len(valid)) <= len(codes):
            majority = False
    return {
        "expected": len(codes),
        "known": len(valid),
        "positive": up,
        "majority": majority,
        "median": round(median(valid.values()), 4) if valid else None,
        "changes": valid,
        "prices": {c: quotes[c]["price"] for c in valid},
    }


def horizons(seed, future):
    """从 T 收盘起算。按序检查每个开放日，停牌、换因子或缺日不跳过。"""
    result = {}
    for size in (1, 3, 5):
        if len(future) < size:
            result[str(size)] = {"status": "not_due"}
            continue
        prev = seed["close"]
        path = []
        for d, bars in future[:size]:
            bar = bars.get(seed["code"])
            if not bar or bar["trade_date"] != d:
                reason = "当日行情缺失或错日"
                break
            if seed["factor"] != bar["adj_factor"]:
                reason = "复权因子不连续"
                break
            if abs(prev - bar["pre_close"]) >= 0.005:
                reason = "参考昨收不连续"
                break
            path.append(bar["close"])
            prev = bar["close"]
        if len(path) != size:
            result[str(size)] = {"status": "missing_data", "reason": reason, "date": d}
            continue
        result[str(size)] = {
            "status": "complete",
            "date": future[size - 1][0],
            "price": prev,
            "ret": round((prev / seed["close"] - 1) * 100, 4),
            "positive": prev > seed["close"],
            "held": min(path) > seed["close"],
            "over_high": prev > seed["high"],
            "under_low": prev < seed["low"],
            "broke": min(path) < seed["low"],
            "open_return": round((prev / future[0][1][seed["code"]]["open"] - 1) * 100, 4),
        }
    return result
