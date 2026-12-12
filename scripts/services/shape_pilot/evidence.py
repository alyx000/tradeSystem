"""逐股本地证据页。只绘制与原匿名请求摘要和已核日序一致的行情。"""

from __future__ import annotations

import hashlib
from html import escape
from statistics import fmean

from services.shape_pilot import review, sources
from tools.tgb_wide_range_archive import atomic_write

PROOFS = {
    "wave": "前高后最低收盘",
    "range": "前15根最高价",
    "A": "堆量前20根最大量",
    "B": "涨停后最低价",
    "string_yang": "串阳段最高价",
    "board_break": "近5根最高价",
    "ma_pullback": "突破后最低价",
}
ANCHORS = {
    "wave": "前高",
    "range": "堆量起点",
    "A": "堆量起点",
    "B": "堆量起点",
    "string_yang": "串阳起点",
    "board_break": "前日涨停",
    "ma_pullback": "收盘确认突破",
}


def detail(row, bars):
    last = bars[-1]
    days = {b["trade_date"]: i for i, b in enumerate(bars)}
    kind = row["kind"]
    anchor, witness = days[row["anchor"]], days[row["witness_date"]]
    if kind == "wave":
        high = bars[anchor]["high"]
        low = bars[witness]["close"]
        return (
            f"前高 {high:.2f}，回落最低收盘 {low:.2f}（{low / high - 1:+.1%}）。"
            f"末日收盘 {last['close']:.2f}，较该低点 {last['close'] / low - 1:+.1%}。"
        )
    if kind == "range":
        prior = bars[-16:-1]
        return (
            f"此前 15 根价格范围 {min(b['low'] for b in prior):.2f} 至 {max(b['high'] for b in prior):.2f}，"
            f"末日收盘 {last['close']:.2f}。堆量起点后已核实 {row['repairs']} 次独立修复。"
        )
    if kind == "A":
        base = fmean(b["vol"] for b in bars[-23:-3])
        multiples = "、".join(f"{b['vol'] / base:.2f}" for b in bars[-3:])
        return f"相对堆量前 20 根均量，末三根成交量依次为 {multiples} 倍。"
    if kind == "string_yang":
        return (
            f"连续 {row['yang_count']} 根收阳，区间最高 {bars[witness]['high']:.2f}，"
            f"首阴收盘 {last['close']:.2f}，成交额为此前 5 日最大额的 {row['amount_ratio']:.2f} 倍。"
        )
    if kind == "board_break":
        event = "连板后断板、反包首板后再断板" if row["repeat"] else "连续涨停后断板"
        return (
            f"{event}，前段 {row['height']} 板。昨日涨停收盘 {bars[anchor]['close']:.2f}，"
            f"断板日涨跌 {row['change_pct']:+.2f}%，收盘 {last['close']:.2f}，近 5 日最高 {bars[witness]['high']:.2f}。"
            "本项只核对当日承接，未使用次日表现。"
        )
    if kind == "ma_pullback":
        return (
            f"突破日收盘 {bars[anchor]['close']:.2f}，当日 MA4 为 {row['anchor_ma4']:.2f}。"
            f"第 {row['age']} 个开放日首次触线或下穿，最低 {last['low']:.2f}，"
            f"MA4 为 {row['ma4']:.2f}，收盘 {last['close']:.2f}，成交额为突破日的 {last['amount'] / bars[anchor]['amount']:.1%}。"
        )
    limit = days[row["limit"]]
    base = fmean(b["vol"] for b in bars[anchor : limit + 1])
    post = fmean(b["vol"] for b in bars[limit + 1 :])
    return (
        f"{row['limit']} 收盘涨停。相对堆量段至涨停日的均量，回调均量为 {post / base:.1%}，"
        f"末日量为 {last['vol'] / base:.1%}。回调最低价 {bars[witness]['low']:.2f}，"
        f"堆量首根最低价 {bars[anchor]['low']:.2f}。"
    )


def plot(row, bars):
    low, high = min(b["low"] for b in bars), max(b["high"] for b in bars)
    largest = max(b["vol"] for b in bars)
    step = 900 / (1 - bars[0]["offset"])
    width = step * 0.68

    def price(n):
        return 20 + 210 * (high - n) / (high - low) if high > low else 125

    parts = ['<svg viewBox="0 0 900 320" role="img" aria-label="上方前复权日线，下方成交量">']
    for y in (20, 125, 230, 249, 315):
        parts.append(f'<path d="M0 {y}H900" stroke="#e1e6ec"/>')
    for b in bars:
        x = 900 + step * (b["offset"] - 0.5)
        o, h, l, c = (price(b[k]) for k in ("open", "high", "low", "close"))
        vol = b["vol"] / largest * 60
        color = "#c43d39" if c < o else "#008061" if c > o else "#576e85"
        d = b["trade_date"]
        label = (
            f"{d}　开 {b['open']:.2f}　高 {b['high']:.2f}　低 {b['low']:.2f}　"
            f"收 {b['close']:.2f}　成交 {b['vol']:,.0f} 手"
        )
        parts.append(f'<g fill="{color}"><title>{escape(label)}</title>')
        for key, marker in (("anchor", "#4261c5"), ("witness_date", "#b46900")):
            if d == row[key]:
                parts.append(
                    f'<path d="M{x:.1f} 12V315" stroke="{marker}" stroke-width="2" stroke-dasharray="4 4"/>'
                    f'<circle cx="{x:.1f}" cy="{6 if key == "anchor" else 311}" r="5" fill="{marker}"/>'
                )
        parts.append(
            f'<path d="M{x:.1f} {h:.1f}V{l:.1f}" stroke="{color}" stroke-width="1.5"/>'
            f'<rect x="{x - width / 2:.1f}" y="{min(o, c):.1f}" width="{width:.1f}" height="{max(1.5, abs(o - c)):.1f}"/>'
            f'<rect x="{x - width / 2:.1f}" y="{315 - vol:.1f}" width="{width:.1f}" height="{vol:.1f}" opacity=".72"/></g>'
        )
    if row["kind"] == "ma_pullback":
        points = " ".join(
            f"{900 + step * (b['offset'] - 0.5):.1f},{price(fmean(p['close'] for p in bars[i - 3 : i + 1])):.1f}"
            for i, b in enumerate(bars)
            if i >= 3
        )
        parts.append(
            f'<polyline aria-label="MA4" points="{points}" fill="none" stroke="#753e96" stroke-width="1.8"/>'
        )
    parts.append("</svg>")
    return (
        f"<section>{''.join(parts)}<footer><span>{bars[0]['trade_date']}</span>"
        f"<span>价格 {low:.2f} – {high:.2f}</span><span>{bars[-1]['trade_date']}</span></footer></section>"
    )


