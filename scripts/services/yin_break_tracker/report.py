"""过大阴跨日跟踪渲染器：盘后汇总 Markdown 报告与纯离线单文件交互式 HTML 看板。"""
from __future__ import annotations

import json
from html import escape
from typing import Any

from .rules import (
    EVENT_LABELS,
    LEVEL_KEYS,
    LEVEL_LABELS,
    LEVEL_SHORT_LABELS,
    LEVEL_STATUS_LABELS,
    SIGNAL_TYPE_LABELS,
    STAGE_LABELS,
    format_exit_reason_label,
)

STATUS_ZH = {
    "complete": "核验完成",
    "partial": "部分覆盖",
    "empty": "空池（已核验）",
    "source_failed": "来源失败",
}

ORIGIN_ZH = {
    "scheduled_2015": "20:15 正式盘后自动更新",
    "manual_update": "手工单日更新",
    "rebuilt": "离线区间回放建池",
}


def _fmt_pct(val: float | None, *, signed: bool = True) -> str:
    if val is None:
        return "待核"
    return f"{val:+.2f}%" if signed else f"{val:.2f}%"


def _fmt_num(val: float | None, suffix: str = "", digits: int = 2) -> str:
    if val is None:
        return "待核"
    return f"{val:.{digits}f}{suffix}"


def _fmt_levels_compact(levels: dict[str, Any] | None) -> str:
    if not isinstance(levels, dict):
        return "待核"
    symbols = {
        "above": "↑",
        "intraday_touch_hold": "✓",
        "at": "=",
        "below": "↓",
        "missing": "?",
    }
    parts = []
    for k in LEVEL_KEYS:
        lv = levels.get(k) or {}
        st = lv.get("status", "missing")
        sym = symbols.get(st, "?")
        parts.append(f"{LEVEL_SHORT_LABELS[k]}{sym}")
    return " ".join(parts)


