"""「中美利率与美元周期」参照卡原子本地归档与 SHA256 校验回读。"""
from __future__ import annotations

from datetime import datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any
from zoneinfo import ZoneInfo

from .renderer import render_macro_cycle_html, render_macro_cycle_markdown
from .sources import REPO_ROOT, normalize_iso_date

DEFAULT_ARCHIVE_ROOT = REPO_ROOT / "data" / "reports" / "macro-cycle-card"
SCHEMA_VERSION = "macro-cycle-card-v1"
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _reject_non_finite_json(token: str) -> Any:
    raise RuntimeError(f"归档包含非标准 JSON 数值常量: {token}")


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as fp:
            tmp_path = Path(fp.name)
            fp.write(content)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _resolve_paths(archive_root: Path, as_of_date: str) -> tuple[str, Path, Path, Path]:
    norm_date = normalize_iso_date(as_of_date)
    if not norm_date:
        raise ValueError(f"非法归档日期: {as_of_date!r}")
    root = Path(archive_root).resolve()
    day_dir = (root / norm_date).resolve()
    day_dir.relative_to(root)
    json_path = (day_dir / "snapshot.json").resolve()
    md_path = (day_dir / "snapshot.md").resolve()
    html_path = (day_dir / "card.html").resolve()
    for p in (json_path, md_path, html_path):
        p.relative_to(root)
    return norm_date, json_path, md_path, html_path


def _canonical_report_sha256(report: dict[str, Any]) -> str:
    payload = json.dumps(report, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def archive_macro_cycle_card(
    report: dict[str, Any],
    *,
    input_by: str,
    archive_root: Path | str = DEFAULT_ARCHIVE_ROOT,
) -> dict[str, Any]:
    """原子归档 JSON、Markdown 与离线 HTML，附带 `content_sha256` 审计信封。"""
    actor = str(input_by or "").strip()
    if not actor:
        raise ValueError("归档写入必须提供非空 --input-by")
    as_of_date = str(report.get("as_of_date") or "").strip()
    norm_date, json_path, md_path, html_path = _resolve_paths(Path(archive_root), as_of_date)

    content_sha256 = _canonical_report_sha256(report)
    envelope = {
        "schema_version": SCHEMA_VERSION,
        "archived_at": datetime.now(_SHANGHAI).isoformat(),
        "input_by": actor,
        "content_sha256": content_sha256,
        "report": report,
    }

    md_text = render_macro_cycle_markdown(report)
    html_text = render_macro_cycle_html(report)
    json_text = json.dumps(envelope, ensure_ascii=False, indent=2, allow_nan=False) + "\n"

    _atomic_write_text(md_path, md_text)
    _atomic_write_text(html_path, html_text)
    _atomic_write_text(json_path, json_text)

    return {
        "schema_version": SCHEMA_VERSION,
        "as_of_date": norm_date,
        "input_by": actor,
        "content_sha256": content_sha256,
        "json_path": str(json_path),
        "markdown_path": str(md_path),
        "html_path": str(html_path),
    }


def load_archived_macro_cycle_card(
    as_of_date: str,
    *,
    archive_root: Path | str = DEFAULT_ARCHIVE_ROOT,
) -> dict[str, Any]:
    """只读加载本地归档，强制校验非有限 JSON、日期一致性与 SHA256。"""
    norm_date, json_path, _md_path, _html_path = _resolve_paths(Path(archive_root), as_of_date)
    if not json_path.exists():
        raise FileNotFoundError(f"未找到中美利率与美元周期本地归档: {json_path}")
    envelope = json.loads(
        json_path.read_text(encoding="utf-8"),
        parse_constant=_reject_non_finite_json,
    )
    if not isinstance(envelope, dict) or not isinstance(envelope.get("report"), dict):
        raise RuntimeError(f"归档结构损坏: {json_path}")
    if envelope.get("schema_version") != SCHEMA_VERSION:
        raise RuntimeError(
            f"归档 schema_version 不匹配: expected={SCHEMA_VERSION}, actual={envelope.get('schema_version')!r}"
        )
    report_date = normalize_iso_date(envelope["report"].get("as_of_date"))
    if report_date != norm_date:
        raise RuntimeError(
            f"归档日期与目录不匹配: dir={norm_date}, report.as_of_date={envelope['report'].get('as_of_date')!r}"
        )
    expected = envelope.get("content_sha256")
    if not isinstance(expected, str) or not _SHA256_RE.fullmatch(expected):
        raise RuntimeError(f"归档缺少有效 content_sha256: {json_path}")
    actual = _canonical_report_sha256(envelope["report"])
    if not hmac.compare_digest(expected, actual):
        raise RuntimeError(f"归档 SHA256 校验失败: {json_path}")
    return envelope