def page(row, bars, mode):
    kind = row["kind"]
    heading = escape(row["name"] + " · " + row["code"])
    first = "历史样本" if mode == "sample" else "正式试点"
    indicator = "紫线为 4 日收盘均线。" if kind == "ma_pullback" else ""
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
    <title>{heading} · 形态证据</title>
    <style>
    body{{max-width:930px;margin:22px auto;padding:0 16px;color:#192f46;
    font:16px/1.7 system-ui,sans-serif;font-variant-numeric:tabular-nums}}
    a,b{{color:#3856b3}}strong{{color:#a85b00}}h1{{font-size:24px;margin:14px 0 4px}}
    p{{margin:7px 0}}aside{{padding:10px 14px;background:#f1f5f9;border-radius:8px;margin:14px 0}}
    label{{cursor:pointer;padding:3px 7px}}svg{{display:block;width:100%;margin-top:12px}}
    footer{{display:flex;justify-content:space-between}}footer,small,header{{font-size:14px;color:#51647b}}
    #all:checked~section:last-of-type,#recent:checked~section:first-of-type{{display:none}}
    input:checked+label{{font-weight:650;background:#e5f0fa;border-radius:6px}}
    @media(max-width:520px){{body{{font-size:15px;padding:0 10px}}footer{{font-size:12px}}}}
    </style><header><a href="../../index.html">返回复核列表</a>　/　{first}　/　{bars[-1]["trade_date"]}</header>
    <h1>{heading}</h1><p>[判断] {sources.LABELS[kind]}　·　Astra {row["verdict"]}，{escape(row["reason"])}。</p>
    <aside>[事实] {detail(row, bars)}</aside>
    <p><b>● {ANCHORS[kind]} {row["anchor"]}</b>　<strong>● {PROOFS[kind]} {row["witness_date"]}</strong></p>
    <input type="radio" id="all" name="window" checked><label for="all">全部 {len(bars)} 根</label>
    <input type="radio" id="recent" name="window"><label for="recent">近 30 根</label>
    {plot(row, bars)}{plot(row, bars[-30:])}
    <p><small>上图为前复权日线，下图为成交量。{indicator}红色收阳，绿色收阴，灰色平收。空位为已核实的停牌日。
    缩小窗口后只标出可见范围内的证据。形态意见仅用于研究。</small></p></html>"""


def link(batch, row):
    return f"{batch['mode']}/{batch['date']}/{row['kind']}-{row['code']}-{row['input_sha256'][:12]}.html"


def write_pages(root, batch, current):
    """重建只读取归档，不触发新的复核；来源变化时保留原页。"""
    if current["date"] != batch["date"]:
        return 0
    saved = {(r["kind"], r["code"]): r for r in batch["rows"] if r["status"] == "complete"}
    count = 0
    for source in current["rows"]:
        row = saved.get((source["kind"], source["code"]))
        if not row or "_bars" not in source:
            continue
        group = sources.group_for(row["kind"])
        if group in sources.ADDITIONAL:
            if not row.get("quote_sha256") or row["quote_sha256"] != source.get("quote_sha256"):
                continue
            bindings = {group}
        else:
            bindings = {group, row.get("quote_source", group)}
        if any(
            batch["sources"].get(key, {}).get("sha256") != current["sources"].get(key, {}).get("sha256")
            for key in bindings
        ):
            continue
        bars = source["_bars"]
        if bars[-1]["trade_date"] != batch["date"] or any(
            source.get(k) != row.get(k) for k in ("anchor", "launch", "limit", "quote_source")
        ):
            continue
        prompt, expected = review.prepare(source)
        if (
            hashlib.sha256(prompt.encode()).hexdigest() != row["input_sha256"]
            or expected != row["witness"]
            or not any(b["offset"] == expected and b["trade_date"] == row["witness_date"] for b in bars)
        ):
            continue
        atomic_write(root / link(batch, row), page(row, bars, batch["mode"]).encode())
        count += 1
    return count
