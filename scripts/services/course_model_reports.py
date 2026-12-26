"""课程模型扫描与历史回测的 Markdown 展示，只读取传入的结果。"""
from __future__ import annotations

from typing import Any

from services import shape_review
from utils.course_models import DEFAULT_INTRADAY_STOP_DROP_PCT, DEFAULT_MA_WINDOWS


def _fmt_num(val: float | None, suffix: str = "", digits: int = 2) -> str:
    if val is None:
        return "—"
    return f"{val:.{digits}f}{suffix}"


def _fmt_bool(val: bool | None, yes: str = "是", no: str = "否") -> str:
    if val is None:
        return "—"
    return yes if val else no


def _macd_unverified_lines(report: dict[str, Any]) -> list[str]:
    if not report.get("insufficient"):
        return []
    lines = ["", "### 未核全的样本", ""]
    for row in report["insufficient"]:
        reason = row.get("reason") or "指标样本不足"
        coverage = f"可用日 K {row['valid_bars']} 根"
        if gaps := row.get("missing_open_dates"):
            required = row["required_bars"]
            coverage = f"窗口内 {required - len(gaps)}/{required} 根，缺 " + "、".join(gaps)
        lines.append(f"- {row['name']} {row['ts_code']}，{reason}，{coverage}")
    return lines


def render_macd_cyq_markdown(report: dict[str, Any]) -> str:
    day = report.get("trade_date", "")
    status = report.get("status", "")
    params = report.get("params") or {}
    summary = report.get("summary") or {}
    lines = [
        f"# 模式一观察清单：MACD(DIF)新高 + 筹码单峰涨停（{day}）",
        "",
        f"> 出处：`teacher_notes#1493`（鞠磊 20250506 线下课）｜状态：`{status}`｜全量前复权日线 + 本地 CYQ 推演",
        "> 定位：纯 `[事实]` 条件筛选与 `[判断]` 观察参考，不构成买卖建议，不自动写入关注池或交易计划。",
        "",
    ]
    if status == "source_failed":
        lines.append(f"**[来源失败]** {report.get('error') or '核心行情源不可用，不代表已完成筛选后的空池。'}")
        lines.extend(_macd_unverified_lines(report))
        return "\n".join(lines)

    ma_str = "/".join(str(w) for w in (params.get("ma_windows") or DEFAULT_MA_WINDOWS))
    lines.extend([
        "## 一、筛选口径与样本统计 [事实]",
        "",
        f"- **筛选口径**：涨停日（剔 ST/退市/北交所）∩ MACD(DIF) 零上创近 `{params.get('dif_lookback')}` 交易日新高 ∩ MA `{ma_str}` 多头排列 ∩ CYQ 获利比例 ≥ `{params.get('min_profit_ratio')}%` 且主筹码峰位于涨停价下方",
        f"- **样本统计**：当日原始涨停 `{summary.get('raw_limit_up_count', 0)}` 只 → 剔 ST/北交所 `{summary.get('excluded_st_or_bj', 0)}` 只 → 待评估 `{summary.get('candidate_count', 0)}` 只 → 完成评估 `{summary.get('evaluated_count', 0)}` 只（样本不足 `{summary.get('insufficient_count', 0)}` / 异常 `{summary.get('error_count', 0)}`）→ **命中 `{summary.get('hit_count') if summary.get('hit_count') is not None else '未核验'}` 只**",
        "",
    ])

    for check in report.get("factor_verifications", []):
        days = "、".join(item["trade_date"] for item in check["conflicts"])
        lines.append(
            f"- [事后核验] {check['name']}（{check['ts_code']}）{days} 绝对因子仍冲突。"
            f"全窗 {check['days']} 个开放日的前复权开高低收与 Tushare stk_factor 一致，"
            f"相对倍数为 1，{'命中' if check['hit'] else '未命中'}。仅用于本次复查。"
        )
    hits = report.get("hits") or []
    if params.get("first_wave"):
        lines.append("- **双突破** 当日收盘严格超过此前 60 根日 K 最高价，前 20 根日 K 无收盘突破、无零上 DIF 新高。各日独立滚动比较。")
    if params.get("max_limit_times") is not None:
        lines.append(f"- 启用连板上限 {params['max_limit_times']} 板。")
    if params.get("require_dense"):
        lines.append(f"- 要求 70% 筹码集中度 ≤ {params['max_conc_70']}%。")
    lines.append("## 二、命中标的清单 [事实]")
    lines.append("")
    if not hits and status == "partial":
        lines.append("当前仅有部分证据，未核实全部候选。")
    elif not hits:
        lines.append("当日无满足全部条件的涨停标的。")
    else:
        lines.append("| 代码 | 名称 | 板型 | 行业 | 连板 | 首封 | 一字 | 涨停价 | 成交额(亿) | DIF/前高 | 获利% | 70%集中度 | 主峰距现价 | 单峰密集 | 55线多头 |")
        lines.append("|---|---|---|---|---:|---|---|---:|---:|---|---:|---:|---:|---|---|")
        for r in hits:
            m = r["macd"]
            c = r["cyq"]
            seal = f"{r['first_time']}{'(早)' if r['early_seal'] else ''}" if r["first_time"] else "—"
            dif_str = f"{_fmt_num(m['dif'])}/{_fmt_num(m['prev_dif_max'])}"
            lines.append(
                f"| {r['ts_code']} | {r['name']} | {r['board']} | {r['industry'] or '—'} | "
                f"{r['limit_times'] or '板数待核'} | {seal} | {_fmt_bool(r['is_one_word'])} | "
                f"{_fmt_num(r['close'])} | {_fmt_num(r['amount_billion'])} | {dif_str} | "
                f"{_fmt_num(c['profit_ratio_pct'], '%')} | {_fmt_num(c['concentration_70_pct'], '%')} | "
                f"{_fmt_num(c['peak_diff_pct'], '%')} | {_fmt_bool(c['single_peak_dense'])} | "
                f"{_fmt_bool(r['ma_strict_55'])} |"
            )

    lines.extend(shape_review.report_lines(report, hits))
    near_misses = report.get("near_misses") or []
    if near_misses:
        lines.extend(["", "## 三、仅缺一项条件的临近标的（最多 10 只）[事实]", ""])
        lines.append("| 代码 | 名称 | 缺失条件 | 连板 | 获利% | 70%集中度 | DIF/前高 | MA多头 |")
        lines.append("|---|---|---|---:|---:|---:|---|---|")
        for r in near_misses:
            m = r["macd"]
            c = r["cyq"]
            lines.append(
                f"| {r['ts_code']} | {r['name']} | `{r.get('missing_condition')}` | "
                f"{r['limit_times'] or '板数待核'} | {_fmt_num(c['profit_ratio_pct'], '%')} | "
                f"{_fmt_num(c['concentration_70_pct'], '%')} | "
                f"{_fmt_num(m['dif'])}/{_fmt_num(m['prev_dif_max'])} | {_fmt_bool(r['ma_aligned'])} |"
            )

    lines.extend(_macd_unverified_lines(report))

    if report.get("errors"):
        lines.extend(["", "## 四、取数异常隔离项（未参与判定）[事实]", ""])
        for err in report["errors"][:15]:
            lines.append(f"- `{err['ts_code']}` {err['name']}: {err['error']}")

    lines.extend([
        "",
        "## 五、次日盘中观察框架参考 [判断·课程方法论]",
        "",
        "- 记录不同首封时段的次日表现，比较开盘后五分钟的价格与开盘价。",
    ])
    return "\n".join(lines)


