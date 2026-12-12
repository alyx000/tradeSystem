"""拥挤度 Markdown 渲染。命名与 volume-watch 严格区分：本报告=「全行业交易拥挤度」
（行业成交额÷全市场），volume-watch=「Top20 主线集中度」（Top20 内部占比）。"""
from __future__ import annotations

from utils.etf_flow import etf_previous_session, label_etf_flow

from .analyzer import (
    ETF_JUMP_RATIO,
    GAIN_WINDOWS,
    SHARE_EXTREME_PCT,
    SHARE_WARN_PCT,
    SLOPE_PCTILE_WINDOW,
    sector_label_definitions,
)

PROXY_DISCLAIMER = "（资金流代理，非公募持仓真值）"
L2_TOP_N = 10

_SLOPE_KEY = f"gain_pctile_{SLOPE_PCTILE_WINDOW}d"
_GAIN_LABEL = "/".join(str(n) for n in GAIN_WINDOWS)


def _share_cell(s: dict) -> str:
    v = s.get("share_pct")
    if v is None:
        return "-"
    mark = " 🔴极值区" if v >= SHARE_EXTREME_PCT else (" ⚠高" if v >= SHARE_WARN_PCT else "")
    return f"{v:.1f}%{mark}"


def _pct(v) -> str:
    return f"{v:.0f}" if v is not None else "-"


def _sector_line(s: dict) -> str:
    gains = "/".join(_pct(s.get(f"gain_{n}d")) for n in GAIN_WINDOWS)
    return (f"| {s.get('name')} | {_share_cell(s)} | {_pct(s.get('share_pctile'))} "
            f"| {gains} | {_pct(s.get(_SLOPE_KEY))} |")


_TABLE_HEADER = [
    f"| 板块 | 占比 | 占比分位 | 涨幅{_GAIN_LABEL}日% | {SLOPE_PCTILE_WINDOW}日斜率分位 |",
    "|---|---|---|---|---|",
]


def _format_sector_labels(labels: dict | None) -> list[str]:
    definitions = (labels or {}).get("definitions") or sector_label_definitions()
    half_year_window = definitions["half_year_ma_window"]
    year_window = definitions["year_ma_window"]
    lookback_days = definitions["resonance_lookback_days"]
    breakout_window = definitions["resonance_breakout_window"]
    lines = [
        "",
        "### 板块趋势标签（申万二级）",
        f"> 半年线上 [事实]：当日板块指数收盘 > MA{half_year_window}"
        f"（最近{half_year_window}个交易快照收盘均值）；"
        f"年线上 [事实]：当日板块指数收盘 > MA{year_window}"
        f"（最近{year_window}个交易快照收盘均值）；"
        f"近期价量共振 [判断]：最近{lookback_days}个交易快照日内，"
        f"指数收盘与成交额同日严格突破此前{breakout_window}个交易快照日高点。",
    ]
    if not labels:
        return lines + ["- 标签数据不足"]

    summary = labels["summary"]
    if labels.get("status") == "missing_l2":
        missing_count = summary.get("missing_l2_count", 0)
        if missing_count:
            return lines + [
                f"- ⚠ 当日快照完全缺少申万二级；保留预期板块清单 {missing_count} 个，"
                "全部标签按数据不足处理"
            ]
        return lines + ["- 标签数据不足"]
    if labels.get("status") not in {"success", "partial"}:
        return lines + ["- 标签数据不足"]
    if labels.get("status") == "partial":
        lines.append(
            f"- ⚠ 当日申万二级覆盖不完整：缺失 "
            f"{summary.get('missing_l2_count', 0)} 个板块；"
            "缺失项保留并按数据不足处理"
        )
    lines.append(
        f"- 汇总：半年线上 {summary['above_half_year_ma']} / "
        f"年线上 {summary['above_year_ma']} / "
        f"近期共振 {summary['recent_resonance']} / "
        f"年线+共振 {summary['year_and_resonance']} / 申万二级 {summary['total_l2']} / "
        f"半年线数据不足 {summary.get('half_year_ma_insufficient', 0)} / "
        f"年线数据不足 {summary.get('year_ma_insufficient', 0)} / "
        f"共振数据不足 {summary.get('resonance_insufficient', 0)}"
    )
    tagged = [
        item for item in labels["items"]
        if item.get("above_half_year_ma") is True
        or item.get("above_year_ma") is True
        or item.get("recent_price_volume_resonance") is True
    ]
    if not tagged:
        half_year_unknown = summary.get("half_year_ma_insufficient", 0)
        year_unknown = summary.get("year_ma_insufficient", 0)
        resonance_unknown = summary.get("resonance_insufficient", 0)
        if half_year_unknown or year_unknown or resonance_unknown:
            return lines + [
                "- 暂无已确认命中；"
                f"半年线数据不足 {half_year_unknown} 个，"
                f"年线数据不足 {year_unknown} 个，共振数据不足 {resonance_unknown} 个"
            ]
        return lines + ["- 无命中标签板块（已完成判定）"]
    for item in tagged:
        tags = []
        if item.get("above_half_year_ma") is True:
            tags.append("半年线上")
        if item.get("above_year_ma") is True:
            tags.append("年线上")
        if item.get("recent_price_volume_resonance") is True:
            event = item.get("last_resonance") or {}
            tags.append(f"最近共振 {event.get('date', '-')}")
        lines.append(f"- {item['name']}({item['code']})：{' / '.join(tags)}")
    return lines


