"""沿用断板的连板基线和分钟契约。独立按收盘重建，不依赖尾盘入选或 PK。"""

import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
from threading import local

from services.selection_risk import SelectionRisk
from providers.base import DataResult
from services.board_break_intraday import data, eastmoney
from services.course_core_minutes import (
    SOURCES,
    ClosedMarketSource,
    _check_window,
    _daily_rows,
)
from services.intraday_events.limit_down_book import _read
from utils import is_st_stock
from utils.realtime_quote import quote_is_fresh, shanghai_now

from . import rules

BAD = (ValueError, KeyError, TypeError, OSError, AttributeError, OverflowError)
ALLOWED = SOURCES | {eastmoney.TRENDS_SOURCE, "tushare:rt_min_daily"}
MIXED_OPEN = "09:30 含多个成交价，改用备源完整分钟"


class CourseMinuteSource(ClosedMarketSource):
    """保留实时源分列的开盘成交。其余来源继续沿用原分钟契约。"""

    keep_opening_auction = True

    def _tushare_minutes(self, code, day, cutoff, mode):
        result = super()._tushare_minutes(code, day, cutoff, mode)
        row = result.get("opening_auction")
        if row is not None:
            # 部分实时分桶混有连续竞价。交给既有逐源流程重取整窗，不能丢弃该段或猜测成交顺序。
            prices = {data.number(row.get(k), positive=True) for k in ("open", "high", "low", "close")}
            if len(prices) > 1:
                raise data.EvidenceError(MIXED_OPEN)
        return result


class OpeningError(ValueError):
    """只含本地定义的校验原因，可在缺口栏展示。"""


def daily(raw, codes):
    evidence = raw["zhong_prefix_effect"]["evidence"]
    return _daily_rows(
        DataResult(evidence["quotes"], evidence["quote_source"]),
        "tushare:daily",
        raw["date"],
        codes,
        ("pre_close", "open", "close"),
    )


def eligible_names(raw):
    pool = raw["market_strength"]
    if pool["trade_date"] != raw["date"] or any(
        pool["sources"][field]["status"] != "success" for field in ("identity", "st", "quotes")
    ):
        raise ValueError("当日主板身份或风险名单缺失")
    members = {r["code"]: r for r in pool["rows"]}
    if len(members) != len(pool["rows"]):
        raise ValueError("市场强度成分重复")
    return {code: r for code, r in members.items() if r.get("name") and not is_st_stock(r["name"])}


def select(lead, broken):
    universe = data.baseline(lead, lead["date"])
    up = {r["code"] for r in data.limit_rows(broken)}
    down = {r["code"] for r in data.limit_rows(broken, key="limit_down")}
    members = eligible_names(broken)
    quotes = daily(broken, {r["code"] for r in universe})
    candidates, excluded, gaps = [], [], []
    for r in universe:
        c = r["code"]
        q = quotes.get(c)
        if c not in members or not q or r["height"] < 2 or is_st_stock(r["name"]):
            gaps.append(c + " 断板日交易、非ST身份或日线待核")
            continue
        reason = rules.break_day(q["close"], q["pre_close"], c in up, c in down)
        if reason == "invalid":
            gaps.append(c + " 涨跌停与日线冲突")
            continue
        item = {
            "code": c,
            "name": members[c]["name"],
            "height": r["height"],
            "industry": members[c].get("industry"),
            "break_pct": rules.pct(q["close"], q["pre_close"]),
            "break_close": q["close"],
            "limit_down": c in down,
        }
        if reason in ("above", "resealed"):
            excluded.append(dict(item, reason=reason))
        else:
            candidates.append(item)
    return {
        "universe": len(universe),
        "candidates": candidates,
        "excluded": excluded,
        "gaps": gaps,
    }


