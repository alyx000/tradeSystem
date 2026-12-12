from __future__ import annotations

import html
from typing import Any

from services.daily_leaders.models import (
    BOARD_TYPES,
    LEADER_ROLES,
    MAX_CONFIRMATION_CANDIDATES,
)
from services.daily_leaders.llm import (
    MAX_RISK_FLAGS,
    is_safe_llm_reason,
    is_safe_llm_risk_flag,
)
from services.daily_leaders.selection import candidate_review_status, stock_identity_key


KNOWN_LLM_FAILURE_REASONS = {
    "auth_required",
    "disabled",
    "empty_mapping",
    "empty_output",
    "exception",
    "incomplete_mapping",
    "invalid_json",
    "invalid_mapping",
    "missing_status",
    "nonzero_exit",
    "quota_exhausted",
    "timeout",
    "teacher_context_in_judgement",
    "unknown_error",
}
CANDIDATE_LIMIT_FIELDS = {
    "deduped_count",
    "duplicate_trimmed_count",
    "final_count",
    "max_candidates",
    "original_count",
    "review_pool_count",
    "review_pool_trimmed_count",
    "sector_role_trimmed_count",
    "stock_duplicate_trimmed_count",
    "trimmed_count",
}


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def _count(value: Any) -> int | None:
    try:
        count = int(value)
    except (TypeError, ValueError):
        return None
    return count if count >= 0 else None


def _plain_evidence(value: Any) -> str:
    text = html.escape(" ".join(str(value or "").split()))
    for char in ("\\", "`", "*", "_", "[", "]", "!"):
        text = text.replace(char, "\\" + char)
    return text


def _render_evidence_details(item: dict[str, Any], *, include_teacher: bool = True) -> list[str]:
    lines = []
    teacher = item.get("teacher_evidence")
    if include_teacher and isinstance(teacher, dict):
        lines.append(f"- 老师观点范围：个股 {_plain_evidence(teacher.get('stock_status'))}；板块 {_plain_evidence(teacher.get('sector_status'))}")
        for row in teacher.get("evidence") or []:
            note = row.get("note") or {}
            scope = "个股" if row.get("scope") == "stock" else "板块"
            quote = row.get("quote") or "仅来源标签匹配，无对应正文原句"
            lines.append(f"  - [老师观点] {scope}／{_plain_evidence(row.get('status'))} · "
                         f"{_plain_evidence(note.get('date') or '日期缺失')} · "
                         f"{_plain_evidence(note.get('teacher_name'))} · teacher_notes#{_plain_evidence(note.get('id'))}：{_plain_evidence(quote)}")
    card = item.get("role_evidence")
    if isinstance(card, dict):
        capacity = card.get("capacity") or {}
        complete = capacity.get("status") == "complete"
        own_amount = capacity.get("amount_yi")
        max_amount = capacity.get("max_amount_yi")
        own_label = f"{own_amount} 亿" if own_amount is not None else "待核"
        max_label = f"{max_amount} 亿" if max_amount is not None else "待核"
        tie_label = ("最高额并列" if capacity.get("tied") else "最高额未并列") if complete else "并列状态待核"
        max_scope = "候选最高" if complete else "已知样本最高"
        lines.append(f"- 比较范围：[事实] 同板块已准入候选 {card.get('peer_count')} 只；不代表全板块覆盖。")
        lines.append(f"- 容量对照：[事实] 本票 {own_label}／{max_scope} {max_label}；"
                     f"{tie_label}；{'覆盖完整' if complete else '覆盖有缺口'}。")
        lines.append("- 趋势证据：未计算，缺少可核验的多日日线证据。")
    if item.get("role_evidence_gap"):
        lines.append(f"- 属性证据缺口：[判断] {_plain_evidence(item['role_evidence_gap'])}")
    return lines


