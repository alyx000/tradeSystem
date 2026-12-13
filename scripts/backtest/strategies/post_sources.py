"""读取盘后已存在的三种凭据。只投影公开字段，不导出提示词、上下文或人工笔记。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256

from services.board_break_intraday.data import TZ, digest, limit_rows
from services.emotion_leader.history import (
    _clean_limit_rows,
    _front_codes,
    normalize_code,
)
from utils.limit_identity import verified_streak

from ..data.calendar import local, stamp
from ..data.point_in_time import completed_source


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


def _limit_up_facts(m, day):
    """保留完整收盘榜，候选筛选与次日晋级核对使用不同范围。"""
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
    return frame[0], rows, body["limit_up"]


def verified_limit_count(m, day, codes, height, asof):
    """用原始行校验入选股的连板数，保留前排和来源的核验标记。"""
    known, _, block = _limit_up_facts(m, day)
    if known > asof or not completed_source(block) or type(block["count"]) is not int:
        raise ValueError("涨停榜不完整或尚不可见")
    matches = [r for r in block["stocks"] if r["code"] in codes]
    if any(verified_streak(r, block["_source"])[0] != height for r in matches):
        raise ValueError("连板高度未核实或与原名单不一致")
    return len(matches)


def _heights(m, day):
    known, rows, _ = _limit_up_facts(m, day)
    top = _front_codes(rows)
    return known, {
        r["code"]: r for r in rows if not r["is_st"] and r["code"] not in top
    }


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
            and not r.get("promoted_date")
            # 生产会对已满足自动发现条件的标的附加人工元信息，不改变晋级日。
            # 拒绝纯人工对象、状态矛盾或事后标注，附加信息不进入信号或排序。
            and (
                (
                    r.get("manual_confirmed", False) is False
                    and not r.get("manual_last_seen_date")
                )
                or (
                    r.get("manual_confirmed") is True
                    and r.get("manual_last_seen_date") in m.axis
                    and r["manual_last_seen_date"] <= day
                )
            )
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
    from services.daily_leaders.readiness import MIN_QUOTES

    from .leader_audit import verify_selection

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
    at = stamp(receipt["created_at"])
    if at.date().isoformat() > day:
        return Archive("archived_proposal", "postdated", "skipped", at, [])
    a = doc["llm_audit"]
    ready = doc.get("readiness") or {}
    if not (
        ready.get("status") == "ready"
        and ready["trade_date"] == day
        and type(ready["quote_count"]) is type(ready["universe_count"]) is int
        and MIN_QUOTES <= ready["quote_count"] <= ready["universe_count"]
        and ready["quote_count"] / ready["universe_count"] >= 0.98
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
    start, finish = stamp(a["started_at"]), stamp(a["completed_at"])
    if (
        not local(day, "16:00")
        <= stamp(ready["post_generated_at"], naive=TZ)
        <= start
        <= finish
        <= at
    ):
        raise ValueError("候选稿时序非法")
    verify_selection(doc, day)
    items = []
    for group in ("top_leaders", "backup_candidates"):
        for i, r in enumerate(doc[group]):
            primary = group == "top_leaders"
            items.append(
                Item(
                    normalize_code(r["code"]),
                    r["stock"],
                    "候选稿主名单" if primary else "备选仅观察",
                    f"{group}/{i}",
                    primary,
                    r["llm_rank"],
                    role=r["llm_role"],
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