def render_macd_cyq_intraday_markdown(report: dict[str, Any]) -> str:
    day = report.get("trade_date", "")
    prev_day = report.get("prev_trade_date") or "—"
    slot = report.get("slot", "0935")
    mode = report.get("mode", "live")
    status = report.get("status", "")
    summary = report.get("summary") or {}
    params = report.get("params") or {}
    stop_pct = params.get("stop_drop_pct", DEFAULT_INTRADAY_STOP_DROP_PCT)
    slot_title = "09:35 前5分钟强弱" if slot == "0935" else "14:00 全天底线与午后承接"
    mode_label = "实时快照" if mode == "live" else "盘后全天日线复盘"
    if mode == "post":
        slot_title = f"全天区间对照（使用 {slot} 分类规则）"

    lines = [
        f"# 模式一次日盘中状态检查：{slot_title}（{day} · {mode_label}）",
        "",
        f"> 出处：`teacher_notes#1493`｜前日涨停池：`{prev_day}`（来源 `{report.get('prev_pool_source')}`）｜状态：`{status}`",
        "> 定位：纯 `[事实]` 盘中状态分桶与算术红线参考，不构成买卖指令，不自动写入关注池或交易计划。",
        "",
    ]
    if status == "source_failed":
        lines.append(f"**[来源失败]** {report.get('error') or '前置涨停池或实时行情不可用。'}")
        return "\n".join(lines)

    if mode == "post":
        lines.append("> 采用全天开高低收，仅供收盘后对照。目标分钟的实际状态未核验。")
        lines.append("")

    bc = summary.get("bucket_counts") or {}
    bc_parts = [f"`{k}`={v}" for k, v in bc.items() if v]
    lines.extend([
        "## 一、样本与状态分布 [事实]",
        "",
        f"- **候选总数**：`{summary.get('candidate_count', 0)}` 只 → 完成核验 `{summary.get('evaluated_count', 0)}` 只（陈旧/缺失 `{summary.get('stale_or_missing_count', 0)}` 只）｜开盘回撤红线：`-{stop_pct:g}%`",
        f"- **分桶汇总**：{' ｜ '.join(bc_parts) if bc_parts else '无有效标的'}",
        "",
        "## 二、逐股盘中状态明细 [事实]",
        "",
    ])

    items = report.get("items") or []
    if not items:
        lines.append("前日无命中标的或无有效行情。")
    else:
        lines.append(f"| 状态 | 代码 | 名称 | 前日板数 | 早封 | 开盘价 | -{stop_pct:g}%红线 | 现价 | 较开盘% | 日低较开盘% | 较T日涨停% | 当日涨跌% | 时点 |")
        lines.append("|---|---|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---|")
        for r in items:
            lines.append(
                f"| {r['bucket_label']} | {r['ts_code']} | {r['name']} | "
                f"{r.get('prev_limit_times') or '板数待核'} | {_fmt_bool(r.get('prev_early_seal'))} | {_fmt_num(r['open'])} | "
                f"{_fmt_num(r['open_stop_price'])} | {_fmt_num(r['price'])} | "
                f"{_fmt_num(r['pct_vs_open'], '%')} | {_fmt_num(r['low_vs_open_pct'], '%')} | "
                f"{_fmt_num(r['pct_vs_prev_limit_up'], '%')} | {_fmt_num(r['pct_chg'], '%')} | "
                f"{r['quote_time']} |"
            )

    for item in items:
        if item.get("comparison_gap"):
            lines.append(f"- {item['ts_code']} {item['comparison_gap']}，仅显示当日变化。")
    if report.get("stale_or_missing"):
        lines.extend(["", "## 三、陈旧/缺失隔离项 [事实]", ""])
        for item in report["stale_or_missing"]:
            lines.append(f"- `{item['ts_code']}` {item['name']}: {item['reason']}")

    lines.extend([
        "",
        "## 四、课程观察条件",
        "",
        f"- 观察最低价是否跌破开盘价下方 {stop_pct:g}%，并核对报价时是否收回。",
        "- 涨停价成交与封单状态分开，单次行情无法确认封单。",
    ])
    return "\n".join(lines)