def _render_candidate_limit(candidate_limit: dict[str, Any]) -> str:
    role_aware_keys = {
        "review_pool_count",
        "sector_role_trimmed_count",
        "stock_duplicate_trimmed_count",
        "final_count",
    }
    if role_aware_keys.intersection(candidate_limit):
        parts: list[str] = []
        fields = (
            ("original_count", "原始候选 {} 条"),
            ("deduped_count", "按股票去重后 {} 条"),
            ("review_pool_count", "LLM 复核池 {} 条"),
            ("sector_role_trimmed_count", "同板块同属性收敛 {} 条"),
            ("stock_duplicate_trimmed_count", "股票重复收敛 {} 条"),
            ("backup_count", "观察备选 {} 条（不参与确认）"),
            ("excluded_count", "复核剔除 {} 条"),
            ("final_count", "最终候选 {} 条"),
            ("max_candidates", "硬上限 {} 条"),
        )
        for key, template in fields:
            count = _count(candidate_limit.get(key)) if key in candidate_limit else None
            if count is not None:
                parts.append(template.format(count))
        return f"> 候选收敛：[判断] {'，'.join(parts)}。" if parts else ""

    trimmed_count = _count(candidate_limit.get("trimmed_count"))
    if not trimmed_count:
        return ""
    parts = []
    original_count = _count(candidate_limit.get("original_count"))
    deduped_count = _count(candidate_limit.get("deduped_count"))
    max_candidates = _count(candidate_limit.get("max_candidates"))
    if original_count is not None:
        parts.append(f"原始候选 {original_count} 条")
    if deduped_count is not None:
        parts.append(f"按股票去重后 {deduped_count} 条")
    if max_candidates is not None:
        parts.append(f"展示前 {max_candidates} 条")
    parts.append(f"已折叠 {trimmed_count} 条")
    return f"> 候选收敛：[判断] {'，'.join(parts)}。"


def _has_verified_role_aware_metadata(proposal: dict[str, Any], leaders: Any) -> bool:
    if not isinstance(leaders, list):
        return False
    candidate_limit = proposal.get("candidate_limit")
    if not isinstance(candidate_limit, dict):
        return False
    if not CANDIDATE_LIMIT_FIELDS.issubset(candidate_limit):
        return False
    if any(
        type(candidate_limit[field]) is not int or candidate_limit[field] < 0
        for field in CANDIDATE_LIMIT_FIELDS
    ):
        return False
    llm_status = proposal.get("llm_status")
    if (
        not isinstance(llm_status, dict)
        or type(llm_status.get("ok")) is not bool
        or llm_status.get("ok") is not False
    ):
        return False
    max_candidates = candidate_limit.get("max_candidates")
    original_count = candidate_limit.get("original_count")
    deduped_count = candidate_limit.get("deduped_count")
    review_pool_count = candidate_limit.get("review_pool_count")
    final_count = candidate_limit.get("final_count")
    if not 1 <= max_candidates <= MAX_CONFIRMATION_CANDIDATES:
        return False
    if final_count != len(leaders):
        return False
    if final_count > max_candidates or final_count > MAX_CONFIRMATION_CANDIDATES:
        return False
    if not original_count >= deduped_count >= review_pool_count >= final_count:
        return False
    if candidate_limit.get("duplicate_trimmed_count") != original_count - deduped_count:
        return False
    if candidate_limit.get("review_pool_trimmed_count") != original_count - review_pool_count:
        return False
    if candidate_limit.get("trimmed_count") != original_count - final_count:
        return False

    seen_stocks: set[str] = set()
    seen_sector_roles: set[tuple[str, str]] = set()
    for item in leaders:
        if not isinstance(item, dict):
            return False
        leader_role = item.get("leader_role")
        if leader_role not in LEADER_ROLES:
            return False
        if item.get("attribute_type") != leader_role:
            return False
        if type(item.get("is_new")) is not bool:
            return False
        if item.get("selection_basis") != "deterministic_fallback":
            return False
        if "board_type" in item and item.get("board_type") not in BOARD_TYPES:
            return False

        stock_key = stock_identity_key(item)
        if not stock_key or stock_key in seen_stocks:
            return False
        seen_stocks.add(stock_key)

        sector = " ".join(str(item.get("sector") or "").split())
        sector_role = (sector, leader_role)
        if not sector or sector_role in seen_sector_roles:
            return False
        seen_sector_roles.add(sector_role)
    return True


