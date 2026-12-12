"""同一标的与日期的交叉核验。行业口径不强行映射，资金项与成交额分列。"""

from services import institution_survey
from services.etf_option_sentiment import DEFAULT_UNDERLYINGS

from .history import BAD, raw_rows, unique, value
from .patterns import percentile
from .sources import read


def profit(root, d, code):
    r = read(root / "market-followup" / d / (code + ".income.json"), d)
    data = r["summary"]
    if (
        r["source"] != "tushare:income"
        or r["code"] != code
        or data["status"] != "complete"
    ):
        raise ValueError
    latest, old = data["latest"], data["prior_year"]
    if (
        not all(x["end_date"] <= x["ann_date"] <= d for x in (latest, old))
        or latest["end_date"][4:] != old["end_date"][4:]
        or int(latest["end_date"][:4]) - int(old["end_date"][:4]) != 1
        or not old["value"]
    ):
        raise ValueError
    return (
        latest["end_date"],
        latest["ann_date"],
        round(100 * (latest["value"] - old["value"]) / abs(old["value"]), 2),
    )


def research_day(day, rows):
    return bool(rows) and all(
        isinstance(r, dict)
        and r.get("date") == day
        and isinstance(r.get("institution"), str)
        and r["institution"].strip()
        and isinstance(r.get("stock_code"), str)
        and r["stock_code"].isdigit()
        and len(r["stock_code"]) == 6
        for r in rows
    )


def stock_margin(rows, days):
    for d in reversed(days[-2:]):
        if d not in rows:
            continue
        net = {}
        for c, r in unique(rows[d], "ts_code").items():
            buy, repay = value(r.get("rzmre")), value(r.get("rzche"))
            if (
                r.get("code") == c
                and r.get("trade_date") == d.replace("-", "")
                and None not in (buy, repay)
                and min(buy, repay) >= 0
            ):
                net[c] = d + " " + str(round((buy - repay) / 1e4, 1))
        return net
    return {}


def institutions(root, conn, days, frames, gaps):
    d = days[-1]
    s = institution_survey.load_archived_survey_scan(
        d, archive_root=root / "institution-survey"
    )["report"]
    if s["end_date"] != d or s["days"] != 7 or s["include_briefings"]:
        raise ValueError
    sources = raw_rows(conn, "research_report_list", days[-10], d)
    sources = {
        dt: rows
        for dt, rows in sources.items()
        if dt in days[-10:] and research_day(dt, rows)
    }
    financing = stock_margin(raw_rows(conn, "margin_detail", days[-2], d), days)
    if not financing:
        gaps.append("近两日逐证券融资披露缺口")
    broker = raw_rows(conn, "top_inst", days[-5], d)
    now = frames.get(d, {})
    old = frames.get(days[-2], {})
    heating = {x["sector"] for x in s.get("heating_sectors", [])}
    rows = []
    if s["truncated"] or len(sources) < 10 or len(broker) < 5:
        gaps.append(
            f"调研截断 {s['truncated']}，研报有效 {len(sources)}/10 日、龙虎榜 {len(broker)}/5 日"
        )
    for r in s["top_stocks"][:10]:
        c = r["ts_code"]
        if r["latest_notice_date"] > d:
            raise ValueError
        firms = [
            {
                x["institution"]
                for dt in window
                for x in sources.get(dt, [])
                if x.get("date") == dt
                and x.get("stock_code") == c[:6]
                and x.get("institution")
            }
            for window in (days[-10:-5], days[-5:])
        ]
        coverage = [
            len(firms[j]) if all(dt in sources for dt in window) else None
            for j, window in enumerate((days[-10:-5], days[-5:]))
        ]
        try:
            period, ann, yoy = profit(root, d, c)
        except BAD:
            period = ann = yoy = None
            gaps.append(c + " 已披露归母净利未核验")
        changes = [now.get("amount", {}).get(c), old.get("amount", {}).get(c)]
        diff = round(changes[0] - changes[1], 2) if None not in changes else None
        # 同一股票多个上榜理由可能重复计金额，仅用最近一个有唯一口径的日期。
        flow = None
        for day in reversed(days[-5:]):
            if day not in broker:
                break
            values = {
                value(x.get("net_amount"))
                for x in broker.get(day, [])
                if x.get("code") == c
            }
            if values:
                if len(values) == 1 and None not in values:
                    flow = day + " " + str(round(values.pop() / 1e4, 1))
                break
        if None in coverage or yoy is None or diff is None:
            label = None
        elif coverage[1] > coverage[0] and yoy > 0 and diff > 0:
            label = "研报扩围、盈利增长、放量"
        elif coverage[1] > coverage[0] and (yoy <= 0 or diff < 0):
            label = "研报扩围但业绩或成交不同向"
        else:
            label = "未齐升"
        rows.append(
            [
                r["name"] + " " + c,
                r["sector"],
                r["total_orgs"],
                "升温榜" if r["sector"] in heating else None,
                *coverage,
                period,
                ann,
                yoy,
                diff,
                financing.get(c),
                flow,
                label,
            ]
        )
    return rows


