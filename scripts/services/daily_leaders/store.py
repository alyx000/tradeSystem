from __future__ import annotations

import datetime as dt
import json
import hashlib
import os
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any

from services.daily_leaders.renderer import render_markdown

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_ROOT = REPO_ROOT / "data" / "reports" / "daily-leaders"
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _safe_date(value: Any) -> str:
    date = str(value or "").strip()
    if not DATE_RE.fullmatch(date):
        raise ValueError("date must be YYYY-MM-DD")
    try:
        parsed = dt.date.fromisoformat(date)
    except ValueError as exc:
        raise ValueError("date must be a valid YYYY-MM-DD date") from exc
    if parsed.isoformat() != date:
        raise ValueError("date must be YYYY-MM-DD")
    return date


def _atomic_write(path: Path, content: str | bytes) -> None:
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content.encode("utf-8") if isinstance(content, str) else content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_proposal(proposal: dict[str, Any], *, root: str | Path | None = None) -> dict[str, Path]:
    date = _safe_date(proposal.get("date"))

    output_root = Path(root) if root is not None else DEFAULT_ROOT
    output_root.mkdir(parents=True, exist_ok=True)

    json_path = output_root / f"{date}.json"
    markdown_path = output_root / f"{date}.md"
    run_id = uuid.uuid4().hex
    proposal["run_id"] = run_id
    # Serialize everything before touching current files. Immutable run copies
    # are written first; latest files remain compatible with show/confirm.
    json_text = json.dumps(proposal, ensure_ascii=False, indent=2) + "\n"
    markdown_text = render_markdown(proposal, compact=True)
    runs = output_root / "runs" / date
    runs.mkdir(parents=True, exist_ok=True)
    # Preserve the current legacy output too, even if no run receipt existed.
    for old_path in (json_path, markdown_path):
        if old_path.exists():
            content = old_path.read_bytes()
            backup = runs / f"previous-{hashlib.sha256(content).hexdigest()}{old_path.suffix}"
            if not backup.exists() or backup.read_bytes() != content:
                _atomic_write(backup, content)
    archive = runs / run_id
    archive.mkdir(mode=0o700)
    _atomic_write(archive / "proposal.json", json_text)
    _atomic_write(archive / "proposal.md", markdown_text)
    receipt = {"run_id": run_id, "date": date, "input_by": proposal.get("input_by"),
               "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
               "sha256": {"proposal.json": hashlib.sha256(json_text.encode()).hexdigest(),
                          "proposal.md": hashlib.sha256(markdown_text.encode()).hexdigest()}}
    _atomic_write(archive / "receipt.json", json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
    _atomic_write(markdown_path, markdown_text)
    _atomic_write(json_path, json_text)
    return {"json": json_path, "markdown": markdown_path, "archive": archive}


def read_proposal(date: str, *, root: str | Path | None = None) -> dict[str, Any]:
    safe_date = _safe_date(date)
    input_root = Path(root) if root is not None else DEFAULT_ROOT
    json_path = input_root / f"{safe_date}.json"
    return json.loads(json_path.read_text(encoding="utf-8"))


def write_readiness_stop(date, input_by, issue, attempts, stopped_at, *, root=None):
    from providers.base import source_failure_kind

    date = _safe_date(date)
    path = Path(root or DEFAULT_ROOT) / "readiness" / (date + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"date": date, "state": "blocked", "input_by": input_by, "attempts": attempts,
             "stopped_at": stopped_at.isoformat(), "source": getattr(issue, "key", "盘后输入"),
             "reason": getattr(issue, "recovery_reason", None) or source_failure_kind(issue)}
    _atomic_write(path, json.dumps(entry, ensure_ascii=False))


def readiness_summary(date, concept_block, root):
    """历史仅使用目标日收盘时段到该日结束前已登记的合格稿件。"""
    from zoneinfo import ZoneInfo
    from providers.base import source_failure_kind

    date = _safe_date(date)
    root = Path(root)
    zone = ZoneInfo("Asia/Shanghai")
    latest = None
    for day_dir in sorted((root / "runs").glob("????-??-??"), reverse=True):
        if day_dir.name > date:
            continue
        for record in day_dir.glob("*/receipt.json"):
            try:
                receipt = json.loads(record.read_bytes())
                created = dt.datetime.fromisoformat(receipt["created_at"])
                if created.tzinfo is None or created.astimezone(zone).date().isoformat() != day_dir.name:
                    continue
                raw = (record.parent / "proposal.json").read_bytes()
                if (hashlib.sha256(raw).hexdigest() != receipt["sha256"]["proposal.json"]
                        or receipt["date"] != day_dir.name or receipt["run_id"] != record.parent.name):
                    continue
                data = json.loads(raw)
                gate = data["readiness"]
                if (data["date"] == gate["trade_date"] == day_dir.name and gate["status"] == "ready"
                        and receipt.get("input_by") == data.get("input_by") == "launchd"
                        and data.get("run_id") == receipt["run_id"]):
                    latest = day_dir.name
                    break
            except (KeyError, TypeError, ValueError, OSError):
                continue
        if latest:
            break
    result = {"date": date, "latest": latest, "state": "ready" if latest == date else "unverified"}
    if latest != date:
        try:
            stop = json.loads((root / "readiness" / (date + ".json")).read_bytes())
            observed = dt.datetime.fromisoformat(stop["stopped_at"])
            if (stop["date"] == date and stop["input_by"] == "launchd" and stop["state"] == "blocked"
                    and observed.tzinfo and observed.astimezone(zone).date().isoformat() == date
                    and type(stop["attempts"]) is int and stop["attempts"] > 0):
                result.update(state="blocked", source=stop["source"], reason=stop["reason"], attempts=stop["attempts"])
                return result
        except (KeyError, TypeError, OSError, ValueError):
            pass
        if isinstance(concept_block, dict) and concept_block.get("error"):
            error = str(concept_block["error"])
            # 旧归档的多源错误没有逐轮回执，只显示原始盘后来源。
            labels = []
            for part in error.split(";"):
                for provider in ("tushare", "akshare"):
                    if provider + ":" in part.lower():
                        labels.append(provider + " " + source_failure_kind(part))
            result.update(state="archive_gap", source="sector_concept",
                          reason="、".join(labels) or source_failure_kind(error))
    return result
