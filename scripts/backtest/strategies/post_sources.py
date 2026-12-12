"""读取盘后已存在的三种凭据。只投影公开字段，不导出提示词、上下文或人工笔记。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256

from services.board_break_intraday.data import TZ, digest, limit_rows
from services.emotion_leader.history import _clean_limit_rows, normalize_code

from ..data.calendar import local, stamp


@dataclass(frozen=True)
class Item:
    code: str
    name: str
    reason: str
    ref: str
    selected: bool = True
    rank: int | None = None
    height: int | None = None
    role: str | None = None


@dataclass(frozen=True)
class Archive:
    origin: str
    version: str
    status: str
    at: datetime
    items: list[Item]
    details: dict = field(default_factory=dict)


def _file(m, path, clock=False):
    """把无独立完成回执的文件最后写入时刻也记入输入指纹。"""
    key = m.relative(path)
    raw = path.read_bytes()
    at = datetime.fromtimestamp(path.stat().st_mtime, TZ) if clock else None
    h = sha256(raw).hexdigest()
    m.track(key, h, at)
    return raw, h, at


def _report(m, path, day):
    raw, _, written = _file(m, path, True)
    md, h, at = _file(m, path.with_name(day + ".md"), True)
    doc = json.loads(raw)
    generated = stamp(doc["generated_at"])
    if (
        not local(day, "15:00") <= generated <= written
        or at < local(day, "15:00")
        or max(at, written).date().isoformat() != day
    ):
        raise ValueError("同日发布时点缺失或文件已跨日更新")
    return doc, md.decode(), h, max(written, at)


def trend(m, path, day):
    from services.trend_leader.observations import LABELS
    from services.trend_leader.review_evidence import validate

    doc, _, h, at = _report(m, path, day)
    d = validate(doc, day)
    if d.get("status") not in ("partial", "complete") or d["report_sha256"] != h:
        raise ValueError("趋势快照或报告校验失败")
    items = []
    for i, r in enumerate(d["observations"]):
        if r["label"] != LABELS[r["state"]]:
            raise ValueError("观察状态与当日标签冲突")
        items.append(
            Item(
                normalize_code(r["code"]),
                r["name"],
                r["label"],
                f"observations/{i}",
                r["state"] == "launched",
            )
        )
    return Archive(
        "archived_observation",
        d["schema"],
        d["status"],
        at,
        items,
        {"source_gaps": [f"原档有 {len(d['gaps'])} 项覆盖说明"] if d["gaps"] else []},
    )


def _heights(m, day):
    frame = m.summary(day)
    if frame is None:
        raise ValueError("同日涨停事实可用时刻未核实")
    # summary 同一只读事务内已检查双层信封的日期、写入与生成时刻。
    (raw,) = m.db.execute(
        "SELECT raw_data FROM daily_market WHERE date=?", (day,)
    ).fetchone()
    body = json.loads(raw)["raw_data"]
    if frame[0].date().isoformat() != day:
        raise ValueError("同日涨停事实补录或更新已跨日")
    try:
        original = limit_rows(body, day)
    except ValueError as exc:
        raise ValueError("同日涨停来源、日期、代码或名单覆盖异常") from exc
    rows, errors = _clean_limit_rows(body["limit_up"], day)
    if errors or len(rows) != len(original):
        raise ValueError("涨停事实缺项")
    m.track(
        "sqlite:daily_market:limit_up:" + day,
        digest(body["limit_up"]),
        frame[0],
        len(rows),
    )
    return frame[0], {r["code"]: r for r in rows if not r["is_st"]}


def emotion(m, path, day):
    d, md, _, at = _report(m, path, day)
    if (
        d["date"] != day
        or d["status"] not in ("ok", "complete", "partial")
        or not d["definition"].startswith("非ST二连板自动发现")
        or ("current_height" in d and d["current_height"]["as_of"] != day)
        or not isinstance(d["new_candidates"], list)
    ):
        raise ValueError("情绪归档错日、失败或定义不同")
    names = "、".join(r["name"] for r in d["new_candidates"])
    header = "- 新增二连板候选："
    if [s for s in md.splitlines() if s.startswith(header)] != [
        header + (names or "无")
    ]:
        raise ValueError("情绪报告和结构化名单不一致")
    known, heights = _heights(m, day)
    items = []
    for i, r in enumerate(d["new_candidates"]):
        code = normalize_code(r["code"])
        fact = heights.get(code)
        if not (
            fact
            and fact["name"] == r["name"]
            and fact["height"] == r["max_height"] == 2
            and r["launch_method"] == "limit_chain"
            and r["candidate_date"] == r["last_limit_up_date"] == day
            and r["launch_date"] in m.axis
            and r["launch_date"] < day
        ):
            raise ValueError("新增二连板与当日事实不符")
        items.append(
            Item(
                code, r["name"], "非 ST 当日新增二连板", f"new_candidates/{i}", height=2
            )
        )
    # 无独立不可变的发布回执。即使同日逐股相符也不提升至完整。
    return Archive(
        "archived_new_candidates",
        "emotion-new2-v1",
        "partial",
        max(known, at),
        items,
        {
            "source_status": d["status"],
            "source_gaps": ["情绪名单无独立摘要回执，已对照同日涨停事实"],
        },
    )


def proposal(m, path, day):
    from services.daily_leaders import llm

    folder = path.parent
    ident = folder.name
    receipt = m.read(path)
    raw, h, _ = _file(m, folder / "proposal.json")
    _, md, _ = _file(m, folder / "proposal.md")
    if receipt["sha256"] != {"proposal.json": h, "proposal.md": md}:
        raise ValueError("候选稿与回执摘要不符")
    doc = json.loads(raw)
    if not (
        re.fullmatch(r"[a-f0-9]{32}", ident)
        and receipt["run_id"] == doc["run_id"] == ident
        and receipt["date"] == doc["date"] == day
        and receipt["input_by"] == doc["input_by"]
        and receipt["input_by"]
    ):
        raise ValueError("候选稿身份不符")
    a = doc["llm_audit"]
    ready = doc.get("readiness") or {}
    if not (
        ready.get("status") == "ready"
        and ready["trade_date"] == day
        and 4000 <= ready["quote_count"] <= ready["universe_count"]
        and all(
            doc["candidate_policy"][k] is True
            for k in (
                "history_context_only",
                "teacher_context_only",
                "backups_observation_only",
            )
        )
        and doc["llm_status"]["ok"] is True
        and a["status"]["ok"] is True
        and a["input_date"] == day
        and a["prompt_version"] == "daily-leaders-market-only-v3"
        and sha256(a["prompt"].encode()).hexdigest() == a["prompt_sha256"]
    ):
        raise ValueError("候选稿盘后覆盖、提示版本或模型状态不足")
    at = stamp(receipt["created_at"])
    start, finish = stamp(a["started_at"]), stamp(a["completed_at"])
    if (
        not local(day, "15:00")
        <= stamp(ready["post_generated_at"], naive=TZ)
        <= start
        <= finish
        <= at
    ):
        raise ValueError("候选稿时序非法")
    result = llm._parse_json_object(a["response_text"])
    if not isinstance(result, dict):
        raise TypeError("缺少历史模型原始结果")
    items = []
    for group in ("top_leaders", "backup_candidates"):
        if not isinstance(doc[group], list):
            raise TypeError("候选名单格式非法")
        for i, r in enumerate(doc[group]):
            key = llm._candidate_key(r)
            check = {}
            if (
                not key
                or not llm._apply_llm_judgement(check, result.get(key))
                or r["code"] != r["stock_code"]
                or check["llm_role"] != r["llm_role"]
                or check["llm_rank"] != r["llm_rank"]
            ):
                raise ValueError("候选稿股票、角色或排名与历史模型结果不一致")
            primary = group == "top_leaders"
            items.append(
                Item(
                    normalize_code(r["code"]),
                    r["stock"],
                    "候选稿主名单" if primary else "备选仅观察",
                    f"{group}/{i}",
                    primary,
                    check["llm_rank"],
                    role=check["llm_role"],
                )
            )
    return Archive(
        "archived_proposal",
        a["prompt_version"],
        "complete",
        at,
        items,
        {
            "provider": a["provider"],
            "model": a["model"],
            "model_status": "complete",
            "model_end": finish.isoformat(),
            "started_at": start.isoformat(),
            "elapsed_s": (finish - start).total_seconds(),
        },
    )
