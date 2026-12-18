"""0811 分钟复核。逐只重读从开盘到指定时点的闭合分钟，不用最新价代替时点证据。"""

from concurrent.futures import ThreadPoolExecutor
from statistics import mean
from threading import local

from services import course_0811_rules as rules
from services.board_break_intraday.data import number
from services.course_core_minutes import ClosedMarketSource, _check_window, _daily_rows
from services.course_model_scanner import _quotes_by_code
from services.selection_risk import SelectionRisk
from utils.realtime_quote import quote_is_fresh, shanghai_now


def watchlist(parent):
    """同股只取一次分钟，保留跨模式、跨题材身份。已破位不再给新突破提醒。"""
    pool = {}

    def stock(r):
        return pool.setdefault(
            r["code"], {"code": r["code"], "name": r["name"], "close": r["close"], "waves": []}
        )

    for r in parent["ladder"]["hits"]:
        if not r["broken"] and not r["already_crossed"]:
            stock(r)["ladder"] = r
    for r in parent["followups"]:
        stock(r)["followup"] = r
    for r in parent["waves"]:
        # 有可核前收、缺长均线时，仍保留前五的相对强弱观察，但不认定重上MA5。
        if r.get("close"):
            stock(r)["waves"].append(r)
    return pool


def inspect(stock, block, quote, up_limit):
    rows = block["rows"]
    opening = number(quote["open"], positive=True)
    pre_close = number(quote["pre_close"], positive=True)
    scale = pre_close / stock["close"]
    trades = [b for b in rows if b["vol"] > 0]
    last = trades[-1]["close"]
    result = {
        "code": stock["code"],
        "name": stock["name"],
        "source": block["source"],
        "minute_sha256": block["raw_sha256"],
        "requested_at": block["requested_at"],
        "reference_time": quote.get("quote_time"),
        "open": opening,
        "pre_close": pre_close,
        "minutes": len(rows),
        "traded_minutes": len(trades),
        "last_trade": trades[-1]["time"],
        "price": last,
        "change_pct": round((last / pre_close - 1) * 100, 2),
        "volume_shares": sum(b["vol"] for b in rows),
        "alerts": [],
    }
    if up_limit:
        result["up_limit"] = up_limit
        result["first_touch"] = (
            "09:30"
            if abs(opening - up_limit) < 1e-8
            else next((r["time"][11:16] for r in trades if r["high"] >= up_limit), None)
        )
        result["opened"] = bool(result["first_touch"] and last < up_limit)
    for kind in ("ladder", "followup"):
        if kind not in stock:
            continue
        setup = stock[kind]
        flags = rules.intraday(rows, opening, scale, setup, followup=kind == "followup")
        result[kind] = flags
        flags["first_yin"] = setup["first_yin"]
        for key, label in (
            ("breach", "跌破结构低点"),
            ("breakout", "越过首阴实体上沿"),
            ("attack", "线上出现上攻梯量"),
            ("reverse", "分时倒梯量"),
        ):
            at = flags[key]
            if not at or (kind == "followup" and key in ("breakout", "attack")):
                continue
            if key in ("breakout", "attack") and flags["breach"] and flags["breach"] <= at:
                continue
            if (
                key == "reverse"
                and kind == "ladder"
                and (
                    not flags["breakout"]
                    or flags["breakout"] > at
                    or (flags["breach"] and flags["breach"] <= flags["breakout"])
                )
            ):
                continue
            if key == "breakout" and flags["gap_open"]:
                label = "开盘已越首阴上沿"
            result["alerts"].append({"key": kind + "-" + key, "at": at, "label": label})
        if flags["order"] == "同分钟先后待核":
            result["alerts"].append({"key": kind + "-both", "at": flags["breach"], "label": flags["order"]})
    if "followup" in stock:
        result["followup"]["below_open"] = last < opening
    result["waves"] = []
    for w in stock["waves"]:
        if w.get("gap"):
            result["waves"].append(
                {
                    "theme": w["theme"],
                    "theme_code": w["theme_code"],
                    "rank": w["rank"],
                    "watch_ma": [],
                    "line": None,
                    "volume_ratio": None,
                    "qualified_known": False,
                    "above": None,
                    "signal": None,
                    "gap": w["gap"],
                }
            )
            continue
        line = w["next_line"] * scale
        # 分钟单位股，日线单位手。跨除权只能折价，不能保证成交股数可比。
        comparable = w["next_mean_vol"] and abs(stock["close"] - pre_close) < 0.005
        ratio = result["volume_shares"] / (100 * w["next_mean_vol"]) if comparable else None
        signal = None
        if w["watch_ma"] and ratio is not None:
            volume = 0
            for b in trades:
                volume += b["vol"]
                if b["close"] > line + 1e-8 and volume >= rules.VOLUME_MULTIPLE * 100 * w["next_mean_vol"]:
                    signal = b["time"][11:16]
                    break
        result["waves"].append(
            {
                "theme": w["theme"],
                "theme_code": w["theme_code"],
                "rank": w["rank"],
                "watch_ma": w["watch_ma"],
                "line": line,
                "volume_ratio": ratio,
                "qualified_known": bool(w["watch_ma"]) or not w.get("missing_ma"),
                "above": last > line + 1e-8,
                "signal": signal,
            }
        )
        if signal:
            result["alerts"].append(
                {
                    "key": "wave-" + w["theme_code"],
                    "at": signal,
                    "label": w["theme"] + " 放量重上动态MA5（盘中）",
                }
            )
    return result


