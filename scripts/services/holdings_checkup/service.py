"""活跃持仓盘后深度体检服务：采集并原子落本地 Markdown/JSON（不推钉钉、不写业务库）。"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
from typing import Any

from services.intraday_summary.state import atomic_write_text
from .collector import collect
from .formatter import render_markdown

DEFAULT_ROOT = Path(__file__).resolve().parents[3] / "data/reports/holdings-checkup"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def run(
    registry: Any,
    *,
    date: str,
    input_by: str,
    dry_run: bool = False,
    root: Path | str = DEFAULT_ROOT,
    db_path: Path | str | None = None,
    now: datetime | None = None,
    tick_summarizer=None,
) -> dict[str, Any]:
    actor = str(input_by or "").strip()
    if not actor:
        raise ValueError("--input-by 不能为空")

    report = collect(
        registry,
        date,
        db_path=db_path,
        now=now,
        tick_summarizer=tick_summarizer,
    )
    report["input_by"] = actor

    if report["status"] == "skipped":
        return {
            "trade_date": date,
            "status": "skipped",
            "reason": report.get("reason"),
            "dry_run": dry_run,
            "report_path": None,
            "json_path": None,
        }

    md_text = render_markdown(report)
    out_dir = Path(root)
    md_path = out_dir / f"{date}.md"
    json_path = out_dir / f"{date}.json"

    if not dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)
        raw_json = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        report["sha256"] = _sha256(raw_json)
        raw_json = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        atomic_write_text(md_path, md_text)
        atomic_write_text(json_path, raw_json)

    return {
        "trade_date": date,
        "status": report["status"],
        "count": report.get("count", 0),
        "dry_run": dry_run,
        "report_path": None if dry_run else str(md_path),
        "json_path": None if dry_run else str(json_path),
        "gaps": report.get("gaps", []),
        "markdown": md_text if dry_run else None,
    }
