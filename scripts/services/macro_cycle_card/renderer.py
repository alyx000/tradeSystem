"""「中美利率与美元周期」只读宏观参照卡 Markdown & 离线 HTML 渲染器。"""
from __future__ import annotations

from html import escape
import math
from typing import Any


def _fmt_num(
    v: float | None,
    *,
    digits: int = 2,
    suffix: str = "",
    signed: bool = False,
) -> str:
    if v is None or isinstance(v, bool) or not math.isfinite(float(v)):
        return "—"
    fmt = f"{{:{'+' if signed else ''}.{digits}f}}"
    return fmt.format(float(v)) + suffix


def _fmt_pctile(block: dict[str, Any] | None, *, digits: int = 2, unit: str = "") -> str:
    if not isinstance(block, dict):
        return "样本不足(0)"
    if not block.get("available"):
        cnt = block.get("sample_count", 0)
        if block.get("reason") == "zero_variance":
            return f"零波动({cnt})"
        return f"样本不足({cnt})"
    pct = _fmt_num(block.get("percentile"), digits=1, suffix="%")
    lo = _fmt_num(block.get("min"), digits=digits, suffix=unit)
    hi = _fmt_num(block.get("max"), digits=digits, suffix=unit)
    return f"{pct}（{lo} ~ {hi}）"


def _fmt_bool_pos(flag: bool | None) -> str:
    if flag is True:
        return "上方"
    if flag is False:
        return "下方"
    return "—"


def _fmt_scissors_trend(tr: dict[str, Any] | None) -> str:
    tr = tr or {}
    direction = tr.get("direction", "")
    streak = tr.get("streak", 0)
    if direction == "rising":
        return f"连续回升 {streak} 个月"
    if direction == "falling":
        return f"连续回落 {streak} 个月"
    if direction == "flat":
        return f"连续持平 {streak} 个月"
    return "样本不足/存在断月"


