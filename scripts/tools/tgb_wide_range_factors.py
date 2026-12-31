"""宽幅震荡专用。只为上市首日漏行核验同一证券、同一日的原始技术因子。"""

import ast
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd

from providers.adj_factor_evidence import positive_factor
from utils.qfq import OHLC_PRICE_KEYS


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
        if count != 1:
            raise ValueError("技术因子回包为空或重复")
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


def complete_listing_factors(day, quotes, factors, basic, history, registry, receipt, folder):
    """原始截面另存。只追加已核实的漏行，不替换已有值，不从未来交易日反推。"""
    if date.fromisoformat(day).isoformat() != day or (folder / "SHA256SUMS").exists():
        raise ValueError("行情日无效或归档已封存")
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
        return factors
    used = _attempts_used(folder, day, receipt, len(factors))
    if used + len(missing) > 3:
        raise ValueError(f"source_failed {day} 因子来源或剩余核对次数不足，缺 {len(missing)} 只")
    if (not basic.ts_code.is_unique or not set(quotes.ts_code) <= set(basic.ts_code)
            or any(set(missing).intersection(frame.ts_code) for frame in history)
            or not basic.set_index("ts_code").loc[missing, "list_date"].isin([compact, day]).all()):
        raise ValueError(f"source_failed {day} 因子缺口无法确认为上市首日 {missing}")
    if "symbol" in basic:
        symbols = basic.set_index("ts_code").loc[missing, "symbol"].tolist()
        if symbols != [code[:6] for code in missing]:
            raise ValueError(f"source_failed {day} 上市证券代码不符")
    provider = registry.get_provider("tushare")
    indexed = quotes.set_index("ts_code", drop=False)
    with (folder / f"factor-market-{day}.pkl").open("xb") as batch:
        factors.to_pickle(batch)
    supplements = []
    for attempt, code in enumerate(missing, used + 1):
        row = _reference(provider, indexed.loc[code], day, attempt, folder)
        supplements.append(row)
    receipt.extend(("stk_factor_pro", str((code, day)), "tushare:stk_factor_pro", attempt)
                   for attempt, code in enumerate(missing, used + 1))
    return pd.concat([factors, pd.DataFrame(supplements)], ignore_index=True)
