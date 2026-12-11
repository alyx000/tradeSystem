"""09:25 盘前竞价速览渲染器（精简钉钉版 + 完整本地归档版）。"""
from __future__ import annotations

from typing import Any

MAX_DINGTALK_BYTES = 18000


def _fmt_pct(val: Any) -> str:
    if val is None:
        return "—"
    return f"{float(val):+.2f}%"


def _fmt_amt_wan(val: Any) -> str:
    if val is None:
        return "—"
    num = float(val)
    if abs(num) >= 10000:
        return f"{num / 10000:.2f}亿"
    return f"{num:.0f}万"


def _fmt_unmatched(val: Any) -> str:
    if val is None:
        return ""
    num = float(val)
    if abs(num) < 1:
        return ""
    side = "买余" if num > 0 else "卖余"
    return f"{side}{abs(num):.0f}手"


def _truncate_utf8(text: str, limit: int = MAX_DINGTALK_BYTES) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    lines = text.splitlines()
    kept: list[str] = []
    suffix = "\n\n> 正文已按字节上限截断，完整明细见本地报告。"
    budget = limit - len(suffix.encode("utf-8"))
    used = 0
    for line in lines:
        add = len((line + "\n").encode("utf-8"))
        if used + add > budget:
            break
        kept.append(line)
        used += add
    return "\n".join(kept) + suffix