def render_20cm_amplitude_markdown(report: dict[str, Any]) -> str:
    day = report.get("trade_date", "")
    prev_day = report.get("prev_trade_date") or "—"
    mode = report.get("mode", "post")
    status = report.get("status", "")
    params = report.get("params") or {}
    summary = report.get("summary") or {}
    mode_label = "盘中实时快照" if mode == "live" else "盘后日线复盘"

    lines = [
        f"# 模式二观察清单：20cm 涨停次日高振幅观察（{day} · {mode_label}）",
        "",
        f"> 出处：`teacher_notes#1493`（鞠磊 20250506 线下课）｜前日涨停日：`{prev_day}`｜状态：`{status}`",
        "> 定位：纯 `[事实]` 指标筛选与算术参考线，不构成买卖建议，不自动写入关注池或交易计划。",
        "",
    ]
    if status == "source_failed":
        lines.append(f"**[来源失败]** {report.get('error') or '核心行情源不可用，不代表已完成筛选后的空池。'}")
        return "\n".join(lines)

    lines.extend([
        "## 一、筛选口径与样本统计 [事实]",
        "",
        f"- **筛选口径**：`{prev_day}` 20cm（300/301/688/689）非一字涨停 ∩ `{day}` 振幅 > `{params.get('min_amplitude')}%` 且涨跌幅 > `-{params.get('max_drop')}%`（{'排除已封连板' if params.get('exclude_limit_up') else '含连板'}）",
        f"- **样本统计**：前日 20cm 涨停 `{summary.get('prev_20cm_limit_up_count', 0)}` 只 → 剔一字板 `{summary.get('excluded_one_word_count', 0)}` 只 → 待评估 `{summary.get('candidate_count', 0)}` 只 → 完成评估 `{summary.get('evaluated_count', 0)}` 只（缺失/陈旧 `{summary.get('stale_or_missing_count', 0)}`）→ **命中 `{summary.get('hit_count') if summary.get('hit_count') is not None else '未核验'}` 只**（黄金小幅区 `-3%~+3%`：`{summary.get('tight_close_hit_count', 0)}` 只）",
        "",
    ])

    hits = report.get("hits") or []
    if params.get("max_gain") is not None:
        lines.append(f"- 启用涨幅上限 ≤ {params['max_gain']}%。")
    lines.append("## 二、命中标的清单 [事实]")
    lines.append("")
    if not hits and status == "partial":
        lines.append("当前仅有部分证据，未核实全部候选。")
    elif not hits:
        lines.append("当日无满足条件的 20cm 高振幅标的。")
    else:
        lines.append("| 代码 | 名称 | 行业 | 现价/收盘 | 涨跌幅% | 振幅% | 黄金区 | 成交额(亿) | 时点 | +3%参考 | -3%参考 | -5%参考 |")
        lines.append("|---|---|---|---:|---:|---:|---|---:|---|---:|---:|---:|")
        for r in hits:
            rp = r["ref_prices"] or {}
            lines.append(
                f"| {r['ts_code']} | {r['name']} | {r['industry'] or '—'} | "
                f"{_fmt_num(r['price'])} | {_fmt_num(r['pct_chg'], '%')} | "
                f"{_fmt_num(r['amplitude_pct'], '%')} | {_fmt_bool(r['tight_close'], '★', '—')} | "
                f"{_fmt_num(r['amount_billion'])} | {r['quote_time']} | "
                f"{_fmt_num(rp.get('up_3pct'))} | {_fmt_num(rp.get('down_3pct'))} | {_fmt_num(rp.get('down_5pct'))} |"
            )

    non_hits = report.get("non_hits") or []
    if non_hits:
        lines.extend(["", "## 三、前日 20cm 非一字涨停未命中明细 [事实]", ""])
        lines.append("| 代码 | 名称 | 涨跌幅% | 振幅% | 振幅>8% | 跌幅<5% |")
        lines.append("|---|---|---:|---:|---|---|")
        for r in non_hits:
            lines.append(
                f"| {r['ts_code']} | {r['name']} | {_fmt_num(r['pct_chg'], '%')} | "
                f"{_fmt_num(r['amplitude_pct'], '%')} | {_fmt_bool(r['amp_ok'])} | {_fmt_bool(r['drop_ok'])} |"
            )

    if report.get("stale_or_missing") or report.get("errors"):
        lines.extend(["", "## 四、缺失/陈旧隔离项 [事实]", ""])
        for item in report.get("stale_or_missing") or []:
            lines.append(f"- `{item['ts_code']}` {item['name']}: {item['reason']}")
        for err in report.get("errors") or []:
            lines.append(f"- `{err['ts_code']}` {err['name']}: {err['error']}")

    lines.extend([
        "",
        "## 五、次日节奏与纪律参考 [判断·课程方法论]",
        "",
        "- 核对次日最高、最低与收盘价相对信号日收盘价的变化，日线不能确认盘中先后顺序。",
    ])
    return "\n".join(lines)