def event_differences(previous, current, slot):
    """只比较两次均已闭合的区间，不能把后来发生的事件当成换源分歧。"""
    end = slot[:2] + ":" + slot[2:]

    def recorded(row):
        events = {"首次触板": row.get("first_touch")}
        for kind in ("ladder", "followup"):
            if kind in row:
                for key, title in (
                    ("breakout", "越线"),
                    ("breach", "破位"),
                    ("attack", "上攻梯量"),
                    ("reverse", "倒梯量"),
                ):
                    events[("次日" if kind == "followup" else "") + title] = row[kind][key]
        for w in row.get("waves", []):
            events[w["theme"] + "重上MA5"] = w["signal"]
        return {key: t for key, t in events.items() if t and t <= end}

    before, after = recorded(previous), recorded(current)
    differences = []
    for key in sorted(before.keys() | after.keys()):
        if before.get(key) != after.get(key):
            differences.append(f"{key} {before.get(key, '—')} / {after.get(key, '—')}")
    if not differences:
        return None
    provider = {"tdx": "通达信", "sina": "新浪", "tushare": "Tushare", "eastmoney": "东方财富"}
    sources = " / ".join(
        provider.get(r["source"].split(":")[0], r["source"].split(":")[0]) for r in (previous, current)
    )
    return f"{current['name']} {current['code']} 截至 {end} 两源差异（{sources}）" + "、".join(differences)


def _first(events):
    """同一分钟内不能用股票代码判定先后。"""
    if not events:
        return None
    minute = min(t for t, _ in events)
    return {"at": minute, "codes": [code for t, code in events if t == minute]}


def groups_at_cutoff(groups, items):
    current = {r["code"]: r for r in items}
    summaries = []
    for g in groups:
        rows = [current[s["code"]] for s in g["top"] if s["code"] in current]
        signals = [
            (w["signal"], r["code"])
            for r in rows
            for w in r["waves"]
            if w["theme_code"] == g["code"] and w["signal"]
        ]
        touches = [(r["first_touch"], r["code"]) for r in rows if r.get("first_touch")]
        complete = len(rows) == 5
        qualified = {
            r["code"]
            for r in rows
            for w in r["waves"]
            if w["theme_code"] == g["code"]
            and w["qualified_known"]
            and (not w["watch_ma"] or w["volume_ratio"] is not None)
        }
        best = max((r["change_pct"] for r in rows), default=None)
        leaders = [r["code"] for r in rows if r["change_pct"] == best] if complete else []
        touch_coverage = sum("up_limit" in r for r in rows)
        original = current.get(g["top"][0]["code"])
        summaries.append(
            {
                "name": g["name"],
                "code": g["code"],
                "coverage": len(rows),
                "original_first": g["top"][0]["code"],
                "original_pct": original["change_pct"] if original else None,
                "up": sum(r["change_pct"] > 0 for r in rows),
                "mean_pct": round(mean(r["change_pct"] for r in rows), 2) if rows else None,
                "strongest": leaders,
                "touch_coverage": touch_coverage,
                "reclaim_coverage": len(qualified),
                "first_reclaim": _first(signals) if len(qualified) == 5 else None,
                "first_touch": _first(touches) if touch_coverage == 5 else None,
                "opened": [r["code"] for r in rows if r.get("opened")],
            }
        )
    return summaries


