"""每日最票按历史模型映射复用生产的入围、证据降级、去重与计数。"""

from __future__ import annotations

import re

from ..data.calendar import local, stamp
from ..data.sources import INVALID


def verify_selection(doc, day):
    from services.daily_leaders import llm, service

    audit = doc["candidate_audit"]
    evidence = doc["llm_audit"]
    raw = audit["admitted_candidates"]
    if (
        doc["candidate_policy"]["evidence_version"] != 1
        or not isinstance(raw, list)
        or not raw
        or any(r["code"] != r["stock_code"] for r in raw)
    ):
        raise ValueError("准入候选或证据版本异常")
    pool = service.prepare_llm_review_pool(service.attach_role_evidence(raw, day))
    if (
        pool != audit["review_pool"]
        or llm._build_prompt({"date": day, "top_leaders": pool}) != evidence["prompt"]
    ):
        raise ValueError("入围原档或模型输入与准入候选不符")
    mapped = llm._parse_json_object(evidence["response_text"])
    keys = [llm._candidate_key(r) for r in pool]
    if (
        not isinstance(mapped, dict)
        or not all(keys)
        or len(keys) != len(mapped)
        or set(keys) != set(mapped)
    ):
        raise ValueError("历史模型未覆盖同一组唯一候选")
    for row, key in zip(pool, keys, strict=True):
        if not llm._apply_llm_judgement(row, mapped[key]):
            raise ValueError("历史模型名单格式非法")
    reviewed = service.enforce_role_evidence(llm._sort_with_llm(pool), llm_ok=True)
    if reviewed != audit["reviewed_candidates"]:
        raise ValueError("角色、名次或降级与审核记录不符")
    limits = doc["candidate_limit"]
    maximum = limits["max_candidates"]
    chosen, stats = service.select_confirmation_candidates(
        reviewed, max_candidates=maximum, llm_ok=True
    )
    backups = [
        {
            **r,
            "review_status": "备选",
            "leader_role": None,
            "attribute_type": None,
            "selection_basis": "observation_only",
        }
        for r in reviewed
        if service.candidate_review_status(r) == "备选"
    ]
    if (
        service._without_internal_fields(chosen) != doc["top_leaders"]
        or service._without_internal_fields(backups) != doc["backup_candidates"]
    ):
        raise ValueError("最终主名单或备选与生产筛选结果冲突")
    dedup, trim = service._raw_stock_counts(raw)
    expected = {
        **stats,
        "max_candidates": maximum,
        "original_count": len(raw),
        "deduped_count": dedup,
        "duplicate_trimmed_count": trim,
        "trimmed_count": len(raw) - len(chosen),
        "review_pool_trimmed_count": len(raw) - len(pool),
        "backup_count": len(backups),
        "excluded_count": sum(
            service.candidate_review_status(r) == "剔除" for r in reviewed
        ),
    }
    if limits != expected or any(type(v) is not int for v in limits.values()):
        raise ValueError("候选筛选各阶段计数冲突")


def readiness_stop(m, path, day):
    """核对原服务的同日停发回执，忽略跨日、非自动任务与不合法的停止记录。"""
    if not path.is_file():
        return None
    ref = str(path.relative_to(m.base))
    try:
        r = m.read(path)
        at = stamp(r["stopped_at"])
        if (
            r["date"] == day
            and r["state"] == "blocked"
            and r["input_by"] == "launchd"
            and type(r["attempts"]) is int
            and r["attempts"] > 0
            and at >= local(day, "16:00")
            and at.date().isoformat() == day
            and re.fullmatch(r"[\w-]{1,60}", r["source"])
            and isinstance(r["reason"], str)
            and r["reason"]
        ):
            reason = (
                r["reason"]
                if re.fullmatch(r"[\u4e00-\u9fff、]{1,50}", r["reason"])
                else "未通过输入检查"
            )
            return {
                "attempts": r["attempts"],
                "finished_at": at.isoformat(),
                "evidence": ref,
                "source_status": "blocked",
                "reason": f"{r['source']} · {reason}",
            }
    except INVALID:
        m.missing(ref, "停发回执无法读取")
    return None
