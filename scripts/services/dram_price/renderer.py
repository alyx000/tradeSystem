"""DRAM 价格快照与变化报告渲染。"""
from __future__ import annotations

from typing import Any


def render_report(
    snapshot: dict[str, Any],
    changes: list[dict[str, Any]],
    *,
    chart_filename: str | None = None,
    trend_points: int | None = None,
) -> str:
    source = snapshot.get("source") or {}
    status = snapshot.get("status", "source_failed")
    lines = [
        f"# CFM DRAM 价格监控 · {str(source.get('source_updated_at') or source.get('fetched_at') or '')[:10]}",
        "",
        f"> 状态：`{status}` · 来源更新时间：{source.get('source_updated_at', '未获取')} · "
        f"抓取时间：{source.get('fetched_at', '未获取')}",
        f"> 来源：[CFM DDR 公开报价]({source.get('price_url', '')})；仅供个人观察，不构成交易建议。",
        "",
    ]
    errors = snapshot.get("errors") or []
    if errors:
        lines.extend(["## 数据状态", ""])
        lines.extend(f"- `{status}`：{error}" for error in errors)
        lines.append("")

    index = snapshot.get("dram_index")
    if index:
        lines.extend(
            [
                "## DRAM 综合指数",
                "",
                f"[事实] {index['as_of_date']}：**{index['value']}**，较上期 "
                f"**{_signed(index['change_pct'])}%**。",
                "",
            ]
        )

    if chart_filename:
        points_text = f"（最近 {trend_points} 期完整快照）" if trend_points else ""
        lines.extend(
            [
                "## 最近趋势",
                "",
                f"![CFM DRAM 最近趋势{points_text}]({chart_filename})",
                "",
                "[事实] 图中只连接完整可信快照；品种缺失处断线，不补零、不插值。",
                "",
            ]
        )

    lines.extend(["## DDR 颗粒公开报价", ""])
    quotes = snapshot.get("quotes") or []
    if quotes:
        lines.extend(
            [
                "| 产品 | 本周价(美元) | 涨跌额 | 涨跌幅 | 上周价 | 周高/低 |",
                "|---|---:|---:|---:|---:|---:|",
            ]
        )
        for quote in quotes:
            lines.append(
                f"| [{quote['product']}]({quote['product_url']}) | {quote['current_price_usd']} | "
                f"{_signed(quote['change_usd'])} | {_signed(quote['change_pct'])}% | "
                f"{quote['previous_price_usd']} | {quote['weekly_high_usd']} / {quote['weekly_low_usd']} |"
            )
    else:
        lines.append("[事实] 本次未取得可信报价，不能解释为空品种或价格为零。")
    lines.append("")

    lines.extend(["## 相对上次可信快照", ""])
    if status == "source_failed":
        lines.append("[事实] 来源失败，本次不能与可信基线比较；既有基线保持不变。")
    elif status == "partial" and not changes:
        lines.append("[事实] 本次数据不完整；已取得字段未发现变化，缺失部分不可判，可信基线未推进。")
    elif not changes:
        lines.append("[事实] 未发现结构化价格变化；首次运行时表示已建立基线。")
    else:
        for change in changes:
            lines.append(f"- {_change_text(change)}")
    lines.extend(
        [
            "",
            "## 口径说明",
            "",
            "- [事实] 本报告保存公开页面的最小结构化快照，不保存或转载整页内容。",
            "- [事实] `partial` / `source_failed` 不会推进可信基线，也不会被解释为价格为零或无品种。",
            "- [判断] 报价与指数变化仅用于行业观察，不能单独推出股票价格方向。",
            "",
        ]
    )
    return "\n".join(lines)


def render_push(
    snapshot: dict[str, Any],
    changes: list[dict[str, Any]],
    report_path: str,
    *,
    artifact_error: str | None = None,
) -> str:
    source = snapshot.get("source") or {}
    lines = [
        f"### CFM DRAM 价格监控 · {str(source.get('source_updated_at') or '')[:10]}",
        f"- 状态：`{snapshot.get('status')}`",
        f"- 来源更新时间：{source.get('source_updated_at', '未获取')}",
    ]
    index = snapshot.get("dram_index")
    if index:
        lines.append(f"- DRAM 指数：{index['value']}（{_signed(index['change_pct'])}%）")
    status = snapshot.get("status")
    if artifact_error:
        lines.append(f"- 本地产物生成失败：{artifact_error}")
        lines.append("- 本次未推进可信基线")
    elif changes:
        lines.append("- 变化：")
        lines.extend(f"  - {_change_text(item)}" for item in changes[:12])
    elif status == "source_failed":
        lines.append("- 来源失败，本次不可比较；既有可信基线保持不变")
    elif status == "partial":
        lines.append("- 数据不完整，缺失部分不可判；可信基线未推进")
    else:
        lines.append("- 未发现价格变化")
    if snapshot.get("errors"):
        lines.extend(f"- 数据缺口：{error}" for error in snapshot["errors"][:3])
    lines.extend([f"- 本地报告：`{report_path}`", "", "> 公开报价观察，不构成交易建议。"])
    return "\n".join(lines)


def _signed(value: str) -> str:
    return value if value.startswith("-") or value == "0" or value.startswith("0.") else f"+{value}"


def _change_text(change: dict[str, Any]) -> str:
    kind = change.get("kind")
    if kind == "price_changed":
        return (
            f"[事实] {change['product']}：{change['before']} → {change['after']} 美元"
            f"（{_signed(change['change_pct'])}%）"
        )
    if kind == "product_added":
        return f"[事实] 新增品种 {change['product']}，当前 {change['after']} 美元"
    if kind == "product_removed":
        return f"[事实] 页面移除品种 {change['product']}（上次 {change['before']} 美元）"
    if kind == "index_changed":
        return f"[事实] DRAM 指数：{change['before']} → {change['after']}（{_signed(change['change_pct'])}%）"
    return f"[事实] {change}"