def monitor(tp, day, cutoff, parent, live, deadline, *, source_factory=ClosedMarketSource):
    risk = SelectionRisk(day, cutoff)
    pool = {k: r for k, r in watchlist(parent).items() if not risk.excludes(k, r["name"])}
    gaps = [] if parent["status"] == "complete" else ["前一开放日基准仅部分覆盖"]
    items = []
    refs, limits = {}, {}
    if pool:
        if live:
            quotes = source_factory().sina.get_realtime_quotes(list(pool))
            if quotes.success:
                refs = _quotes_by_code(quotes.data, day, kind="live")
        else:
            fields = ("open", "pre_close", "close") if cutoff == "15:00" else ("open", "pre_close")
            refs = _daily_rows(tp.get_market_daily_quotes(day), "tushare:daily", day, pool, fields)
        wave_codes = {code for code, r in pool.items() if r["waves"]}
        if wave_codes:
            try:
                limits = _daily_rows(
                    tp.get_stock_limit_prices(day),
                    "tushare:stk_limit",
                    day,
                    wave_codes,
                    ("up_limit", "down_limit"),
                )
            except (TypeError, ValueError, RuntimeError, OSError):
                limits = {}
            if wave_codes - limits.keys():
                gaps.append(f"固定前五缺当日限价 {len(wave_codes - limits.keys())} 只")

    workers = local()

    def fetch(stock):
        code = stock["code"]
        try:
            quote = refs[code]
            if live and not quote_is_fresh(quote, received)[0]:
                raise ValueError("参考行情过期")
            if live and shanghai_now() >= deadline:
                raise TimeoutError
            if not hasattr(workers, "source"):
                workers.source = source_factory()
            reference = quote if not live and cutoff == "15:00" else None
            block = workers.source.minutes(
                code,
                day,
                cutoff,
                "live" if live else "history",
                verify_rows=lambda bars: _check_window(bars, reference),
                fallback_round=1,
            )
            fetched = shanghai_now()
            if live and fetched >= deadline:
                raise TimeoutError
            item = inspect(stock, block, quote, limits.get(code, {}).get("up_limit"))
            item["captured_at"] = fetched.isoformat()
            return item
        except Exception as exc:  # noqa: BLE001 - 逐票保留缺口，绝不输出上游异常正文。
            return {"code": code, "name": stock["name"], "gap": type(exc).__name__}

    received = shanghai_now()
    with ThreadPoolExecutor(max_workers=4) as executor:
        for r in executor.map(fetch, pool.values()):
            if "gap" in r:
                gaps.append(f"{r['name']} {r['code']} 开盘参考或完整分钟缺口（{r['gap']}）")
                continue
            if any(w["watch_ma"] and w["volume_ratio"] is None for w in r["waves"]):
                gaps.append(r["code"] + " 跨复权变化或缺量比，二波放量待核")
            items.append(r)
    return {
        "status": "source_failed" if pool and not items else "partial" if gaps else "complete",
        "items": items,
        "selection_risk": risk.audit,
        "groups": groups_at_cutoff(parent["groups"], items),
        "gaps": gaps,
        "previous": parent["date"],
        "expected": len(pool),
        "evaluated": len(items),
    }