def render_markdown(report: dict[str, Any], *, compact: bool = False, report_path: str | None = None) -> tuple[str, str]:
    """返回 (title, markdown_body)。compact=True 为钉钉精简版，无 HTML 标签。"""
    day = report.get("trade_date", "")
    status = report.get("status", "unknown")
    title = f"盘前竞价速览 · {day}"
    lines = [f"### {title} [事实]"]
    if report.get("mode") == "historical_replay":
        lines.append("> 历史回放模式：不含无日期参数的当日终态快照，仅展示风向标与竞价异动信号。")

    # 1. 短线风向标
    bench = report.get("benchmark") or {}
    lines.append("\n**一、短线风向标**")
    if bench.get("status") == "complete" and bench.get("items"):
        for it in bench["items"][: (8 if compact else 20)]:
            tags = "/".join((it.get("tags") or [])[:2])
            tag_str = f"（{tags}）" if tags else ""
            lines.append(f"- {it['name']} `{it['code'][:6]}` **{_fmt_pct(it.get('auction_pct'))}**{tag_str}")
    else:
        lines.append(f"- 待核（{bench.get('error') or '暂无数据'}）")

    # 2. 昨日涨停梯队竞价反馈
    lu = report.get("prior_limit_up") or {}
    lines.append(f"\n**二、昨日涨停梯队竞价（来源 {lu.get('previous_date') or '—'}）**")
    if lu.get("status") in ("complete", "partial") and lu.get("all"):
        a = lu["all"]
        c = lu.get("consecutive") or {}
        f = lu.get("first_board") or {}
        lines.append(
            f"- 非ST涨停 {a['observed']}/{a['expected']} 只：红盘率 **{a['red_ratio_pct']}%**，"
            f"中位 **{_fmt_pct(a['median_pct'])}**，竞价涨停 {a['limit_up_count']} 只，深水(≤-5%) {a['deep_drop_count']} 只"
        )
        if c.get("observed"):
            lines.append(
                f"- 连板({c['observed']}只)：红盘率 {c['red_ratio_pct']}%，中位 {_fmt_pct(c['median_pct'])}；"
                f"首板({f.get('observed', 0)}只)：红盘率 {f.get('red_ratio_pct')}%，中位 {_fmt_pct(f.get('median_pct'))}"
            )
        consec_rows = lu.get("consecutive_rows") or []
        show_rows = consec_rows[: (8 if compact else 30)]
        for r in show_rows:
            um = _fmt_unmatched(r.get("auction_unmatched"))
            um_str = f"｜{um}" if um else ""
            yr = f"｜昨量比{r['auction_yesterday_ratio_pct']:.1f}%" if r.get("auction_yesterday_ratio_pct") is not None else ""
            lines.append(
                f"  - {r['limit_times']}板 **{r['name']}** `{r['code'][:6]}` {_fmt_pct(r.get('auction_pct'))}"
                f"｜额{_fmt_amt_wan(r.get('auction_amount_wan'))}{yr}{um_str}"
            )
    elif lu.get("status") == "skipped":
        lines.append(f"- {lu.get('reason') or '已跳过'}")
    else:
        lines.append(f"- 待核（{lu.get('reason') or '昨日涨停竞价不可用'}）")

    # 3. 自选池（持仓 + 关注池 + 手写锚点）定向体检
    pool = report.get("my_pool") or {}
    rows = pool.get("rows") or []
    lines.append(f"\n**三、持仓 / 关注 / 锚点竞价体检（共 {pool.get('total', 0)} 只，重点异动 {pool.get('highlighted_count', 0)} 只）**")
    if not rows:
        lines.append("- 当前无活跃持仓/关注池/手写锚点。")
    else:
        highlighted = [r for r in rows if r.get("highlighted")]
        holdings_plain = [r for r in rows if r.get("is_holding") and not r.get("highlighted")]
        show_list = highlighted[:12] if compact else rows
        for r in show_list:
            role_str = "/".join(r.get("roles") or [])
            sig_str = f"｜信号：**{'、'.join(r['signals'])}**" if r.get("signals") else ""
            um = _fmt_unmatched(r.get("auction_unmatched"))
            um_str = f"｜{um}" if um else ""
            yr = f"｜昨量比{r['auction_yesterday_ratio_pct']:.1f}%" if r.get("auction_yesterday_ratio_pct") is not None else ""
            lines.append(
                f"- [{role_str}] **{r['name']}** `{r['code'][:6]}` {_fmt_pct(r.get('auction_pct'))}"
                f"｜额{_fmt_amt_wan(r.get('auction_amount_wan'))}{yr}{um_str}{sig_str}"
            )
        if compact and not highlighted:
            lines.append("- 均未触发显著竞价异动（|涨幅|≥3%、昨量比≥10%或同花顺竞价信号）。")
        if compact and holdings_plain:
            plain_str = "、".join(f"{r['name']}({_fmt_pct(r.get('auction_pct'))})" for r in holdings_plain[:8])
            lines.append(f"- 其余持仓：{plain_str}")

    # 4. 全市场稀缺异动精选
    rare = report.get("rare_signals") or {}
    lines.append("\n**四、全市场稀缺竞价异动精选（剔ST）**")
    any_rare = False
    for blk in rare.get("buckets") or []:
        if blk.get("status") != "complete":
            lines.append(f"- {blk['label']}：来源不可用")
            any_rare = True
            continue
        cap = blk.get("compact_cap", 5) if compact else 10
        items = (blk.get("items") or [])[:cap]
        if not items:
            continue
        any_rare = True
        brief = "、".join(
            f"{it['name']}({_fmt_pct(it.get('bid_pct'))}/{_fmt_amt_wan(it.get('bid_amount_wan'))})"
            for it in items
        )
        lines.append(f"- **{blk['label']}**（全市场{blk.get('raw_total')}只，展示≥{int(blk.get('min_amount_wan', 0))}万）：{brief}")
    if not any_rare:
        lines.append("- 当日无达门槛的稀缺竞价异动。")

    if report.get("gaps"):
        lines.append("\n> 缺口提示：" + "；".join(report["gaps"][:4]))

    footer = "> 以上均为客观竞价事实整理，不构成买卖建议、价位目标或仓位建议。"
    if compact and report_path:
        footer += f"完整报告：`{report_path}`"
    lines.append("\n" + footer)

    body = "\n".join(lines).strip() + "\n"
    if compact:
        body = _truncate_utf8(body, MAX_DINGTALK_BYTES)
    return title, body
