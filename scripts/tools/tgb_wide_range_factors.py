"""宽幅震荡专用。核实上市首日漏行，原始行情与有因子的计算样本分开保存。"""

import ast
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd

from providers.adj_factor_evidence import positive_factor
from utils.qfq import OHLC_PRICE_KEYS

FIELDS = (*OHLC_PRICE_KEYS, "vol", "amount")
RAW_LISTING_QUOTES = "wide_range_unadjusted_listing_quotes"


def _attempts_used(folder, day, receipt, row_count):
    """成功回执没有后续空回包或失败记录，须同时核对本批逐次调用日志。"""
    error = f"source_failed {day} 无法核实本批因子尝试次数"
    try:
        log = [ast.literal_eval(line) for line in (folder / "attempts.txt").read_text().splitlines()]
        calls = [row for row in log if row[0] in ("get_adj_factor", "get_stock_adj_factor_range",
                                                   "stk_factor_pro") and day in row[1]]
        count = len(calls)
        expected = ("get_adj_factor", str((day,)), "tushare:adj_factor", count)
        if (not calls or count >= 3 or receipt.count(expected) != 1
                or any(row[:3] != ("get_adj_factor", (day,), i) for i, row in enumerate(calls, 1))
                or calls[-1][3:6] != (True, "tushare:adj_factor", row_count)):
            raise ValueError(error)
    except (OSError, SyntaxError, TypeError, ValueError, IndexError, KeyError):
        raise ValueError(error) from None
    return count


def _reference(provider, quote, day, attempt, folder):
    code = quote["ts_code"]
    compact = day.replace("-", "")
    verified = False
    count = None
    try:
        rows = provider._query_records(
            "stk_factor_pro", ts_code=code, start_date=compact, end_date=compact,
            fields="ts_code,trade_date,open,high,low,close,adj_factor",
        )
        count = len(rows)
        pd.to_pickle(rows, folder / f"factor-reference-{day}-{code}.pkl")
        if rows == []:
            return None
        if count != 1:
            raise ValueError("技术因子回包重复")
        row = rows[0]
        if (row["ts_code"] != code or row.get("code", code) != code
                or row["trade_date"] not in (day, compact)):
            raise ValueError("技术因子证券或日期不符")
        prices = {k: positive_factor(row[k]) for k in OHLC_PRICE_KEYS}
        if (any(prices[k] != positive_factor(quote[k]) for k in OHLC_PRICE_KEYS)
                or not prices["low"] <= min(prices["open"], prices["close"])
                <= max(prices["open"], prices["close"]) <= prices["high"]):
            raise ValueError("技术因子开高低收与日线不符")
        value = positive_factor(row["adj_factor"])
        verified = True
        return dict(ts_code=code, trade_date=compact, adj_factor=value)
    except Exception as exc:
        # 原始异常可能含上游连接信息。
        raise ValueError(f"source_failed {day} {code} 无法核实上市首日复权因子 ({type(exc).__name__})") from None
    finally:
        stamp = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
        with (folder / "attempts.txt").open("a", encoding="utf-8") as stream:
            print(("stk_factor_pro", (code, day), attempt, verified, "tushare:stk_factor_pro", count, stamp),
                  file=stream)


def _listing_codes(day, quotes, factors, basic, history):
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("行情日无效")
    compact = day.replace("-", "")
    for frame in (quotes, factors):
        if (len(frame) < 4000 or not frame.ts_code.is_unique
                or not frame.ts_code.str.fullmatch(r"[0-9]{6}\.(?:SH|SZ|BJ)", na=False).all()
                or ("code" in frame and not frame.ts_code.equals(frame.code))
                or not frame.trade_date.isin([day, compact]).all()):
            raise ValueError("全市场行情或因子不足、重复或错日")
    factors.adj_factor.map(positive_factor)
    missing = sorted(set(quotes.ts_code) - set(factors.ts_code))
    if not missing:
        return []
    if len(quotes) - len(missing) < 4000:
        raise ValueError("source_failed 有效联结不足 4000 只")
    if (not basic.ts_code.is_unique or not set(quotes.ts_code) <= set(basic.ts_code)
            or any(set(missing).intersection(frame.ts_code) for frame in history)
            or not basic.set_index("ts_code").loc[missing, "list_date"].isin([compact, day]).all()):
        raise ValueError(f"source_failed {day} 因子缺口无法确认为上市首日 {missing}")
    if "symbol" in basic:
        symbols = basic.set_index("ts_code").loc[missing, "symbol"].tolist()
        if symbols != [code[:6] for code in missing]:
            raise ValueError(f"source_failed {day} 上市证券代码不符")
    return missing


