"""断板反包 MD 渲染（盘后只读）。

五段结构（spec「报告结构」）：
① 头部（日期+prev_trade_date+用户规则转述+红线声明）
② 候选表（仅PK排名，加权分只参考；未完赛无排名，同名次代码仅供查找）
③ 每票打分依据明细（八维度 `维度|得分|依据` 全列，含 0 分维度，`evidence.detail` 原样使用；
   末行附「长周期乖离」[事实] 展示项——不计分，文案由 scorer 拼好同"原样使用"契约）
④ PK 理由段（红线过滤后的 reason；熔断/未跑/未运行分别标注原因）
⑤ 脚注（剔除统计逐项 + 数据完整性：三源状态/prev_trade_date/维度缺失统计/长周期乖离缺失计数/
   主线 degraded/PK invalid+attempted/total+熔断状态/excluded 未进池）

全部打分/PK 结论标 [判断]；筛选/取数标 [事实]；6% 参考位显式声明为机械换算，非价格预测。
`render_source_failed` 对应 `scanner.run_daily` 的 `source_failed` 状态，不产出正常候选清单。
"""
from __future__ import annotations

import logging
import pathlib

from services.board_break import turnover

logger = logging.getLogger(__name__)

_REDLINE = (
    "> 红线声明：本报告筛选结果为 [事实]，打分与 PK 排名为 [判断]，"
    "非买卖建议、不预测价格目标；6% 参考位为用户既定规则的机械换算（收盘 × 1.06），"
    "非价格预测。"
)

_RULE_NOTE = (
    "> 用户既定打法转述：断板日涨幅 ≤6% 视为候选断板；隔日突破 6%、回踩后重新突破 6% "
    "为用户隔日盘中交易动作，本清单**不跟踪、不建池、不保留状态**，仅供次日观察参考。"
    "盘后筛选保留昨日连板≥2的原分支，另含连续四个开放日的"
    "“连板≥2→断板→反包首板→再断板”独立分支；两次断板均≤6%且未跌停。"
)

_DIMENSION_LABELS = {
    "main_sector": "主线板块",
    "increase": "增持/回购",
    "placement": "定增",
    "reduce": "减持",
    "announce": "其他重大公告",
    "earnings": "业绩",
    "gain10": "近期涨幅辨识度",
    "macd": "MACD零轴",
}

_REJECT_LABELS = {
    "lt_below_min": "连板数<2",
    "dirty_limit_times": "limit_times脏值",
    "non_main_board": "非主板",
    "st": "ST",
    "still_limit_up": "仍涨停（未断板）",
    "limit_down": "跌停",
    "bar_missing": "停牌或行情缺失",
    "pct_too_high": "断板日涨幅>6%",
}

_MISSING_STATUSES = ("missing", "source_failed")

# ② 候选表空态文案：按 scanner 的 empty_kind 三分语义区分「源本身无候选」与
# 「入口候选存在但全被规则剔除」，避免两种截然不同的空态共用一句模糊文案。
_EMPTY_KIND_MESSAGES = {
    "source_ok_empty": "今日无断板反包候选（昨日无连板≥2 的入口票）。",
    "rule_filtered_empty": "今日无断板反包候选（有入口票但全部被规则剔除，明细见脚注）。",
}
_DEFAULT_EMPTY_MSG = "今日无断板反包候选。"


def _fmt_num(value, spec: str = ".2f") -> str:
    if value is None:
        return "—"
    try:
        return format(value, spec)
    except (ValueError, TypeError):
        return str(value)


def _render_source_status_lines(sources: dict) -> list[str]:
    """数据完整性脚注用：`sources` 恒为 scanner 产出的 `{"ok": bool, "source": str}` 形状
    （正常报告可为ok或新分支降级的partial；核心source_failed由CLI单独渲染）。"""
    lines = []
    for name, v in (sources or {}).items():
        status = "成功" if v.get("ok") else "失败"
        src = v.get("source") or ""
        lines.append(f"  - {name}：{status}" + (f"（源={src}）" if src else ""))
    return lines


