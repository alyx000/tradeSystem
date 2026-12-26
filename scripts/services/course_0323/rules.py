"""成交额排名和 MA4 量额复核。日线统一用千元、手，不拼接缺失日。"""

import itertools
import re
from collections import defaultdict

from services.board_break_intraday.data import number
from services.ma_breakout import constants, detectors, scanner

MIN_ROWS = constants.MIN_TARGET_QUOTE_ROWS
WINDOWS = (5, 13)
SIGNALS = ("amount_above", "vol_above", "amount_cross", "vol_cross")
CODE = re.compile(r"[0-9]{6}\.(SH|SZ|BJ)")


def market_rows(rows, day):
    if not isinstance(rows, list) or len(rows) < MIN_ROWS:
        raise ValueError("日线范围不足")
    out = {}
    for row in rows:
        code = row["ts_code"]
        if (
            not CODE.fullmatch(code)
            or code in out
            or row.get("code", code) != code
            or row["trade_date"] not in (day, day.replace("-", ""))
        ):
            raise ValueError("日线日期或证券代码冲突")
        out[code] = {
            "trade_date": day,
            "pct_chg": number(row["pct_chg"]),
            **{k: number(row[k], positive=True) for k in ("vol", "close", "amount", "pre_close")},
        }
    return out


def exchange_coverage(market, previous):
    """按交易所检查覆盖，防止只返回部分市场时仍给出全市场榜单。"""
    for suffix in (".SH", ".SZ", ".BJ"):
        size = sum(c.endswith(suffix) for c in market)
        baseline = sum(c.endswith(suffix) for c in previous)
        if not size or (previous and (not baseline or size < baseline * 0.95)):
            return False
    return True


def leaderboard(market, mapping):
    """按未舍入金额降序，同额以代码升序打破平局。先取百名再统计上涨。"""
    codes = sorted(market, key=lambda c: (-market[c]["amount"], c))[:100]
    if len(codes) != 100:
        raise ValueError("前百样本不足")
    rows = []
    for rank, code in enumerate(codes, 1):
        sw = mapping.get(code, {})
        if not isinstance(sw, dict):
            sw = {}
        industry = sw["sw_l2"].strip() if isinstance(sw.get("sw_l2"), str) else ""
        if industry in ("", "未知", "UNCLASSIFIED"):
            industry = "未分类"
        bar = market[code]
        name = sw["name"].strip() if isinstance(sw.get("name"), str) else ""
        rows.append(
            {
                "code": code,
                "name": name,
                "rank": rank,
                "industry": industry,
                "pct_chg": bar["pct_chg"],
                "amount_yi": bar["amount"] / 1e5,
            }
        )
    return rows


def _groups(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["industry"]].append(row)
    total = sum(x["amount_yi"] for x in rows)
    result = {}
    for industry, members in groups.items():
        amt = sum(m["amount_yi"] for m in members)
        result[industry] = {
            "count": len(members),
            "up": sum(m["pct_chg"] > 0 for m in members),
            "top10": sum(m["rank"] <= 10 for m in members),
            "amount_yi": amt,
            "share_pct": 100 * amt / total,
        }
    return result


def concentration(today, previous):
    current = _groups(today)
    prior = _groups(previous or [])
    gaps = []
    classified = sum(x["industry"] != "未分类" for x in today)
    if classified < 100:
        gaps.append(f"当日前百有 {100 - classified} 只缺行业")
    if not previous:
        gaps.append("缺上一开放日完整成交榜，未计算换位")
    elif "未分类" in prior:
        gaps.append("上一开放日行业不全，暂停行业对比")
    compare = bool(previous and classified == 100 and "未分类" not in prior)
    empty = {"count": 0, "up": 0, "top10": 0, "amount_yi": 0, "share_pct": 0}
    labels = current.keys() | prior.keys() if compare else current.keys()
    industries = [
        dict(industry=k, **current.get(k, empty), previous=prior.get(k, empty) if compare else None) for k in labels
    ]
    industries.sort(key=lambda s: (s["industry"] == "未分类", -s["count"], -s["amount_yi"], s["industry"]))
    now = [x["code"] for x in today[:10]]
    old = [x["code"] for x in (previous or [])[:10]]
    return {
        "status": "partial" if gaps else "complete",
        "gaps": gaps,
        "classified": classified,
        "industries": industries,
        "stocks": today,
        "previous_top10": previous[:10] if previous else None,
        "entered": [c for c in now if c not in old] if old else None,
        "exited": [c for c in old if c not in now] if old else None,
        "retained": len(set(now) & set(old)) if old else None,
    }


def _lines(bars, field):
    seq = [number(x[field], positive=True) for x in bars]
    metrics = {"today": seq[-1], "previous": seq[-2]}
    for n in WINDOWS:
        metrics[f"ma{n}"] = sum(seq[-n:]) / n
        metrics[f"prev_ma{n}"] = sum(seq[-n - 1 : -1]) / n
    return metrics


def wave_signal(code, name, bars, days):
    """原扫描使用不复权 MA4。保留原值并标出昨收与前收不连续的日期。"""
    if len(days) != 14 or days != sorted(set(days)) or [x["trade_date"] for x in bars] != days:
        raise ValueError("须严格连续 14 个开放日")
    for row in bars:
        number(row["close"], positive=True)
    breaks = [
        b["trade_date"]
        for a, b in itertools.pairwise(bars)
        if abs(number(b["pre_close"], positive=True) - a["close"]) > 0.005
    ]
    number(bars[-1]["pct_chg"])
    name = bars[-1].get("name") or name
    limit = scanner._is_today_limit_up(code, bars[-1], name)
    turn, ma = detectors.is_ma_turning_up(bars)
    result = {
        "code": code,
        "name": name,
        "turn": turn,
        "ma": ma,
        "limit": limit,
        "reference_breaks": breaks,
        "quote_time": bars[-1].get("quote_time"),
    }
    for key in ("amount", "vol"):
        line = _lines(bars, key)
        above = turn and not limit and all(line["today"] > line[f"ma{n}"] for n in WINDOWS)
        result[key] = line
        result[key + "_above"] = above
        result[key + "_cross"] = above and all(line["previous"] <= line[f"prev_ma{n}"] for n in WINDOWS)
    return result


def changes(items, earlier, *, pool=None):
    """同池逐股对照，缺一方保留未知。首次仅指已观测的同日批次。"""
    result = {}
    for key in SIGNALS:
        now = {c for c, item in items.items() if item[key]}
        seen = {c for batch in earlier for c, item in batch.items() if item[key]}
        row = {
            "hits": sorted(now),
            "first_seen": sorted(now - seen),
            "new": None,
            "kept": None,
            "lost": None,
            "unknown": None,
        }
        if earlier:
            prior = earlier[-1]
            then = {c for c, item in prior.items() if item[key]}
            listed = set(pool) if pool is not None else prior.keys() | items.keys()
            row.update(
                new=sorted((now - then) & prior.keys()),
                kept=sorted(now & then),
                lost=sorted((then - now) & items.keys()),
                unknown=sorted(listed - (prior.keys() & items.keys())),
            )
        result[key] = row
    return result
