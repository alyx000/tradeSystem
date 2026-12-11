"""09:25 盘前竞价速览渲染器（手机钉钉精简排版版 + 完整本地归档版）。"""
from __future__ import annotations

from typing import Any

MAX_DINGTALK_BYTES = 18000
_HIGH_PRIORITY_SIGNALS = frozenset({"涨停撤单", "买一剩余大", "卖一剩余大", "大幅高开", "大幅低开"})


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


def _fmt_unmatched(val: Any, price: Any = None, *, min_yuan: float = 0.0) -> str:
    if val is None:
        return ""
    num = float(val)
    if abs(num) < 1:
        return ""
    side = "买余" if num > 0 else "卖余"
    if price is not None and float(price) > 0:
        yuan = abs(num) * 100.0 * float(price)
        if yuan < min_yuan:
            return ""
        if yuan >= 1e8:
            return f"{side} {yuan / 1e8:.1f}亿"
        if yuan >= 1e6:
            return f"{side} {yuan / 1e4:.0f}万"
        if min_yuan > 0:
            return ""
    elif min_yuan > 0:
        return ""
    return f"{side} {abs(num):.0f}手"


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


def _render_compact(report: dict[str, Any], title: str, report_path: str | None) -> str:
    """手机钉钉易读精简版：分段留白 + 分隔线 + 关键数字加粗 + 过滤小额噪音。"""
    blocks: list[str] = []

    header = [f"### {title}"]
    if report.get("mode") == "historical_replay":
        header.append("> 历史回放模式（无当日终态快照）")
    blocks.append("\n".join(header))

    # 1. 短线风向标（每行最多 3 只，避免手机端折行割裂）
    bench = report.get("benchmark") or {}
    b_lines = ["**一、短线风向标**"]
    if bench.get("status") == "complete" and bench.get("items"):
        items = bench["items"][:6]
        for i in range(0, len(items), 3):
            chunk = items[i:i + 3]
            row_text = " · ".join(f"{it['name']} **{_fmt_pct(it.get('auction_pct'))}**" for it in chunk)
            b_lines.append(f"> {row_text}")
    else:
        b_lines.append(f"> 待核（{bench.get('error') or '暂无数据'}）")
    blocks.append("\n".join(b_lines))

    # 2. 昨日涨停梯队竞价
    lu = report.get("prior_limit_up") or {}
    lu_lines = []
    if lu.get("status") in ("complete", "partial") and lu.get("all"):
        a = lu["all"]
        c = lu.get("consecutive") or {}
        f = lu.get("first_board") or {}
        lu_lines.append(f"**二、昨涨停竞价（{a['observed']}只）**")
        lu_lines.append(
            f"> 红盘 **{a['red_ratio_pct']}%** ｜ 中位 **{_fmt_pct(a['median_pct'])}** ｜ "
            f"涨停 **{a['limit_up_count']}** / 深水 **{a['deep_drop_count']}**"
        )
        sub_parts = []
        if c.get("observed"):
            sub_parts.append(f"连板({c['observed']})：红 **{c['red_ratio_pct']}%** / 中 **{_fmt_pct(c['median_pct'])}**")
        if f.get("observed"):
            sub_parts.append(f"首板({f['observed']})：红 **{f['red_ratio_pct']}%** / 中 **{_fmt_pct(f['median_pct'])}**")
        if sub_parts:
            lu_lines.append("> " + " ｜ ".join(sub_parts))

        consec_rows = lu.get("consecutive_rows") or []
        top_consec = [r for r in consec_rows if (r.get("limit_times") or 0) >= 3][:4] or consec_rows[:4]
        if top_consec:
            lu_lines.append("")
            for r in top_consec:
                notes: list[str] = []
                um = _fmt_unmatched(r.get("auction_unmatched"), r.get("auction_price"), min_yuan=1_000_000.0)
                if um:
                    notes.append(um)
                if (r.get("auction_yesterday_ratio_pct") or 0) >= 20:
                    notes.append(f"昨量 {r['auction_yesterday_ratio_pct']:.0f}%")
                tail = f"（{' · '.join(notes)}）" if notes else ""
                lu_lines.append(f"- {r['limit_times']}板 {r['name']} **{_fmt_pct(r.get('auction_pct'))}**{tail}")
    elif lu.get("status") == "skipped":
        lu_lines.append("**二、昨涨停竞价**")
        lu_lines.append(f"> {lu.get('reason') or '已跳过'}")
    else:
        lu_lines.append("**二、昨涨停竞价**")
        lu_lines.append(f"> 待核（{lu.get('reason') or '不可用'}）")
    blocks.append("\n".join(lu_lines))

    # 3. 持仓与 L1/L2 核心异动
    pool = report.get("my_pool") or {}
    rows = pool.get("rows") or []
    holdings = [r for r in rows if r.get("is_holding")]
    others = [r for r in rows if not r.get("is_holding")]

    p_lines = ["**三、持仓与 L1/L2 核心**"]
    if holdings:
        # 持仓按信号优先级 + |涨幅| 排序，每票单独 1 行避免折行混乱
        holdings_sorted = sorted(
            holdings,
            key=lambda r: (
                not any(s in _HIGH_PRIORITY_SIGNALS for s in (r.get("signals") or [])),
                not bool(r.get("signals")),
                -(abs(float(r["auction_pct"])) if r.get("auction_pct") is not None else -1.0),
                r["code"],
            ),
        )
        for r in holdings_sorted[:8]:
            tags: list[str] = []
            if r.get("signals"):
                tags.append("、".join(r["signals"][:2]))
            um = _fmt_unmatched(r.get("auction_unmatched"), r.get("auction_price"), min_yuan=2_000_000.0)
            if um:
                tags.append(um)
            tail = f" ｜ {' · '.join(tags)}" if tags else ""
            p_lines.append(f"- [持仓] {r['name']} **{_fmt_pct(r.get('auction_pct'))}**{tail}")
    else:
        p_lines.append("- [持仓] 无")

    key_others = [
        r for r in others
        if (r.get("auction_pct") is not None and abs(float(r["auction_pct"])) >= 5.0)
        or any(s in _HIGH_PRIORITY_SIGNALS for s in (r.get("signals") or []))
    ]
    if not key_others:
        key_others = [r for r in others if r.get("highlighted")]
    key_others.sort(key=lambda r: -(abs(float(r["auction_pct"])) if r.get("auction_pct") is not None else -1.0))
    if key_others:
        p_lines.append("")
        for r in key_others[:4]:
            roles = r.get("roles") or []
            role_tag = "L2" if "L2最票" in roles else ("L1" if "L1核心" in roles else "关注")
            sig = next((s for s in (r.get("signals") or []) if s in _HIGH_PRIORITY_SIGNALS), "") or (
                r["signals"][0] if r.get("signals") else ""
            )
            amt = _fmt_amt_wan(r.get("auction_amount_wan")) if (r.get("auction_amount_wan") or 0) >= 3000 else ""
            meta = " · ".join(x for x in (sig, amt) if x)
            tail = f" ｜ {meta}" if meta else ""
            p_lines.append(f"- [{role_tag}] {r['name']} **{_fmt_pct(r.get('auction_pct'))}**{tail}")
    blocks.append("\n".join(p_lines))

    # 4. 全市场稀缺异动（剔 ST，4 类各占 1 行）
    rare = report.get("rare_signals") or {}
    by_code = {b.get("warn_type"): b for b in (rare.get("buckets") or []) if isinstance(b, dict)}
    r_lines: list[str] = []

    for wt, cap in (("68712", 2), ("68721", 2), ("68722", 2), ("68715", 3)):
        blk = by_code.get(wt)
        if not blk or blk.get("status") != "complete":
            continue
        its = (blk.get("items") or [])[:cap]
        if not its:
            continue
        summary = " · ".join(
            f"{it['name']} {_fmt_pct(it.get('bid_pct'))} ({_fmt_amt_wan(it.get('bid_amount_wan'))})"
            for it in its
        )
        r_lines.append(f"- **{blk['label']}({blk.get('raw_total')})**：{summary}")

    if r_lines:
        blocks.append("**四、全市场稀缺异动（剔ST）**\n" + "\n".join(r_lines))

    footer_lines: list[str] = []
    if report.get("gaps"):
        footer_lines.append("> 缺口：" + "；".join(report["gaps"][:2]))
    note = "*客观竞价事实整理，不构成买卖建议。*"
    if report_path:
        note += f" 完整版：`{report_path.split('/')[-1]}`"
    footer_lines.append(note)
    blocks.append("\n".join(footer_lines))

    body = "\n\n---\n\n".join(blocks[:1] + blocks[1:-1]) + "\n\n---\n\n" + blocks[-1] + "\n"
    return _truncate_utf8(body, MAX_DINGTALK_BYTES)