def render_backtest_markdown(result: dict[str, Any]) -> str:
    model = result.get("model", "")
    win = result.get("window") or {}
    s = result.get("summary") or {}
    lines = [
        f"# 历史只读事实回看：{model}（{win.get('start_signal_date')} ~ {win.get('end_signal_date')}）",
        "",
        "> 纯 `[事实]` 历史样本统计（以收盘价/次日 OHLC 算术核算，不含滑点与手续费，不构成策略收益承诺）。",
        "",
    ]
    lines.append(f"状态 {result['status']}，来源失败 {result['failed_days']} 日，部分覆盖 {result['partial_days']} 日，"
                 f"缺少可比反馈 {result['missing_outcomes']} 项。")
    for row in result["days"]:
        if row["status"] not in ("complete", "empty"):
            reason = row.get("error") or "明细有未核验项"
            lines.append(f"- {row['signal_date']} {row['status']}，{reason}")
    if result["status"] == "source_failed":
        return "\n".join(lines + ["信号日均未核验，无法统计命中数。"])
    if model == "amp-20cm":
        hi = s.get("next_high_pct") or {}
        cl = s.get("next_close_pct") or {}
        lo = s.get("next_low_pct") or {}
        ts = s.get("tight_close_subgroup") or {}
        thi = ts.get("next_high_pct") or {}
        tcl = ts.get("next_close_pct") or {}
        lines.extend([
            "## 汇总指标 [事实]",
            "",
            f"- 观察交易日数：`{win.get('signal_days')}`｜总命中样本：`{s.get('total_hits')}`｜有次日行情样本：`{s.get('outcome_available')}`",
            f"- **全样本**：T+2 冲高 ≥ +3% 占比 `{_fmt_num(s.get('hit_up_3pct_rate'), '%', 1)}`（`{s.get('hit_up_3pct_count')}/{s.get('outcome_available')}`）｜收盘收红 `{_fmt_num(s.get('positive_close_rate'), '%', 1)}`｜破 -5% 占比 `{_fmt_num(s.get('hit_stop_5pct_rate'), '%', 1)}`",
            f"- **全样本幅度**：T+2 最高均值/中位 `{_fmt_num(hi.get('mean'), '%')}` / `{_fmt_num(hi.get('median'), '%')}`｜收盘 `{_fmt_num(cl.get('mean'), '%')}` / `{_fmt_num(cl.get('median'), '%')}`｜最低 `{_fmt_num(lo.get('mean'), '%')}` / `{_fmt_num(lo.get('median'), '%')}`",
            f"- **黄金小幅区（信号日 -3%~+3%）**：样本 `{ts.get('outcome_available', 0)}` 只｜T+2 冲高 ≥ +3% 占比 `{_fmt_num(ts.get('hit_up_3pct_rate'), '%', 1)}`（`{ts.get('hit_up_3pct_count', 0)}/{ts.get('outcome_available', 0)}`）｜收盘收红 `{_fmt_num(ts.get('positive_close_rate'), '%', 1)}`｜破 -5% 占比 `{_fmt_num(ts.get('hit_stop_5pct_rate'), '%', 1)}`｜最高均值/中位 `{_fmt_num(thi.get('mean'), '%')}` / `{_fmt_num(thi.get('median'), '%')}`｜收盘均值/中位 `{_fmt_num(tcl.get('mean'), '%')}` / `{_fmt_num(tcl.get('median'), '%')}`",
            "",
            "## 逐笔样本明细 [事实]",
            "",
            "| 信号日 | 代码 | 名称 | 信号日涨跌% | 信号日振幅% | 黄金区 | T+2开盘% | T+2最高% | T+2最低% | T+2收盘% | 冲高≥3% | 破-5% |",
            "|---|---|---|---:|---:|---|---:|---:|---:|---:|---|---|",
        ])
        for row in result.get("samples") or []:
            o = row["outcome"]
            lines.append(
                f"| {row['signal_date']} | {row['ts_code']} | {row['name']} | "
                f"{_fmt_num(row['signal_pct_chg'], '%')} | {_fmt_num(row['signal_amplitude_pct'], '%')} | "
                f"{_fmt_bool(row['tight_close'], '★', '—')} | "
                f"{_fmt_num(o.get('open_pct'), '%')} | {_fmt_num(o.get('high_pct'), '%')} | "
                f"{_fmt_num(o.get('low_pct'), '%')} | {_fmt_num(o.get('close_pct'), '%')} | "
                f"{_fmt_bool(o.get('hit_up_3pct'))} | {_fmt_bool(o.get('hit_stop_5pct'))} |"
            )
    else:
        t1o = s.get("t1_open_pct") or {}
        t1h = s.get("t1_high_pct") or {}
        t1c = s.get("t1_close_pct") or {}
        t2h = s.get("t2_high_vs_t1_open_pct") or {}
        t2c = s.get("t2_close_vs_t1_open_pct") or {}
        lines.extend([
            "## 汇总指标 [事实]",
            "",
            f"- 观察交易日数：`{win.get('signal_days')}`｜总命中样本：`{s.get('total_hits')}`｜有效 T+1 样本：`{s.get('t1_available')}`",
            f"- T+1 高开占比：`{_fmt_num(s.get('t1_positive_open_rate'), '%', 1)}`｜T+1 开盘均值/中位：`{_fmt_num(t1o.get('mean'), '%')}` / `{_fmt_num(t1o.get('median'), '%')}`",
            f"- T+1 最高冲高（较T收盘）：均值 `{_fmt_num(t1h.get('mean'), '%')}` / 中位 `{_fmt_num(t1h.get('median'), '%')}`",
            f"- T+1 收盘涨跌（较T收盘）：均值 `{_fmt_num(t1c.get('mean'), '%')}` / 中位 `{_fmt_num(t1c.get('median'), '%')}`",
            f"- T+2 最高冲高（较T+1开盘价）：均值 `{_fmt_num(t2h.get('mean'), '%')}` / 中位 `{_fmt_num(t2h.get('median'), '%')}`（为正占比 `{_fmt_num(s.get('t2_positive_high_rate'), '%', 1)}`）",
            f"- T+2 收盘涨跌（较T+1开盘价）：均值 `{_fmt_num(t2c.get('mean'), '%')}` / 中位 `{_fmt_num(t2c.get('median'), '%')}`",
            "",
            "## 逐笔样本明细 [事实]",
            "",
            "| 涨停日 | 代码 | 名称 | 板型 | 连板 | 早封 | 获利% | T+1开盘% | T+1最高% | T+1收盘% | 破开盘-3% | T+2最高/T+1开 |",
            "|---|---|---|---|---:|---|---:|---:|---:|---:|---|---:|",
        ])
        for row in result.get("samples") or []:
            t1 = row["t1"]
            t2 = row["t2"]
            lines.append(
                f"| {row['signal_date']} | {row['ts_code']} | {row['name']} | {row['board']} | "
                f"{row['limit_times']} | {_fmt_bool(row['early_seal'])} | {_fmt_num(row['profit_ratio_pct'], '%')} | "
                f"{_fmt_num(t1.get('open_pct'), '%')} | {_fmt_num(t1.get('high_pct'), '%')} | "
                f"{_fmt_num(t1.get('close_pct'), '%')} | {_fmt_bool(t1.get('broke_open_minus_3pct'))} | "
                f"{_fmt_num(t2.get('high_vs_t1_open_pct'), '%')} |"
            )
    return "\n".join(lines)