def _cell(x) -> str:
    """自由文本进 markdown 表格单元格前的转义：竖线会拆表格列，换行会打断行结构。

    门1 correctness 复查：`x is None` 须先兜底成空串——`c.get("name", "")` 这类
    default 只在**键缺失**时生效，若上游给出显式 `None`（如某些行业分类为空的
    个股），`str(None)` 会把字面量 "None" 渲染进表格单元格，而非期望的空白。

    门1 reuse 复查：`scripts/automations/four_trading_day_review.py` 的 `_md_cell`
    做同样的转义（也含 None 兜底，写法是 `.strip() or "-"`），两处小工具重复。
    未合并抽取的理由：对方模块与本服务无引用关系、抽取需新开
    `scripts/utils/markdown.py` 并改两处调用点，超出本轮门1 批次范围；
    defer——下次任一侧改动时顺手提取共享。
    """
    if x is None:
        return ""
    return str(x).replace("|", "｜").replace("\n", " ")


def _blank_wrapped(*msgs: str) -> list[str]:
    """空态提示块：空行 + 1~N 行消息 + 空行（候选表/打分依据明细两处空候选提示复用
    同一 shape）。门1 correctness 复查：候选表分支有两句话须相邻展示——若外部拼接
    额外一行再包一层空行，会在两句话之间插入多余空行；改为变参一次性传入两句
    话，保持它们相邻，同时仍与打分依据明细分支共用同一 helper。"""
    return ["", *msgs, ""]


def _pk_stats_phrase(attempted: int, total: int, invalid: int, valid_ratio: float) -> str:
    """PK 场次统计短语（熔断态与正常态收尾复用同一口径，防两处措辞漂移）。"""
    return f"已打 {attempted}/{total} 场，无效 {invalid} 场，有效率 {valid_ratio:.0%}"


_PK_MELT_REASONS = {
    "budget": "超过运行时限",
    "invalid_ratio": "全场无效比例过高",
    "model_invalid_ratio": "模型裁决无效比例过高",
}


def _pk_summary_lines(pk_result: dict | None) -> list[str]:
    """④ PK 理由段：区分未运行/熔断/未打/正常四态，正常态列每场有效理由。"""
    version = (pk_result or {}).get("policy_version", "")
    mode = "板块规则优先，其余LLM两两裁判" if version == "industry-bounds-sector-priority-v3" else "LLM 两两裁判"
    lines = [f"## PK 理由（{mode}，[判断]）", ""]
    if pk_result is None:
        lines.append("PK 未运行（`--no-llm` 或 LLM runner 不可用），无排名；加权分仅作参考。")
        return lines
    if pk_result.get("policy_version"):
        lines.append(f"评价口径：{_cell(pk_result['policy_version'])}；"
                     f"{_cell(pk_result.get('policy_summary', ''))}")
        lines.append("")
    status = pk_result.get("status")
    attempted = pk_result.get("attempted", 0)
    total = pk_result.get("total", 0)
    invalid = pk_result.get("invalid", 0)
    valid_ratio = pk_result.get("valid_ratio", 0.0)
    if "model_total" in pk_result:
        lines += [f"板块规则裁决 {pk_result['program_matches']} 场，"
                  f"模型有效裁决 {pk_result['model_valid']}/{pk_result['model_total']} 场。", ""]
    if status == "skipped":
        lines.append("候选不足 2 只，PK 未运行。")
        return lines
    if status == "melted":
        cause = _PK_MELT_REASONS.get(pk_result.get("melt_reason"), "预算超时或无效场占比过高")
        lines.append(
            f"PK 因{cause}熔断，未完赛（"
            f"{_pk_stats_phrase(attempted, total, invalid, valid_ratio)}）；"
            "本报告无正式排名，加权分仅作参考。"
        )
        return lines
    matches = pk_result.get("matches") or []
    valid_matches = [m for m in matches if m.get("state") == "valid"]
    if not valid_matches:
        lines.append("PK 已完赛，但暂无可展示的有效理由。")
        return lines
    for m in valid_matches:
        loser = m["b"] if m["winner"] == m["a"] else m["a"]
        reason = _cell(m.get("reason") or "（无理由）")
        lines.append(f"- {m['a']} vs {m['b']} → 胜者 {m['winner']}（负 {loser}）：{reason}")
    lines.append("")
    lines.append(f"（{_pk_stats_phrase(attempted, total, invalid, valid_ratio)}）")
    return lines