def render_macro_cycle_markdown(report: dict[str, Any]) -> str:
    """渲染结构化 Markdown 宏观参照卡（区分 `[事实]` 与 `[判断]`）。"""
    as_of = report.get("as_of_date") or "—"
    status = report.get("status") or "unknown"
    generated_at = report.get("generated_at") or "—"
    errors = report.get("errors") or []

    lines = [
        f"# 中美利率与美元周期 · 只读宏观参照卡（截至 {as_of}）",
        "",
        f"> [事实] 整体状态：`{status}` | 取得时间：`{generated_at}` | 回看窗口：`{report.get('lookback_years') or '—'} 年`",
        "> 定位说明：仅作跨资产与中长期宏观背景参照（呼应中美利率错配、DXY 周期位置、M1-M2 剪刀差与 A 股商品/消费传导检验）；**不写业务库、不推送、不构成具体买卖建议或目标价**。",
        "",
    ]

    # 1. DXY
    dxy = report.get("dxy") or {}
    lines.append("## 1. 美元指数（DXY）周期位置 `[事实]`")
    lines.append("")
    if dxy.get("status") != "ok":
        lines.append("- 状态：`缺失`（未能获取有效 DXY 历史日线）")
    else:
        ret = dxy.get("returns_pct") or {}
        ma = dxy.get("ma") or {}
        pcts = dxy.get("percentiles") or {}
        r1y = dxy.get("range_1y") or {}
        lines.extend([
            f"- 来源：`{dxy.get('source')}` | 最新观测日：`{dxy.get('latest_date')}` | 样本：`{dxy.get('sample_count')}` 日（起自 `{dxy.get('history_start')}`）",
            "",
            "| 最新点位 | 日涨跌 | 近20日 | 近60日 | 近120日 | 近250日 | MA20 / MA60 / MA250 |",
            "|---:|---:|---:|---:|---:|---:|---|",
            f"| **{_fmt_num(dxy.get('latest_close'), digits=2)}** "
            f"| {_fmt_num(dxy.get('daily_change_pct'), suffix='%', signed=True)} "
            f"| {_fmt_num(ret.get('20d'), suffix='%', signed=True)} "
            f"| {_fmt_num(ret.get('60d'), suffix='%', signed=True)} "
            f"| {_fmt_num(ret.get('120d'), suffix='%', signed=True)} "
            f"| {_fmt_num(ret.get('250d'), suffix='%', signed=True)} "
            f"| {_fmt_num(ma.get('ma20'), digits=2)}({_fmt_bool_pos(dxy.get('above_ma20'))}) / "
            f"{_fmt_num(ma.get('ma60'), digits=2)}({_fmt_bool_pos(dxy.get('above_ma60'))}) / "
            f"{_fmt_num(ma.get('ma250'), digits=2)}({_fmt_bool_pos(dxy.get('above_ma250'))}) |",
            "",
            "| 历史分位窗口 | 当前分位与区间高低 | 关键高点/低点日期 |",
            "|---|---|---|",
        ])
        for label, key in (("近 3 年", "3y"), ("近 5 年", "5y"), ("近 10 年", "10y")):
            p = pcts.get(key) or {}
            dates_str = (
                f"低 `{p.get('min_date')}` / 高 `{p.get('max_date')}`"
                if p.get("available")
                else "—"
            )
            lines.append(f"| {label} | {_fmt_pctile(p, digits=2)} | {dates_str} |")
        ref_str = " | ".join(
            f"相对 `{int(r['level'])}`：{r['relation']} `{abs(r['diff_points']):.2f}` 点（{r['diff_pct']:+.2f}%）"
            for r in dxy.get("reference_levels") or []
        )
        lines.extend([
            "",
            f"- 近 1 年高点：`{_fmt_num(r1y.get('high'), digits=2)}`（`{r1y.get('high_date') or '—'}`，距今 `{_fmt_num(r1y.get('drawdown_from_1y_high_pct'), suffix='%', signed=True)}`）"
            f"；近 1 年低点：`{_fmt_num(r1y.get('low'), digits=2)}`（`{r1y.get('low_date') or '—'}`，距今 `{_fmt_num(r1y.get('rebound_from_1y_low_pct'), suffix='%', signed=True)}`）",
            f"- 参照带标尺（106 / 108 / 110）：{ref_str}",
        ])
    lines.append("")

    # 2. 中美国债收益率与利差
    rates = report.get("rates") or {}
    lines.append("## 2. 中美国债收益率与利差 `[事实]`")
    lines.append("")
    cn = rates.get("cn") or {}
    us = rates.get("us") or {}
    sp10 = rates.get("spread_10y_cn_minus_us") or {}
    sp2 = rates.get("spread_2y_cn_minus_us") or {}
    if rates.get("status") == "missing":
        lines.append("- 状态：`缺失`（未能获取中美国债收益率曲线）")
    else:
        lines.extend([
            "| 曲线 | 最新观测日 | 2Y | 5Y | 10Y | 30Y | 10Y-2Y | 10Y 近20/60/120/250日变动 | 10Y 5年分位 |",
            "|---|---|---:|---:|---:|---:|---:|---|---|",
        ])
        for curve in (cn, us):
            if curve.get("status") != "ok":
                lines.append(f"| {curve.get('label') or '—'} | 缺失 | — | — | — | — | — | — | — |")
                continue
            ch = curve.get("y10_changes_bp") or {}
            chg_str = " / ".join(
                _fmt_num(ch.get(f"{w}d"), digits=1, suffix="bp", signed=True)
                for w in (20, 60, 120, 250)
            )
            lines.append(
                f"| {curve.get('label')} (`{curve.get('source')}`) | `{curve.get('latest_date')}` "
                f"| {_fmt_num(curve.get('y2_pct'), digits=2, suffix='%')} "
                f"| {_fmt_num(curve.get('y5_pct'), digits=2, suffix='%')} "
                f"| **{_fmt_num(curve.get('y10_pct'), digits=2, suffix='%')}** "
                f"| {_fmt_num(curve.get('y30_pct'), digits=2, suffix='%')} "
                f"| {_fmt_num(curve.get('term_spread_10y_2y_bp'), digits=1, suffix='bp', signed=True)} "
                f"| {chg_str} "
                f"| {_fmt_pctile((curve.get('y10_percentiles') or {}).get('5y'), digits=2, unit='%')} |"
            )
        lines.append("")
        if sp10.get("status") == "ok":
            sch = sp10.get("changes_bp") or {}
            sp_chg = " / ".join(
                _fmt_num(sch.get(f"{w}d"), digits=1, suffix="bp", signed=True)
                for w in (20, 60, 120, 250)
            )
            lines.append(
                f"- **中美 10Y 同日利差（CN10Y - US10Y）**：`{_fmt_num(sp10.get('spread_bp'), digits=1, suffix='bp', signed=True)}`"
                f"（共同有效日 `{sp10.get('latest_common_date')}`：中 `{_fmt_num(sp10.get('cn_10y_on_common_date'), digits=2, suffix='%')}` vs 美 `{_fmt_num(sp10.get('us_10y_on_common_date'), digits=2, suffix='%')}`）"
                f"；近 20/60/120/250 共同日变动：`{sp_chg}`"
            )
            lines.append(
                f"- **10Y 利差历史分位**：近 3 年 `{_fmt_pctile((sp10.get('percentiles') or {}).get('3y'), digits=1, unit='bp')}`"
                f" | 近 5 年 `{_fmt_pctile((sp10.get('percentiles') or {}).get('5y'), digits=1, unit='bp')}`"
            )
            if sp2.get("spread_bp") is not None:
                lines.append(
                    f"- **中美 2Y 同日利差（CN2Y - US2Y）**：`{_fmt_num(sp2.get('spread_bp'), digits=1, suffix='bp', signed=True)}`（共同日 `{sp2.get('latest_common_date')}`）"
                )
            if sp10.get("date_mismatch_note"):
                lines.append(f"- 注：{sp10['date_mismatch_note']}")
        else:
            lines.append("- 中美同日利差：`缺失`（缺少中/美共同有效观测日）")
    lines.append("")

    # 3. 中国货币剪刀差与通胀
    cm = report.get("china_macro") or {}
    ms = cm.get("money_supply") or {}
    cpi = cm.get("cpi") or {}
    ppi = cm.get("ppi") or {}
    lines.append("## 3. 中国货币剪刀差与通胀温度计 `[事实]`")
    lines.append("")
    if cm.get("historical_truncation_note"):
        lines.append(f"> 说明：{cm['historical_truncation_note']}")
        lines.append("")
    if ms.get("status") == "ok":
        dir_zh = _fmt_scissors_trend(ms.get("scissors_trend"))
        lines.extend([
            f"- 货币来源：`{ms.get('source')}` | 最新统计月：`{ms.get('latest_month')}`（月度滞后约 1 个月）",
            f"- M2 余额：`{_fmt_num(ms.get('m2_trillion_cny'), digits=2, suffix=' 万亿')}`（同比 `{_fmt_num(ms.get('m2_yoy_pct'), suffix='%', signed=True)}`）"
            f" | M1 余额：`{_fmt_num(ms.get('m1_trillion_cny'), digits=2, suffix=' 万亿')}`（同比 `{_fmt_num(ms.get('m1_yoy_pct'), suffix='%', signed=True)}`）",
            f"- **M1 - M2 剪刀差**：`{_fmt_num(ms.get('m1_minus_m2_pp'), suffix='pp', signed=True)}`"
            f"（1M/3M/12M 变动：`{_fmt_num(ms.get('scissors_change_1m_pp'), suffix='pp', signed=True)}` / "
            f"`{_fmt_num(ms.get('scissors_change_3m_pp'), suffix='pp', signed=True)}` / "
            f"`{_fmt_num(ms.get('scissors_change_12m_pp'), suffix='pp', signed=True)}`，{dir_zh}）",
            f"- 剪刀差历史分位：近 3 年 `{_fmt_pctile((ms.get('percentiles') or {}).get('3y'), digits=2, unit='pp')}`"
            f" | 近 5 年 `{_fmt_pctile((ms.get('percentiles') or {}).get('5y'), digits=2, unit='pp')}`",
            "",
            "| 近 6 个月 | M1 同比 | M2 同比 | M1 - M2 剪刀差 |",
            "|---|---:|---:|---:|",
        ])
        for row in ms.get("recent_6m") or []:
            lines.append(
                f"| `{row['month']}` | {_fmt_num(row['m1_yoy'], suffix='%', signed=True)} "
                f"| {_fmt_num(row['m2_yoy'], suffix='%', signed=True)} "
                f"| {_fmt_num(row['m1_minus_m2_pp'], suffix='pp', signed=True)} |"
            )
    else:
        lines.append("- M1 / M2 货币供应量：`缺失`")
    lines.append("")

    cpi_str = (
        f"`{_fmt_num(cpi.get('cpi_yoy_pct'), suffix='%', signed=True)}`（`{cpi.get('latest_month')}`，环比 `{_fmt_num(cpi.get('cpi_mom_pct'), suffix='%', signed=True)}`，来源 `{cpi.get('source')}`）"
        if cpi.get("status") == "ok"
        else "`缺失`"
    )
    ppi_str = (
        f"`{_fmt_num(ppi.get('ppi_yoy_pct'), suffix='%', signed=True)}`（`{ppi.get('latest_month')}`，生产资料 `{_fmt_num(ppi.get('ppi_mp_yoy_pct'), suffix='%', signed=True)}` / 生活资料 `{_fmt_num(ppi.get('ppi_cg_yoy_pct'), suffix='%', signed=True)}`，来源 `{ppi.get('source')}`）"
        if ppi.get("status") == "ok"
        else "`缺失`"
    )
    cp_sp = cm.get("cpi_minus_ppi") or {}
    lines.append(f"- CPI 同比：{cpi_str}")
    lines.append(f"- PPI 同比：{ppi_str}")
    if cp_sp.get("spread_pp") is not None:
        lines.append(
            f"- CPI - PPI 剪刀差（`{cp_sp.get('month')}`）：`{_fmt_num(cp_sp.get('spread_pp'), suffix='pp', signed=True)}`"
        )
    lines.append("")

    # 4. 全球非美商品对照
    comm = report.get("commodities") or {}
    lines.append("## 4. 全球非美商品对照（黄金 · 铜 · 原油）`[事实]`")
    lines.append("")
    lines.extend([
        "| 品种 | 观测日 | 最新收盘 | 日涨跌 | 近20日 | 近60日 | 近120日 | 近250日 | 5年分位 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---|",
    ])
    for it in comm.get("items") or []:
        if it.get("status") != "ok":
            lines.append(f"| {it.get('name')} | 缺失 | — | — | — | — | — | — | — |")
            continue
        r = it.get("returns_pct") or {}
        lines.append(
            f"| {it['name']} (`{it['symbol']}`) | `{it['latest_date']}` "
            f"| {_fmt_num(it.get('latest_close'), digits=2)} {it.get('unit')} "
            f"| {_fmt_num(it.get('daily_change_pct'), suffix='%', signed=True)} "
            f"| {_fmt_num(r.get('20d'), suffix='%', signed=True)} "
            f"| {_fmt_num(r.get('60d'), suffix='%', signed=True)} "
            f"| {_fmt_num(r.get('120d'), suffix='%', signed=True)} "
            f"| {_fmt_num(r.get('250d'), suffix='%', signed=True)} "
            f"| {_fmt_pctile((it.get('percentiles') or {}).get('5y'), digits=2)} |"
        )
    lines.append("")

    # 5. A股传导分组对照
    ash = report.get("ashare_transmission") or {}
    lines.append("## 5. A 股内部传导对照（本地申万 L1）`[事实]`")
    lines.append("")
    if ash.get("status") == "skipped":
        lines.append(f"- 状态：`skipped`（{ash.get('reason') or '已跳过本地 A 股传导对照'}）")
    elif ash.get("status") == "missing":
        lines.append("- 状态：`缺失`（未加载本地 `sector_crowding_daily` 或库内无对应日期快照）")
    else:
        lines.append(
            f"- 来源：`{ash.get('source')}` | 快照区间：`{ash.get('first_date')}` ~ `{ash.get('latest_date')}`（共 `{ash.get('snapshot_count')}` 个快照日）"
        )
        if ash.get("stale_sectors"):
            lines.append(f"- 滞后剔除（未对齐最新快照日）：{', '.join(ash['stale_sectors'])}")
        lines.extend([
            "",
            "| 传导分组 | 有效行业数 | 近20日等权 | 近60日等权 | 近120日等权 | 近250日等权 | 组内成交占比合计 |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ])
        for grp in ash.get("groups") or []:
            ar = grp.get("avg_returns_pct") or {}
            lines.append(
                f"| {grp['name']} | {grp['valid_count']}/{grp['total_count']} "
                f"| {_fmt_num(ar.get('20d'), suffix='%', signed=True)} "
                f"| {_fmt_num(ar.get('60d'), suffix='%', signed=True)} "
                f"| {_fmt_num(ar.get('120d'), suffix='%', signed=True)} "
                f"| {_fmt_num(ar.get('250d'), suffix='%', signed=True)} "
                f"| {_fmt_num(grp.get('total_share_pct'), suffix='%')} |"
            )

        rel = ash.get("relative_spreads_pp") or {}
        lines.extend([
            "",
            "| 风格/传导相对强弱（组均差） | 近20日 | 近60日 | 近120日 | 近250日 |",
            "|---|---:|---:|---:|---:|",
        ])
        for label, key in (
            ("商品资源 − 内需消费", "resources_minus_consumption"),
            ("商品资源 − 顺周期/地产链", "resources_minus_pro_cyclical"),
            ("红利防御 − 利率敏感科技", "dividend_minus_tech"),
        ):
            sp = rel.get(key) or {}
            lines.append(
                f"| {label} | {_fmt_num(sp.get('20d'), suffix='pp', signed=True)} "
                f"| {_fmt_num(sp.get('60d'), suffix='pp', signed=True)} "
                f"| {_fmt_num(sp.get('120d'), suffix='pp', signed=True)} "
                f"| {_fmt_num(sp.get('250d'), suffix='pp', signed=True)} |"
            )

        lines.extend([
            "",
            "<details><summary>展开申万 L1 分行业明细</summary>",
            "",
            "| 分组 | 申万一级行业 | 最新日 | 近20日 | 近60日 | 近120日 | 近250日 | 成交占比(较60日均) |",
            "|---|---|---|---:|---:|---:|---:|---:|",
        ])
        for grp in ash.get("groups") or []:
            for m in grp.get("members") or []:
                if m.get("status") != "ok":
                    st_lbl = f"滞后({m.get('latest_date')})" if m.get("status") == "stale" else "缺失"
                    lines.append(f"| {grp['key']} | {m['name']} `{m['code']}` | {st_lbl} | — | — | — | — | — |")
                    continue
                mr = m.get("returns_pct") or {}
                sh = _fmt_num(m.get("share_pct"), suffix="%")
                sd = _fmt_num(m.get("share_vs_ma60_pp"), suffix="pp", signed=True)
                lines.append(
                    f"| {grp['key']} | {m['name']} `{m['code']}` | `{m['latest_date']}` "
                    f"| {_fmt_num(mr.get('20d'), suffix='%', signed=True)} "
                    f"| {_fmt_num(mr.get('60d'), suffix='%', signed=True)} "
                    f"| {_fmt_num(mr.get('120d'), suffix='%', signed=True)} "
                    f"| {_fmt_num(mr.get('250d'), suffix='%', signed=True)} "
                    f"| {sh} ({sd}) |"
                )
        lines.extend(["", "</details>"])
    lines.append("")

    # 6. 观察要点 [判断]
    lines.append("## 6. 宏观状态观察要点 `[判断·规则派生]`")
    lines.append("")
    obs = report.get("observations") or []
    if not obs:
        lines.append("- 有效宏观事实不足，暂不生成派生观察要点。")
    else:
        for item in obs:
            lines.append(f"- **{item['label']} {item['tag']}**：{item['text']}")
    lines.append("")

    # 缺口与审计
    if errors:
        lines.append("## 7. 采集缺口与降级审计 `[事实]`")
        lines.append("")
        for err in errors:
            lines.append(f"- `{err.get('panel')}`: {err.get('error')}")
        lines.append("")

    lines.extend([
        "## 口径说明",
        "- 历史分位均采用「截至观测日窗口内 `<= 当前值` 样本占比」；样本不足返回 `样本不足`，零波动序列返回 `零波动`，不强算不补零。",
        "- 中美 10Y/2Y 利差严格按中、美双方同日均有有效报价的日期交集计算；一方休市日不借用前日数值凑同日。",
        "- 本卡片严格只读，不写入业务表、关注池或交易计划；所有 `[判断]` 仅为宏观状态描述，不构成买卖依据。",
    ])
    return "\n".join(lines) + "\n"


def _svg_line_chart(
    points: list[dict[str, Any]],
    *,
    stroke: str = "#2563eb",
    ref_lines: list[tuple[float, str]] | None = None,
    width: int = 560,
    height: int = 160,
) -> str:
    """生成轻量内联 SVG 走势图（无外部脚本依赖）。"""
    valid = [
        (str(p.get("date") or ""), float(p["value"]))
        for p in (points or [])
        if p.get("value") is not None and math.isfinite(float(p["value"]))
    ]
    if len(valid) < 2:
        return '<div class="empty-chart">暂无足够序列绘制趋势图</div>'

    vals = [v for _d, v in valid]
    vals_for_scale = vals + [lv for lv, _lbl in ref_lines] if ref_lines else vals
    vmin, vmax = min(vals_for_scale), max(vals_for_scale)
    span = vmax - vmin
    if span <= 1e-9:
        vmin -= 1.0
        vmax += 1.0
        span = 2.0
    pad_l, pad_r, pad_t, pad_b = 58, 16, 14, 24
    inner_w = width - pad_l - pad_r
    inner_h = height - pad_t - pad_b

    def _xy(idx: int, val: float) -> tuple[float, float]:
        x = pad_l + inner_w * (idx / (len(valid) - 1))
        y = pad_t + inner_h * (1.0 - (val - vmin) / span)
        return round(x, 2), round(y, 2)

    poly = " ".join(f"{x},{y}" for x, y in (_xy(i, v) for i, (_d, v) in enumerate(valid)))
    last_x, last_y = _xy(len(valid) - 1, valid[-1][1])

    ref_svg = []
    for lv, lbl in (ref_lines or []):
        _rx, ry = _xy(0, lv)
        ref_svg.append(
            f'<line x1="{pad_l}" y1="{ry}" x2="{width - pad_r}" y2="{ry}" '
            f'stroke="#f59e0b" stroke-dasharray="4 3" stroke-width="1" opacity="0.75" />'
            f'<text x="{width - pad_r - 2}" y="{ry - 3}" text-anchor="end" '
            f'font-size="10" fill="#b45309">{escape(lbl)}</text>'
        )

    return (
        f'<svg viewBox="0 0 {width} {height}" class="spark-svg" role="img">'
        f'<line x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{height - pad_b}" stroke="#cbd5e1" stroke-width="1"/>'
        f'<line x1="{pad_l}" y1="{height - pad_b}" x2="{width - pad_r}" y2="{height - pad_b}" stroke="#cbd5e1" stroke-width="1"/>'
        f'<text x="{pad_l - 6}" y="{pad_t + 8}" text-anchor="end" font-size="10" fill="#64748b">{vmax:.2f}</text>'
        f'<text x="{pad_l - 6}" y="{height - pad_b}" text-anchor="end" font-size="10" fill="#64748b">{vmin:.2f}</text>'
        f'<text x="{pad_l}" y="{height - 6}" font-size="10" fill="#64748b">{escape(valid[0][0])}</text>'
        f'<text x="{width - pad_r}" y="{height - 6}" text-anchor="end" font-size="10" fill="#64748b">{escape(valid[-1][0])}</text>'
        + "".join(ref_svg)
        + f'<polyline fill="none" stroke="{stroke}" stroke-width="2" points="{poly}"/>'
        + f'<circle cx="{last_x}" cy="{last_y}" r="3.5" fill="{stroke}"/>'
        + "</svg>"
    )


def _pctile_bar_html(block: dict[str, Any] | None) -> str:
    if not isinstance(block, dict) or not block.get("available"):
        if isinstance(block, dict) and block.get("reason") == "zero_variance":
            return f'<span class="muted">零波动({block.get("sample_count", 0)})</span>'
        return '<span class="muted">样本不足</span>'
    pct = block.get("percentile")
    if pct is None or not math.isfinite(float(pct)):
        return '<span class="muted">样本不足</span>'
    clamped = max(0.0, min(100.0, float(pct)))
    return (
        f'<div class="pbar"><div class="pbar-fill" style="width:{clamped:.1f}%"></div></div>'
        f'<span class="pbar-num">{clamped:.1f}%</span>'
    )


def _tone_cls(v: float | None) -> str:
    if v is None or not math.isfinite(float(v)):
        return ""
    if v > 0:
        return "pos"
    if v < 0:
        return "neg"
    return ""


def render_macro_cycle_html(report: dict[str, Any]) -> str:
    """渲染独立离线可读 HTML 宏观参照卡（零外链依赖，支持窄屏）。"""
    as_of = escape(str(report.get("as_of_date") or "—"))
    status = escape(str(report.get("status") or "unknown"))
    generated = escape(str(report.get("generated_at") or "—"))

    dxy = report.get("dxy") or {}
    rates = report.get("rates") or {}
    cn = rates.get("cn") or {}
    us = rates.get("us") or {}
    sp10 = rates.get("spread_10y_cn_minus_us") or {}
    cm = report.get("china_macro") or {}
    ms = cm.get("money_supply") or {}
    cpi = cm.get("cpi") or {}
    ppi = cm.get("ppi") or {}
    comm = report.get("commodities") or {}
    ash = report.get("ashare_transmission") or {}

    dxy_val = _fmt_num(dxy.get("latest_close"), digits=2) if dxy.get("status") == "ok" else "缺失"
    dxy_p5 = (dxy.get("percentiles") or {}).get("5y")
    us10_val = _fmt_num(us.get("y10_pct"), digits=2, suffix="%") if us.get("status") == "ok" else "缺失"
    cn10_val = _fmt_num(cn.get("y10_pct"), digits=2, suffix="%") if cn.get("status") == "ok" else "缺失"
    sp10_val = _fmt_num(sp10.get("spread_bp"), digits=1, suffix="bp", signed=True) if sp10.get("status") == "ok" else "缺失"
    sp10_p5 = (sp10.get("percentiles") or {}).get("5y")
    sc_val = _fmt_num(ms.get("m1_minus_m2_pp"), digits=2, suffix="pp", signed=True) if ms.get("status") == "ok" else "缺失"
    sc_p5 = (ms.get("percentiles") or {}).get("5y")

    dxy_svg = _svg_line_chart(
        dxy.get("sparkline_3y") or [],
        stroke="#0f766e",
        ref_lines=[(106.0, "106"), (108.0, "108"), (110.0, "110")],
    )
    spread_svg = _svg_line_chart(
        sp10.get("sparkline_3y") or [],
        stroke="#dc2626",
        ref_lines=[(0.0, "0bp")],
    )

    comm_rows = []
    for it in comm.get("items") or []:
        if it.get("status") != "ok":
            comm_rows.append(
                f"<tr><td>{escape(str(it.get('name')))}</td><td colspan='7' class='muted'>缺失</td></tr>"
            )
            continue
        r = it.get("returns_pct") or {}
        p5 = (it.get("percentiles") or {}).get("5y")
        comm_rows.append(
            f"<tr><td>{escape(it['name'])} <code>{escape(it['symbol'])}</code></td>"
            f"<td>{escape(str(it['latest_date']))}</td>"
            f"<td class='num'>{escape(_fmt_num(it.get('latest_close'), digits=2))} {escape(it['unit'])}</td>"
            f"<td class='num {_tone_cls(r.get('20d'))}'>{escape(_fmt_num(r.get('20d'), suffix='%', signed=True))}</td>"
            f"<td class='num {_tone_cls(r.get('60d'))}'>{escape(_fmt_num(r.get('60d'), suffix='%', signed=True))}</td>"
            f"<td class='num {_tone_cls(r.get('120d'))}'>{escape(_fmt_num(r.get('120d'), suffix='%', signed=True))}</td>"
            f"<td class='num {_tone_cls(r.get('250d'))}'>{escape(_fmt_num(r.get('250d'), suffix='%', signed=True))}</td>"
            f"<td>{_pctile_bar_html(p5)}</td></tr>"
        )

    ash_status = ash.get("status")
    if ash_status == "skipped":
        ash_body_html = (
            f"<p class='muted'>已跳过：{escape(str(ash.get('reason') or '--no-local-db'))}</p>"
        )
    elif ash_status == "missing":
        ash_body_html = "<p class='muted'>缺失：未加载本地 <code>sector_crowding_daily</code> 或库内无对应日期快照。</p>"
    else:
        ash_rows = []
        for grp in ash.get("groups") or []:
            ar = grp.get("avg_returns_pct") or {}
            ash_rows.append(
                f"<tr><td><strong>{escape(grp['name'])}</strong></td>"
                f"<td class='num'>{grp['valid_count']}/{grp['total_count']}</td>"
                f"<td class='num {_tone_cls(ar.get('20d'))}'>{escape(_fmt_num(ar.get('20d'), suffix='%', signed=True))}</td>"
                f"<td class='num {_tone_cls(ar.get('60d'))}'>{escape(_fmt_num(ar.get('60d'), suffix='%', signed=True))}</td>"
                f"<td class='num {_tone_cls(ar.get('120d'))}'>{escape(_fmt_num(ar.get('120d'), suffix='%', signed=True))}</td>"
                f"<td class='num {_tone_cls(ar.get('250d'))}'>{escape(_fmt_num(ar.get('250d'), suffix='%', signed=True))}</td>"
                f"<td class='num'>{escape(_fmt_num(grp.get('total_share_pct'), suffix='%'))}</td></tr>"
            )
        rel_rows = []
        rel = ash.get("relative_spreads_pp") or {}
        for lbl, key in (
            ("商品资源 − 内需消费", "resources_minus_consumption"),
            ("商品资源 − 顺周期/地产链", "resources_minus_pro_cyclical"),
            ("红利防御 − 利率敏感科技", "dividend_minus_tech"),
        ):
            sp = rel.get(key) or {}
            rel_rows.append(
                f"<tr><td>{escape(lbl)}</td>"
                + "".join(
                    f"<td class='num {_tone_cls(sp.get(f'{w}d'))}'>{escape(_fmt_num(sp.get(f'{w}d'), suffix='pp', signed=True))}</td>"
                    for w in (20, 60, 120, 250)
                )
                + "</tr>"
            )
        stale_note_html = (
            f"<p class='note'>滞后剔除（未对齐最新快照日）：{escape(', '.join(ash['stale_sectors']))}</p>"
            if ash.get("stale_sectors")
            else ""
        )
        ash_body_html = (
            stale_note_html
            + '<div class="tbl-wrap"><table>'
            '<thead><tr><th>传导分组</th><th class="num">有效行业</th><th class="num">20日等权</th>'
            '<th class="num">60日等权</th><th class="num">120日等权</th><th class="num">250日等权</th>'
            '<th class="num">成交占比合计</th></tr></thead>'
            f'<tbody>{"".join(ash_rows)}</tbody></table></div>'
            '<div class="tbl-wrap" style="margin-top:10px;"><table>'
            '<thead><tr><th>传导相对强弱（组均差）</th><th class="num">20日</th><th class="num">60日</th>'
            '<th class="num">120日</th><th class="num">250日</th></tr></thead>'
            f'<tbody>{"".join(rel_rows)}</tbody></table></div>'
        )

    m6_rows = []
    for row in (ms.get("recent_6m") or []):
        m6_rows.append(
            f"<tr><td><code>{escape(str(row['month']))}</code></td>"
            f"<td class='num'>{escape(_fmt_num(row.get('m1_yoy'), suffix='%', signed=True))}</td>"
            f"<td class='num'>{escape(_fmt_num(row.get('m2_yoy'), suffix='%', signed=True))}</td>"
            f"<td class='num {_tone_cls(row.get('m1_minus_m2_pp'))}'>{escape(_fmt_num(row.get('m1_minus_m2_pp'), suffix='pp', signed=True))}</td></tr>"
        )

    obs_html = "".join(
        f"<li><span class='badge badge-judge'>{escape(it['label'])}</span> "
        f"<strong>{escape(it['tag'])}</strong>：{escape(it['text'])}</li>"
        for it in (report.get("observations") or [])
    ) or "<li class='muted'>有效事实不足，暂不生成规则派生观察。</li>"

    err_html = ""
    if report.get("errors"):
        items = "".join(
            f"<li><code>{escape(str(e.get('panel')))}</code>: {escape(str(e.get('error')))}</li>"
            for e in report["errors"]
        )
        err_html = f"<section class='card warn'><h2>采集缺口与降级审计</h2><ul>{items}</ul></section>"

    mismatch_html = (
        f"<p class='note'>{escape(sp10['date_mismatch_note'])}</p>"
        if sp10.get("date_mismatch_note")
        else ""
    )
    hist_note_html = (
        f"<p class='note'>{escape(cm['historical_truncation_note'])}</p>"
        if cm.get("historical_truncation_note")
        else ""
    )

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>中美利率与美元周期参照卡 · {as_of}</title>
<style>
  :root {{ --bg:#f8fafc; --card:#ffffff; --ink:#0f172a; --muted:#64748b; --line:#e2e8f0; --pos:#dc2626; --neg:#16a34a; --accent:#0f766e; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:20px 14px 40px; font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif; background:var(--bg); color:var(--ink); line-height:1.55; }}
  .wrap {{ max-width:1080px; margin:0 auto; }}
  header {{ margin-bottom:16px; }}
  h1 {{ margin:0 0 6px; font-size:22px; }}
  h2 {{ margin:0 0 10px; font-size:16px; display:flex; align-items:center; gap:8px; }}
  .meta {{ color:var(--muted); font-size:12px; }}
  .badge {{ display:inline-block; padding:1px 7px; border-radius:999px; font-size:11px; font-weight:600; }}
  .badge-fact {{ background:#dbeafe; color:#1d4ed8; }}
  .badge-judge {{ background:#fef3c7; color:#b45309; }}
  .kpi-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(210px,1fr)); gap:12px; margin-bottom:16px; }}
  .kpi {{ background:var(--card); border:1px solid var(--line); border-radius:10px; padding:12px 14px; }}
  .kpi-label {{ font-size:12px; color:var(--muted); }}
  .kpi-val {{ font-size:22px; font-weight:700; margin:4px 0; }}
  .kpi-sub {{ font-size:12px; color:var(--muted); }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:10px; padding:14px 16px; margin-bottom:14px; }}
  .card.warn {{ border-color:#fcd34d; background:#fffbeb; }}
  .chart-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(300px,1fr)); gap:14px; margin-bottom:14px; }}
  .spark-svg {{ width:100%; height:auto; display:block; }}
  .empty-chart {{ padding:24px; text-align:center; color:var(--muted); background:#f1f5f9; border-radius:8px; font-size:13px; }}
  .tbl-wrap {{ overflow-x:auto; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th,td {{ padding:7px 8px; border-bottom:1px solid var(--line); text-align:left; white-space:nowrap; }}
  th {{ background:#f1f5f9; font-weight:600; color:#334155; }}
  .num {{ text-align:right; font-variant-numeric:tabular-nums; }}
  .pos {{ color:var(--pos); font-weight:600; }}
  .neg {{ color:var(--neg); font-weight:600; }}
  .muted {{ color:var(--muted); }}
  .note {{ font-size:12px; color:#92400e; background:#fef3c7; padding:6px 10px; border-radius:6px; margin:8px 0 0; }}
  .pbar {{ display:inline-block; width:72px; height:8px; background:#e2e8f0; border-radius:999px; overflow:hidden; vertical-align:middle; margin-right:6px; }}
  .pbar-fill {{ height:100%; background:var(--accent); }}
  .pbar-num {{ font-size:12px; font-variant-numeric:tabular-nums; }}
  ul {{ margin:6px 0 0 18px; padding:0; }}
  li {{ margin-bottom:6px; font-size:13px; }}
  footer {{ font-size:12px; color:var(--muted); margin-top:16px; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>中美利率与美元周期 · 只读宏观参照卡</h1>
    <div class="meta">观察截止日：<code>{as_of}</code> · 状态：<code>{status}</code> · 取得时间：<code>{generated}</code> · 不写业务库、不构成买卖建议</div>
  </header>

  <section class="kpi-grid">
    <div class="kpi">
      <div class="kpi-label"><span class="badge badge-fact">[事实]</span> 美元指数 DXY（{escape(str(dxy.get('latest_date') or '—'))}）</div>
      <div class="kpi-val">{escape(dxy_val)}</div>
      <div class="kpi-sub">5年分位：{_pctile_bar_html(dxy_p5)}</div>
    </div>
    <div class="kpi">
      <div class="kpi-label"><span class="badge badge-fact">[事实]</span> 美债 10Y / 中债 10Y</div>
      <div class="kpi-val">{escape(us10_val)} / {escape(cn10_val)}</div>
      <div class="kpi-sub">美 <code>{escape(str(us.get('latest_date') or '—'))}</code> · 中 <code>{escape(str(cn.get('latest_date') or '—'))}</code></div>
    </div>
    <div class="kpi">
      <div class="kpi-label"><span class="badge badge-fact">[事实]</span> 中美 10Y 同日利差（CN-US）</div>
      <div class="kpi-val">{escape(sp10_val)}</div>
      <div class="kpi-sub">5年分位：{_pctile_bar_html(sp10_p5)}</div>
    </div>
    <div class="kpi">
      <div class="kpi-label"><span class="badge badge-fact">[事实]</span> 中国 M1-M2 剪刀差（{escape(str(ms.get('latest_month') or '—'))}）</div>
      <div class="kpi-val">{escape(sc_val)}</div>
      <div class="kpi-sub">5年分位：{_pctile_bar_html(sc_p5)}</div>
    </div>
  </section>

  <section class="chart-grid">
    <div class="card">
      <h2><span class="badge badge-fact">[事实]</span> DXY 近 3 年走势（虚线 106/108/110）</h2>
      {dxy_svg}
    </div>
    <div class="card">
      <h2><span class="badge badge-fact">[事实]</span> 中美 10Y 同日利差近 3 年（bp）</h2>
      {spread_svg}
      {mismatch_html}
    </div>
  </section>

  <section class="card">
    <h2><span class="badge badge-fact">[事实]</span> 中国货币与通胀温度计</h2>
    {hist_note_html}
    <div class="meta">M2 余额：{escape(_fmt_num(ms.get('m2_trillion_cny'), suffix=' 万亿'))} · CPI 同比：{escape(_fmt_num(cpi.get('cpi_yoy_pct'), suffix='%', signed=True))}（{escape(str(cpi.get('latest_month') or '—'))}） · PPI 同比：{escape(_fmt_num(ppi.get('ppi_yoy_pct'), suffix='%', signed=True))}（{escape(str(ppi.get('latest_month') or '—'))}）</div>
    <div class="tbl-wrap" style="margin-top:8px;">
      <table>
        <thead><tr><th>月份</th><th class="num">M1 同比</th><th class="num">M2 同比</th><th class="num">M1 - M2 剪刀差</th></tr></thead>
        <tbody>{''.join(m6_rows) or "<tr><td colspan='4' class='muted'>缺失</td></tr>"}</tbody>
      </table>
    </div>
  </section>

  <section class="card">
    <h2><span class="badge badge-fact">[事实]</span> 全球非美商品对照（黄金 · 铜 · 原油）</h2>
    <div class="tbl-wrap">
      <table>
        <thead><tr><th>品种</th><th>观测日</th><th class="num">最新收盘</th><th class="num">20日</th><th class="num">60日</th><th class="num">120日</th><th class="num">250日</th><th>5年分位</th></tr></thead>
        <tbody>{''.join(comm_rows)}</tbody>
      </table>
    </div>
  </section>

  <section class="card">
    <h2><span class="badge badge-fact">[事实]</span> A 股内部传导对照（本地申万 L1 · 截至 {escape(str(ash.get('latest_date') or '—'))}）</h2>
    {ash_body_html}
  </section>

  <section class="card">
    <h2><span class="badge badge-judge">[判断]</span> 宏观状态观察要点（规则派生）</h2>
    <ul>{obs_html}</ul>
  </section>

  {err_html}

  <footer>
    口径声明：本卡片全部外部与本地事实独立失败隔离，缺失不补零、不跨缺口推断；中美利差仅取共同有效交易日；所有 [判断] 仅为背景状态描述，不构成买卖建议或仓位指令。
  </footer>
</div>
</body>
</html>
"""