def render_yin_break_markdown(report: dict[str, Any]) -> str:
    day = report.get("trade_date", "")
    mode = report.get("mode", "post")
    status = report.get("status", "")
    summary = report.get("summary") or {}
    params = report.get("params") or {}
    mode_label = "盘中实时快照" if mode == "live" else "盘后日线扫描"

    lines = [
        f"# 涨停次日放量大阴线突破（{day} · {mode_label}）",
        "",
        f"> 出处：`teacher_notes#1493`（鞠磊 20250506 线下课）｜历史起点：`{report.get('window_start', '—')}`｜状态：`{status}`",
        "> 定位：纯 `[事实]` 形态与状态池追踪，不构成买卖建议，不自动写入关注池或交易计划。",
        "",
    ]
    if status == "source_failed":
        lines.append(f"**[来源失败]** {report.get('error') or '核心行情源不可用。'}")
        return "\n".join(lines)

    price_label = "实时价" if mode == "live" else "收盘价"
    price_field = "price" if mode == "live" else "close"
    breakout_label = "突破大阴线最高价"
    if params.get("first_close_only"):
        breakout_label = "盘中突破大阴线最高价（待收盘确认）" if mode == "live" else "收盘首次突破大阴线最高价"
        lines.append("每根大阴线仅在首次收盘严格站上折算高点时判定。首次站上未满足阳线或涨幅条件，后续不再入选。")
    if mode == "live":
        lines.append("盘中量比按报价时刻的累计成交量计算，形态尚待收盘确认。")
    cap = params.get("max_mv_billion")
    cap_text = f"总市值≤{cap}亿" if cap is not None else "总市值不限"
    if status == "partial":
        lines.append("仅统计已核验样本，覆盖不完整，缺失部分未计算。")
    doji_text = (
        "未计算（盘中累计量能，待收盘）"
        if summary.get("pullback_doji_status") == "not_evaluated_intraday"
        else f"**`{summary.get('pullback_doji_count', 0)}`** 只"
    )
    lines.extend([
        "## 一、口径与当日状态汇总 [事实]",
        "",
        f"- **入池口径**：前日涨停（`{params.get('min_limit_times', 1)}..{params.get('max_limit_times')}`板、剔ST/北交所）∩ 当日真阴实体≥`{params.get('min_body_pct')}%` ∩ 放量≥`{params.get('min_vol_ratio')}x`（同口径换手率优先）∩ {cap_text}；观察窗 `{params.get('watch_days')}` 开放日",
        f"- **当日计数**：{breakout_label} **`{summary.get('breakout_count', 0)}`** 只 ｜ 突破后缩量十字星 {doji_text} ｜ 次日反包变体命中 **`{summary.get('variant_hit_count', 0)}`** / 待盯 `{summary.get('variant_watchlist_count', 0)}` 只 ｜ 今天新增的放量大阴线 **`{summary.get('new_entry_count', 0)}`** 只（一字后大阴 `{summary.get('new_one_word_entry_count', 0)}` 只）｜ 收盘价尚未突破大阴线最高价 `{summary.get('active_pool_count', 0)}` 只",
        "",
    ])

    variants = report.get("variants") or []
    lines.append("## 二、次日反包变体命中（一字板大阴线紧邻次日突破最高价）[事实]")
    lines.append("")
    if not variants:
        lines.append("已核验样本中未发现反包变体。")
    else:
        lines.append("| 代码 | 名称 | 行业 | 大阴日 | 开盘% | 下影% | 形态参考线 | 现价 | 当日涨跌% | 倍量 | 光头阴 | 市值(亿) |")
        lines.append("|---|---|---|---|---:|---:|---:|---:|---:|---:|---|---:|")
        for r in variants:
            lines.append(
                f"| {r['ts_code']} | {r['name']} | {r['industry'] or '—'} | {r['yin_date']} | "
                f"{_fmt_num(r['open_pct_chg'], '%')} | {_fmt_num(r['lower_wick_pct'], '%')} | "
                f"{_fmt_num(r['yin_high_adj'])} | {_fmt_num(r['price'])} | {_fmt_num(r['pct_chg'], '%')} | "
                f"{_fmt_num(r['vol_ratio'], 'x')} | {_fmt_bool(r['is_bald_head'])} | {_fmt_num(r['total_mv_billion'])} |"
            )

    breakouts = report.get("breakouts") or []
    lines.extend(["", f"## 三、{breakout_label} · 股价高于开盘价且涨幅 > {params.get('min_break_pct')}% [事实]", ""])
    if not breakouts:
        lines.append("已核验样本中未发现标准突破。")
    else:
        extra = " 突破日成交额(亿) | 突破日总市值(亿) |" if mode == "post" else ""
        lines.append(f"| 代码 | 名称 | 板型 | 行业 | 大阴日 | 间隔日 | 涨停突破 | 缩量突破 | 量比(vs阴) | 涨跌幅% | {price_label} | 大阴线最高价（复权） | 前一字 | 大阴线日总市值(亿) |{extra}")
        lines.append("|---|---|---|---|---|---:|---|---|---:|---:|---:|---:|---|---:|" + ("---:|---:|" if extra else ""))
        for r in breakouts:
            values = (
                f" {_fmt_num(r.get('breakout_amount_yi'))} | {_fmt_num(r.get('breakout_total_mv_yi'))} |"
                if extra else ""
            )
            lines.append(
                f"| {r['ts_code']} | {r['name']} | {r['board']} | {r['industry'] or '—'} | "
                f"{r['yin_date']} | {r['days_since_yin']} | {_fmt_bool(r['is_limit_up'])} | "
                f"{_fmt_bool(r['is_shrink_vol'])} | {_fmt_num(r['vol_vs_yin'], 'x')} | "
                f"{shape_review.yin_gain(r, params)} | {_fmt_num(r[price_field])} | {_fmt_num(r['yin_high_adj'])} | "
                f"{_fmt_bool(r['prev_was_one_word'])} | {_fmt_num(r['total_mv_billion'])} |{values}"
            )

    lines.extend(shape_review.report_lines(report, breakouts))
    dojis = report.get("pullback_dojis") or []
    if dojis:
        lines.extend(["", "## 四、突破后缩量回踩十字星观察 [事实]", ""])
        lines.append(f"| 代码 | 名称 | 突破日 | 间隔 | {price_label} | 大阴线最高价（复权） | 实体% | 缩量比(vs突破) |")
        lines.append("|---|---|---|---:|---:|---:|---:|---:|")
        for r in dojis:
            lines.append(
                f"| {r['ts_code']} | {r['name']} | {r['breakout_date']} | {r['days_since_breakout']} | "
                f"{_fmt_num(r[price_field])} | {_fmt_num(r['yin_high_adj'])} | "
                f"{_fmt_num(r['body_pct'], '%')} | {_fmt_num(r['vol_vs_break'], 'x')} |"
            )

    new_entries = report.get("new_entries") or []
    if new_entries:
        lines.extend(["", "## 五、今天新增的放量大阴线（含明日反包预警价）[事实]", ""])
        lines.append("| 代码 | 名称 | 行业 | 前连板 | 前一字 | 实体跌幅% | 放量倍数 | 大阴线最高价 | 光头阴 | 市值(亿) |")
        lines.append("|---|---|---|---:|---|---:|---:|---:|---|---:|")
        for r in new_entries:
            lines.append(
                f"| {r['ts_code']} | {r['name']} | {r['industry'] or '—'} | {r['prev_limit_times']} | "
                f"{_fmt_bool(r['prev_was_one_word'], '★一字', '否')} | {_fmt_num(r['body_pct'], '%')} | "
                f"{_fmt_num(r['vol_ratio'], 'x')} | {_fmt_num(r['yin_high'])} | "
                f"{_fmt_bool(r['is_bald_head'])} | {_fmt_num(r['total_mv_billion'])} |"
            )

    pool = report.get("active_pool") or []
    if pool:
        lines.extend([
            "",
            "## 六、收盘价尚未突破大阴线最高价（按与最高价的距离排序，最多 15 只）[事实]",
            "",
            "最高价包含上影线，已按当日复权。盘中超过最高价的股票也会保留到收盘确认。",
            "",
        ])
        lines.append("| 代码 | 名称 | 大阴日 | 已过交易日 | 现价 | 大阴线最高价（复权） | 距突破% | 倍量 | 前一字 | 市值(亿) |")
        lines.append("|---|---|---|---:|---:|---:|---:|---:|---|---:|")
        for r in pool[:15]:
            lines.append(
                f"| {r['ts_code']} | {r['name']} | {r['yin_date']} | {r['age_days']} | "
                f"{_fmt_num(r['latest_price'])} | {_fmt_num(r['yin_high_adj'])} | "
                f"{_fmt_num(r['dist_to_high_pct'], '%')} | {_fmt_num(r['vol_ratio'], 'x')} | "
                f"{_fmt_bool(r['prev_was_one_word'])} | {_fmt_num(r['total_mv_billion'])} |"
            )

    if report.get("suspended"):
        lines.extend(["", "### 观察窗内停牌且无日线的样本"])
        for row in report["suspended"]:
            lines.append(f"- {row['trade_date']} {row['ts_code']}（suspend_d）")
    if report.get("stale_or_missing") or report.get("source_errors"):
        lines.extend(["", "## 七、缺口与隔离项 [事实]", ""])
        for item in report.get("stale_or_missing") or []:
            lines.append(f"- `{item['ts_code']}`: {item['reason']}")
        for err in report.get("source_errors") or []:
            lines.append(f"- {err}")

    return "\n".join(lines)


