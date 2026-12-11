"""09:25 盘前竞价速览渲染器（一屏精简钉钉版 + 完整本地归档版）。"""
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


def _fmt_unmatched(val: Any, price: Any = None) -> str:
    if val is None:
        return ""
    num = float(val)
    if abs(num) < 1:
        return ""
    side = "买余" if num > 0 else "卖余"
    if price is not None and float(price) > 0:
        yuan = abs(num) * 100.0 * float(price)
        if yuan >= 1e8:
            return f"{side}{yuan / 1e8:.1f}亿"
        if yuan >= 1e6:
            return f"{side}{yuan / 1e4:.0f}万"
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


def _render_compact(report: dict[str, Any], title: str, report_path: str | None) -> str:
    """手机钉钉一屏精简版（~10–14 行，10 秒扫完核心事实）。"""
    lines = [f"### {title} [事实]"]
    if report.get("mode") == "historical_replay":
        lines.append("> 历史回放（无当日终态快照）")

    # 1. 短线风向标（压成 1 行）
    bench = report.get("benchmark") or {}
    if bench.get("status") == "complete" and bench.get("items"):
        items = bench["items"][:6]
        b_str = "、".join(f"{it['name']}({_fmt_pct(it.get('auction_pct'))})" for it in items)
        lines.append(f"**一、风向标**：{b_str}")
    else:
        lines.append(f"**一、风向标**：待核（{bench.get('error') or '暂无数据'}）")

    # 2. 昨日涨停梯队竞价（压成 1～2 行）
    lu = report.get("prior_limit_up") or {}
    if lu.get("status") in ("complete", "partial") and lu.get("all"):
        a = lu["all"]
        c = lu.get("consecutive") or {}
        f = lu.get("first_board") or {}
        parts = [f"非ST({a['observed']}只) 红{a['red_ratio_pct']}%/中{_fmt_pct(a['median_pct'])}"]
        if c.get("observed"):
            parts.append(f"连板({c['observed']}) 红{c['red_ratio_pct']}%/中{_fmt_pct(c['median_pct'])}")
        if f.get("observed"):
            parts.append(f"首板({f['observed']}) 红{f['red_ratio_pct']}%/中{_fmt_pct(f['median_pct'])}")
        parts.append(f"竞价涨停{a['limit_up_count']}/深水{a['deep_drop_count']}")
        lines.append("**二、昨涨停竞价**：" + "｜".join(parts))

        consec_rows = lu.get("consecutive_rows") or []
        top_consec = [r for r in consec_rows if (r.get("limit_times") or 0) >= 3][:4]
        if not top_consec:
            top_consec = consec_rows[:4]
        if top_consec:
            segs = []
            for r in top_consec:
                extra = _fmt_unmatched(r.get("auction_unmatched"), r.get("auction_price"))
                if not extra and (r.get("auction_yesterday_ratio_pct") or 0) >= 20:
                    extra = f"昨量{r['auction_yesterday_ratio_pct']:.0f}%"
                tail = f"/{extra}" if extra else ""
                segs.append(f"{r['limit_times']}板 {r['name']}({_fmt_pct(r.get('auction_pct'))}{tail})")
            lines.append("- 高标：" + "、".join(segs))
    elif lu.get("status") == "skipped":
        lines.append(f"**二、昨涨停竞价**：{lu.get('reason') or '已跳过'}")
    else:
        lines.append(f"**二、昨涨停竞价**：待核（{lu.get('reason') or '不可用'}）")

    # 3. 持仓与重点锚点（持仓必显 + 锚点/关注仅留极端异动，最多 5 只）
    pool = report.get("my_pool") or {}
    rows = pool.get("rows") or []
    holdings = [r for r in rows if r.get("is_holding")]
    others = [r for r in rows if not r.get("is_holding")]

    lines.append("**三、持仓与重点异动**")
    if holdings:
        h_segs = []
        for r in holdings[:8]:
            sig = r["signals"][0] if r.get("signals") else ""
            um = _fmt_unmatched(r.get("auction_unmatched"), r.get("auction_price"))
            extras = [x for x in (sig, um if abs(float(r.get("auction_unmatched") or 0)) >= 1000 else "") if x]
            tail = ("/" + "/".join(extras)) if extras else ""
            h_segs.append(f"{r['name']}({_fmt_pct(r.get('auction_pct'))}{tail})")
        lines.append("- 持仓：" + "、".join(h_segs))
    else:
        lines.append("- 持仓：无")

    # 锚点/关注只保留极端涨跌(|pct|>=5%)或高信号(涨停撤单/剩余大/大幅高开低开)，防刷屏
    key_others = [
        r for r in others
        if (r.get("auction_pct") is not None and abs(float(r["auction_pct"])) >= 5.0)
        or any(s in _HIGH_PRIORITY_SIGNALS for s in (r.get("signals") or []))
    ]
    if not key_others:
        key_others = [r for r in others if r.get("highlighted")]
    key_others.sort(key=lambda r: -(abs(float(r["auction_pct"])) if r.get("auction_pct") is not None else -1.0))
    if key_others:
        o_segs = []
        for r in key_others[:5]:
            sig = next((s for s in (r.get("signals") or []) if s in _HIGH_PRIORITY_SIGNALS), "") or (
                r["signals"][0] if r.get("signals") else ""
            )
            tail = f"/{sig}" if sig else ""
            o_segs.append(f"{r['name']}({_fmt_pct(r.get('auction_pct'))}{tail})")
        more = f" 等{len(key_others)}只" if len(key_others) > 5 else ""
        lines.append("- 关注/锚点：" + "、".join(o_segs) + more)

    # 4. 全市场稀缺异动（仅 4 类核心稀缺信号，压成 3 行，每类最多 3 只）
    rare = report.get("rare_signals") or {}
    by_code = {b.get("warn_type"): b for b in (rare.get("buckets") or []) if isinstance(b, dict)}
    rare_lines: list[str] = []

    def _top_brief(wt: str, cap: int = 3) -> tuple[dict[str, Any] | None, str]:
        blk = by_code.get(wt)
        if not blk or blk.get("status") != "complete":
            return blk, ""
        its = (blk.get("items") or [])[:cap]
        if not its:
            return blk, ""
        return blk, "、".join(f"{it['name']}({_fmt_pct(it.get('bid_pct'))}/{_fmt_amt_wan(it.get('bid_amount_wan'))})" for it in its)

    b_cancel, s_cancel = _top_brief("68712", 3)
    if s_cancel:
        rare_lines.append(f"- 涨停撤单({b_cancel.get('raw_total')})：{s_cancel}")

    _, s_buy = _top_brief("68721", 2)
    _, s_sell = _top_brief("68722", 2)
    rem_parts = []
    if s_buy:
        rem_parts.append(f"买 {s_buy}")
    if s_sell:
        rem_parts.append(f"卖 {s_sell}")
    if rem_parts:
        rare_lines.append("- 盘口剩余大：" + "；".join(rem_parts))

    b_high, s_high = _top_brief("68715", 3)
    if s_high:
        rare_lines.append(f"- 大幅高开({b_high.get('raw_total')})：{s_high}")

    if rare_lines:
        lines.append("**四、全市场稀缺异动（剔ST）**")
        lines.extend(rare_lines)

    if report.get("gaps"):
        lines.append("> 缺口：" + "；".join(report["gaps"][:2]))

    footer = "> 客观事实整理，不构成买卖建议。"
    if report_path:
        footer += f" 完整版：`{report_path}`"
    lines.append(footer)

    return _truncate_utf8("\n".join(lines).strip() + "\n", MAX_DINGTALK_BYTES)


def render_markdown(report: dict[str, Any], *, compact: bool = False, report_path: str | None = None) -> tuple[str, str]:
    """返回 (title, markdown_body)。compact=True 为手机一屏钉钉精简版，无 HTML 标签。"""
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

    # 3. 自选池（持仓 + 关注池 + 手写锚点）全量明细
    pool = report.get("my_pool") or {}
    rows = pool.get("rows") or []
    lines.append(f"\n**三、持仓 / 关注 / 锚点竞价体检（共 {pool.get('total', 0)} 只，重点异动 {pool.get('highlighted_count', 0)} 只）**")
    if not rows:
        lines.append("- 当前无活跃持仓/关注池/手写锚点。")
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
