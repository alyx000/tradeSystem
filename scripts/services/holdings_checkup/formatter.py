"""活跃持仓盘后深度体检 Markdown 渲染器（仅本地归档）。"""
from __future__ import annotations

from typing import Any


def _fmt_yuan(val: Any, *, signed: bool = False) -> str:
    if val is None:
        return "—"
    num = float(val)
    sign = "+" if signed and num > 0 else ("-" if num < 0 else "")
    a = abs(num)
    if a >= 1e8:
        return f"{sign}{a / 1e8:.2f}亿"
    if a >= 1e4:
        return f"{sign}{a / 1e4:.0f}万"
    return f"{sign}{a:.0f}元"


def _fmt_pct(val: Any, *, signed: bool = True) -> str:
    if val is None:
        return "—"
    return f"{float(val):+.2f}%" if signed else f"{float(val):.2f}%"


def render_markdown(report: dict[str, Any]) -> str:
    day = report.get("trade_date", "")
    status = report.get("status", "unknown")
    items = report.get("holdings") or []
    lines = [
        f"# 活跃持仓盘后深度体检 · {day}",
        "",
        f"> 状态：`{status}` ｜ 活跃持仓：`{len(items)}` 只 ｜ 采集时间：`{report.get('captured_at', '')}`",
        "> 定位：纯本地只读盘后事实整理（不推送、不写业务表、不构成买卖或加减仓建议）。",
    ]

    if not items:
        lines.extend(["", "- 当日无活跃持仓记录。"])
        return "\n".join(lines) + "\n"

    # 顶部总览表
    lines.extend([
        "",
        "## 一、持仓体检总览 [事实]",
        "",
        "| 标的 | 收盘 / 浮盈 | 成交额 | 净主动 | 大单(≥100万)净流 | POC 筹码价 | 7日热榜 | 近3日公告 | 监管 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ])
    for h in items:
        tk = h.get("ticks") or {}
        hr = h.get("hot_rank_trend") or {}
        nt = h.get("notices") or {}
        mon = h.get("monitor")
        price_str = f"{h['last_price']:.2f}" if h.get("last_price") is not None else "—"
        pnl_str = _fmt_pct(h.get("unrealized_pct"))
        amt_str = _fmt_yuan(tk.get("session_amount")) if tk.get("status") in ("complete", "partial") else tk.get("status", "—")
        net_str = _fmt_yuan(tk.get("net_active"), signed=True) if tk.get("status") in ("complete", "partial") else "—"
        lg_str = _fmt_yuan(tk.get("large_net_active"), signed=True) if tk.get("status") in ("complete", "partial") else "—"
        poc_str = f"{tk['poc_price']:.2f}" if tk.get("poc_price") is not None else "—"
        rank_str = f"#{hr['latest_rank']}" if hr.get("latest_rank") is not None else "—"
        n_cnt = f"{nt.get('recent_3d_count', 0)}篇" if nt.get("status") == "complete" else "待核"
        mon_str = f"**{mon['label']}**" if isinstance(mon, dict) else ("无" if h.get("monitor_status") == "complete" else "待核")
        lines.append(
            f"| **{h['name']}** `{h['code']}` | {price_str} ({pnl_str}) | {amt_str} | {net_str} | {lg_str} | {poc_str} | {rank_str} | {n_cnt} | {mon_str} |"
        )

    # 逐票深度体检卡
    lines.extend(["", "## 二、逐票五维体检明细"])
    for idx, h in enumerate(items, 1):
        sector = f" · {h['sector']}" if h.get("sector") else ""
        lines.extend(["", f"### {idx}. {h['name']}（`{h['code']}`{sector}）"])

        # 维度 5（先放仓位与交易思路锚，便于对照盘口）
        cost_str = f"{h['entry_price']:.3f}" if h.get("entry_price") is not None else "—"
        last_str = f"{h['last_price']:.2f}" if h.get("last_price") is not None else "—"
        pr = h.get("position_ratio")
        ratio_pct = (pr * 100.0 if 0 < pr <= 1.0 else pr) if pr is not None else None
        ratio_str = f"{ratio_pct:.1f}%" if ratio_pct is not None else "—"
        lines.append(
            f"- **[事实] 持仓与成本**：成本 `{cost_str}` ｜ 现价 `{last_str}`（{_fmt_pct(h.get('unrealized_pct'))}）｜ 仓位 `{ratio_str}`"
        )
        if h.get("entry_reason") or h.get("failure_condition") or h.get("stop_loss") or h.get("target_price"):
            anchor_parts = []
            if h.get("stop_loss") is not None:
                anchor_parts.append(f"止损 `{h['stop_loss']}`")
            if h.get("target_price") is not None:
                anchor_parts.append(f"目标 `{h['target_price']}`")
            if h.get("failure_condition"):
                anchor_parts.append(f"失效条件：{h['failure_condition']}")
            if h.get("entry_reason"):
                anchor_parts.append(f"买入逻辑：{h['entry_reason']}")
            lines.append("- **[既有记录] 交易思路与失效锚**：" + " ｜ ".join(anchor_parts))

        # 维度 1：3 秒分笔盘口结构
        tk = h.get("ticks") or {}
        if tk.get("status") in ("complete", "partial"):
            div = f"（**{tk['large_vs_small_note']}**）" if tk.get("large_vs_small_note") else ""
            lines.append(
                f"- **[事实] 3秒分笔大单结构**：全天 {_fmt_yuan(tk.get('session_amount'))}（差额 `{tk.get('amount_diff')}`），"
                f"净主动 **{_fmt_yuan(tk.get('net_active'), signed=True)}**（买{_fmt_pct(tk.get('buy_pct'), signed=False)}/卖{_fmt_pct(tk.get('sell_pct'), signed=False)}）；"
                f"大单(≥100万) **{_fmt_yuan(tk.get('large_net_active'), signed=True)}**（占{_fmt_pct(tk.get('large_share_pct'), signed=False)}），"
                f"中单 {_fmt_yuan(tk.get('medium_net_active'), signed=True)}，小单 {_fmt_yuan(tk.get('small_net_active'), signed=True)}{div}"
            )
            poc_pos = tk.get("poc_position") or {}
            rel = f"（收盘{poc_pos.get('relation')} {_fmt_pct(poc_pos.get('diff_pct'))}）" if poc_pos else ""
            if tk.get("poc_price") is not None:
                lines.append(
                    f"- **[事实] 筹码 POC 与竞价**：POC **{tk['poc_price']:.2f} 元**"
                    f"（成交 {_fmt_yuan(tk.get('poc_amount'))}，净主动 {_fmt_yuan(tk.get('poc_net_active'), signed=True)}）{rel}；"
                    f"开盘竞价 {_fmt_yuan(tk.get('open_auction_amount'))}，收盘竞价 {_fmt_yuan(tk.get('close_auction_amount'))}"
                )
            p_list = tk.get("periods") or []
            if p_list:
                p_str = " ｜ ".join(
                    f"{p['label']} {_fmt_yuan(p.get('amount'))}({_fmt_pct(p.get('share_pct'), signed=False)}, 净{_fmt_yuan(p.get('net_active'), signed=True)})"
                    for p in p_list
                    if p.get("key") != "open_auction"
                )
                lines.append(f"- **[事实] 分时段节奏**：{p_str}")
        else:
            lines.append(f"- **[事实] 3秒分笔盘口**：{tk.get('reason') or tk.get('status') or '不可用'}")

        # 维度 2：同花顺 7 日热榜轨迹
        hr = h.get("hot_rank_trend") or {}
        if hr.get("status") == "complete" and hr.get("points"):
            trail = " → ".join(f"{p['date'][5:]}:#{p['rank']}" for p in hr["points"])
            lines.append(f"- **[事实] 近7日同花顺热榜**：{trail}（最高 `#{hr.get('best_rank_7d')}`）")
        elif hr.get("status") == "complete":
            lines.append("- **[事实] 近7日同花顺热榜**：近 7 日未上榜")
        else:
            lines.append("- **[事实] 近7日同花顺热榜**：待核")

        # 维度 3：近 3 日公告与监管
        mon = h.get("monitor")
        if isinstance(mon, dict):
            lines.append(
                f"- **[事实] 异动监管提醒**：**{mon['label']}**（{mon.get('start_date') or '—'} 至 {mon.get('end_date') or '—'}）"
            )
        nt = h.get("notices") or {}
        if nt.get("status") == "complete":
            rec3 = nt.get("recent_3d") or []
            if rec3:
                lines.append(f"- **[事实] 近3日公告（{len(rec3)} 篇）**：")
                for n in rec3:
                    url_part = f" [原文]({n['url']})" if n.get("url") else ""
                    lines.append(f"  - `{n['date']}` {n['title']}{url_part}")
                    for sm in n.get("summary_items") or []:
                        head = f"{sm['title']}：" if sm.get("title") else ""
                        lines.append(f"    - [来源陈述] {head}{sm.get('content', '')}")
            else:
                prior = nt.get("latest_prior")
                prior_txt = f"（最近历史公告：`{prior['date']}` {prior['title']}）" if prior else ""
                lines.append(f"- **[事实] 近3日公告**：无新公告{prior_txt}")
        else:
            lines.append("- **[事实] 近3日公告**：待核")

        # 维度 4：当日机构龙虎榜与异动归因
        lhb = h.get("institution_lhb") or {}
        if lhb.get("status") == "complete" and lhb.get("on_list"):
            for r in lhb.get("items") or []:
                lines.append(
                    f"- **[事实] 龙虎榜机构（{r.get('range_days')}日）**：机构买 {r.get('org_buy_num')} 家 {_fmt_yuan(r.get('org_buy_value'))}，"
                    f"卖 {r.get('org_sell_num')} 家 {_fmt_yuan(r.get('org_sell_value'))}，"
                    f"净买 **{_fmt_yuan(r.get('org_net_value'), signed=True)}**"
                )
        anom = h.get("anomaly") or {}
        hm_groups = anom.get("hot_money_groups") or []
        if hm_groups:
            hm_str = "、".join(f"{g['name']}({_fmt_yuan(g.get('net_yuan'), signed=True)})" for g in hm_groups[:5])
            lines.append(f"- **[事实] 当日游资龙虎榜**：{hm_str}")
        for a in anom.get("anomalies") or []:
            kw = "、".join(a.get("keywords") or []) or a.get("summary") or ""
            lines.append(f"- **[来源陈述] 同花顺异动归因（{a.get('tag_name') or '异动'}）**：{kw}")

    if report.get("gaps"):
        lines.extend(["", "## 三、采集缺口", *[f"- {g}" for g in report["gaps"]]])

    return "\n".join(lines).strip() + "\n"