def render_markdown(report: dict[str, Any], *, compact: bool = False, report_path: str | None = None) -> tuple[str, str]:
    """返回 (title, markdown_body)。compact=True 为手机钉钉精简排版版，无 HTML 标签。"""
    day = report.get("trade_date", "")
    title = f"盘前竞价速览 · {day}"
    if compact:
        return title, _render_compact(report, title, report_path)

    lines = [f"### {title} [事实]"]
    if report.get("mode") == "historical_replay":
        lines.append("> 历史回放模式：不含无日期参数的当日终态快照，仅展示风向标与竞价异动信号。")

    # 1. 短线风向标
    bench = report.get("benchmark") or {}
    lines.append("\n**一、短线风向标**")
    if bench.get("status") == "complete" and bench.get("items"):
        for it in bench["items"][:20]:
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
        for r in (lu.get("consecutive_rows") or [])[:30]:
            um = _fmt_unmatched(r.get("auction_unmatched"), r.get("auction_price"))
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

    # 3. 持仓与 L1/L2 核心全量明细
    pool = report.get("my_pool") or {}
    rows = pool.get("rows") or []
    lines.append(f"\n**三、持仓与 L1/L2 核心竞价体检（共 {pool.get('total', 0)} 只，重点异动 {pool.get('highlighted_count', 0)} 只）**")
    if not rows:
        lines.append("- 当前无活跃持仓或前夜 L1/L2 核心。")
    else:
        for r in rows:
            role_str = "/".join(r.get("roles") or [])
            sig_str = f"｜信号：**{'、'.join(r['signals'])}**" if r.get("signals") else ""
            um = _fmt_unmatched(r.get("auction_unmatched"), r.get("auction_price"))
            um_str = f"｜{um}" if um else ""
            yr = f"｜昨量比{r['auction_yesterday_ratio_pct']:.1f}%" if r.get("auction_yesterday_ratio_pct") is not None else ""
            lines.append(
                f"- [{role_str}] **{r['name']}** `{r['code'][:6]}` {_fmt_pct(r.get('auction_pct'))}"
                f"｜额{_fmt_amt_wan(r.get('auction_amount_wan'))}{yr}{um_str}{sig_str}"
            )

    # 4. 全市场稀缺异动全量明细
    rare = report.get("rare_signals") or {}
    lines.append("\n**四、全市场稀缺竞价异动精选（剔ST）**")
    any_rare = False
    for blk in rare.get("buckets") or []:
        if blk.get("status") != "complete":
            lines.append(f"- {blk['label']}：来源不可用")
            any_rare = True
            continue
        items = (blk.get("items") or [])[:10]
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

    lines.append("\n> 以上均为客观竞价事实整理，不构成买卖建议、价位目标或仓位建议。")
    return title, "\n".join(lines).strip() + "\n"