def live_refs(response, codes, now):
    if not response.success or response.source != "sina" or not isinstance(response.data, list):
        raise ValueError("同日昨收来源缺失")
    counts = Counter(r.get("code") for r in response.data if isinstance(r, dict))
    refs = {}
    for q in response.data:
        code = q.get("code") if isinstance(q, dict) else None
        if code not in codes or counts[code] != 1 or not q.get("name") or is_st_stock(q["name"]):
            continue
        try:
            valid, _, at = quote_is_fresh(q, now)
            if valid and at <= now:
                refs[code] = {
                    "source": response.source,
                    "pre_close": data.number(q["pre_close"], positive=True),
                    "open": data.number(q["open"], positive=True),
                    "quote_at": at.isoformat(),
                }
        except BAD:
            continue
    return refs


def _opening(block, code, day, quote, first):
    reference = rules.price(quote["open"])
    if "opening_auction" not in block:
        if abs(rules.price(first["open"]) - reference) > Decimal("0.005"):
            raise OpeningError("首分钟与开盘价不符，缺少独立竞价记录")
        return None
    row = block["opening_auction"]
    if (
        block["source"] != "tushare:rt_min_daily"
        or quote.get("source") != "sina"
        or not isinstance(row, dict)
        or row.get("ts_code") != code
        or row.get("code", code) != code
        or datetime.fromisoformat(str(row.get("trade_time", row.get("time"))))
        != datetime.fromisoformat(day + "T09:30:00")
    ):
        raise OpeningError("竞价记录的来源、代码或时点不符")
    values = {
        k: data.number(row.get(k), positive=True) for k in ("open", "high", "low", "close", "vol", "amount")
    }
    price = rules.price(values["open"])
    if (
        not values["open"] == values["high"] == values["low"] == values["close"]
        or abs(price - reference) > Decimal("0.005")
        or abs(rules.price(values["amount"]) / rules.price(values["vol"]) - price) > Decimal("0.01")
    ):
        raise OpeningError("竞价成交与开盘价或量额不符")
    return dict(ts_code=code, time=day + " 09:30:00", **values)


def evaluate(block, code, day, cutoff, quote, *, as_of=None):
    if (
        block["status"] != "complete"
        or block["source"] not in ALLOWED
        or block["volume_unit"] != "share"
        or block["amount_unit"] != "CNY"
        or block.get("adjust", "none") != "none"
        or not re.fullmatch("[a-f0-9]{64}", str(block["raw_sha256"]))
        or not block["requested_at"]
    ):
        raise ValueError("分钟来源、单位或状态不可用")
    requested = datetime.fromisoformat(block["requested_at"])
    end = datetime.fromisoformat(day + "T" + cutoff).replace(tzinfo=data.TZ)
    if not requested.tzinfo or requested < end or as_of is not None and requested > as_of:
        raise ValueError("分钟取数时间早于窗口或晚于采集时点")
    rows = block["rows"]
    if any(b.get("code", code) != code or b.get("ts_code", code) != code for b in rows):
        raise ValueError("分钟股票不一致")
    checked = data.normalize_minutes([dict(r, ts_code=code) for r in rows], code, day, cutoff)["rows"]
    if rows[: len(checked)] != checked:
        raise ValueError("分钟顺序不符")
    auction = _opening(block, code, day, quote, checked[0])
    _check_window(checked, quote if "close" in quote else None)
    result = rules.path(checked, quote["pre_close"], opening_auction=auction)
    if any(a.get("reason") == MIXED_OPEN for a in block.get("attempts", [])):
        result["fallback_reason"] = MIXED_OPEN
    return dict(
        result,
        source=block["source"],
        requested_at=block["requested_at"],
        raw_sha256=block["raw_sha256"],
        window_sha256=data.digest(checked),
        reference_source=quote.get("source"),
        reference_at=quote.get("quote_at"),
    )


def archives(base, day):
    found = {}
    issues = []
    for folder, schema, key in (
        ("course-core-minutes", "course-core-minutes-v1", "minutes"),
        ("theme-intraday-breadth/minutes", "course-theme-minutes-v1", "bars"),
    ):
        try:
            doc = _read(base / folder / (day + ".json"), day)
            if not doc:
                continue
            if doc["schema"] != schema:
                raise ValueError
            for code, stock in doc["stocks"].items():
                ref = stock.get("reference") or {}
                if stock.get(key) and ref.get("code") == code and ref.get("trade_date") == day:
                    found.setdefault(code, []).append((folder, ref, stock[key]))
        except BAD:
            issues.append(folder + " 原档未通过日期或摘要核验")
    return found, issues