def option_context(root, days, reader, gaps):
    rows = []
    for code in DEFAULT_UNDERLYINGS:
        data = {}
        for d in days[-21:]:
            try:
                item = reader(root, d, code)
                if item["complete"]:
                    data[d] = item
            except BAD:
                continue
        day = days[-1]
        if day not in data:
            gaps.append(code + " 无已核验当日期权链")
            continue
        item = data.pop(day)
        iv = item["near_atm"]["atm_iv_pct"]
        same = data.get(days[-2])
        change = (
            round(iv - same["near_atm"]["atm_iv_pct"], 2)
            if same and same["near_month"] == item["near_month"]
            else None
        )
        rank = percentile([x["near_atm"]["atm_iv_pct"] for x in data.values()], iv)
        if rank is None:
            gaps.append(f"{code} 期权历史 {len(data)}/20 日，少于10日不算分位")
        spot = item["spot_pct"]
        label = None
        if change is not None and spot is not None:
            label = (
                "上涨且波动升温"
                if spot > 0 and change >= 1
                else "下跌且波动降温"
                if spot < 0 and change <= -1
                else "未见价格与波动同向大幅变化"
            )
        rows.append(
            [
                item["underlying_name"] + " " + code,
                spot,
                iv,
                change,
                len(data),
                rank,
                label,
            ]
        )
    return rows


def spread(root, d):
    report = read(root / "domestic-index-futures" / (d + ".json"), d)
    products = report["products"]
    codes = {c[2:] for c in products["IF"]["basis_points"] if c.startswith("IF")} & {
        c[2:] for c in products["IM"]["basis_points"] if c.startswith("IM")
    }
    contract = min(codes)
    ratios = []
    for prefix, spot in (("IF", "000300.SH"), ("IM", "000852.SH")):
        item = products[prefix]
        if item["status"] != "complete":
            raise ValueError
        code = prefix + contract
        price = item["spot"][spot]["data"]["close"]
        diff = item["bars"][code]["data"]["close"] - price
        if price <= 0 or abs(diff - item["basis_points"][code]) > 0.001:
            raise ValueError
        ratios.append(round(diff / price * 100, 3))
    return contract, *ratios


def risk(root, frames, days, gaps):
    d = days[-1]
    frame = frames[d]
    index = frame["indices"]
    rows = []
    sh = index.get("shanghai")
    up = frame["up"]
    if up is not None and sh is not None:
        rows.append(
            ["上证 / 全市场", d, f"{sh:+.2f}%", f"上涨 {up:.2f}%", frame["state"]]
        )
    if (
        "csi300" in index
        and "csi1000" in index
        and None not in (index["csi300"], index["csi1000"])
    ):
        large, small = index["csi300"], index["csi1000"]
        rows.append(
            [
                "沪深300 / 中证1000",
                d,
                f"{large:+.2f}%",
                f"{small:+.2f}%",
                f"小盘相对 {small - large:+.2f} pp",
            ]
        )
        try:
            contract, base_if, base_im = spread(root, d)
            rows.append(
                [
                    "IF / IM " + contract,
                    d,
                    f"{base_if:+.3f}%",
                    f"{base_im:+.3f}%",
                    "期现风格背离"
                    if (small - large) * (base_im - base_if) < 0
                    else "未见反向",
                ]
            )
        except BAD:
            gaps.append("IF、IM 同月基差不完整")
    prior = frames.get(days[-2], {})
    margins = [x.get("margin", {}) for x in (prior, frame)]
    dates = [x.get("trade_date") for x in margins]
    if (
        all(t in days for t in dates)
        and days.index(dates[1]) - days.index(dates[0]) == 1
        and margins[0].get("market_scope")
        and margins[0].get("market_scope") == margins[1].get("market_scope")
        and all(value(m.get("total_rzye_yi")) is not None for m in margins)
    ):
        delta = round(margins[1]["total_rzye_yi"] - margins[0]["total_rzye_yi"], 2)
        match = frames.get(dates[1], {}).get("indices", {}).get("shanghai")
        rows.append(
            [
                "上证 / 融资余额",
                dates[1],
                f"{match:+.2f}%" if match is not None else None,
                f"{delta:+.2f} 亿",
                ("价融背离" if delta * match < 0 else "未见反向")
                if match is not None
                else None,
            ]
        )
    else:
        gaps.append("融资披露非连续或范围不可比")
    for fund in frame["etf"]:
        if fund.get("code") not in ("510300", "510500", "510050", "588000"):
            continue
        asof = fund.get("as_of_date")
        before = fund.get("prev_date")
        delta = value(fund.get("shares_change_billion"))
        if (
            asof not in days
            or before not in days
            or days.index(asof) - days.index(before) != 1
            or delta is None
        ):
            gaps.append(fund["code"] + " ETF披露日期或份额缺口")
            continue
        match = (
            frames.get(asof, {})
            .get("indices", {})
            .get({"510300": "csi300", "588000": "star50"}.get(fund["code"]))
        )
        rows.append(
            [
                fund["name"] + " " + fund["code"],
                asof,
                f"{match:+.2f}%" if match is not None else None,
                f"{delta:+.3f} 亿份",
                ("指数与份额背离" if match * delta < 0 else "未见反向")
                if match is not None
                else "仅份额",
            ]
        )
    return rows


def index_ranks(frames, days):
    today = frames.get(days[-1], {})
    rows = []
    for name, key in (
        ("上证指数", "shanghai"),
        ("沪深300", "csi300"),
        ("中证1000", "csi1000"),
        ("创业板指", "chinext"),
        ("科创50", "star50"),
        ("上涨占比", None),
    ):

        def metric(d, key=key):
            frame = frames.get(d, {})
            return frame.get("indices", {}).get(key) if key else frame.get("up")

        past = [metric(d) for d in days[-21:-1] if metric(d) is not None]
        now = metric(days[-1])
        rows.append([name, now, len(past), percentile(past, now)])
    return rows if today else []