def _md_cell(val: Any) -> str:
    """转义 Markdown 表格单元中的竖线、换行与尖括号，防止表格结构被破坏或注入原始 HTML。"""
    text = str(val if val is not None else "—")
    return (
        text.replace("\r\n", " ")
        .replace("\n", " ")
        .replace("\r", " ")
        .replace("|", "\\|")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _fmt_events(events: list[str] | None) -> str:
    if not events:
        return "—"
    return "、".join(EVENT_LABELS.get(e, e) for e in events)


def render_markdown(snapshot: dict[str, Any]) -> str:
    day = snapshot.get("trade_date", "")
    status = snapshot.get("status", "")
    origin = snapshot.get("origin", "")
    params = snapshot.get("params") or {}
    summary = snapshot.get("summary") or {}
    by_stage = summary.get("by_stage") or {}
    active_items = snapshot.get("active_items") or []
    exited_today = snapshot.get("exited_today") or []
    newly_ids = set(snapshot.get("newly_added_ids") or [])
    gaps = snapshot.get("gaps") or []

    scope_variant_txt = (
        "含一字板次日反包变体" if params.get("include_variants", True) else "仅标准突破"
    )
    lines: list[str] = [
        f"# 过大阴突破跨日跟踪报告（{day}）",
        "",
        (
            f"> 范围：课程模式三（涨停次日放量大阴线突破 · {scope_variant_txt}）｜"
            f"来源：`{ORIGIN_ZH.get(origin, origin)}`｜状态：`{STATUS_ZH.get(status, status)}`"
        ),
        (
            f"> 口径：基础跟踪 `{params.get('max_track_days', 15)}` 有效交易日，"
            f"站稳阴高且在 MA10 上方可顺延至 `{params.get('extended_max_days', 30)}` 日；"
            f"连续 `{params.get('yin_open_break_days', 2)}` 日破阴线实体上沿或连续 "
            f"`{params.get('ma10_break_days', 2)}` 日同时破 MA10 且低于阴高自动退出。"
        ),
        "> 定位：纯 `[事实]` 五线守破追踪与 `[判断]` 阶段归类，仅供本地研究复盘，不构成买卖建议，不写关注池或交易计划。",
        "",
        "## 一、当日总览 [事实]",
        "",
        (
            f"- **活跃跟踪池**：**`{summary.get('active_count', 0)}`** 只"
            f"（今日新增 `{summary.get('new_today_count', 0)}`｜含次日反包 `{summary.get('variant_active_count', 0)}`｜"
            f"五线全守 `{summary.get('all_five_held_count', 0)}`｜强势顺延 `{summary.get('extended_window_count', 0)}`）"
        ),
        (
            f"- **阶段分布 `[判断]`**：二次启动 `{by_stage.get('relaunch', 0)}` ｜ "
            f"今日入池 `{by_stage.get('new_breakout', 0)}` ｜ "
            f"强势延续 `{by_stage.get('strong_trend', 0)}` ｜ "
            f"回踩蓄势 `{by_stage.get('pullback_watch', 0)}` ｜ "
            f"走弱预警 `{by_stage.get('weak_warning', 0)}` ｜ "
            f"待核均线 `{by_stage.get('unverified', 0)}`"
        ),
        (
            f"- **变动与审计**：今日退出 `{summary.get('exited_today_count', 0)}` 只 ｜ "
            f"历史归档 `{summary.get('archived_count', 0)}` 只 ｜ "
            f"今日组合②十字星 `{summary.get('pullback_doji_today_count', 0)}` 只 ｜ "
            f"数据缺口 `{summary.get('gap_count', 0)}` 项 ｜ 风控移出/拦截 `{summary.get('risk_excluded_count', 0)}` 项"
        ),
        "",
        "## 二、活跃跟踪池 [事实/判断]",
        "",
        "五线图例：`↑` 全天上方 · `✓` 盘中回踩收盘收回 · `=` 贴线 · `↓` 收盘跌破 · `?` 待核",
        "",
    ]

    if not active_items:
        lines.append("当前无活跃跟踪标的。")
    else:
        lines.append(
            "| 代码 | 名称 | 类型 | 行业 | 突破日 | T+k | 阶段[判断] | 收盘 | 当日% | 累计% | 最高% | 最大回撤% | 五线守破[事实] | 当日事件 | Astra[判断] |"
        )
        lines.append(
            "|---|---|---|---|---|---:|---|---:|---:|---:|---:|---:|---|---|---|"
        )
        for it in active_items:
            lat = it.get("latest") or {}
            meta = it.get("breakout_meta") or {}
            tags = "/".join(it.get("signal_tags") or [SIGNAL_TYPE_LABELS.get(it.get("signal_type", ""), "")])
            st_lbl = STAGE_LABELS.get(it.get("stage", ""), it.get("stage", ""))
            if it.get("in_extended_window"):
                st_lbl += "·顺延"
            age_s = f"T+{it.get('track_open_days', 0)}"
            if it.get("track_open_days") != it.get("track_trading_days"):
                age_s += f"({it.get('track_trading_days', 0)}日)"
            astra = meta.get("astra_verdict") or "—"
            lines.append(
                f"| {_md_cell(it['ts_code'])} | {_md_cell(it['name'])} | {_md_cell(tags)} | {_md_cell(it.get('industry') or '—')} | "
                f"{_md_cell(it['breakout_date'])} | {_md_cell(age_s)} | {_md_cell(st_lbl)} | {_fmt_num(lat.get('close'))} | "
                f"{_fmt_pct(lat.get('pct_chg'))} | {_fmt_pct(lat.get('cum_return_pct'))} | "
                f"{_fmt_pct(it.get('max_high_return_pct'))} | {_fmt_pct(it.get('max_drawdown_pct'))} | "
                f"`{_fmt_levels_compact(lat.get('levels'))}` | {_md_cell(_fmt_events(lat.get('events')))} | {_md_cell(astra)} |"
            )

    lines.extend(["", "## 三、今日新入池与今日退出 [事实]", ""])
    new_items = [it for it in active_items if it.get("track_id") in newly_ids]
    lines.append(f"### 今日新入池（{len(new_items)} 只）")
    lines.append("")
    if not new_items:
        lines.append("今日无新入池标的。")
    else:
        for it in new_items:
            meta = it.get("breakout_meta") or {}
            lv = (it.get("latest") or {}).get("levels") or {}
            tags = "/".join(it.get("signal_tags") or [])
            lines.append(
                f"- **{_md_cell(it['name'])} {_md_cell(it['ts_code'])}**（{_md_cell(tags)}｜{_md_cell(it.get('industry') or '—')}）"
                f"｜大阴日 {_md_cell(it['yin_date'])}｜突破涨幅 {_fmt_pct(meta.get('breakout_pct_chg'))}"
                f"｜大阴高点 {_fmt_num((lv.get('yin_high') or {}).get('price'))}"
                f"｜实体上沿 {_fmt_num((lv.get('yin_open') or {}).get('price'))}"
                f"｜突破低点 {_fmt_num((lv.get('breakout_low') or {}).get('price'))}"
            )

    lines.extend(["", f"### 今日退出归档（{len(exited_today)} 只）", ""])
    if not exited_today:
        lines.append("今日无退出归档标的。")
    else:
        lines.append("| 代码 | 名称 | 类型 | 突破日 | 跟踪交易日 | 累计% | 最高% | 最大回撤% | 退出原因 | 说明 |")
        lines.append("|---|---|---|---|---:|---:|---:|---:|---|---|")
        for it in exited_today:
            lat = it.get("latest") or {}
            tags = "/".join(it.get("signal_tags") or [])
            reason_zh = format_exit_reason_label(it.get("exit_reason"), params)
            lines.append(
                f"| {_md_cell(it['ts_code'])} | {_md_cell(it['name'])} | {_md_cell(tags)} | {_md_cell(it['breakout_date'])} | "
                f"{it.get('track_trading_days', 0)} | {_fmt_pct(lat.get('cum_return_pct'))} | "
                f"{_fmt_pct(it.get('max_high_return_pct'))} | {_fmt_pct(it.get('max_drawdown_pct'))} | "
                f"{_md_cell(reason_zh)} | {_md_cell(it.get('exit_detail') or '—')} |"
            )

    exited_stats = (summary.get("exited_stats") or {})
    overall = exited_stats.get("overall") or {}
    lines.extend(["", "## 四、已退出样本描述统计 [事实]", ""])
    if not overall.get("count"):
        lines.append("暂无已退出归档样本。")
    else:
        lines.append("| 分组 | 样本数 | 正收益占比 | 累计收益中位数 | 期间最高中位数 | 最大回撤中位数 |")
        lines.append("|---|---:|---:|---:|---:|---:|")
        rows_stat: list[tuple[str, dict[str, Any]]] = [("全部已退出", overall)]
        for k, st_obj in (exited_stats.get("by_signal_type") or {}).items():
            if st_obj.get("count"):
                rows_stat.append((f"类型 · {SIGNAL_TYPE_LABELS.get(k, k)}", st_obj))
        for k, label in (("shrink", "突破量能 · 缩量突破"), ("non_shrink", "突破量能 · 非缩量突破")):
            st_obj = (exited_stats.get("by_shrink") or {}).get(k) or {}
            if st_obj.get("count"):
                rows_stat.append((label, st_obj))
        for k, st_obj in (exited_stats.get("by_exit_reason") or {}).items():
            if st_obj.get("count"):
                rows_stat.append((f"退出 · {format_exit_reason_label(k, params)}", st_obj))
        for grp_name, st_obj in rows_stat:
            wr = f"{st_obj['win_rate_pct']:.1f}%" if st_obj.get("win_rate_pct") is not None else "待核"
            lines.append(
                f"| {grp_name} | {st_obj.get('count', 0)} | {wr} | "
                f"{_fmt_pct(st_obj.get('median_cum_return_pct'))} | "
                f"{_fmt_pct(st_obj.get('median_max_high_return_pct'))} | "
                f"{_fmt_pct(st_obj.get('median_max_drawdown_pct'))} |"
            )

    lines.extend(["", "## 五、数据覆盖与缺口审计 [事实]", ""])
    sources = snapshot.get("sources") or {}
    sig_src = sources.get("signal_source") or {}
    lines.append(f"- 信号来源：`{sig_src.get('kind', 'unknown')}`（状态：`{sig_src.get('status', '—')}`）")
    lines.append(f"- 复用 `yin-day-v1` 闭市缓存天数：`{len(sources.get('yin_cache_hits') or [])}`")
    lines.append(f"- 快照 SHA-256：`{snapshot.get('content_sha256') or 'preview'}`")
    if not gaps:
        lines.append("- 缺口记录：无。")
    else:
        lines.append("")
        lines.append("| 日期 | 代码 | 名称 | 类型 | 明细 |")
        lines.append("|---|---|---|---|---|")
        for g in gaps:
            lines.append(
                f"| {_md_cell(g.get('trade_date') or '—')} | {_md_cell(g.get('ts_code') or '—')} | "
                f"{_md_cell(g.get('name') or '—')} | `{_md_cell(g.get('kind') or '—')}` | {_md_cell(g.get('detail') or '—')} |"
            )

    return "\n".join(lines) + "\n"


_HTML_STYLE = """
*{box-sizing:border-box}
:root{
  --bg:#f5f6f2;--surface:#ffffff;--surface-alt:#edf2ee;--border:#d8e3dd;
  --text:#183033;--muted:#586e72;--brand:#0f6856;--brand-soft:#e1f0eb;
  --up:#c9372c;--down:#1a7f4b;--hold:#0e7a62;--touch:#0b7690;--warn:#b36b16;--miss:#7a8a8e;
}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.6 system-ui,-apple-system,'PingFang SC','Helvetica Neue',sans-serif;font-variant-numeric:tabular-nums}
.wrap{max-width:1360px;margin:0 auto;padding:24px 20px 64px}
header{border-top:4px solid var(--brand);padding-top:16px;margin-bottom:18px;display:flex;flex-wrap:wrap;justify-content:space-between;gap:12px;align-items:flex-end}
h1{font-size:24px;margin:0 0 4px;line-height:1.3}
.sub{color:var(--muted);font-size:13px}
.pill-status{display:inline-block;padding:3px 10px;border-radius:999px;font-size:12px;font-weight:600;background:var(--brand-soft);color:var(--brand)}
.pill-status.partial{background:#fff1d6;color:var(--warn)}
.pill-status.source_failed{background:#fde8e6;color:var(--up)}
.kpis{display:grid;grid-template-columns:repeat(6,1fr);gap:10px;margin:14px 0 18px}
.kpi{background:var(--surface);border:1px solid var(--border);border-radius:8px;padding:12px 14px}
.kpi .label{color:var(--muted);font-size:12px}
.kpi .val{font-size:24px;font-weight:700;color:var(--brand);margin-top:2px}
.kpi .hint{font-size:11px;color:var(--muted);margin-top:2px}
.tabs{display:flex;gap:8px;border-bottom:1px solid var(--border);margin-bottom:14px;flex-wrap:wrap}
.tab{background:none;border:none;padding:9px 14px;cursor:pointer;font:inherit;font-weight:600;color:var(--muted);border-bottom:2px solid transparent;margin-bottom:-1px}
.tab.active{color:var(--brand);border-bottom-color:var(--brand)}
.toolbar{background:var(--surface);border:1px solid var(--border);border-radius:8px;padding:12px 14px;margin-bottom:14px;display:flex;flex-wrap:wrap;gap:10px;align-items:center}
.chip-group{display:flex;gap:6px;flex-wrap:wrap}
.chip{border:1px solid var(--border);background:var(--bg);color:var(--text);padding:4px 10px;border-radius:999px;cursor:pointer;font-size:12px}
.chip.active{background:var(--brand);color:#fff;border-color:var(--brand)}
.toolbar input[type="search"],.toolbar select{padding:6px 10px;border:1px solid var(--border);border-radius:6px;font:inherit;background:#fff;color:var(--text)}
.toolbar label.chk{display:inline-flex;align-items:center;gap:4px;font-size:12px;color:var(--text);cursor:pointer;user-select:none}
.card{background:var(--surface);border:1px solid var(--border);border-radius:8px;overflow:hidden}
.scroll{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:13px;text-align:left;min-width:980px}
th,td{padding:9px 10px;border-bottom:1px solid #e6eee9;vertical-align:middle}
th{background:var(--surface-alt);font-size:12px;color:var(--muted);white-space:nowrap;font-weight:600}
tr.main-row{cursor:pointer;transition:background .12s}
tr.main-row:hover{background:#f3faf6}
tr.main-row.expanded{background:#eaf5ef}
tr.detail-row td{background:#fafcfa;padding:14px 16px;border-bottom:2px solid var(--border)}
.code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;color:var(--muted)}
.stock-name{font-weight:700;font-size:14px}
.tag{display:inline-block;padding:1px 6px;border-radius:4px;font-size:11px;font-weight:600;margin-right:3px;white-space:nowrap}
.tag-breakout{background:#e4f1ec;color:#0e6451}
.tag-variant{background:#efe7fb;color:#5d34a4}
.tag-stage-relaunch{background:#fde8e6;color:#b42318}
.tag-stage-new_breakout{background:#e0f2fe;color:#075985}
.tag-stage-strong_trend{background:#dcfce7;color:#166534}
.tag-stage-pullback_watch{background:#fef3c7;color:#92400e}
.tag-stage-weak_warning{background:#ffedd5;color:#9a3412}
.tag-stage-unverified{background:#f1f5f9;color:#475569}
.tag-stage-exited{background:#e5e7eb;color:#374151}
.tag-ext{background:#dbeafe;color:#1e40af}
.tag-ev{background:#eef3f1;color:#2c4a4d;font-weight:500}
.num-up{color:var(--up);font-weight:600}
.num-down{color:var(--down);font-weight:600}
.num-flat{color:var(--muted)}
.lv-grid{display:flex;gap:4px;flex-wrap:nowrap}
.lv{display:inline-flex;flex-direction:column;align-items:center;min-width:44px;padding:2px 5px;border-radius:4px;font-size:11px;line-height:1.25;border:1px solid transparent}
.lv .lv-k{font-weight:600}
.lv .lv-d{font-size:10px;opacity:.9}
.lv-above{background:#e6f6ef;color:var(--hold);border-color:#b8e3d1}
.lv-intraday_touch_hold{background:#e0f4f8;color:var(--touch);border-color:#a9dce8}
.lv-at{background:#eef6f0;color:var(--hold);border-color:#c6dfd1}
.lv-below{background:#fdeceb;color:var(--up);border-color:#f5c2be}
.lv-missing{background:#f1f3f4;color:var(--miss);border-color:#dce1e3}
.detail-grid{display:grid;grid-template-columns:1.35fr 1fr;gap:16px;align-items:start}
.chart-box{background:#fff;border:1px solid var(--border);border-radius:6px;padding:10px}
.chart-box svg{width:100%;height:auto;display:block}
.meta-box{background:#fff;border:1px solid var(--border);border-radius:6px;padding:12px}
.meta-grid{display:grid;grid-template-columns:repeat(2,1fr);gap:6px 12px;font-size:12px;margin-bottom:10px}
.meta-grid .mk{color:var(--muted)}
.lv-cards{display:grid;grid-template-columns:repeat(5,1fr);gap:6px;margin:10px 0}
.lv-card{border:1px solid var(--border);border-radius:6px;padding:6px 8px;background:#fff;font-size:12px}
.lv-card .k{color:var(--muted);font-size:11px}
.lv-card .p{font-weight:700;font-size:13px}
.mini-table{width:100%;border-collapse:collapse;font-size:12px;margin-top:12px;min-width:680px}
.mini-table th,.mini-table td{padding:6px 8px;border-bottom:1px solid #e6eee9}
.empty{padding:36px 16px;text-align:center;color:var(--muted)}
.notice{background:#fff7e6;border-left:3px solid var(--warn);padding:10px 14px;border-radius:4px;font-size:12px;color:#784a12;margin-bottom:14px}
.stat-cards{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:14px}
.hidden{display:none!important}
footer{margin-top:24px;color:var(--muted);font-size:12px;display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px}
@media(max-width:960px){.kpis{grid-template-columns:repeat(3,1fr)}.detail-grid{grid-template-columns:1fr}.lv-cards{grid-template-columns:repeat(2,1fr)}.stat-cards{grid-template-columns:repeat(2,1fr)}}
"""

_HTML_SCRIPT = r"""
(function(){
  const DATA = JSON.parse(document.getElementById('tracker-data').textContent);
  const LEVEL_KEYS = ['yin_high','yin_open','breakout_low','ma5','ma10'];
  const LEVEL_SHORT = {yin_high:'阴高',yin_open:'阴实',breakout_low:'突低',ma5:'MA5',ma10:'MA10'};
  const LEVEL_NAME = {yin_high:'大阴最高价',yin_open:'阴线实体上沿',breakout_low:'突破日最低价',ma5:'MA5',ma10:'MA10'};
  const LEVEL_STATUS = {above:'上方',intraday_touch_hold:'回踩收回',at:'贴线',below:'跌破',missing:'待核'};
  const STAGE_LABEL = {new_breakout:'今日入池',strong_trend:'强势延续',pullback_watch:'回踩蓄势',relaunch:'二次启动',weak_warning:'走弱预警',unverified:'待核均线',exited:'已退出'};
  const PARAMS = DATA.params || {};
  const EXIT_LABEL = {
    lost_yin_open_2d:'连续' + (PARAMS.yin_open_break_days || 2) + '日破阴线实体上沿',
    lost_ma10_below_yin_high_2d:'连续' + (PARAMS.ma10_break_days || 2) + '日破MA10且低于阴高',
    expired:'满' + (PARAMS.max_track_days || 15) + '交易日到期归档',
    extended_lost_ma10:'强势顺延后跌破MA10或阴高',
    expired_extended:'满' + (PARAMS.extended_max_days || 30) + '交易日顺延上限归档',
    risk_excluded:'触发选股风控移出',
    superseded:'同股新大阴突破替换'
  };
  const EVENT_LABEL = {
    new_breakout:'突破入池',variant_reclaim:'次日反包',limit_up:'涨停',new_high:'创跟踪新高',
    pullback_doji:'组合②缩量十字星',pullback_hold:'缩量回踩守线',relaunch:'二次启动',extended_hold:'强势顺延',
    first_below_yin_high:'首破阴高',first_below_yin_open:'首破实体',first_below_breakout_low:'首破突低',
    first_below_ma5:'首破MA5',first_below_ma10:'首破MA10'
  };
  const STAGE_ORDER = {relaunch:0,new_breakout:1,strong_trend:2,pullback_watch:3,weak_warning:4,unverified:5,exited:6};

  const state = {
    tab: 'active',
    stage: 'all',
    includeVariant: true,
    onlyAllFive: false,
    onlyTouchHold: false,
    onlyExtended: false,
    onlyShrink: false,
    query: '',
    sort: 'stage',
    expandedActive: new Set(),
    expandedArchived: new Set(),
    archivedQuery: ''
  };

  function esc(v){
    return String(v == null ? '' : v)
      .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
  }
  function fmtPct(v, signed=true){
    if (v == null || Number.isNaN(Number(v))) return '<span class="num-flat">待核</span>';
    const n = Number(v);
    const cls = n > 0 ? 'num-up' : (n < 0 ? 'num-down' : 'num-flat');
    const txt = (signed && n > 0 ? '+' : '') + n.toFixed(2) + '%';
    return '<span class="' + cls + '">' + txt + '</span>';
  }
  function fmtNum(v, digits=2, suffix=''){
    if (v == null || Number.isNaN(Number(v))) return '待核';
    return Number(v).toFixed(digits) + suffix;
  }
  function holds(st){ return st === 'above' || st === 'at' || st === 'intraday_touch_hold'; }
  function renderLevels(levels){
    const lv = levels || {};
    return '<div class="lv-grid">' + LEVEL_KEYS.map(k => {
      const o = lv[k] || {status:'missing'};
      const st = o.status || 'missing';
      const tip = LEVEL_NAME[k] + ': ' + (o.price != null ? o.price.toFixed(2) : '待核') + ' (' + (LEVEL_STATUS[st] || st) + (o.dist_pct != null ? ', ' + (o.dist_pct > 0 ? '+' : '') + o.dist_pct.toFixed(2) + '%' : '') + ')';
      const distTxt = o.dist_pct != null ? ((o.dist_pct > 0 ? '+' : '') + o.dist_pct.toFixed(1) + '%') : '待核';
      return '<span class="lv lv-' + esc(st) + '" title="' + esc(tip) + '"><span class="lv-k">' + LEVEL_SHORT[k] + '</span><span class="lv-d">' + distTxt + '</span></span>';
    }).join('') + '</div>';
  }
  function renderTags(it){
    const out = [];
    if (it.signal_type === 'variant') out.push('<span class="tag tag-variant">次日反包</span>');
    else out.push('<span class="tag tag-breakout">标准突破</span>');
    if (it.signal_type === 'breakout' && it.also_variant) out.push('<span class="tag tag-variant">兼反包</span>');
    if (it.in_extended_window) out.push('<span class="tag tag-ext">顺延中</span>');
    return out.join('');
  }
  function renderEvents(evs){
    if (!evs || !evs.length) return '<span class="num-flat">—</span>';
    return evs.map(e => '<span class="tag tag-ev">' + esc(EVENT_LABEL[e] || e) + '</span>').join('');
  }

  function buildSvg(it){
    const logs = (it.daily_logs || []).filter(d => (d.day_status === 'ok' || d.day_status === 'superseded') && d.close != null && d.adj_factor > 0);
    if (!logs.length) return '<div class="empty">暂无有效K线轨迹</div>';
    const curAf = logs[logs.length - 1].adj_factor;
    const norm = (px, af) => (px != null && af > 0) ? (px * af / curAf) : null;
    const pts = logs.map((d, i) => ({
      i, date: d.trade_date, age: d.open_day_age,
      o: norm(d.open, d.adj_factor),
      h: norm(d.high, d.adj_factor),
      l: norm(d.low, d.adj_factor),
      c: norm(d.close, d.adj_factor),
      ma5: d.levels && d.levels.ma5 && d.levels.ma5.raw != null ? norm(d.levels.ma5.raw, d.adj_factor) : null,
      ma10: d.levels && d.levels.ma10 && d.levels.ma10.raw != null ? norm(d.levels.ma10.raw, d.adj_factor) : null,
      stage: d.stage
    }));
    const anc = it.anchors || {};
    const refYH = norm(anc.yin_high, anc.yin_adj_factor);
    const refYO = norm(anc.yin_open, anc.yin_adj_factor);
    const refBL = norm(anc.breakout_low, anc.breakout_adj_factor);

    const allVals = [];
    pts.forEach(p => {
      [p.h, p.l, p.ma5, p.ma10].forEach(v => { if (v != null && Number.isFinite(v)) allVals.push(v); });
    });
    [refYH, refYO, refBL].forEach(v => { if (v != null && Number.isFinite(v)) allVals.push(v); });
    let minV = Math.min(...allVals), maxV = Math.max(...allVals);
    if (maxV - minV < 1e-6){ minV *= 0.98; maxV *= 1.02; }
    const pad = (maxV - minV) * 0.10;
    minV -= pad; maxV += pad;

    const W = 620, H = 240, ML = 16, MR = 76, MT = 18, MB = 28;
    const PW = W - ML - MR, PH = H - MT - MB;
    const xOf = i => pts.length === 1 ? (ML + PW / 2) : (ML + (i / (pts.length - 1)) * PW);
    const yOf = v => MT + (1 - (v - minV) / (maxV - minV)) * PH;

    let svg = '<svg viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="五线前复权价格轨迹">';
    // Grid lines
    for (let g = 0; g <= 4; g++){
      const v = minV + (maxV - minV) * (g / 4);
      const y = yOf(v);
      svg += '<line x1="' + ML + '" y1="' + y.toFixed(1) + '" x2="' + (W - MR) + '" y2="' + y.toFixed(1) + '" stroke="#edf2ee" stroke-width="1"/>';
      svg += '<text x="' + (W - MR + 6) + '" y="' + (y + 4).toFixed(1) + '" fill="#64787c" font-size="10">' + v.toFixed(2) + '</text>';
    }
    // Reference horizontal lines
    const refs = [
      {v: refYH, label:'阴高', color:'#0f6856', dash:'5,3'},
      {v: refYO, label:'阴实', color:'#b36b16', dash:'4,3'},
      {v: refBL, label:'突低', color:'#c9372c', dash:'2,3'}
    ];
    refs.forEach(r => {
      if (r.v == null) return;
      const y = yOf(r.v);
      svg += '<line x1="' + ML + '" y1="' + y.toFixed(1) + '" x2="' + (W - MR) + '" y2="' + y.toFixed(1) + '" stroke="' + r.color + '" stroke-width="1.3" stroke-dasharray="' + r.dash + '"/>';
      svg += '<text x="' + (ML + 4) + '" y="' + (y - 3).toFixed(1) + '" fill="' + r.color + '" font-size="10" font-weight="600">' + r.label + ' ' + r.v.toFixed(2) + '</text>';
    });
    // MA5 / MA10 polylines
    function poly(field, color){
      let seg = [], out = '';
      pts.forEach(p => {
        if (p[field] != null){ seg.push(xOf(p.i).toFixed(1) + ',' + yOf(p[field]).toFixed(1)); }
        else if (seg.length){
          if (seg.length > 1) out += '<polyline fill="none" stroke="' + color + '" stroke-width="1.4" points="' + seg.join(' ') + '"/>';
          seg = [];
        }
      });
      if (seg.length > 1) out += '<polyline fill="none" stroke="' + color + '" stroke-width="1.4" points="' + seg.join(' ') + '"/>';
      return out;
    }
    svg += poly('ma10', '#6366f1');
    svg += poly('ma5', '#0284c7');

    // Close line
    if (pts.length > 1){
      const cpts = pts.map(p => xOf(p.i).toFixed(1) + ',' + yOf(p.c).toFixed(1)).join(' ');
      svg += '<polyline fill="none" stroke="#183033" stroke-width="1.8" points="' + cpts + '"/>';
    }
    // Candlesticks
    const bw = Math.max(4, Math.min(12, PW / Math.max(pts.length, 4) * 0.45));
    pts.forEach(p => {
      const x = xOf(p.i);
      const col = p.c >= p.o ? '#c9372c' : '#1a7f4b';
      svg += '<line x1="' + x.toFixed(1) + '" y1="' + yOf(p.h).toFixed(1) + '" x2="' + x.toFixed(1) + '" y2="' + yOf(p.l).toFixed(1) + '" stroke="' + col + '" stroke-width="1.3"/>';
      const top = yOf(Math.max(p.o, p.c)), bot = yOf(Math.min(p.o, p.c));
      const bh = Math.max(1.8, bot - top);
      svg += '<rect x="' + (x - bw / 2).toFixed(1) + '" y="' + top.toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + bh.toFixed(1) + '" fill="' + col + '" rx="1"><title>' + esc(p.date + ' T+' + p.age + ' 收:' + p.c.toFixed(2)) + '</title></rect>';
    });
    // X-axis labels
    const step = Math.max(1, Math.ceil(pts.length / 6));
    pts.forEach((p, idx) => {
      if (idx % step === 0 || idx === pts.length - 1){
        svg += '<text x="' + xOf(idx).toFixed(1) + '" y="' + (H - 8) + '" text-anchor="middle" fill="#64787c" font-size="10">' + esc(p.date.slice(5)) + '</text>';
      }
    });
    svg += '</svg>';
    svg += '<div class="sub" style="margin-top:6px;display:flex;gap:12px;flex-wrap:wrap">'
      + '<span>图例（全部前复权至最新观察日）：</span>'
      + '<span style="color:#0f6856">--- 大阴最高价</span>'
      + '<span style="color:#b36b16">--- 阴线实体上沿</span>'
      + '<span style="color:#c9372c">--- 突破日最低价</span>'
      + '<span style="color:#0284c7">── MA5</span>'
      + '<span style="color:#6366f1">── MA10</span>'
      + '</div>';
    return svg;
  }

  function renderDetail(it){
    const lat = it.latest || {};
    const lv = lat.levels || {};
    const meta = it.breakout_meta || {};
    const lvCards = LEVEL_KEYS.map(k => {
      const o = lv[k] || {status:'missing'};
      return '<div class="lv-card"><div class="k">' + LEVEL_NAME[k] + '</div>'
        + '<div class="p">' + fmtNum(o.price) + '</div>'
        + '<div><span class="lv lv-' + esc(o.status || 'missing') + '" style="min-width:auto;padding:1px 5px">'
        + esc(LEVEL_STATUS[o.status] || '待核') + ' ' + (o.dist_pct != null ? ((o.dist_pct > 0 ? '+' : '') + o.dist_pct.toFixed(2) + '%') : '')
        + '</span></div></div>';
    }).join('');

    const volDir = meta.is_shrink_vol === true ? '缩量突破' : (meta.is_shrink_vol === false ? '放量/平量突破' : '待核');
    const luStr = meta.is_limit_up === true ? '涨停突破' : (meta.is_limit_up === false ? '非涨停突破' : '待核');
    const astraTxt = meta.astra_verdict ? (meta.astra_verdict + (meta.astra_reason ? '（' + meta.astra_reason + '）' : '')) : '未复核';

    const logs = (it.daily_logs || []).slice().reverse().map(d => {
      if (d.day_status !== 'ok' && !(d.day_status === 'superseded' && d.close != null)){
        return '<tr><td>' + esc(d.trade_date) + '</td><td>T+' + d.open_day_age + '</td><td colspan="7"><span class="num-flat">' + esc(d.day_status + ' · ' + (d.note || '')) + '</span></td></tr>';
      }
      const evHtml = d.day_status === 'superseded'
        ? '<span class="tag tag-stage-exited">替换退出</span> ' + esc(d.note || '')
        : renderEvents(d.events);
      return '<tr>'
        + '<td>' + esc(d.trade_date) + '</td>'
        + '<td>T+' + d.open_day_age + ' (' + d.trading_day_age + '日)</td>'
        + '<td>' + fmtNum(d.close) + '</td>'
        + '<td>' + fmtPct(d.pct_chg) + '</td>'
        + '<td>' + fmtPct(d.cum_return_pct) + '</td>'
        + '<td>' + (d.vol_vs_breakout != null ? d.vol_vs_breakout.toFixed(2) + 'x' : '待核') + '</td>'
        + '<td>' + renderLevels(d.levels) + '</td>'
        + '<td>' + evHtml + '</td>'
        + '<td><span class="tag tag-stage-' + esc(d.stage) + '">' + esc(STAGE_LABEL[d.stage] || d.stage) + '</span></td>'
        + '</tr>';
    }).join('');

    return '<div class="detail-grid">'
      + '<div class="chart-box">' + buildSvg(it) + '</div>'
      + '<div class="meta-box">'
      + '<div class="meta-grid">'
      + '<div><span class="mk">大阴线日期：</span>' + esc(it.yin_date) + '（隔 ' + esc(meta.days_since_yin) + ' 交易日）</div>'
      + '<div><span class="mk">阴线特征：</span>实体跌 ' + fmtNum(meta.yin_body_pct, 2, '%') + ' / 放量 ' + fmtNum(meta.yin_vol_ratio, 2, 'x') + '</div>'
      + '<div><span class="mk">突破当日：</span>' + esc(it.breakout_date) + ' / ' + fmtPct(meta.breakout_pct_chg) + ' / ' + volDir + ' / ' + luStr + '</div>'
      + '<div><span class="mk">成交额/市值：</span>' + fmtNum(meta.breakout_amount_yi, 2, '亿') + ' / ' + fmtNum(meta.breakout_total_mv_yi, 2, '亿') + '</div>'
      + '<div><span class="mk">连破计数：</span>破实体 ' + (it.streak_below_yin_open || 0) + ' 日 / 破MA10且低阴高 ' + (it.streak_below_ma10_and_yin_high || 0) + ' 日</div>'
      + '<div><span class="mk">Astra [判断]：</span>' + esc(astraTxt) + '</div>'
      + (it.exit_reason ? '<div style="grid-column:1/-1"><span class="mk">退出说明：</span>' + esc((EXIT_LABEL[it.exit_reason] || it.exit_reason) + ' · ' + (it.exit_detail || '')) + '</div>' : '')
      + '</div>'
      + '<div class="lv-cards">' + lvCards + '</div>'
      + '</div>'
      + '</div>'
      + '<div class="scroll"><table class="mini-table"><thead><tr>'
      + '<th>日期</th><th>跟踪日</th><th>收盘</th><th>涨跌%</th><th>累计%</th><th>量比(vs突破)</th><th>五线守破</th><th>触发事件</th><th>阶段[判断]</th>'
      + '</tr></thead><tbody>' + logs + '</tbody></table></div>';
  }

  function renderActiveTable(){
    let items = (DATA.active_items || []).slice();
    if (!state.includeVariant) items = items.filter(it => it.signal_type === 'breakout');
    if (state.stage !== 'all') items = items.filter(it => it.stage === state.stage);
    if (state.onlyAllFive){
      items = items.filter(it => {
        const lat = it.latest || {};
        if (lat.day_status !== 'ok') return false;
        const lv = lat.levels || {};
        return LEVEL_KEYS.every(k => holds((lv[k] || {}).status));
      });
    }
    if (state.onlyTouchHold){
      items = items.filter(it => {
        const lat = it.latest || {};
        if (lat.day_status !== 'ok') return false;
        const lv = lat.levels || {};
        return LEVEL_KEYS.some(k => (lv[k] || {}).status === 'intraday_touch_hold');
      });
    }
    if (state.onlyExtended) items = items.filter(it => it.in_extended_window);
    if (state.onlyShrink) items = items.filter(it => (it.breakout_meta || {}).is_shrink_vol === true);
    if (state.query.trim()){
      const q = state.query.trim().toLowerCase();
      items = items.filter(it =>
        (it.ts_code || '').toLowerCase().includes(q) ||
        (it.name || '').toLowerCase().includes(q) ||
        (it.industry || '').toLowerCase().includes(q)
      );
    }
    items.sort((a, b) => {
      if (state.sort === 'cum_desc') return ((b.latest && b.latest.cum_return_pct) ?? -999) - ((a.latest && a.latest.cum_return_pct) ?? -999);
      if (state.sort === 'age_asc') return (a.track_open_days || 0) - (b.track_open_days || 0);
      if (state.sort === 'age_desc') return (b.track_open_days || 0) - (a.track_open_days || 0);
      if (state.sort === 'dist_yh'){
        const da = (a.latest && a.latest.levels && a.latest.levels.yin_high && a.latest.levels.yin_high.dist_pct) ?? -999;
        const db = (b.latest && b.latest.levels && b.latest.levels.yin_high && b.latest.levels.yin_high.dist_pct) ?? -999;
        return db - da;
      }
      const sa = STAGE_ORDER[a.stage] ?? 99, sb = STAGE_ORDER[b.stage] ?? 99;
      if (sa !== sb) return sa - sb;
      return ((b.latest && b.latest.cum_return_pct) ?? -999) - ((a.latest && a.latest.cum_return_pct) ?? -999);
    });

    const tbody = document.getElementById('active-tbody');
    if (!items.length){
      tbody.innerHTML = '<tr><td colspan="12" class="empty">当前筛选条件下无活跃跟踪标的</td></tr>';
      return;
    }
    tbody.innerHTML = items.map(it => {
      const lat = it.latest || {};
      const exp = state.expandedActive.has(it.track_id);
      const ageTxt = 'T+' + it.track_open_days + (it.track_open_days !== it.track_trading_days ? ' (' + it.track_trading_days + '日)' : '');
      const statusBadge = lat.day_status && lat.day_status !== 'ok' ? ' <span class="tag tag-ev">' + esc(lat.day_status) + '</span>' : '';
      let html = '<tr class="main-row' + (exp ? ' expanded' : '') + '" data-id="' + esc(it.track_id) + '">'
        + '<td><div class="stock-name">' + esc(it.name) + '</div><div class="code">' + esc(it.ts_code) + ' · ' + esc(it.industry || '—') + '</div></td>'
        + '<td>' + renderTags(it) + '</td>'
        + '<td><div>' + esc(it.breakout_date) + '</div><div class="code">阴 ' + esc(it.yin_date) + '</div></td>'
        + '<td>' + ageTxt + '</td>'
        + '<td><span class="tag tag-stage-' + esc(it.stage) + '">' + esc(STAGE_LABEL[it.stage] || it.stage) + '</span>' + statusBadge + '</td>'
        + '<td>' + fmtNum(lat.close) + '</td>'
        + '<td>' + fmtPct(lat.pct_chg) + '</td>'
        + '<td>' + fmtPct(lat.cum_return_pct) + '</td>'
        + '<td>' + fmtPct(it.max_high_return_pct) + '</td>'
        + '<td>' + fmtPct(it.max_drawdown_pct) + '</td>'
        + '<td>' + renderLevels(lat.levels) + '</td>'
        + '<td>' + renderEvents(lat.events) + '</td>'
        + '</tr>';
      if (exp){
        html += '<tr class="detail-row"><td colspan="12">' + renderDetail(it) + '</td></tr>';
      }
      return html;
    }).join('');

    tbody.querySelectorAll('tr.main-row').forEach(tr => {
      tr.addEventListener('click', () => {
        const id = tr.getAttribute('data-id');
        if (state.expandedActive.has(id)) state.expandedActive.delete(id);
        else state.expandedActive.add(id);
        renderActiveTable();
      });
    });
  }

  function renderArchivedTable(){
    let items = (DATA.exited_today || []).concat(DATA.archived_items || []);
    if (state.archivedQuery.trim()){
      const q = state.archivedQuery.trim().toLowerCase();
      items = items.filter(it =>
        (it.ts_code || '').toLowerCase().includes(q) ||
        (it.name || '').toLowerCase().includes(q) ||
        (it.industry || '').toLowerCase().includes(q) ||
        (EXIT_LABEL[it.exit_reason] || it.exit_reason || '').toLowerCase().includes(q)
      );
    }
    const tbody = document.getElementById('archived-tbody');
    if (!items.length){
      tbody.innerHTML = '<tr><td colspan="10" class="empty">暂无已退出归档样本</td></tr>';
      return;
    }
    tbody.innerHTML = items.map(it => {
      const lat = it.latest || {};
      const exp = state.expandedArchived.has(it.track_id);
      let html = '<tr class="main-row' + (exp ? ' expanded' : '') + '" data-id="' + esc(it.track_id) + '">'
        + '<td><div class="stock-name">' + esc(it.name) + '</div><div class="code">' + esc(it.ts_code) + ' · ' + esc(it.industry || '—') + '</div></td>'
        + '<td>' + renderTags(it) + '</td>'
        + '<td>' + esc(it.breakout_date) + '</td>'
        + '<td>' + esc(it.exit_date || '—') + '</td>'
        + '<td>' + (it.track_trading_days || 0) + ' 日</td>'
        + '<td>' + fmtPct(lat.cum_return_pct) + '</td>'
        + '<td>' + fmtPct(it.max_high_return_pct) + '</td>'
        + '<td>' + fmtPct(it.max_drawdown_pct) + '</td>'
        + '<td><span class="tag tag-stage-exited">' + esc(EXIT_LABEL[it.exit_reason] || it.exit_reason || '—') + '</span></td>'
        + '<td class="code">' + esc(it.exit_detail || '—') + '</td>'
        + '</tr>';
      if (exp){
        html += '<tr class="detail-row"><td colspan="10">' + renderDetail(it) + '</td></tr>';
      }
      return html;
    }).join('');

    tbody.querySelectorAll('tr.main-row').forEach(tr => {
      tr.addEventListener('click', () => {
        const id = tr.getAttribute('data-id');
        if (state.expandedArchived.has(id)) state.expandedArchived.delete(id);
        else state.expandedArchived.add(id);
        renderArchivedTable();
      });
    });
  }

  document.querySelectorAll('.tab').forEach(btn => {
    btn.addEventListener('click', () => {
      state.tab = btn.dataset.tab;
      document.querySelectorAll('.tab').forEach(b => b.classList.toggle('active', b === btn));
      document.querySelectorAll('.tab-panel').forEach(p => p.classList.toggle('hidden', p.id !== 'panel-' + state.tab));
    });
  });
  document.querySelectorAll('[data-stage]').forEach(btn => {
    btn.addEventListener('click', () => {
      state.stage = btn.dataset.stage;
      document.querySelectorAll('[data-stage]').forEach(b => b.classList.toggle('active', b === btn));
      renderActiveTable();
    });
  });
  document.getElementById('chk-variant').addEventListener('change', e => { state.includeVariant = e.target.checked; renderActiveTable(); });
  document.getElementById('chk-allfive').addEventListener('change', e => { state.onlyAllFive = e.target.checked; renderActiveTable(); });
  document.getElementById('chk-touch').addEventListener('change', e => { state.onlyTouchHold = e.target.checked; renderActiveTable(); });
  document.getElementById('chk-ext').addEventListener('change', e => { state.onlyExtended = e.target.checked; renderActiveTable(); });
  document.getElementById('chk-shrink').addEventListener('change', e => { state.onlyShrink = e.target.checked; renderActiveTable(); });
  document.getElementById('search-active').addEventListener('input', e => { state.query = e.target.value; renderActiveTable(); });
  document.getElementById('sort-active').addEventListener('change', e => { state.sort = e.target.value; renderActiveTable(); });
  document.getElementById('search-archived').addEventListener('input', e => { state.archivedQuery = e.target.value; renderArchivedTable(); });

  renderActiveTable();
  renderArchivedTable();
})();
"""


def render_html(snapshot: dict[str, Any]) -> str:
    day = str(snapshot.get("trade_date") or "")
    status = str(snapshot.get("status") or "")
    origin = str(snapshot.get("origin") or "")
    summary = snapshot.get("summary") or {}
    by_stage = summary.get("by_stage") or {}
    params = snapshot.get("params") or {}
    active_items = snapshot.get("active_items") or []
    newly_ids = set(snapshot.get("newly_added_ids") or [])
    new_items = [it for it in active_items if it.get("track_id") in newly_ids]
    exited_today = snapshot.get("exited_today") or []
    gaps = snapshot.get("gaps") or []
    sources = snapshot.get("sources") or {}
    exited_stats = summary.get("exited_stats") or {}

    safe_json = (
        json.dumps(snapshot, ensure_ascii=False, allow_nan=False)
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )

    # 今日新增 & 退出面板（静态渲染，确保无 JS 也可阅读核心信息）
    today_new_rows = "".join(
        f"<tr><td><b>{escape(it['name'])}</b> <span class='code'>{escape(it['ts_code'])}</span></td>"
        f"<td>{escape('/'.join(it.get('signal_tags') or []))}</td>"
        f"<td>{escape(it.get('industry') or '—')}</td>"
        f"<td>{escape(it['yin_date'])}</td>"
        f"<td>{escape(_fmt_pct((it.get('breakout_meta') or {}).get('breakout_pct_chg')))}</td>"
        f"<td><code>{escape(_fmt_levels_compact((it.get('latest') or {}).get('levels')))}</code></td></tr>"
        for it in new_items
    ) or "<tr><td colspan='6' class='empty'>今日无新突破入池标的</td></tr>"

    today_exit_rows = "".join(
        f"<tr><td><b>{escape(it['name'])}</b> <span class='code'>{escape(it['ts_code'])}</span></td>"
        f"<td>{escape('/'.join(it.get('signal_tags') or []))}</td>"
        f"<td>{escape(it['breakout_date'])}</td>"
        f"<td>{it.get('track_trading_days', 0)} 日</td>"
        f"<td>{escape(_fmt_pct((it.get('latest') or {}).get('cum_return_pct')))}</td>"
        f"<td>{escape(format_exit_reason_label(it.get('exit_reason'), params))}</td>"
        f"<td class='code'>{escape(it.get('exit_detail') or '—')}</td></tr>"
        for it in exited_today
    ) or "<tr><td colspan='7' class='empty'>今日无退出归档标的</td></tr>"

    # 已退出分组统计卡片
    stat_rows_data: list[tuple[str, dict[str, Any]]] = [("全部已退出", exited_stats.get("overall") or {})]
    for k, obj in (exited_stats.get("by_signal_type") or {}).items():
        if obj.get("count"):
            stat_rows_data.append((SIGNAL_TYPE_LABELS.get(k, k), obj))
    for k, lbl in (("shrink", "缩量突破"), ("non_shrink", "非缩量突破")):
        obj = (exited_stats.get("by_shrink") or {}).get(k) or {}
        if obj.get("count"):
            stat_rows_data.append((lbl, obj))
    for k, obj in (exited_stats.get("by_exit_reason") or {}).items():
        if obj.get("count"):
            stat_rows_data.append((format_exit_reason_label(k, params), obj))

    def _fmt_rate(val: Any) -> str:
        return f"{val:.1f}%" if val is not None else "待核"

    stat_table_rows = "".join(
        f"<tr><td>{escape(lbl)}</td><td>{obj.get('count', 0)}</td>"
        f"<td>{escape(_fmt_rate(obj.get('win_rate_pct')))}</td>"
        f"<td>{escape(_fmt_pct(obj.get('median_cum_return_pct')))}</td>"
        f"<td>{escape(_fmt_pct(obj.get('median_max_high_return_pct')))}</td>"
        f"<td>{escape(_fmt_pct(obj.get('median_max_drawdown_pct')))}</td></tr>"
        for lbl, obj in stat_rows_data if obj.get("count")
    ) or "<tr><td colspan='6' class='empty'>暂无已退出统计样本</td></tr>"

    gap_rows = "".join(
        f"<tr><td>{escape(str(g.get('trade_date') or '—'))}</td>"
        f"<td class='code'>{escape(str(g.get('ts_code') or '—'))}</td>"
        f"<td>{escape(str(g.get('name') or '—'))}</td>"
        f"<td><code>{escape(str(g.get('kind') or '—'))}</code></td>"
        f"<td>{escape(str(g.get('detail') or '—'))}</td></tr>"
        for g in gaps
    ) or "<tr><td colspan='5' class='empty'>当日数据核验完整，无缺口记录</td></tr>"

    sig_src = sources.get("signal_source") or {}
    notice_html = ""
    if status in ("partial", "source_failed"):
        notice_html = (
            f"<div class='notice'>当前批次状态为 <b>{escape(STATUS_ZH.get(status, status))}</b>，"
            f"共记录 <b>{len(gaps)}</b> 项缺口或风控提示。缺失行情、停牌与缺复权因子均按 fail-closed 留缺，不补零、不误判退出。</div>"
        )

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>过大阴突破跨日跟踪看板 · {escape(day)}</title>
<style>{_HTML_STYLE}</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>过大阴突破跨日跟踪看板 · {escape(day)}</h1>
      <div class="sub">课程模式三（涨停次日放量大阴线突破 · {escape('含次日反包变体' if params.get('include_variants', True) else '仅标准突破')}）｜来源：{escape(ORIGIN_ZH.get(origin, origin))}｜基础 {params.get('max_track_days', 15)} 日 / 强势顺延上限 {params.get('extended_max_days', 30)} 日｜纯本地研究，不构成买卖建议</div>
    </div>
    <div><span class="pill-status {escape(status)}">{escape(STATUS_ZH.get(status, status))}</span></div>
  </header>

  {notice_html}

  <section class="kpis">
    <div class="kpi"><div class="label">活跃跟踪池</div><div class="val">{summary.get('active_count', 0)}</div><div class="hint">今日新增 {summary.get('new_today_count', 0)} · 含反包 {summary.get('variant_active_count', 0)}</div></div>
    <div class="kpi"><div class="label">二次启动 / 强势延续</div><div class="val">{by_stage.get('relaunch', 0) + by_stage.get('strong_trend', 0)}</div><div class="hint">二次启动 {by_stage.get('relaunch', 0)} · 强势 {by_stage.get('strong_trend', 0)}</div></div>
    <div class="kpi"><div class="label">回踩蓄势</div><div class="val">{by_stage.get('pullback_watch', 0)}</div><div class="hint">今日组合②十字星 {summary.get('pullback_doji_today_count', 0)}</div></div>
    <div class="kpi"><div class="label">走弱预警</div><div class="val">{by_stage.get('weak_warning', 0)}</div><div class="hint">单日破位观察，连续 {params.get('yin_open_break_days', 2)} 日破实体退出</div></div>
    <div class="kpi"><div class="label">五线全守 / 顺延中</div><div class="val">{summary.get('all_five_held_count', 0)}</div><div class="hint">强势顺延中 {summary.get('extended_window_count', 0)} 只</div></div>
    <div class="kpi"><div class="label">今日退出 / 历史归档</div><div class="val">{summary.get('exited_today_count', 0)} / {summary.get('archived_count', 0)}</div><div class="hint">数据缺口 {summary.get('gap_count', 0)} · 风控过滤 {summary.get('risk_excluded_count', 0)}</div></div>
  </section>

  <nav class="tabs">
    <button class="tab active" data-tab="active">活跃跟踪池 ({summary.get('active_count', 0)})</button>
    <button class="tab" data-tab="changes">今日变化 (新增 {len(new_items)} / 退出 {len(exited_today)})</button>
    <button class="tab" data-tab="archived">历史已退出归档 ({len(exited_today) + len(snapshot.get('archived_items') or [])})</button>
    <button class="tab" data-tab="audit">覆盖与缺口审计 ({len(gaps)})</button>
  </nav>

  <section id="panel-active" class="tab-panel">
    <div class="toolbar">
      <div class="chip-group">
        <button class="chip active" data-stage="all">全部</button>
        <button class="chip" data-stage="relaunch">二次启动 ({by_stage.get('relaunch', 0)})</button>
        <button class="chip" data-stage="new_breakout">今日入池 ({by_stage.get('new_breakout', 0)})</button>
        <button class="chip" data-stage="strong_trend">强势延续 ({by_stage.get('strong_trend', 0)})</button>
        <button class="chip" data-stage="pullback_watch">回踩蓄势 ({by_stage.get('pullback_watch', 0)})</button>
        <button class="chip" data-stage="weak_warning">走弱预警 ({by_stage.get('weak_warning', 0)})</button>
        <button class="chip" data-stage="unverified">待核均线 ({by_stage.get('unverified', 0)})</button>
      </div>
      <input id="search-active" type="search" placeholder="搜索代码 / 名称 / 行业..." />
      <select id="sort-active">
        <option value="stage">按阶段优先级</option>
        <option value="cum_desc">按累计收益降序</option>
        <option value="dist_yh">按距阴高偏离降序</option>
        <option value="age_asc">按跟踪天数升序</option>
        <option value="age_desc">按跟踪天数降序</option>
      </select>
      <label class="chk"><input id="chk-variant" type="checkbox" checked /> 含次日反包</label>
      <label class="chk"><input id="chk-allfive" type="checkbox" /> 仅五线全守</label>
      <label class="chk"><input id="chk-touch" type="checkbox" /> 仅回踩收回</label>
      <label class="chk"><input id="chk-ext" type="checkbox" /> 仅强势顺延</label>
      <label class="chk"><input id="chk-shrink" type="checkbox" /> 仅缩量突破</label>
    </div>
    <div class="card scroll">
      <table>
        <thead>
          <tr>
            <th>标的</th><th>类型</th><th>突破/大阴日</th><th>跟踪日</th><th>阶段[判断]</th>
            <th>收盘</th><th>当日%</th><th>累计%</th><th>最高%</th><th>最大回撤%</th>
            <th>五线守破[事实]（点行展开轨迹）</th><th>当日事件[事实]</th>
          </tr>
        </thead>
        <tbody id="active-tbody"></tbody>
      </table>
    </div>
  </section>

  <section id="panel-changes" class="tab-panel hidden">
    <h3>今日新入池 ({len(new_items)})</h3>
    <div class="card scroll" style="margin-bottom:18px">
      <table>
        <thead><tr><th>标的</th><th>类型</th><th>行业</th><th>大阴日</th><th>突破涨幅</th><th>五线守破</th></tr></thead>
        <tbody>{today_new_rows}</tbody>
      </table>
    </div>
    <h3>今日退出归档 ({len(exited_today)})</h3>
    <div class="card scroll">
      <table>
        <thead><tr><th>标的</th><th>类型</th><th>突破日</th><th>跟踪交易日</th><th>累计%</th><th>退出原因</th><th>说明</th></tr></thead>
        <tbody>{today_exit_rows}</tbody>
      </table>
    </div>
  </section>

  <section id="panel-archived" class="tab-panel hidden">
    <h3>已退出样本描述统计 [事实]</h3>
    <div class="card scroll" style="margin-bottom:16px">
      <table>
        <thead><tr><th>分组</th><th>样本数</th><th>正收益占比</th><th>累计收益中位数</th><th>期间最高中位数</th><th>最大回撤中位数</th></tr></thead>
        <tbody>{stat_table_rows}</tbody>
      </table>
    </div>
    <div class="toolbar">
      <input id="search-archived" type="search" placeholder="搜索历史退出代码 / 名称 / 行业 / 退出原因..." style="min-width:280px" />
      <span class="sub">点击任一行可展开前复权五线轨迹图与逐日流水</span>
    </div>
    <div class="card scroll">
      <table>
        <thead><tr><th>标的</th><th>类型</th><th>突破日</th><th>退出日</th><th>跟踪交易日</th><th>累计%</th><th>最高%</th><th>最大回撤%</th><th>退出原因</th><th>说明</th></tr></thead>
        <tbody id="archived-tbody"></tbody>
      </table>
    </div>
  </section>

  <section id="panel-audit" class="tab-panel hidden">
    <div class="card" style="padding:14px;margin-bottom:16px">
      <div class="meta-grid">
        <div><span class="mk">信号来源：</span><code>{escape(str(sig_src.get('kind') or '—'))}</code>（状态：{escape(str(sig_src.get('status') or '—'))}）</div>
        <div><span class="mk">闭市缓存命中：</span>{len(sources.get('yin_cache_hits') or [])} 个开放日</div>
        <div><span class="mk">上一日快照：</span><code>{escape(str(snapshot.get('prev_trade_date') or '无'))}</code></div>
        <div><span class="mk">快照校验 SHA-256：</span><code>{escape(str(snapshot.get('content_sha256') or 'preview')[:16])}…</code></div>
      </div>
    </div>
    <div class="card scroll">
      <table>
        <thead><tr><th>日期</th><th>代码</th><th>名称</th><th>缺口类型</th><th>明细</th></tr></thead>
        <tbody>{gap_rows}</tbody>
      </table>
    </div>
  </section>

  <footer>
    <span>生成时间：{escape(str(snapshot.get('generated_at') or ''))} ｜ 请求者：{escape(str(snapshot.get('input_by') or ''))}</span>
    <span>五线口径均按前复权动态折算，缺失/停牌严格留缺不补零</span>
  </footer>
</div>
<script id="tracker-data" type="application/json">{safe_json}</script>
<script>{_HTML_SCRIPT}</script>
</body>
</html>
"""