def format_report(view: dict) -> str:
    lines = [f"## 全行业交易拥挤度 · {view['date']}", "",
             "> 行业占比/涨幅/分位为客观取数 [事实];「双高拥挤」为派生信号 [判断],不构成买卖建议。"]
    total = view.get("market_total_billion")
    lines.append(f"两市总成交额:{total:.0f} 亿" if total is not None
                 else "两市总成交额缺失,当日占比不可算")
    lines.append("")
    dh = view.get("double_high") or []
    lines.append(f"### 双高拥挤(交易分位≥90 且 {SLOPE_PCTILE_WINDOW}日斜率分位≥90)[判断]")
    if dh:
        lines += [f"- {s['name']}({s['code']}) 占比 {_share_cell(s)} / "
                  f"{SLOPE_PCTILE_WINDOW}日涨幅 {_pct(s.get(f'gain_{SLOPE_PCTILE_WINDOW}d'))}%"
                  for s in dh]
    else:
        lines.append("- 无双高拥挤板块")
    lines += _format_sector_labels(view.get("sector_labels"))
    meta = view.get("meta") or {}
    l1 = _by_share(view["sectors"], "L1")
    l2 = _by_share(view["sectors"], "L2")[:L2_TOP_N]
    lines += ["", "### 申万一级(全量) [事实]"]
    if l1:
        lines += _TABLE_HEADER + [_sector_line(s) for s in l1]
        if meta.get("l1_status") == "synthesized":
            lines.append("> L1 由 L2 成交额归并合成(close 缺席,斜率维度不可用)")
    else:
        lines.append("L1 数据缺失(映射不可靠,禁止合成)")
    lines += ["", f"### 申万二级 TOP{L2_TOP_N} [事实]"]
    lines += _TABLE_HEADER + [_sector_line(s) for s in l2]
    lines += ["", f"### 资金流代理 [事实]{PROXY_DISCLAIMER}"]
    lines += _proxy_lines(view.get("proxy"), view["date"])
    return "\n".join(lines)


def _by_share(sectors: list, level: str) -> list:
    return sorted((s for s in sectors if s.get("level") == level),
                  key=lambda s: -(s.get("share_pct") or 0))


def _proxy_lines(proxy, date: str) -> list[str]:
    if not proxy:
        return ["- 代理数据缺失"]
    lines = []
    mf = proxy.get("moneyflow") or []
    top = sorted(mf, key=lambda r: -r["net_amount_yi"])[:5]
    lines += [f"- {r['name']} 主力净流入 {r['net_amount_yi']:+.1f} 亿{PROXY_DISCLAIMER}"
              for r in top] or ["- 行业资金流缺失"]
    etf = proxy.get("etf") or []
    for e in label_etf_flow(etf, date, previous_session=etf_previous_session(date) if etf else None):
        total, chg = e.get("total_shares_billion"), e.get("shares_change_billion")
        anomaly = (" ⚠份额跳变(疑拆分/异常,勿直读)"
                   if total and chg and abs(chg) > abs(total) * ETF_JUMP_RATIO else "")
        chg_txt = f"{chg:+.2f}" if chg is not None else "-"
        baseline = f"，对比数据日 {e['prev_date']}" if e["prev_date"] else ""
        lines.append(f"- ETF {e.get('name')}({e.get('code')}) 份额变动 "
                     f"{chg_txt} 亿份 · {e['date_label']}{baseline}{anomaly}{PROXY_DISCLAIMER}")
    m = proxy.get("margin")
    if m:
        # proxy 是原样持久化的外部 dict:硬索引遇缺键/None 会让 run_report 该日永炸
        # (脏数据已落库无法自愈),安全取值缺失即跳行
        rzrq = m.get("total_rzrqye_yi")
        if isinstance(rzrq, (int, float)):
            stale = f"(数据日 {m.get('trade_date')})" if m.get("trade_date") != date else ""
            lines.append(f"- 全市场两融余额 {rzrq:.0f} 亿{stale}{PROXY_DISCLAIMER}")
    if proxy.get("errors"):
        lines.append(f"- 代理缺口: {'; '.join(proxy['errors'])}")
    return lines


def format_trend(rows: list[dict], sector: str) -> str:
    data_lines = []
    for rec in rows:
        for s in rec.get("sectors") or []:
            if s.get("code") == sector or s.get("name") == sector:
                share = f"{s['share_pct']:.1f}%" if s.get("share_pct") is not None else "-"
                close = f"{s['close']:.1f}" if s.get("close") is not None else "-"
                data_lines.append(f"| {rec['date']} | {share} | {close} |")
    if not data_lines:
        return f"{sector} 无历史拥挤度数据。"
    return "\n".join([f"## 拥挤度趋势 · {sector}", "",
                      "| 日期 | 占比 | 收盘 |", "|---|---|---|"] + data_lines)
