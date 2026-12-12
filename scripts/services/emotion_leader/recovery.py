"""历史涨跌停补采收据校验；仅读取报告旁路原文。"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path


def read_recovered_limits(recovery_dir, target_date: str, limit_type: str = "U") -> dict:
    if limit_type not in {"U", "D"}:
        raise ValueError("非法涨跌停类型")
    path = Path(recovery_dir) / f"limit_list_d-{target_date}-{limit_type}.json"
    content = path.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    if path.with_suffix(".sha256").read_text().strip() != digest:
        raise ValueError("补采原文哈希不匹配")
    proof = json.loads(content)
    compact_day = target_date.replace("-", "")
    if (proof.get("status") != "complete" or proof.get("endpoint") != "limit_list_d"
            or proof.get("source") != "tushare.xyz" or proof.get("source_date") != target_date
            or proof.get("params") != {"trade_date": compact_day, "limit_type": limit_type}
            or not proof.get("input_by")):
        raise ValueError("补采身份或状态不匹配")
    retrieved = datetime.fromisoformat(proof["retrieved_at"])
    if retrieved.tzinfo is None or retrieved.date().isoformat() < target_date:
        raise ValueError("补采时间无效")
    rows, pages = proof.get("rows"), proof.get("pages")
    if (not isinstance(rows, list) or not isinstance(pages, list) or not pages
            or any(not isinstance(p, dict) or type(p.get("rows")) is not int
                   or not 0 <= p["rows"] <= 2000 or type(p.get("offset")) is not int
                   or p["offset"] != i * 2000
                   or (i < len(pages) - 1 and p["rows"] != 2000)
                   for i, p in enumerate(pages))
            or pages[-1]["rows"] >= 2000 or sum(p["rows"] for p in pages) != len(rows)
            or any(not isinstance(r, dict) or r.get("trade_date") != compact_day
                   or r.get("limit") != limit_type for r in rows)):
        raise ValueError("补采分页或逐股身份不完整")
    codes = [row.get("ts_code") for row in rows]
    if any(not isinstance(code, str) or not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", code) for code in codes) or len(codes) != len(set(codes)):
        raise ValueError("补采股票身份非法或重复")
    if any("code" in row and row["code"] not in (row["ts_code"], row["ts_code"][:6]) for row in rows):
        raise ValueError("补采股票身份冲突")
    return {**proof, "source_sha256": digest}
