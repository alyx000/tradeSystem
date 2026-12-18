"""形态篇观察清单 Markdown 渲染。"""
from __future__ import annotations

from pathlib import Path

from services.pattern_scan import constants as C
from services.string_yang.renderer import mainline_status_label
from utils.pattern import MA_ALIGNMENT_WINDOWS, VOLUME_MA_WINDOWS

_REDLINE = ("> 盘后只读观察清单 · 全部为 [判断] · "
            "不构成买卖建议、不含价位、不预测点位、不写交易计划层、不入关注池。")

_SOURCE = ("> 口径出处：老师《形态篇（第一节技术课程）》（teacher_notes#444，认知 cog_3b32e660）。"
           "形态成立只说明「资金进场且空间未透支」，不等于应当买入；是否参与由用户判断。")

_GAP_REASONS = (("bar_missing", "缺日线"), ("qfq_failed", "前复权失败"),
                ("stale_last_bar", "末根行情过期"), ("insufficient_history", "历史样本不足"))


def render_dingtalk(result: dict) -> str:
    """钉钉只列已判定样本的结果和主要缺口，沿用扫描的成交额顺序。"""
    lines = [f"**形态篇 · {result['date']} [判断]**"]
    if result["status"] == "source_failed":
        errors = result.get("source_errors") or []
        reason = {
            "sw_map": "行业数据缺失",
            "mainline_coverage_empty": "主线范围无法核实",
            "stock_daily_range_or_adj_factor_or_stale": "行情或复权数据不可用",
        }.get(errors[-1] if errors else None, "主线数据不可用")
        return "  \n".join([*lines, f"{reason}，未完成扫描"])

    candidates = result["candidates"]
    evaluated, total = result["evaluated_count"], result["universe_count"]
    outcome = f"{len(candidates)} 只命中" if evaluated else "命中数待核"
    lines.append(f"已判定 {evaluated}/{total} 只，{outcome}")
    missing = result["unevaluated_count"]
    if missing:
        rejects = result["rejects"]
        count, label = max((rejects.get(key, 0), label) for key, label in _GAP_REASONS)
        if count == missing:
            lines.append(f"{missing} 只因{label}未判定")
        else:
            detail = f"，其中 {count} 只{label}" if count else ""
            lines.append(f"{missing} 只未判定{detail}")
    if result.get("missing_concepts"):
        lines.append("概念成分不全，仅统计已知范围")
    mainline = result.get("mainline") or {}
    if mainline.get("status") == "llm_fallback":
        lines.append("主线改按成交额集中度选取")
    elif mainline.get("source_errors"):
        lines.append("主线数据不全")
    if result.get("main_sector_degraded"):
        lines.append("主线沿用最近一日数据")
    if result.get("mainline_limited"):
        lines.append("仅扫描指定范围")

    preview = candidates[:5]
    if len(preview) > 1:
        lines.append("按成交额从高到低")
    lines.extend(f"{c['name']} {c['code']}" for c in preview)
    if len(candidates) > len(preview):
        lines.append(f"另 {len(candidates) - len(preview)} 只见本地报告")
    return "  \n".join(lines)


def _fmt_pct(v) -> str:
    return f"{float(v):+.2f}%" if v is not None else "-"


def _fmt_yi(v) -> str:
    """成交额 → 亿元。

    Tushare `daily.amount` 单位是**千元**（不是元），故 1 亿元 = 1e5。
    与 `ma_breakout/renderer.py` 同一换算。写成 /1e8 会小 1000 倍——
    2026-07-24 真跑实测：全志科技 amount=5000999.24（千元）=50.01 亿，
    误算成 0.05 亿，由 `test_amount_unit_is_thousand_yuan` 锁死。
    """
    return f"{float(v) / 1e5:.2f}亿" if v is not None else "-"


def _fmt_num(v, digits: int = 3) -> str:
    return f"{float(v):.{digits}f}" if v is not None else "-"


def _ma_cell(values: dict) -> str:
    """均线值按窗口顺序拼成一列，避免每根均线单开一列把表撑爆。"""
    parts = []
    for n in MA_ALIGNMENT_WINDOWS:
        v = (values or {}).get(f"ma{n}")
        parts.append(f"{n}:{_fmt_num(v, 2)}" if v is not None else f"{n}:·")
    return " ".join(parts)


def _rhythm_cell(c: dict) -> str:
    yang = f"{c.get('yang_above_count', '-')}/{c.get('yang_total', '-')}"
    yin = f"{c.get('yin_shrink_count', '-')}/{c.get('yin_total', '-')}"
    return f"{c.get('rhythm_groups', '-')}组 阳{yang} 阴{yin}"