def _check_quote(quote, day, rows):
    code = quote["ts_code"]
    if (not isinstance(rows, list) or len(rows) != 1 or rows[0].get("ts_code") != code
            or rows[0].get("code", code) != code or rows[0].get("trade_date") not in (day, day.replace("-", ""))
            or any(positive_factor(rows[0].get(k)) != positive_factor(quote[k]) for k in FIELDS)
            or not quote.low <= min(quote.open, quote.close) <= max(quote.open, quote.close) <= quote.high):
        raise ValueError(f"source_failed {day} {code} 上市首日单股量价与全市场不一致")


def _listing_quote(provider, quote, day, folder):
    code, compact = quote.ts_code, day.replace("-", "")
    verified = False
    count = None
    try:
        rows = provider._query_records("daily", ts_code=code, start_date=compact, end_date=compact,
                                       fields="ts_code,trade_date,open,high,low,close,vol,amount")
        count = len(rows)
        pd.to_pickle(rows, folder / f"listing-daily-{day}-{code}.pkl")
        _check_quote(quote, day, rows)
        verified = True
    except Exception as exc:
        raise ValueError(f"source_failed {day} {code} 无法核实上市首日量价 ({type(exc).__name__})") from None
    finally:
        stamp = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
        with (folder / "attempts.txt").open("a", encoding="utf-8") as stream:
            print(("get_stock_daily_range", (code, day, day), 1, verified, "tushare:daily", count, stamp),
                  file=stream)


def complete_listing_factors(day, quotes, factors, basic, history, registry, receipt, folder):
    """原始截面另存。只追加已核实的漏行，不替换已有值，不从未来交易日反推。"""
    if (folder / "SHA256SUMS").exists():
        raise ValueError("归档已封存")
    missing = _listing_codes(day, quotes, factors, basic, history)
    if not missing:
        return factors
    used = _attempts_used(folder, day, receipt, len(factors))
    if used + len(missing) > 3:
        raise ValueError(f"source_failed {day} 因子来源或剩余核对次数不足，缺 {len(missing)} 只")
    provider = registry.get_provider("tushare")
    indexed = quotes.set_index("ts_code", drop=False)
    with (folder / f"factor-market-{day}.pkl").open("xb") as batch:
        factors.to_pickle(batch)
    supplements, checks = [], []
    for attempt, code in enumerate(missing, used + 1):
        row = _reference(provider, indexed.loc[code], day, attempt, folder)
        checks.append(("stk_factor_pro", str((code, day)), "tushare:stk_factor_pro" if row else
                       "tushare:stk_factor_pro:empty", attempt))
        if row:
            supplements.append(row)
        else:
            _listing_quote(provider, indexed.loc[code], day, folder)
            checks.append(("get_stock_daily_range", str((code, day, day)), "tushare:daily", 1))
    receipt.extend(checks)
    return pd.concat([factors, pd.DataFrame(supplements)], ignore_index=True) if supplements else factors


def separate_listing_quotes(day, quotes, factors, basic, history, folder):
    """只在技术因子明确为空、单股量价吻合且无更早行情时，单列首日样本。"""
    if (folder / "SHA256SUMS").exists():
        raise ValueError("归档已封存")
    missing = _listing_codes(day, quotes, factors, basic, history)
    if missing:
        rows = _gap_evidence(folder, day, quotes, missing)
        rows.to_csv(folder / f"listing-gaps-{day}.csv", index=False, mode="x")
    return quotes[~quotes.ts_code.isin(missing)].copy()


