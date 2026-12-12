"""Reuse validated model responses for identical market inputs, with run provenance."""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Callable

from services.daily_leaders import llm
from services.daily_leaders.store import DEFAULT_ROOT, _safe_date
from utils.llm_cli import resolve_config


@contextlib.contextmanager
def generation_lock(date: str, root: str | Path | None):
    """Serialize same-date generation through publication; process death releases it."""
    output = Path(root) if root is not None else DEFAULT_ROOT
    output.mkdir(parents=True, exist_ok=True)
    path = output / f".{_safe_date(date)}.generation.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        deadline = time.monotonic() + 600
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("daily-leaders same-date generation still running")
                time.sleep(0.1)
        yield
    finally:
        os.close(fd)


def request_identity(proposal: dict[str, Any], max_candidates: int) -> dict[str, Any] | None:
    config = resolve_config(default_timeout=180)
    # Other runners can resolve an unspecified model or local runtime state.
    # Do not claim reproducibility for those unresolved execution identities.
    if config.provider != "openai" or not config.model.strip():
        return None
    here = Path(__file__).parent
    files = [here / f"{name}.py" for name in
             ("candidates", "evidence", "llm", "models", "selection", "service", "reuse")]
    files.extend(here.parents[1] / "utils" / name for name in ("llm_cli.py", "openai_responses.py"))
    identity = {
        "version": 1,
        "prompt_sha256": hashlib.sha256(llm._build_prompt(proposal).encode()).hexdigest(),
        "provider": config.provider, "model": config.model.strip(),
        "max_output_tokens": os.getenv("OPENAI_MAX_OUTPUT_TOKENS", "4096"),
        "timeout_seconds": config.timeout_seconds,
        "max_candidates": max_candidates,
        "selection_context": [
            {key: row.get(key) for key in ("stock", "stock_code", "sector", "fallback_role", "_selection_score")}
            for row in proposal.get("top_leaders") or [] if isinstance(row, dict)
        ],
        "rules_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
    }
    identity["key"] = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return identity


def _matching_runs(date: str, root: str | Path | None, identity: dict[str, Any]):
    output = Path(root) if root is not None else DEFAULT_ROOT
    matches = []
    for receipt_path in (output / "runs" / _safe_date(date)).glob("*/receipt.json"):
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            created_at = dt.datetime.fromisoformat(receipt["created_at"].replace("Z", "+00:00"))
            if created_at.tzinfo is None or created_at.utcoffset() is None:
                continue
            created_at = created_at.astimezone(dt.timezone.utc)
            archive = receipt_path.parent
            data = (archive / "proposal.json").read_bytes()
            markdown = (archive / "proposal.md").read_bytes()
            if any(hashlib.sha256(content).hexdigest() != receipt["sha256"][name]
                   for name, content in (("proposal.json", data), ("proposal.md", markdown))):
                continue
            saved = json.loads(data)
            audit = saved.get("llm_audit") or {}
            reuse = saved.get("llm_reuse") or {}
            if (receipt["date"] != date or saved.get("date") != date
                    or receipt["run_id"] != archive.name or saved.get("run_id") != archive.name
                    or reuse.get("identity") != identity or reuse.get("status") != "generated"
                    or (saved.get("llm_status") or {}).get("ok") is not True
                    or (audit.get("status") or {}).get("ok") is not True
                    or audit.get("provider") != identity["provider"]
                    or audit.get("model") != identity["model"]
                    or audit.get("prompt_sha256") != identity["prompt_sha256"]
                    or hashlib.sha256(audit.get("prompt", "").encode()).hexdigest() != identity["prompt_sha256"]):
                continue
            matches.append((created_at, archive.name, saved))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
            # Incomplete/corrupt archives are never treated as a valid result.
            continue
    return [saved for _, _, saved in sorted(matches, key=lambda row: (row[0], row[1]), reverse=True)]


def enrich_or_reuse(
    proposal: dict[str, Any], *, root: str | Path | None,
    refresh: bool, max_candidates: int, generate: Callable,
) -> dict[str, Any]:
    """Only replay the response; validate it again against today's output policy."""
    identity = request_identity(proposal, max_candidates)
    if identity is not None and not refresh:
        for saved in _matching_runs(proposal["date"], root, identity):
            original = saved["llm_audit"]
            try:
                mapping = llm._parse_json_object(original.get("response_text", ""))
            except (ValueError, TypeError):
                continue
            out = llm.enrich_with_llm_reason(proposal, runner=lambda _: mapping)
            if (out.get("llm_status") or {}).get("ok") is not True:
                continue
            out["llm_audit"].update(
                provider=identity["provider"], model=identity["model"],
                model_status="explicit", execution="reused", source_run_id=saved["run_id"],
                source_completed_at=original.get("completed_at"),
            )
            out["llm_reuse"] = {"status": "reused", "identity": identity,
                                "source_run_id": saved["run_id"], "refresh_requested": False}
            return out
    out = generate(proposal, enabled=True)
    ok = (out.get("llm_status") or {}).get("ok") is True
    out["llm_reuse"] = {
        "status": "generated" if ok else "failed",
        "identity": identity, "refresh_requested": refresh,
        "eligible": identity is not None,
    }
    if isinstance(out.get("llm_audit"), dict):
        out["llm_audit"]["execution"] = "called"
    return out
