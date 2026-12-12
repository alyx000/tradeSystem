"""低位换手再突破观察清单 Markdown 渲染与原子落盘。"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from services.bottom_rebreak import constants as C

_REDLINE = ("> 盘后只读观察清单 · 不构成买卖建议、不含目标价、不写 TradeDraft / "
            "TradePlan、不自动加入持仓池或关注池。")
_SOURCE = ("> 形态来源：用户提供的义翘神州课程片段。原文描述的是时序过程；本程序的数值阈值是"
           "首版 [判断] 参数，不冒充老师原话。")


def _pct(value, *, signed: bool = False) -> str:
    if value is None:
        return "-"
    number = float(value)
    return f"{number:+.2f}%" if signed else f"{number * 100:.1f}%"


def _amount_yi(value) -> str:
    return f"{float(value) / 1e5:.2f}亿" if value is not None else "-"


def _num(value, digits: int = 2) -> str:
    return f"{float(value):.{digits}f}" if value is not None else "-"


def _stage(value: str) -> str:
    return {
        "confirmed": "再突破确认",
        "breakout_unconfirmed": "突破但量能/MACD未同时确认",
        "touched": "盘中触碰、收盘未确认",
        "ready": "一阳穿线、等待确认",
        "waiting": "确认窗口内等待",
    }.get(value, value or "-")


def render_daily(result: dict) -> str:
    date = result.get("date", "")
    candidates = result.get("candidates") or []
    lines = [f"# 低位换手再突破观察 · {date}  [判断]", "", _REDLINE, "", _SOURCE, ""]
    lines += [
        "## 机械口径 [判断]",
        "- 顺序必须完整：相对低位与空头发散 → 低位放量换手并脱离低点、突破前平台 → 缩量挖坑 → 均线收敛 → 一阳穿多线 → 1～3 个交易日内收盘再突破。",
        f"- 相对低位：过去 {C.POSITION_WINDOW} 日区间位置 <= {C.LOW_POSITION_MAX:.0%}，距区间高点回撤 >= {C.DRAWDOWN_FROM_HIGH_MIN:.0%}。",
        f"- 底部量能（换手代理）：上推涨幅 >= {C.PUSH_GAIN_MIN:.0%}，均量为低点前基准的 >= {C.PUSH_VOLUME_RATIO_MIN:.2f} 倍，并以收盘突破前平台；这里算的是成交量倍数，不是换手率。",
        f"- 缩量坑：{C.PIT_MIN_BARS}～{C.PIT_MAX_BARS} 日，坑内/上推均量 <= {C.PIT_VOLUME_RATIO_MAX:.0%}，回撤不超过上推段的 {C.PIT_RETRACE_MAX:.1%}。",
        f"- 收敛与触发：MA5/10/20/30 离散度 <= {C.MA_SPREAD_MAX:.0%}；阳线穿越至少 {C.MIN_CROSSED_MAS} 条均线且量比 >= {C.SETUP_VOLUME_RATIO_MIN:.1f}。",
        f"- 确认只认收盘严格越过信号阳线/坑区高点，同时要求较前收上涨、确认量比 >= {C.CONFIRM_VOLUME_RATIO_MIN:.1f}，且 MACD 的 DIF、DEA 同在零轴上并满足 DIF >= DEA；盘中越过不算。",
        "- 当日加速不会被剔除，只标注为事实；板块强弱仅作辅助，不改变技术阶段。",
        "",
        "## 扫描收据 [事实]",
        f"- 完成日行情快照：{'、'.join(result.get('market_dates') or []) or '-'}",
        f"- 本地粗筛事实窗：{len(result.get('coarse_dates') or [])} 个完成交易日（daily_basic + adj_factor）",
        f"- 目标日全市场：{result.get('market_count', 0)} 只；粗筛：{result.get('prefilter_count', 0)} 只（事实不全保守直送 {result.get('prefilter_fallback_count', 0)} 只）；逐票处理已返回：{result.get('scanned_count', 0)} 只（不含预算超时项；行情/复权不可判另列）",
        f"- 单次任务总预算：{C.MAX_RUN_SECONDS / 60:.0f} 分钟；超时未完成项标 partial/source_failed，不计入逐票处理已返回数。",
        f"- 粗筛阈值：最近 {C.PREFILTER_DAYS} 个交易日任一天满足量比 >= {C.COARSE_VOLUME_RATIO_MIN:.1f}、MA5/10/20/30 离散 <= {C.COARSE_MA_SPREAD_MAX:.0%}、穿越至少 {C.COARSE_MIN_CROSSED_MAS} 线；涨幅/成交额性能门为 >= {float(result.get('min_pct', C.DEFAULT_MIN_PCT)):.1f}% / >= {float(result.get('min_amount_yi', C.DEFAULT_MIN_AMOUNT_YI)):.1f} 亿（0 表示关闭，显式调高会降低召回）",
    ]
    if result.get("identical_duplicates_merged"):
        lines.append(f"- 上游完全相同重复日已安全合并：{result.get('identical_duplicates_merged')} 条；内容冲突的重复日仍会拒绝。")
    source = result.get("source") or {}
    market_retry_count = sum((source.get("market_retries") or {}).values())
    identity_retry_count = int(source.get("identity_retry_count") or 0)
    if market_retry_count or identity_retry_count:
        lines.append(
            f"- 全局事实源重试：行情 {market_retry_count} 次、证券宇宙 {identity_retry_count} 次；"
            "达到上限仍失败时保持 source_failed。"
        )
    if result.get("status") == "source_failed":
        lines += [
            "- 扫描状态：数据源失败，未完成全量判断。",
            "",
            "## 数据异常 [事实]",
            "- 本次结果不代表筛选后无命中。",
            f"- 失败源：{'、'.join(result.get('source_errors') or []) or 'unknown'}",
            "",
        ]
        return "\n".join(lines).rstrip() + "\n"

    if result.get("status") == "partial":
        lines.append(f"- 扫描状态：partial；{'、'.join(result.get('source_errors') or [])}，候选只代表已完成验证部分。")
    if result.get("context_warnings"):
        lines.append(f"- 辅助上下文降级：{'、'.join(result.get('context_warnings') or [])}；不改变技术筛选结果。")
    lines += [f"- 展示数量：{len(candidates)}", "", "## 今日状态 [判断]"]
    if not candidates:
        empty_text = "已完成验证部分无命中，不能代表全市场无命中。" if result.get("status") == "partial" else "今日无命中。"
        lines += [empty_text, ""]
    else:
        lines += [
            "| 状态 | 代码 | 名称 | 申万二级 | 当日涨跌 [事实] | 成交额 [事实] | 低位/量能 [事实] | 挖坑/收敛 [事实] | MACD/确认量 [事实] | 板块当日 [事实] |",
            "| --- | --- | --- | --- | ---: | ---: | --- | --- | --- | --- |",
        ]
        for item in candidates:
            acceleration = " · 已加速" if item.get("accelerated_today") else ""
            low_push = (f"250日位{_pct(item.get('low_position_250'))} · 上推{_pct(item.get('push_gain'))} · "
                        f"量能{_num(item.get('push_volume_ratio'))}x")
            pit = (f"回撤{_pct(item.get('pit_drawdown'))} · 缩量{_pct(item.get('pit_volume_ratio'))} · "
                   f"离散{_pct(item.get('ma_spread'))} · 穿{item.get('crossed_ma_count', '-')}线")
            cross = " · 金叉" if item.get("macd_golden_cross") else ""
            confirm_volume = (f" · 确认量{_num(item.get('confirm_volume_ratio'))}x"
                              if item.get("confirm_volume_ratio") is not None else "")
            macd = f"DIF {_num(item.get('macd_dif'))} / DEA {_num(item.get('macd_dea'))}{cross}{confirm_volume}"
            sector = f"上涨占比{_pct(item.get('sector_breadth'))} · 均涨{_pct(item.get('sector_avg_pct'), signed=True)}"
            lines.append(
                f"| {_stage(str(item.get('stage') or ''))}{acceleration} | {item.get('code', '')} | "
                f"{item.get('name', '')} | {item.get('sw_l2', '')} | {_pct(item.get('pct_chg'), signed=True)} | "
                f"{_amount_yi(item.get('today_amount'))} | {low_push} | {pit} | {macd} | {sector} |"
            )
        lines.append("")

    rejects = result.get("rejects") or {}
    data_errors = result.get("data_errors") or []
    if rejects or data_errors:
        lines += ["## 过滤与缺失 [事实]"]
        lines.append("- 过滤计数：" + ("、".join(f"{key}:{value}" for key, value in rejects.items() if value) or "无"))
        if data_errors:
            shown = data_errors[:20]
            suffix = f"（另 {len(data_errors) - len(shown)} 只）" if len(data_errors) > len(shown) else ""
            lines.append(f"- 行情/复权不可判：{'、'.join(shown)}{suffix}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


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