def _gap_evidence(folder, day, quotes, missing):
    indexed = quotes.set_index("ts_code", drop=False)
    for code in missing:
        if pd.read_pickle(folder / f"factor-reference-{day}-{code}.pkl") != []:
            raise ValueError(f"source_failed {day} {code} 非空因子证据不能按缺失处理")
        _check_quote(indexed.loc[code], day, pd.read_pickle(folder / f"listing-daily-{day}-{code}.pkl"))
    return indexed.loc[missing, ["ts_code", "trade_date", *FIELDS]].assign(
        list_date=day, status="sample_insufficient", factor_status="missing",
        reference_source="tushare:stk_factor_pro", reference_status="empty", quote_source="tushare:daily")


def checked_listing_gaps(folder, day, daily):
    """复算和封存都从原行情、原始因子、证券名录和两份单股回包重新核对。"""
    raw = pd.read_pickle(folder / f"quote-raw-{day}.pkl")
    factors = pd.read_pickle(folder / f"factor-raw-{day}.pkl")
    path = folder / f"listing-gaps-{day}.csv"
    if set(raw.ts_code) <= set(factors.ts_code) and not path.exists():
        return []
    basic = pd.read_pickle(folder / "basic.pkl")
    missing = _listing_codes(day, raw, factors, basic, (daily[daily.trade_date <= day],))
    if not missing or not path.is_file():
        raise ValueError("上市首日因子缺口与附件不符")
    expected = _gap_evidence(folder, day, raw, missing)
    if expected.to_csv(index=False) != path.read_text():
        raise ValueError("上市首日单列明细不一致")
    linked = pd.read_pickle(folder / f"market-{day}.pkl")
    if (not linked.ts_code.is_unique or set(linked.ts_code) != set(raw.ts_code) - set(missing)
            or set(daily.loc[daily.trade_date == day, "ts_code"]) != set(linked.ts_code)):
        raise ValueError("上市首日单列与联结行情范围不符")
    retained = [row for row in daily.attrs.get(RAW_LISTING_QUOTES, []) if row["trade_date"] == day]
    if retained != _raw_listings(raw, missing):
        raise ValueError("单股交叉核验用的原始首日行情不一致")
    return missing


def _raw_listings(raw, codes):
    return raw.set_index("ts_code", drop=False).loc[sorted(codes), ["ts_code", "trade_date", *FIELDS]].to_dict("records")


def carry_listing_quotes(daily, history, folder, gaps):
    """单列首日量价随已验签日线缓存滚动，仅在逐票原始量价交叉核验时使用。"""
    days = set(daily.trade_date)
    rows = [row for row in history.attrs.get(RAW_LISTING_QUOTES, []) if row["trade_date"] in days]
    for day, codes in sorted(gaps.items()):
        if codes:
            rows.extend(_raw_listings(pd.read_pickle(folder / f"quote-raw-{day}.pkl"), codes))
    daily.attrs.pop(RAW_LISTING_QUOTES, None)
    if rows:
        daily.attrs[RAW_LISTING_QUOTES] = rows


def verification_history(daily):
    """验证脚本只比较 OHLC、成交量和成交额，不将补入的原始行用于任何复权计算。"""
    rows = daily.attrs.get(RAW_LISTING_QUOTES, [])
    if not rows:
        return daily
    first = daily.groupby("ts_code").trade_date.min().to_dict()
    days = set(daily.trade_date)
    for row in rows:
        code, day = row["ts_code"], row["trade_date"]
        if (day not in days or (code in first and day >= first[code])
                or set(row) != {"ts_code", "trade_date", *FIELDS}):
            raise ValueError("原始首日量价与计算缓存冲突")
        _check_quote(pd.Series(row), day, [row])
    if len({row["ts_code"] for row in rows}) != len(rows):
        raise ValueError("同股有多条单列首日量价")
    columns = ["ts_code", "trade_date", *FIELDS]
    return pd.concat([daily[columns], pd.DataFrame(rows)[columns]], ignore_index=True).sort_values(
        ["ts_code", "trade_date"])


def coverage_text(gaps, linked, factors):
    if not gaps:
        return f"目标日 {linked} 条行情与同日 {factors} 条唯一因子有效联结率100%"
    return (f"全市场复权因子覆盖不完整，行情匹配 {linked}/{linked + len(gaps)}。"
            f"{'、'.join(gaps)} 上市首日缺少因子，单列为样本不足。其余行情全部匹配同日因子")