def render_yin_break_backtest_markdown(result: dict[str, Any]) -> str:
    win = result.get("window") or {}
    s = result.get("summary") or {}
    lines = [
        f"# 涨停次日放量大阴线突破 · 历史回看（{win.get('start_signal_date')} ~ {win.get('end_signal_date')}，共 {win.get('signal_days')} 开放日）",
        "",
        f"> 状态 {result['status']}，缺口 {s['source_error_count']} 项。样本列依次为次日可核验数、完整三日数、信号总数。变体仅以信号日收盘为基准。",
        f"有停牌记录且无日线的样本共 {len(result.get('suspended', []))} 个。",
        *result.get("source_errors", []),
        "",
        "| 分组 | 样本数 | T+1 超收盘 | T+1 冲高≥3% | T+1 高均/中位 | T+1 收均/中位 | 3日超收盘 / 破信号最高 | 3日冲高≥3% | 3日最高均/中位 | 3日最低中位 | 可执行扣费净收均/中 |",
        "|---|---:|---:|---:|---|---|---|---|---|---|---|",
    ]
    if result.get("params", {}).get("first_close_only"):
        lines.insert(2, "标准突破只统计首次收盘站上大阴线折算高点且当日满足阳线与涨幅条件的样本。")
    rows_meta = [
        ("标准突破·全样本", s.get("breakout_all")),
        ("标准突破·涨停突破", s.get("breakout_limit_up")),
        ("标准突破·非涨停", s.get("breakout_non_limit_up")),
        ("标准突破·缩量突破", s.get("breakout_shrink_vol")),
        ("标准突破·放量突破", s.get("breakout_expand_vol")),
        ("标准突破·缩量涨停突破", s.get("breakout_shrink_limit_up")),
        ("标准突破·前一字板大阴", s.get("breakout_prev_one_word")),
        ("标准突破·三倍量以上大阴", s.get("breakout_vol_3x")),
        ("突破后缩量十字星回踩", s.get("pullback_doji")),
        ("次日反包变体(vs当日收盘)", s.get("variant_vs_close")),
    ]
    for label, g in rows_meta:
        if not g or not g.get("count"):
            lines.append(f"| {label} | 0/0/{(g or {}).get('total', 0)} | — | — | — | — | — | — | — | — | — |")
            continue
        t1h = g.get("t1_high_pct") or {}
        t1c = g.get("t1_close_pct") or {}
        h3 = g.get("max_high_3d_pct") or {}
        l3 = g.get("min_low_3d_pct") or {}
        tr = g.get("tradable") or {}
        tr_nc = tr.get("net_close_pct") or {}
        lines.append(
            f"| {label} | {g['count']}/{g['complete_3d']}/{g['total']} | {_fmt_num(g.get('t1_higher_high_rate'), '%', 1)} | "
            f"{_fmt_num(g.get('t1_up3_rate'), '%', 1)} | "
            f"{_fmt_num(t1h.get('mean'), '%')}/{_fmt_num(t1h.get('median'), '%')} | "
            f"{_fmt_num(t1c.get('mean'), '%')}/{_fmt_num(t1c.get('median'), '%')} | "
            f"{_fmt_num(g.get('higher_high_3d_rate'), '%', 1)}/{_fmt_num(g.get('broke_signal_high_3d_rate'), '%', 1)} | "
            f"{_fmt_num(g.get('up3_3d_rate'), '%', 1)} | "
            f"{_fmt_num(h3.get('mean'), '%')}/{_fmt_num(h3.get('median'), '%')} | "
            f"{_fmt_num(l3.get('median'), '%')} | "
            f"{_fmt_num(tr_nc.get('mean'), '%')}/{_fmt_num(tr_nc.get('median'), '%')} |"
        )
    return "\n".join(lines)
