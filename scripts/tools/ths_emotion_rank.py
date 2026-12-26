"""只读计算情绪核心股票的前复权区间涨幅，供同花顺独立环境调用。"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
from fractions import Fraction
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

MARKETS = {"USHA": "SH", "USZA": "SZ", "USTM": "BJ"}


def anchors(pro, day, now):
    end = now.date() if now.hour >= 15 else now.date() - timedelta(days=1)
    start = end - timedelta(days=70)
    rows = pro.trade_cal(exchange="SSE", start_date=start.strftime("%Y%m%d"),
                         end_date=end.strftime("%Y%m%d")).to_dict("records")
    calendar = {row["cal_date"]: str(row["is_open"]) for row in rows}
    expected = {(start + timedelta(days=i)).strftime("%Y%m%d") for i in range(71)}
    if len(rows) != len(expected) or set(calendar) != expected or set(calendar.values()) - {"0", "1"}:
        raise ValueError("开放日历不完整")
    days = sorted((d for d, flag in calendar.items() if flag == "1"), reverse=True)
    if len(days) < 21 or days[0] != day.strftime("%Y%m%d"):
        raise ValueError("事实日不是最新已收盘交易日或日历不足")
    return [days[n] for n in (0, 5, 10, 20)]


def positive(value):
    number = Fraction(str(value))
    if number <= 0:
        raise ValueError("价格、成交量或复权因子无效")
    return number


def rank(codes, days, names, quotes, adjustments):
    def index(rows):
        data = {}
        for row in rows:
            key = row["ts_code"], row["trade_date"]
            if key in data:
                raise ValueError("行情记录重复")
            data[key] = row
        return data

    prices, factors = index(quotes), index(adjustments)
    keys, details = {}, {}
    for code in codes:
        market = MARKETS.get(code[:4])
        symbol = f"{code[4:]}.{market}"
        if not market or symbol not in names:
            details[code] = {"code": code, "fixed": "非股票或身份未核实"}
            continue
        values = []
        for day in days:
            row = prices[symbol, day]
            positive(row["vol"])
            values.append(positive(row["close"]) * positive(factors[symbol, day]["adj_factor"]))
        gains = tuple(values[0] / base - 1 for base in values[1:])
        keys[code] = gains
        details[code] = {"code": code, "name": names[symbol],
                         "pct_5_10_20": [round(float(v * 100), 6) for v in gains]}
    ranked = iter(sorted(keys, key=keys.get, reverse=True))
    return [details[next(ranked) if code in keys else code] for code in codes]


def calculate(pro, day, codes, now):
    days = anchors(pro, day, now)
    names = {}
    for row in pro.stock_basic(list_status="L", fields="ts_code,name").to_dict("records"):
        if row["ts_code"] in names or not row["name"]:
            raise ValueError("证券身份未核实")
        names[row["ts_code"]] = row["name"]
    symbols = [f"{code[4:]}.{MARKETS[code[:4]]}" for code in codes if code[:4] in MARKETS]
    if any(s not in names for s in symbols):
        raise ValueError("股票身份未核实")
    quotes, factors = [], []
    for start in range(0, len(symbols), 40):
        query = dict(ts_code=",".join(symbols[start:start+40]), start_date=days[-1], end_date=days[0])
        quotes.extend(pro.daily(**query, fields="ts_code,trade_date,close,vol").to_dict("records"))
        factors.extend(pro.adj_factor(**query, fields="ts_code,trade_date,adj_factor").to_dict("records"))
    return {"dates": days, "ranking": rank(codes, days, names, quotes, factors)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", type=date.fromisoformat, required=True)
    parser.add_argument("--codes", nargs="*", required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    from dotenv import load_dotenv
    load_dotenv(root / ".env")
    from providers.tushare_provider import TushareProvider
    from utils.network_env import without_standard_http_proxy

    with without_standard_http_proxy():
        provider = TushareProvider()
        if not provider.initialize():
            raise RuntimeError("行情不可用")
        result = calculate(provider.pro, args.date, args.codes, datetime.now(ZoneInfo("Asia/Shanghai")))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