def _dimension_missing_counts(scored: list[dict]) -> dict:
    """跨候选聚合各维度 missing/source_failed 计数（数据完整性脚注用）。"""
    counts: dict[str, int] = {}
    for c in scored:
        for ev in c.get("evidences") or []:
            if ev.get("status") in _MISSING_STATUSES:
                dim = ev.get("dimension", "?")
                counts[dim] = counts.get(dim, 0) + 1
    return counts


def render_daily(result: dict, scored: list, pk_result: dict | None) -> str:
    date = result.get("date", "")
    prev_date = result.get("prev_trade_date", "")
    lines: list[str] = [
        f"# 断板反包观察清单 · {date}  [判断]",
        "",
        f"> 上一交易日（T-1）：{prev_date}",
        _RULE_NOTE,
        _REDLINE,
        "> 排名口径：全部候选参赛；总胜场→同胜场组完整交手胜场，仍相同则并列；同名次内代码仅供查找。PK未完成时无排名，加权分只作参考。",
        "",
    ]

    pk_status = pk_result.get("status") if pk_result else None
    ranks = pk_result.get("ranks") if (pk_result and pk_status == "ok") else None
    wins = pk_result.get("wins") if pk_result else {}

    # —— ② 候选表 ——
    lines.append("## 候选清单（按PK排名；加权分仅供参考）")
    if not scored:
        # 核心源失败由CLI分流；此处同时接受ok与新分支缺源的partial，后者不能报健康空榜。
        if result.get("status") == "partial":
            lines += _blank_wrapped("已核验范围暂无候选；反包后再断板分支存在缺口，不能认定全量无候选。")
        else:
            empty_msg = _EMPTY_KIND_MESSAGES.get(result.get("empty_kind"), _DEFAULT_EMPTY_MSG)
            if result.get("rebreak") is not None:
                empty_msg = "今日无断板反包候选（两分支已核验，筛选统计见脚注）。"
            lines += _blank_wrapped(
                empty_msg, "核心数据源全部成功，本次为真实空候选（非采集故障）。")
    else:
        lines += [
            "| 代码 | 名称 | 连板 | 断板日涨幅 | 收盘 | 6%参考位 | 行业 "
            "| PK胜场及排名[判断] | 加权分[参考] | 入选分支 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        scored = sorted(scored, key=lambda c: ((ranks or {}).get(c.get("code"), float("inf")), c.get("code", "")))
        for c in scored:
            code = c.get("code", "")
            pct_chg = _fmt_num(c.get("pct_chg"), ".2f")
            close = _fmt_num(c.get("close"), ".2f")
            ref_price = c.get("ref_price")
            ref_price_cell = _fmt_num(ref_price, ".2f") if isinstance(ref_price, (int, float)) else (ref_price or "—")
            total_cell = f"{c.get('total', 0.0):.1f}"
            if ranks is not None and code in ranks:
                rank_pk = ranks[code]
                pk_cell = f"{wins.get(code, 0)}胜（第{rank_pk}名）"
            else:
                pk_cell = "—"
            branch_label = "连续板断板"
            if c.get("branch") == "rebreak":
                prior = (c.get("pattern_evidence") or {}).get("prior_limit_times", "—")
                branch_label = f"反包后再断板（前段{prior}板）"
            lines.append(
                f"| {code} | {_cell(c.get('name', ''))} | {c.get('limit_times', '—')} | {pct_chg}% "
                f"| {close} | {ref_price_cell} | {_cell(c.get('industry', ''))} "
                f"| {pk_cell} | {total_cell} | "
                f"{branch_label} |"
            )
        lines.append("")

    factors = [card for card in scored if card.get('turnover')]
    if factors:
        lines += ['## 断板日换手率', '', '按当日 daily_basic 流通股本口径核验。换手限制独立于 PK 名次和加权分。', '']
        for card in factors:
            lines.append(f"- {_cell(card['name'])}（{card['code']}） · {turnover.label(card['turnover'])}")
        lines.append('')

    # —— ③ 每票打分依据明细 ——
    lines.append("## 打分依据明细（[判断]，0 分维度亦列出处；末行长周期乖离为 [事实] 展示项不计分）")
    if not scored:
        lines += _blank_wrapped("（无候选，无需展示打分依据）")
    for c in scored:
        lines.append(f"### {c.get('code', '')} {_cell(c.get('name', ''))}")
        evidence = c.get("pattern_evidence") or {}
        if c.get("branch") == "rebreak":
            lines.append(f"[事实] 反包后再断板：前段{evidence.get('prior_limit_times', '—')}板，"
                         f"昨日{c.get('limit_times', '—')}板；日期链："
                         + " → ".join(evidence.get("dates") or []) + "。")
        if "board_path" in c or "sector_context" in c:
            from services.board_break.pk_context import describe
            path_detail, sector_detail = describe(c)
            lines.append("[事实] PK涨停路径：" + _cell(path_detail))
            lines.append("[事实] PK板块证据：" + _cell(sector_detail))
        lines.append("| 维度 | 得分 | 依据 |")
        lines.append("| --- | --- | --- |")
        for ev in c.get("evidences") or []:
            dim_label = _DIMENSION_LABELS.get(ev.get("dimension"), ev.get("dimension", "?"))
            lines.append(f"| {dim_label} | {ev.get('score', 0.0):+.1f} | {_cell(ev.get('detail', ''))} |")
        # 长周期乖离：[事实] 展示行不计分（得分列恒 "—"）；文案由 scorer 拼好，
        # 与 evidences.detail 同"原样使用"契约
        lines.append(f"| 长周期乖离[事实] | — | {_cell(c.get('bias_detail', ''))} |")
        # 5/144/233 日均线位置（前复权口径）：[事实] 展示行不计分，出处老师课程方向判断体系。
        # 口径写进报告本体而非只写代码注释——读报告的人无从查看源码，
        # 三个扫描共用同一个 `5↑ 144↑ 233↓` 字符串，不注明就无法判断可比性。
        lines.append(f"| 均线位置5/144/233[事实]（前复权） | — | {_cell(c.get('ma_position_label', '—'))} |")
        lines.append("")

    # —— ④ PK 理由段 ——
    lines += _pk_summary_lines(pk_result)
    lines.append("")

    # —— ⑤ 脚注一：剔除统计 ——
    lines.append("## 脚注一：剔除统计")
    rejects = result.get("rejects") or {}
    if not rejects:
        lines.append("（无剔除记录）")
    else:
        for k, v in rejects.items():
            label = _REJECT_LABELS.get(k, k)
            if k == "lt_below_min" and result.get("rebreak") is not None:
                label = "原分支连板数<2（另由新分支核验，非最终剔除数）"
            lines.append(f"- {label}：{v} 只")
    lines.append("")

    # —— ⑤ 脚注二：数据完整性 ——
    lines.append("## 脚注二：数据完整性")
    lines.append(f"- 上一交易日（prev_trade_date）：{prev_date}")
    lines += _render_source_status_lines(result.get("sources") or {})
    repeated = result.get("rebreak")
    if repeated is not None:
        lines.append(f"- 反包后再断板分支：{repeated['status']}；"
                     f"日期链：{' → '.join(repeated.get('dates') or []) or '无需历史核验或日期缺口'}")
        for name, src in repeated.get("sources", {}).items():
            lines.append(f"  - {name}：{src.get('date')} / {src.get('source')} / "
                         + ("成功" if src.get("ok") else "失败"))
        for reason, count in repeated.get("rejects", {}).items():
            lines.append(f"  - 新分支筛除：{reason} × {count} 只")
        for gap in repeated.get("gaps", []):
            lines.append(f"  - 新分支缺口：{_cell(gap)}")
    if result.get("main_sector_degraded"):
        lines.append("- 主线板块：当日成交额集中度快照缺失，已回退最近一日（degraded）")
    missing_counts = _dimension_missing_counts(scored)
    lines.append("- 排名口径：all-candidates-pk-only-v1")
    if missing_counts:
        for dim, n in missing_counts.items():
            lines.append(f"- 维度缺失/源失败：{_DIMENSION_LABELS.get(dim, dim)} × {n} 只")
    else:
        lines.append("- 维度缺失/源失败：无")
    if any("board_path" in c or "sector_context" in c for c in scored):
        gaps = []
        for key, label in (("board_path", "涨停路径"), ("sector_context", "板块强弱")):
            affected = [str(c.get("code", "")) for c in scored
                        if (c.get(key) or {}).get("status") != "complete"]
            if affected:
                gaps.append(f"{label}部分覆盖/缺失 {len(affected)}只（{'、'.join(affected)}）")
        lines.append("- PK附加证据覆盖：" + ("；".join(gaps) if gaps else "完整"))
    # 长周期乖离是展示项（不入 evidences），缺失率不会进上面的维度统计——单列两行，
    # 让它与八维度处在同一可观测水位（次新股批量短样本/qfq 大面积失败时脚注可见）。
    # "单窗口缺失"用异或做全划分：正常契约下只有长窗口样本不足一种（bias60 缺 ⟹ bias120 必缺），
    # 但若上游契约破坏出现反向组合，也不会静默漏出统计。
    bias_all_missing = sum(1 for c in scored if c.get("bias60") is None and c.get("bias120") is None)
    bias_partial = sum(1 for c in scored if (c.get("bias60") is None) != (c.get("bias120") is None))
    if bias_all_missing:
        lines.append(f"- 长周期乖离（展示项）整体缺失 × {bias_all_missing} 只")
    if bias_partial:
        lines.append(f"- 长周期乖离（展示项）单窗口缺失 × {bias_partial} 只（通常为次新股长窗口样本不足）")
    if pk_result is not None:
        lines.append(
            f"- PK：状态={pk_result.get('status')}，无效场={pk_result.get('invalid', 0)}，"
            f"已打场次={pk_result.get('attempted', 0)}/{pk_result.get('total', 0)}"
        )
        excluded = pk_result.get("excluded") or []
        if excluded:
            lines.append(f"- PK 未进池（历史结果）：{'、'.join(excluded)}")
    else:
        lines.append("- PK：未运行")

    return "\n".join(lines)


def render_source_failed(result: dict) -> str:
    """核心数据源失败报告：不产出正常候选清单，只展示失败源与错误摘要。"""
    date = result.get("date", "")
    failed_sources = result.get("failed_sources") or {}
    lines = [
        f"# 断板反包 数据失败 · {date}  [事实]",
        "",
        "> 核心数据源失败，今日不产出候选清单，请人工核实数据源后用 `--date` 手动补跑。",
        "",
        "## 失败源明细",
    ]
    if isinstance(failed_sources, dict):
        for name, err in failed_sources.items():
            lines.append(f"- {name}：{err}")
    else:
        for name in failed_sources:
            lines.append(f"- {name}")
    return "\n".join(lines)


def render_push(result: dict, scored: list[dict], pk_result: dict | None) -> str:
    """既有摘要只展示PK前三名（含并列），无正式PK名次不生成替代榜。"""
    date = result["date"]
    if result.get("status") == "source_failed":
        sources = "、".join(_cell(name) for name in (result.get("failed_sources") or {}))
        detail = f"\n\n失败环节 · {sources}" if sources else ""
        return f"# 断板反包 · {date}\n\n**数据源失败，未完成筛选**{detail}\n"

    lines = [f"# 断板反包摘要 · {date} [判断]", "", f"**已核验候选 {len(scored)} 只**"]
    pk = pk_result or {}
    status = pk.get("status")
    ranks = (pk.get("ranks") or {}) if status == "ok" else {}
    wins = pk.get("wins") or {}
    by_code = {card["code"]: card for card in scored}
    preview = sorted((c for c in by_code.keys() & ranks.keys() if ranks[c] <= 3),
                     key=lambda c: (ranks[c], c))

    if preview:
        lines += ["", f"PK 前3名（含并列，同名次代码仅供查找） · 展示 {len(preview)}/{len(scored)} 只", ""]
        for code in preview:
            card = by_code[code]
            name = _cell(card.get("name")) or code
            parts = [f"**{name}**（{code}）"]
            if card.get("pct_chg") is not None:
                parts.append(f"断板日 {_fmt_num(card['pct_chg'], '+.2f')}%")
            if card.get('turnover'):
                parts.append('换手率 · ' + turnover.label(card['turnover']))
            if code in ranks:
                pk_label = f"PK 第 {ranks[code]}"
                if code in wins:
                    pk_label += f" · {wins[code]} 胜"
                parts.append(pk_label)
            parts.append(f"加权分参考 {_fmt_num(card.get('total'), '.1f')} 分")
            if card.get("branch") == "rebreak":
                parts.append("反包后再断板")
            lines.append("- " + " · ".join(parts))
    elif scored:
        lines += ["", "PK尚无正式名次，不生成替代排名；加权分仅在完整报告中作参考。"]

    alerts = []
    for card in scored:
        factor = card.get('turnover')
        if (factor and card['code'] not in preview
                and (factor['status'] != 'within_limit' or factor.get('band') in ('高换手风险', '强分歧'))):
            alerts.append(f"- {_cell(card['name'])}（{card['code']}）换手率 · {turnover.label(factor)}")
    if alerts:
        lines += ["", "其他候选换手风险" if preview else "候选换手风险", "", *alerts]

    notes = []
    if result.get("status") == "partial":
        notes.append("反包后再断板分支覆盖不全")
    if result.get("main_sector_degraded"):
        notes.append("当日主线快照缺失")
    if _dimension_missing_counts(scored):
        notes.append("部分评分维度缺数据")
    if any((card.get(key) or {}).get("status") != "complete"
           for card in scored if "board_path" in card or "sector_context" in card
           for key in ("board_path", "sector_context")):
        notes.append("PK 板块或涨停路径证据不全")
    if scored and not ranks:
        if status == "melted":
            cause = _PK_MELT_REASONS.get(pk.get("melt_reason"))
            reason = f"（{cause}）" if cause else ""
            notes.append(f"PK 未完赛{reason}，已打 {pk.get('attempted', 0)}/{pk.get('total', 0)} 场")
        else:
            notes.append("候选不足 2 只，PK 跳过" if status == "skipped" else "PK 未出名次")
    elif ranks and pk.get("invalid"):
        notes.append(f"PK 有 {pk['invalid']} 场无效")
    if notes:
        lines += ["", "提示 · " + "；".join(notes)]
    lines += ["", f"全量榜单与依据见本地 `data/reports/board-break/{date}.md`"]
    return "\n".join(lines) + "\n"


def save_report(md: str, date: str, out_root: str = "data/reports/board-break") -> pathlib.Path:
    """落盘 `<out_root>/<date>.md`；`out_root` 可注入供测试使用 `tmp_path`。

    对齐 `research_digest.renderer.write_md` 约定：mkdir + 写盘均纳入 try，失败带路径
    日志后原样 raise（不吞异常静默失败，落盘失败必须让调用方感知）。
    """
    path = pathlib.Path(out_root) / f"{date}.md"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(md, encoding="utf-8")
    except OSError as e:
        logger.error("[board-break] 落盘失败 %s: %s", path, e)
        raise
    return path