def render_daily(result: dict) -> str:
    date = result.get("date", "")
    mainline = result.get("mainline") or {}
    sectors = result.get("main_sectors") or []
    concepts = mainline.get("main_concepts") or []
    candidates = result.get("candidates") or []
    degraded = "（当日主线缺失，已回退最近一日）" if result.get("main_sector_degraded") else ""
    win = "/".join(str(n) for n in MA_ALIGNMENT_WINDOWS)
    vwin = "/".join(str(n) for n in VOLUME_MA_WINDOWS)

    lines = [f"# 形态篇选股观察清单 · {date}  [判断]", "", "## 今日结果"]
    methodology = [
        "## 扫描口径", _REDLINE, "", _SOURCE, "",
        "- 板块优先：复用同日串阳首阴的主线板块与概念裁决，个股按以下四条行情规则筛选",
        f"- 条件① 均线多头排列：MA{win} 严格递减",
        "- 条件② MACD：零轴上方金叉或零上运行（DIF 与 DEA 同时 > 0 且 DIF >= DEA）",
        f"- 条件③ 量能节奏：近 {C.RHYTHM_LOOKBACK} 个交易日内，放量阳线（量站上 MA{vwin} 量）占阳线"
        f" >= {C.MIN_YANG_ABOVE_RATIO:.0%}，且完整「放量阳→缩量阴」>= {C.MIN_RHYTHM_GROUPS} 组",
        f"- 条件④ 尚未加速：近 {C.ACCEL_LOOKBACK_BARS} 个交易日无涨停 / 双创 15%+",
        f"- 价格口径：**前复权**（{C.RANGE_LOOKBACK_DAYS} 自然日窗口，含 open，因子取不到即整票剔除不硬算）",
        "- 排序：今日成交额降序（[事实]），非形态强弱排名",
        "",
    ]
    if mainline:
        lines += [
            f"- 主线来源：复用串阳首阴同日归档（{date}） · {mainline_status_label(mainline)}",
            f"- 主线板块{degraded}：{'、'.join(sectors) or '（无）'}",
            f"- 主线概念分支：{'、'.join(concepts) or '（无）'}",
        ]
        if result.get("mainline_limited"):
            lines.append("- 扫描范围按手动指定上限从归档裁决中截取")
        if concepts:
            lines.append("- 概念成员按扫描时可取的同花顺成分核对")
    if result.get("status") == "source_failed" and not result.get("universe_count"):
        lines.append("- 候选范围未核验")
    elif "universe_count" in result:
        lines.append(f"- 候选宇宙：{result['universe_count']} 只")
    if "evaluated_count" in result:
        total, evaluated = result["universe_count"], result["evaluated_count"]
        lines.append(f"- 已判定 {evaluated}/{total} 只（{evaluated/total:.1%}），"
                     f"未判定 {result['unevaluated_count']} 只")
        gaps = [f"{label} {result['rejects'][key]} 只" for key, label in _GAP_REASONS
                if result["rejects"].get(key)]
        if gaps:
            lines.append("- 未判定原因：" + "、".join(gaps))
        if result.get("missing_concepts"):
            lines.append("- 候选分母仅含已取得成员的范围；缺少概念：" + "、".join(result["missing_concepts"]))
    if result.get("status") == "source_failed":
        lines += ["- 扫描状态：数据源失败，未完成扫描", ""]
        lines += [
            "## 数据源异常",
            "- 数据源失败，未完成扫描；不代表已完成筛选后的空池。",
            f"- 失败源：{'、'.join(result.get('source_errors') or [])}",
            "",
        ]
        return "\n".join(lines + methodology).rstrip() + "\n"

    partial = result.get("status") == "partial"
    if partial and not result["evaluated_count"]:
        lines += ["- 部分覆盖，命中数待核", ""]
    elif partial:
        lines += [f"- 部分覆盖，已判定样本中命中 {len(candidates)} 只", ""]
    else:
        lines += [f"- 命中数量：{len(candidates)}", ""]

    lines += ["## 四条件共振池 [判断]"]
    if not candidates:
        if partial:
            lines.append("没有可判定样本。" if not result["evaluated_count"] else "已判定样本中无命中。")
        else:
            lines.append("今日无命中。")
        lines.append("")
    else:
        lines += [
            "| 代码 | 名称 | 主线归属 | 今日涨跌 | 今日成交额 | 均线（前复权） | MACD DIF/DEA | 量能节奏 |",
            "| --- | --- | --- | ---: | ---: | --- | ---: | --- |",
        ]
        for c in candidates:
            branch = c.get("branch_concepts") or []
            sw_l2 = c.get("sw_l2", "")
            main_hit = f"{sw_l2}·分支:{'、'.join(branch)}" if branch else sw_l2
            cross = " 金叉" if c.get("macd_golden_cross") else ""
            lines.append(
                f"| {c.get('code', '')} | {c.get('name', '')} | {main_hit} | "
                f"{_fmt_pct(c.get('pct_chg'))} | {_fmt_yi(c.get('today_amount'))} | "
                f"{_ma_cell(c.get('ma_values'))} | "
                f"{_fmt_num(c.get('macd_dif'))}/{_fmt_num(c.get('macd_dea'))}{cross} | "
                f"{_rhythm_cell(c)} |"
            )
        lines.append("")

    rejects = result.get("rejects") or {}
    data_errors = result.get("data_errors") or []
    source_errors = result.get("source_errors") or []
    if rejects or data_errors or source_errors:
        lines += ["## 过滤与数据提示"]
        brief = "、".join(f"{k}:{v}" for k, v in rejects.items() if v)
        lines.append(f"- 过滤计数：{brief or '无'}")
        breaks = result.get("alignment_breaks") or {}
        if breaks:
            # 五线严格递减是最强的门（2026-07-24 实测 883 只里 842 只栽在这里）。
            # 列出断点分布供口径调参参考——纯观测，不参与筛选。
            ordered = sorted(breaks.items(), key=lambda kv: (-kv[1], kv[0]))
            detail = "、".join(f"{k}:{v}" for k, v in ordered)
            lines.append(f"- 多头排列断点分布（诊断，不参与筛选）：{detail}")
        if data_errors:
            shown = data_errors[:20]
            more = f"（另有 {len(data_errors) - len(shown)} 只未列出）" if len(data_errors) > len(shown) else ""
            lines.append(f"- 行情/复权因子缺失：{'、'.join(shown)}{more}")
        if source_errors:
            lines.append(f"- 主线来源提示：{'、'.join(source_errors)}")
        lines.append("")

    return "\n".join(lines + methodology).rstrip() + "\n"


def write_report(markdown: str, date: str, *, root: Path | None = None) -> Path:
    repo_root = root or Path(__file__).resolve().parents[3]
    out_dir = repo_root / C.REPORT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{date}.md"
    path.write_text(markdown, encoding="utf-8")
    return path
