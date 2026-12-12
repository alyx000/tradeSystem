"""严重异动反馈观察的 Markdown 渲染与原子落盘。"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from services.shock_feedback import constants as C

_REDLINE = ("> 盘后只读观察 · 逐票数值为 [事实]（前复权算术），汇总规律为 [判断] · "
            "不构成买卖建议、不含价位、不预测方向、不写交易计划层、不入关注池。")

_SOURCE = ("> 事件源：交易所严重异常波动公告（Tushare `stk_high_shock`，由盘后 `post` 落库）。"
           "触发日 = 公告认定达标的那个交易日，基准 = 触发日收盘。"
           "T+N 按实际交易日推进，**停牌日不占位**；样本不足标 `—`，不用最后一根冒充。")

_ERROR_LABELS = {
    "quote_failed": "行情取数失败",
    "adj_failed": "复权因子取数失败",
    "no_bars": "区间内无行情（退市/长期停牌，非取数失败）",
    "qfq_failed": "前复权对不齐",
    "trigger_bar_missing": "触发日无行情",
}

# 钉钉单条 markdown 上限 20000 字节，与 macro_flash / tail_scan / monthly_pattern 同预算。
PUSH_BODY_MAX_BYTES = 18_000


def _pct(v) -> str:
    return f"{float(v):+.1f}%" if v is not None else "—"


def _status_line(result: dict) -> str:
    status = result.get("status")
    if status == "partial":
        # partial 有两种成因，不能一律写成「N 只不可判」：源新鲜度缺口时 N 可能是 0。
        parts = []
        n_err = len(result.get("errors") or [])
        if n_err:
            parts.append(f"{n_err} 只不可判")
        if result.get("source_gaps"):
            parts.append("事件源有缺口")
        return f"状态：**partial**（{'、'.join(parts) or '见下方缺口'}，见下方缺口）"
    return {
        "ok": "状态：ok（窗口内样本全部可判）",
        "empty": "状态：empty（窗口内无个股触发，采集正常）",
        "source_failed": f"状态：**source_failed** — {result.get('source_error', '')}",
    }.get(status, f"状态：{status}")


def _render_errors(result: dict) -> list[str]:
    lines: list[str] = []
    gaps = result.get("source_gaps") or []
    errors = result.get("errors") or []
    if not gaps and not errors:
        return lines
    lines.append("### 数据缺口")
    lines.append("")
    for g in gaps:
        lines.append(f"- {g}")
    for e in errors:
        label = _ERROR_LABELS.get(e.get("error"), e.get("error"))
        lines.append(f"- {e.get('code')} {e.get('name', '')}：{label}（不可判，未计入统计）")
    lines.append("")
    return lines


def _render_summary(summary: dict) -> list[str]:
    lines: list[str] = []
    horizons = summary.get("horizons") or {}
    if horizons:
        lines.append("### 汇总统计 [判断]")
        lines.append("")
        lines.append("| 地平线 | 样本 | 中位数 | 均值 | 正收益 | 最好 | 最差 |")
        lines.append("|---|---|---|---|---|---|---|")
        for h in C.HORIZONS:
            s = horizons.get(h)
            if not s:
                continue
            ratio = f"{s['positive']}/{s['n']}（{100.0 * s['positive'] / s['n']:.0f}%）"
            lines.append(f"| T+{h} | {s['n']} | {_pct(s['median'])} | {_pct(s['mean'])} | "
                         f"{ratio} | {_pct(s['best'])} | {_pct(s['worst'])} |")
        lines.append("")
        lines.append("> 各地平线样本数不同：只统计已走满该地平线的票，故 T+10 的 n 最小。")
        lines.append("")

    full = summary.get("full_window")
    if full:
        n = full["n"]
        lines.append(f"### 窗口对齐口径（走满 T+{C.FULL_WINDOW} 的 {n} 只）[判断]")
        lines.append("")
        lines.append(f"> 下列极值一律截断到 T+1~T+{C.FULL_WINDOW}，与上表「至今」列口径不同，"
                     "这样长短样本才可比。")
        lines.append("")
        lines.append(f"- 窗口内最高价 vs 触发收盘：中位 {_pct(full.get('max_up_median'))}")
        lines.append(f"- 窗口内最低收盘 vs 触发收盘：中位 {_pct(full.get('min_close_median'))}")
        if full.get("end_n"):
            lines.append(f"- T+{C.FULL_WINDOW} 收盘：中位 {_pct(full.get('end_median'))}，"
                         f"正收益 {full['end_positive']}/{full['end_n']}")
        lines.append(f"- 先跌后修复（窗口内曾 <-10% 但 T+{C.FULL_WINDOW} 收正）：{full['recovered']}/{n}")
        lines.append(f"- 一路阴跌（窗口内最高 <+5% 且 T+{C.FULL_WINDOW} 收负）：{full['kept_falling']}/{n}")
        lines.append(f"- 峰值就在触发次日：{full['peak_on_first_day']}/{n}")
        lines.append("")
    return lines


def render_daily(result: dict) -> str:
    date = result.get("date", "")
    lines = [f"# 严重异动反馈观察 · {date}", "", _REDLINE, "", _SOURCE, ""]
    lines.append(f"- 口径：`{result.get('reason', '')}`")
    lines.append(f"- 回看窗口：{result.get('window_start', '')} ~ {date}"
                 f"（{result.get('lookback_days', '')} 个自然日，按触发日过滤）")
    total = result.get("events_total")
    # 源不可用时从未数过事件，写「0 例」会与下一行免责声明自相矛盾。
    total_text = "未知（源不可用，未统计）" if total is None else f"{total} 例（同股二次触发算两例）"
    lines.append(f"- 窗口内事件：{total_text}")
    lines.append(f"- {_status_line(result)}")
    lines.append("")

    if result.get("status") == "source_failed":
        lines.append("**未完成观察**：事件源或行情源不可用，本报告不代表「窗口内无个股触发」。")
        lines.append("")
        # 失败分支同样输出逐票缺口：否则「全票不可判」只剩一句汇总，排障得翻 launchd 日志。
        lines.extend(_render_errors(result))
        return "\n".join(lines).rstrip() + "\n"

    rows = [r for r in result.get("rows") or [] if r.get("feedback")]
    if rows:
        lines.append("### 逐票反馈 [事实]")
        lines.append("")
        # 地平线列按 C.HORIZONS 生成：硬编码 T+1/3/5/10 会在改口径（如 20 日）后
        # 让该列恒为 `—`、真正算出的 r20 不出现在报告里，且不报任何错。
        horizon_head = " | ".join(f"T+{h}" for h in C.HORIZONS)
        lines.append(f"| 触发日 | 代码 | 名称 | {horizon_head} | 至今最高 | 至今最低收盘 | 最新 | 已走 |")
        # 列数 = 触发日/代码/名称(3) + 地平线 + 至今最高/至今最低收盘/最新/已走(4)
        lines.append("|---" * (7 + len(C.HORIZONS)) + "|")
        for r in sorted(rows, key=lambda x: (x["trigger_date"], x["code"]), reverse=True):
            f = r["feedback"]
            cells = " | ".join(_pct(f.get(f"r{h}")) for h in C.HORIZONS)
            lines.append(
                f"| {r['trigger_date']} | {r['code']} | {r.get('name', '')} | {cells} | "
                f"{_pct(f.get('max_up'))} | {_pct(f.get('min_close'))} | {_pct(f.get('last'))} | "
                f"{f.get('bars_after', 0)}日 |"
            )
        lines.append("")
        lines.append("> 「已走」为触发后实际交易日数，停牌不计入；数值列 `—` 表示样本不足，非 0。")
        lines.append("> 「至今最高 / 至今最低收盘」是触发日到最新交易日的**全区间**极值，"
                     "观察窗越长越极端，**逐票之间不可横向比较**；跨样本比较请看下方窗口对齐口径。")
        lines.append("")
    elif result.get("status") == "empty":
        lines.append("窗口内无个股触发该类严重异常波动。")
        lines.append("")

    lines.extend(_render_summary(result.get("summary") or {}))
    lines.extend(_render_errors(result))
    return "\n".join(lines).rstrip() + "\n"


def truncate_for_push(markdown: str, *, report_path: str | None = None,
                      limit: int = PUSH_BODY_MAX_BYTES) -> str:
    """按钉钉字节预算截断推送正文，本地报告仍是全量。

    不截断的话，`--lookback-days 180` 或换成样本更多的 reason 时逐票表会撑破 20000 字节
    上限 → 钉钉直接拒收 → 一条通知都收不到（比截断严重得多）。
    """
    body = markdown.encode("utf-8")
    if len(body) <= limit:
        return markdown
    tail = "\n\n> ⚠️ 内容超出钉钉单条上限，已截断。"
    if report_path:
        tail += f"完整报告：`{report_path}`"
    reserve = len(tail.encode("utf-8"))
    cut = body[: max(0, limit - reserve)].decode("utf-8", errors="ignore")
    # 从最后一个完整换行处切，避免半截表格行。
    if "\n" in cut:
        cut = cut[: cut.rindex("\n")]
    return cut + tail


def write_report(markdown: str, date: str, *, root: Path | None = None) -> Path:
    repo_root = root or Path(__file__).resolve().parents[3]
    out_dir = repo_root / C.REPORT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{date}.md"
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=out_dir,
            prefix=f".{date}.", suffix=".md.tmp", delete=False,
        ) as handle:
            handle.write(markdown)
            handle.flush()
            os.fsync(handle.fileno())
            temp_path = Path(handle.name)
        os.replace(temp_path, path)
    finally:
        if temp_path is not None and temp_path.exists():
            temp_path.unlink()
    return path