def monitor(
    selection,
    base,
    day,
    cutoff,
    today,
    *,
    live,
    fetch,
    cached=None,
    deadline=None,
    source_factory=CourseMinuteSource,
):
    risk = SelectionRisk(day, cutoff)
    targets = risk.keep(selection["candidates"])
    codes = {r["code"] for r in targets}
    local_bars = {}
    gaps = list(selection["gaps"])
    refs = {}
    if codes:
        try:
            if live:
                response = source_factory().sina.get_realtime_quotes(sorted(codes))
                refs = live_refs(response, codes, shanghai_now())
            elif today:
                refs = daily(today, codes & eligible_names(today).keys())
                local_bars, issues = archives(base, day)
                for code, records in (cached or {}).items():
                    local_bars.setdefault(code, []).extend(records)
                gaps.extend(issues)
            else:
                gaps.append("回放日的盘后行情归档缺失")
        except Exception as exc:  # noqa: BLE001 - 参考源异常须保留已确认的候选，避免上游异常泄密。
            gaps.append("当日参考行情不可用（" + type(exc).__name__ + "）")
    workers = local()

    def inspect(stock):
        code = stock["code"]
        quote = refs.get(code)
        if not quote:
            return dict(stock, gap="同日昨收、开盘或非ST身份待核")
        checks = []
        for origin, ref, block in local_bars.get(code, []):
            try:
                if ref["pre_close"] != quote["pre_close"] or ref["close"] != quote["close"]:
                    raise ValueError
                result = evaluate(block, code, day, cutoff, quote, as_of=shanghai_now())
                checks.append((dict(result, origin=origin), block["rows"][: result["minutes"]]))
            except BAD:
                continue
        if checks:
            if len({r["window_sha256"] for r, _ in checks}) != 1:
                return dict(stock, gap="两份本地分钟档不一致")
            return dict(stock, path=checks[0][0], bars=checks[0][1])
        if not (live or fetch):
            return dict(stock, gap="无可核验的完整分钟档")
        try:
            if live and shanghai_now() >= deadline:
                raise TimeoutError
            if not hasattr(workers, "market"):
                workers.market = source_factory()
            block = workers.market.minutes(
                code,
                day,
                cutoff,
                "live" if live else "history",
                verify_rows=lambda rows: _check_window(rows, quote if not live else None),
                fallback_round=1,
            )
            if live and shanghai_now() >= deadline:
                raise TimeoutError
            result = evaluate(block, code, day, cutoff, quote, as_of=shanghai_now())
            return dict(
                stock,
                path=dict(result, origin="live" if live else "history"),
                bars=block["rows"][: result["minutes"]],
            )
        except OpeningError as e:
            return dict(stock, gap=str(e))
        except Exception as e:  # noqa: BLE001 - 逐股捕获上游错误，避免泄露凭据。
            return dict(stock, gap="分钟核验失败（" + type(e).__name__ + "）")

    with ThreadPoolExecutor(max_workers=4) as executor:
        items = list(executor.map(inspect, targets))
    gaps.extend(r["code"] + " " + r["gap"] for r in items if "gap" in r)
    for item in items:
        if invalid := item.get("path", {}).get("vwap_gaps"):
            gaps.append(f"{item['name']} {len(invalid)} 根分钟量额与价格不符，{invalid[0]} 起均价线待核")
    checked = [r["path"] for r in items if "path" in r]
    counts = {
        key: sum(p[key] is not None for p in checked) if checked or not gaps else None
        for key in ("first", "pullback", "recross")
    }
    status = "source_failed" if gaps and not checked else "partial" if gaps else "complete"
    return {
        "status": status,
        "universe": selection["universe"],
        "selection_risk": risk.audit,
        "excluded": selection["excluded"] + [dict(r, reason="selection_risk")
                                             for r in selection["candidates"] if r not in targets],
        "expected": len(items),
        "evaluated": len(checked),
        "items": items,
        "counts": counts,
        "gaps": gaps,
    }
