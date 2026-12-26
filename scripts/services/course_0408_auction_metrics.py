"""0408 描述性比较。未知、未出现、已出现分别记为 None、False、True。"""

from statistics import fmean

from services.course_0408_auction import INVALID
from services.intraday_events.evidence import number


def direction(slots):
    keys = ("09:20", "09:21", "09:24")
    rising = delta = None
    if all(s in slots for s in keys):
        a, b, c = (slots[s]["price"] for s in keys)
        rising = a < b < c
    if "09:20" in slots and "09:24" in slots:
        delta = slots["09:24"]["unmatched"] - slots["09:20"]["unmatched"]
    return {"rising": rising, "net_delta": delta, "improving": delta > 0 if delta is not None else None}


def ratios(seed, trade, history):
    pct = multiple = above = None
    if trade:
        lots = trade["lots"]
        pct = round(lots / seed["vol"] * 100, 4)
        if len(history) == 5 and history.keys() == seed["prior_opens"].keys():
            mean = fmean(row["lots"] for row in history.values())
            multiple = round(lots / mean, 4)
            above = lots > mean
    return {"vs_previous_pct": pct, "vs_five": multiple, "above_mean": above}


def prices(seed, opening, ref, p35, p40, close):
    comparable = bool(ref and abs(seed["close"] - ref) < 0.005)
    return {
        "open_above_previous": opening > ref if opening and ref else None,
        "body_repaired": opening >= seed["open"] if comparable and opening else None,
        "over_0935": p35 > opening if opening and p35 else None,
        "over_0940": p40 > opening if opening and p40 else None,
        "continued": min(p35, p40) > opening if opening and p35 and p40 else None,
        "close_above_open": close > opening if opening and close else None,
        "closing_return": round((close / opening - 1) * 100, 3) if opening and close else None,
    }


def resonance(code, seed, cores, quotes, price, ref):
    groups = {
        k: sorted((set(group) & cores) - {code}) for k, group in seed["peer_groups"].items() if code in group
    }
    groups = {k: v for k, v in groups.items() if v}
    peers = sorted({c for members in groups.values() for c in members})
    facts = {}
    for p in peers:
        try:
            quote = quotes[p]
            facts[p] = {k: number(quote[k], positive=True) for k in ("pre_close", "price")}
        except INVALID:
            continue
    synchronous = None
    if price and ref and peers and len(facts) == len(peers):
        synchronous = price > ref and any(x["price"] > x["pre_close"] for x in facts.values())
    return {"codes": peers, "quotes": facts, "groups": groups, "synchronous": synchronous}


def minute_prices(observation, minute):
    result = {"conflicts": []}
    rows = {r["time"][11:16]: r for r in (minute or {}).get("rows", [])}
    for k in ("09:35", "09:40"):
        key = "price_" + k.replace(":", "")
        bar = rows.get(k)
        price = bar["close"] if bar and bar["vol"] > 0 and bar["amount"] > 0 else None
        orig = observation[key]
        if orig and price and abs(orig - price) >= 0.005:
            result["conflicts"].append(k)
            result[key] = None
        else:
            result[key] = orig or price
    return result