def render_markdown(proposal: dict[str, Any], *, compact: bool = False) -> str:
    date = _text(proposal.get("date")).strip() or "未注明日期"
    raw_leaders = proposal.get("top_leaders")
    all_leaders = raw_leaders if isinstance(raw_leaders, list) else []
    legacy_status_items = [item for item in all_leaders if candidate_review_status(item)]
    leaders = [item for item in all_leaders if not candidate_review_status(item)]
    raw_backups = proposal.get("backup_candidates")
    backups = [item for item in raw_backups if isinstance(item, dict)] if isinstance(raw_backups, list) else []
    backups.extend(item for item in legacy_status_items if candidate_review_status(item) == "备选")

    lines = [
        f"# 每日最票候选确认稿 · {date}",
        "",
        ("> 待人工确认，仅供复盘。" if compact else
         "> 风险提示：以下内容仅用于复盘确认与资料整理，不构成买卖建议，不提供价格目标或仓位建议；是否录入由用户人工确认。"),
    ]
    llm_status = proposal.get("llm_status") if isinstance(proposal.get("llm_status"), dict) else {}
    reuse = proposal.get("llm_reuse") or {}
    if reuse.get("status") == "reused":
        lines.extend(["", "> 评选复用：市场输入、模型配置与规则相同，复用已验证结果；本次未重新调用模型，老师对照按本次资料更新。"])
    elif reuse.get("refresh_requested"):
        lines.extend(["", "> 重新评选：本次显式请求重新调用模型，结果可能变化；旧版本已保留。"])
    if llm_status and not llm_status.get("ok"):
        raw_reason = _text(llm_status.get("reason")).strip()
        reason = raw_reason if raw_reason in KNOWN_LLM_FAILURE_REASONS else "unknown_error"
        verified_metadata = _has_verified_role_aware_metadata(proposal, raw_leaders)
        suffix = (
            "已按确定性板块/属性规则兜底收敛，仍需人工确认。"
            if verified_metadata
            else "旧候选稿未验证新收敛规则，需人工复核。"
        )
        if reason == "disabled":
            warning = f"> LLM 复核已主动跳过：[判断] disabled；{suffix}"
        else:
            warning = f"> LLM 复核未完成：[判断] {reason}；{suffix}"
        lines.extend(
            [
                "",
                warning,
            ]
        )
    candidate_filters = proposal.get("candidate_filters") if isinstance(proposal.get("candidate_filters"), dict) else {}
    min_amount_yi = candidate_filters.get("min_amount_yi")
    try:
        min_amount_yi_float = float(min_amount_yi)
    except (TypeError, ValueError):
        min_amount_yi_float = None
    if min_amount_yi_float is not None and not compact:
        lines.extend(
            [
                "",
                f"> 候选过滤：[判断] 已过滤成交额低于 {min_amount_yi_float:.1f} 亿或缺少可验证成交额的个股。",
            ]
        )
    candidate_policy = proposal.get("candidate_policy") or {}
    teacher_context_only = isinstance(candidate_policy, dict) and candidate_policy.get("teacher_context_only") is True
    if not compact and isinstance(candidate_policy, dict) and candidate_policy.get("history_context_only") is True:
        lines.extend(
            [
                "",
                "> 候选依据：[判断] 历史最票仅作身份与曾入选对照，不独立产生当日候选；须重新命中当日复盘预填、涨幅强度或资金流领涨。",
            ]
        )
    evidence_version = candidate_policy.get("evidence_version") if isinstance(candidate_policy, dict) else None
    lines.extend(
        [
            "",
            ("> 属性口径：[判断] 容量领先仅为同板块已准入候选内比较，不代表全板块第一；多日趋势未计算，不授予趋势中军。"
             if evidence_version == 1 else
             "> 旧版属性口径：[判断] 确定性兜底的“趋势中军”仅指同板块候选中的成交额容量领先，未验证趋势形态；仍需人工确认。"),
        ]
    )
    candidate_limit = proposal.get("candidate_limit") if isinstance(proposal.get("candidate_limit"), dict) else {}
    summary = _render_candidate_limit(candidate_limit)
    if legacy_status_items:
        summary = (
            f"> 旧稿展示隔离：候选条目 {len(leaders)} 条，"
            f"备选或剔除 {len(legacy_status_items)} 条；原稿统计不作为当前可确认数量。"
        )
    if summary and not compact:
        lines.extend(
            [
                "",
                summary,
            ]
        )
    lines.extend(["", "## 候选条目"])
    if legacy_status_items:
        lines.extend([
            "", "> 旧稿含备选或剔除项，已在展示中隔离；整份旧稿不可直接确认，请重新生成候选稿。",
        ])

    skipped = proposal.get("skipped") if isinstance(proposal.get("skipped"), dict) else {}
    if skipped:
        reason = _text(skipped.get("reason")).strip() or "unknown"
        prev_trade_date = _text(skipped.get("prev_trade_date")).strip()
        lines.append("")
        lines.append(f"- 跳过原因：[判断] {reason}")
        if prev_trade_date:
            lines.append(f"- 上一交易日：{prev_trade_date}")

    if not leaders:
        lines.append("")
        lines.append("- 暂无候选。")

    for index, item in enumerate(leaders, start=1):
        stock = _text(item.get("stock")).strip() or "未命名标的"
        sector = _text(item.get("sector")).strip() or "未分类"
        attribute_type = _text(item.get("attribute_type")).strip()
        attribute = _text(item.get("attribute")).strip() or "未注明属性"
        llm_role = _text(item.get("llm_role")).strip()
        leader_role = next(
            (
                role
                for role in (
                    _text(item.get("leader_role")).strip(),
                    llm_role,
                    attribute_type,
                )
                if role in LEADER_ROLES
            ),
            "未注明",
        )
        board_type = next(
            (
                board
                for board in (
                    _text(item.get("board_type")).strip(),
                    attribute_type,
                    llm_role,
                )
                if board in BOARD_TYPES
            ),
            "未注明",
        )
        legacy_attribute = (
            attribute_type
            if attribute_type and attribute_type not in LEADER_ROLES | BOARD_TYPES
            else ""
        )
        selection_basis = _text(item.get("selection_basis")).strip()
        selection_basis_label = {
            "llm": "LLM复核",
            "deterministic_fallback": "确定性兜底",
        }.get(selection_basis, selection_basis or "未注明")
        clarity = _text(item.get("clarity")).strip() or "未注明"
        position = _text(item.get("position")).strip() or "未注明"
        is_new = "是" if item.get("is_new") else "否"
        teacher_alignment = _text(item.get("teacher_alignment")).strip() or "未提及"
        raw_llm_reason = item.get("llm_reason")
        llm_reason = (
            raw_llm_reason.strip()
            if is_safe_llm_reason(raw_llm_reason)
            else ""
        )
        unsafe_llm_reason = bool(raw_llm_reason) and not llm_reason
        llm_rank = _text(item.get("llm_rank")).strip()
        llm_display_role = llm_role if llm_role in LEADER_ROLES else ""
        raw_risk_flags = item.get("risk_flags") or []
        risk_flags_valid = (
            isinstance(raw_risk_flags, list)
            and len(raw_risk_flags) <= MAX_RISK_FLAGS
            and all(is_safe_llm_risk_flag(flag) for flag in raw_risk_flags)
        )
        risk_flags = (
            [flag.strip() for flag in raw_risk_flags]
            if risk_flags_valid
            else []
        )
        unsafe_risk_flags = bool(raw_risk_flags) and not risk_flags_valid

        if compact:
            indent = " " * (len(str(index)) + 2)
            lines.extend([
                "",
                f"{index}. **{_plain_evidence(stock)}｜{_plain_evidence(sector)}｜[判断] {leader_role}**",
            ])
            # Long model explanations remain intact in JSON. Use the existing
            # short attribute summary instead of truncating a qualification.
            reason = llm_reason if llm_reason and len(llm_reason) <= 80 else attribute
            lines.append(f"{indent}- 要点：[判断] {_plain_evidence(reason)}")
            if unsafe_llm_reason:
                lines.append(f"{indent}- 旧稿理由格式不安全，已隐藏。")
            if risk_flags:
                lines.append(f"{indent}- 风险：[判断] {_plain_evidence('、'.join(risk_flags))}")
            elif unsafe_risk_flags:
                lines.append(f"{indent}- 风险：[判断] 旧稿内容格式不安全，已隐藏。")
            if item.get("role_evidence_gap"):
                lines.append(f"{indent}- 证据缺口：[判断] {_plain_evidence(item['role_evidence_gap'])}")
            continue

        lines.extend(
            [
                "",
                f"### {index}. {stock}｜{sector}",
                f"- 最票属性：{leader_role}",
                f"- 板型：{board_type}",
                f"- 入选方式：[判断] {selection_basis_label}",
                f"- 属性说明：{attribute}",
                f"- 清晰度：{clarity}",
                f"- 位置：{position}",
                f"- 新候选：{is_new}",
                *([] if teacher_context_only else [f"- 老师观点对照：{teacher_alignment}"]),
            ]
        )
        if legacy_attribute:
            lines.append(f"- 历史属性：{legacy_attribute}")
        lines.extend(_render_evidence_details(item, include_teacher=not teacher_context_only))
        if llm_rank and llm_display_role:
            lines.append(f"- LLM裁判：[判断] 排序 {llm_rank} / 最票属性 {llm_display_role}")
        elif llm_rank:
            lines.append(f"- LLM裁判：[判断] 排序 {llm_rank}")
        elif llm_display_role:
            lines.append(f"- LLM裁判：[判断] 最票属性 {llm_display_role}")
        if risk_flags:
            flags = "、".join(risk_flags)
            if flags:
                lines.append(f"- 风险标签：[判断] {flags}")
        elif unsafe_risk_flags:
            lines.append("- 风险标签：[判断] 旧稿内容格式不安全，已隐藏。")
        if llm_reason:
            lines.append(f"- LLM 辅助理由：[判断] {llm_reason}")
        elif unsafe_llm_reason:
            lines.append("- LLM 辅助理由：[判断] 旧稿内容格式不安全，已隐藏。")

        lines.append("- 证据：")
        evidence = item.get("evidence") or []
        if not evidence:
            lines.append("  - [判断] 暂无结构化证据，需人工复核。")
        for evidence_item in evidence:
            label = _text(evidence_item.get("label")).strip() or "[判断]"
            text = _text(evidence_item.get("text")).strip() or "未填写"
            lines.append(f"  - {label} {text}")

    if backups:
        lines.extend(["", "## 观察备选（不参与确认）", "",
                      ("> 仅供观察，原因详见完整证据。" if compact else
                       "> 以下条目证据不足，仅保留观察原因，不授予最票属性，不随“全部录入”写入。"), ""])
        seen_backups: set[str] = set()
        for item in backups:
            if candidate_review_status(item) == "剔除":
                continue
            identity = stock_identity_key(item)
            if identity in seen_backups:
                continue
            seen_backups.add(identity)
            stock = _text(item.get("stock")).strip() or "未命名标的"
            sector = _text(item.get("sector")).strip() or "未分类"
            reason = item.get("llm_reason")
            reason = reason.strip() if is_safe_llm_reason(reason) else "缺乏足够最票证据，需重新复核。"
            if compact:
                lines.append(f"- {_plain_evidence(stock)}｜{_plain_evidence(sector)}")
            else:
                lines.extend(["", f"### 观察：{stock}｜{sector}",
                              "- 状态：[判断] 备选", f"- 降级原因：[判断] {reason}"])
                lines.extend(_render_evidence_details(item, include_teacher=not teacher_context_only))

    if teacher_context_only and not compact:
        lines.extend(["", "## 老师观点对照（不参与评选）", "",
                      "> 以下资料在名单确定后附加，仅供查阅；提及与否不影响排序、属性或风险标签。"])
        comparison = proposal.get("teacher_comparison") or {}
        if comparison.get("status") != "complete":
            lines.append("- 对照资料缺失或读取失败，保留市场事实评选结果。")
        else:
            for item in comparison.get("items") or []:
                lines.append(f"\n### {_plain_evidence(item.get('stock'))}｜{_plain_evidence(item.get('sector'))}")
                lines.extend(_render_evidence_details(item))

    hithink_comp = proposal.get("hithink_comparison")
    if isinstance(hithink_comp, dict) and hithink_comp.get("items") and not compact:
        lines.extend(["", "## 同花顺人气 / 游资 / 异动对照（不参与评选）", "",
                      "> 以下资料来自同日盘后同花顺增量快照，仅在名单确定后附加查阅；不影响准入、排序、属性或 LLM 复核。"])
        for item in hithink_comp.get("items") or []:
            lines.append(f"\n### {_plain_evidence(item.get('stock'))}｜{_plain_evidence(item.get('sector'))}")
            if item.get("hot_rank") is not None:
                lines.append(f"- [事实] 同花顺热股榜排名：第 {item['hot_rank']} 名")
            hm_groups = item.get("hot_money_groups") or []
            if hm_groups:
                grp_text = "、".join(_plain_evidence(g.get("name")) for g in hm_groups if g.get("name"))
                lines.append(f"- [事实] 同花顺龙虎榜游资席位：{grp_text}")
            for anom in item.get("anomalies") or []:
                kw = "、".join(anom.get("keywords") or []) or anom.get("summary") or ""
                lines.append(
                    f"- [来源陈述] 异动归因（{_plain_evidence(anom.get('tag_name'))}）：{_plain_evidence(kw)}"
                )

    if compact:
        comparison = proposal.get("teacher_comparison") or {}
        if teacher_context_only and comparison.get("status") != "complete":
            lines.extend(["", "> 老师对照资料缺失或读取失败；不影响市场评选。"])
        lines.extend(["", "完整证据、老师对照与筛选记录保留在同日 JSON（daily-leaders show --date " + date + " --json）。"])

    if leaders and not legacy_status_items and compact:
        lines.extend(["", "可回复：确认，全部录入／确认录入第 N 条／跳过（备选不录入）。"])
    elif leaders and not legacy_status_items:
        lines.extend([
            "", "## 确认方式", "",
            "- 可回复：确认，全部录入（仅上方候选条目，不含观察备选）",
            "- 可回复：确认录入第 1 条",
            "- 可回复：跳过，并说明原因",
        ])
    elif not leaders:
        lines.extend(["", "- 当前没有可确认的最票候选。"])
    return "\n".join(lines).rstrip() + "\n"
