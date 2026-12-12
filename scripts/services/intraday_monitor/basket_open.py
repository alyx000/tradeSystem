"""一次性组合条件：各成员在本窗口中至少一笔成交严格低于该日涨停价。"""
from datetime import time, timedelta
import math

from .guards import is_close_finalization_window, is_intraday_session, quote_is_fresh


def _number(value):
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if not isinstance(value, bool) and math.isfinite(n) and n > 0 else None


def _price(value):
    n = _number(value)
    return n if n is not None and n == round(n, 2) else None


def load_limits(registry, rule, record, day):
    """只缓存同一事实日、成员身份匹配且唯一的正式涨跌停价，不以涨幅估算。"""
    members = dict(rule.members)
    codes = set(members) - record.get("opened", {}).keys()
    cache = record.get("limits", {})
    if cache.get("date") != day:
        cache = record["limits"] = {"date": day, "rows": {}, "conflicts": []}
    rows = cache["rows"]
    conflicts = cache.setdefault("conflicts", [])
    if codes <= rows.keys() | set(conflicts):
        return
    try:
        provider = registry.get_provider("tushare")
        if provider is None or not (getattr(provider, "_initialized", False) or provider.initialize()):
            return
        result = registry.call_specific("tushare", "get_stock_limit_prices", day)
    except Exception:
        return
    if not result.success or result.source != "tushare:stk_limit" or not isinstance(result.data, list):
        return
    by_code = {}
    for item in result.data:
        if (not isinstance(item, dict) or not isinstance(item.get("ts_code"), str)
                or item["ts_code"] not in members or str(item.get("trade_date")) not in (day, day.replace("-", ""))):
            continue
        by_code.setdefault(item["ts_code"], []).append(item)
    for code, matches in by_code.items():
        row = matches[0]
        if code in conflicts:
            continue
        up, down = _price(row.get("up_limit")), _price(row.get("down_limit"))
        bounds = [down, up] if len(matches) == 1 and up and down and down < up else None
        if code in rows and rows[code] != bounds:
            # 同日涨跌停价不变。补取其他成员时发现来源矛盾，隔离到次日；
            # 此前若已用这组矛盾数据记过开板，仅撤回该日的证据。
            conflicts.append(code)
            del rows[code]
            if record.get("opened", {}).get(code, {}).get("quote_at", "")[:10] == day:
                del record["opened"][code]
        elif bounds:
            rows[code] = bounds


def in_window(rule, now):
    return rule.is_effective_on(now.date()) and (is_intraday_session(now) or is_close_finalization_window(now))


def evaluate(rule, record, quotes, now):
    """每只仅保存首次确认时间（不冒充精确开板时刻）。回封/跨日均不撤销。"""
    valid, gaps = {}, []
    if not in_window(rule, now):
        return valid, ["收齐行情时已超出有效时段"], None
    opened = record.setdefault("opened", {})
    seen = record.setdefault("seen", {})
    cache = record.get("limits", {})
    limits = cache.get("rows", {}) if cache.get("date") == now.date().isoformat() else {}
    for code, name in rule.members:
        if code in opened:
            continue
        bounds, q = limits.get(code), quotes.get(code, {})
        if bounds is None:
            problem = "当日涨跌停价来源冲突" if code in cache.get("conflicts", []) else "未取得当日正式涨跌停价"
            gaps.append(f"{name}：{problem}")
            continue
        fresh, _, stamp = quote_is_fresh(q, now)
        if (not fresh or not stamp or not timedelta(0) <= now - stamp <= timedelta(minutes=5)
                or not (time(9, 30) <= stamp.time() <= time(11, 30)
                        or time(13) <= stamp.time() <= time(15))
                or (is_close_finalization_window(now) and stamp.time() != time(15))
                or q.get("_ambiguous") or q.get("_source") != "sina" or _number(q.get("volume")) is None):
            gaps.append(f"{name}：缺少新鲜、唯一且有成交的行情")
            continue
        low, op, last, high = (_price(q.get(k)) for k in ("low", "open", "price", "high"))
        down, up = bounds
        if None in (low, op, last, high) or not (down <= low <= min(op, last) <= max(op, last) <= high <= up):
            gaps.append(f"{name}：报价范围与当日涨跌停价不一致")
            continue
        tick = [stamp.isoformat(), op, low, high, last]
        prior = seen.get(code)
        if prior and (tick[0] < prior[0] or tick[0] == prior[0] and tick != prior
                      or tick[0][:10] == prior[0][:10] and (op != prior[1] or low > prior[2] or high < prior[3])):
            gaps.append(f"{name}：倒序或矛盾报价")
            continue
        valid[code] = stamp
        seen[code] = tick
        if low < up:
            opened[code] = dict(code=code, name=name, low=low, limit=up, quote_at=tick[0],
                                reason="开盘未封" if op < up else "盘中开板")
    if valid:
        record.update(trade_date=now.date().isoformat(), updated_at=now.isoformat(),
                      last_quote_at=max(valid.values()).isoformat())
    if not valid or not all(code in opened for code, _ in rule.members):
        return valid, gaps, None
    record["completed"] = True
    return valid, gaps, dict(rule_id=rule.rule_id, event_id=f"{rule.rule_id}:all-open",
                             quote_at=record["last_quote_at"], threshold_mode=rule.threshold_mode,
                             opened=[opened[code] for code, _ in rule.members])


def status(rule, record):
    opened = record.get("opened", {})
    return dict(condition_text="有效期内累计，全部曾低于各自当日涨停价时提醒一次",
                delivered_at=record.get("delivered_at"),
                all_open_confirmed=bool(record.get("completed")),
                opened=[opened[c] for c, _ in rule.members if c in opened],
                remaining=[name for c, name in rule.members if c not in opened])
