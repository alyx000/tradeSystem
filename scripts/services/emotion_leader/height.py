"""独立的当日非 ST 连板高度事实，不依赖此前突破比较窗口。"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import yaml

from services.emotion_leader.history import _clean_limit_rows, normalize_code
from services.emotion_leader.recovery import read_recovered_limits


def current_height_from_payload(payload: object, target_date: str) -> dict:
    """只认同日完整逐股涨停事实；完整空样本为 0，缺源保持 None。"""
    base = {
        "as_of": target_date, "source_status": "missing-data",
        "current_max_height": None, "source": "daily_market.raw_data.limit_up",
        "reason": "当日涨停事实缺失",
    }
    if not isinstance(payload, dict):
        return base
    raw = payload.get("raw_data", payload)
    if not isinstance(raw, dict):
        return base
    # SQL 日期键或文件名不是信封内部日期的替代品；显式冲突一律拒绝。
    dates = [p.get("date") for p in (payload, raw) if "date" in p]
    if not dates or any(d != target_date for d in dates):
        return {**base, "source_status": "source_failed", "reason": "涨停事实日期缺失或错位"}
    section = raw.get("limit_up")
    rows, errors = _clean_limit_rows(section, target_date)
    if errors:
        return {**base, "source_status": "source_failed", "reason": "；".join(errors)}
    if "status" in section and (
        section["status"] not in ("ok", "success", "complete", "empty")
        or (section["status"] == "empty" and rows)
    ):
        return {**base, "source_status": "source_failed", "reason": "涨停来源未完整"}
    codes = [r["code"] for r in rows]
    if len(codes) != len(set(codes)) or any(r["height"] > 100 for r in rows):
        return {**base, "source_status": "source_failed", "reason": "涨停身份重复或高度非法"}
    for row in section["stocks"]:
        if "code" in row and "ts_code" in row and normalize_code(row["code"]) != normalize_code(row["ts_code"]):
            return {**base, "source_status": "source_failed", "reason": "涨停逐股身份冲突"}
        for key in ("date", "trade_date"):
            if key in row and str(row[key]).replace("-", "") != target_date.replace("-", ""):
                return {**base, "source_status": "source_failed", "reason": "涨停逐股日期错位"}
    if "count" in section and (isinstance(section["count"], bool) or section["count"] != len(rows)):
        return {**base, "source_status": "source_failed", "reason": "涨停计数与逐股明细不一致"}
    eligible = [r for r in rows if not r["is_st"] and r["height"] >= 2]
    return {
        **base, "source_status": "complete", "reason": "",
        "current_max_height": max((r["height"] for r in eligible), default=0),
        "sample_count": len(rows), "eligible_count": len(eligible),
    }


def load_current_height(conn: sqlite3.Connection, target_date: str) -> dict:
    """只读标准盘后事实，历史突破窗口缺源不会遮蔽当日高度。"""
    try:
        row = conn.execute("SELECT raw_data FROM daily_market WHERE date = ?", (target_date,)).fetchone()
        payload = json.loads(row[0]) if row else None
    except (sqlite3.Error, TypeError, ValueError):
        payload = None
    return current_height_from_payload(payload, target_date)


def load_current_height_history(daily_dir, recovery_dir, target_date: str) -> dict:
    """优先同日原盘后归档，失败才读取独立保存且哈希有效的补采原文。

    补采目录仅接受本任务固定的 limit_list_d 分页收据，不改原日归档。
    """
    try:
        payload = yaml.load(
            (Path(daily_dir) / target_date / "post-market.yaml").read_text(),
            Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader),
        )
    except (OSError, ValueError, yaml.YAMLError):
        payload = None
    original = current_height_from_payload(payload, target_date)
    original["source"] = "post-market.yaml:limit_up"
    if original["source_status"] == "complete" or recovery_dir is None:
        return original
    try:
        proof = read_recovered_limits(recovery_dir, target_date)
        rows = proof["rows"]
        recovered = current_height_from_payload({
            "date": target_date, "limit_up": {"stocks": rows, "count": len(rows)},
        }, target_date)
        if recovered["source_status"] != "complete":
            raise ValueError(recovered["reason"])
        recovered.update(source="tushare.xyz:limit_list_d:historical-recovery",
                         recovered_at=proof["retrieved_at"], source_sha256=proof["source_sha256"],
                         original_source_status=original["source_status"])
        return recovered
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        return {**original, "recovery_error": str(exc)}
