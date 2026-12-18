"""课程模型日档和盘中时槽归档。统一处理内容校验、原子写入及旧版保留。"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from providers.tencent_provider import normalize_trade_date
from services.board_break_intraday.store import lock
from utils.course_models import VALID_INTRADAY_SLOTS

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ARCHIVE_ROOT = REPO_ROOT / "data" / "reports" / "course-models"
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
VALID_MODELS = ("macd-cyq", "amp-20cm", "macd-cyq-intraday", "yin-break")


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _canonical_json_sha256(payload: dict[str, Any]) -> str:
    blob = json.dumps(payload, allow_nan=False, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _archive_stem(model: str, day_iso: str, slot: str | None = None) -> str:
    if model == "macd-cyq-intraday":
        if slot not in VALID_INTRADAY_SLOTS:
            raise ValueError(f"macd-cyq-intraday 归档必须指定 slot ({'/'.join(VALID_INTRADAY_SLOTS)})")
        return f"{day_iso}-{slot}"
    if slot is not None:
        raise ValueError("只有盘中模型允许指定 slot")
    return day_iso


def archive_course_model_report(
    report: dict[str, Any],
    markdown_text: str,
    *,
    input_by: str,
    archive_root: Path = DEFAULT_ARCHIVE_ROOT,
) -> dict[str, Any]:
    """原子落盘 JSON + MD 到 `data/reports/course-models/<model>/<stem>.{json,md}`。"""
    actor = str(input_by or "").strip()
    if not actor:
        raise ValueError("归档写入必须提供非空 --input-by")
    model = str(report.get("model") or "").strip()
    if model not in VALID_MODELS:
        raise ValueError(f"非法 model: {model!r}")
    day_iso = normalize_trade_date(report.get("trade_date"))
    if not day_iso:
        raise ValueError("report 缺少合法 trade_date")
    slot = report.get("slot") if model == "macd-cyq-intraday" else None
    stem = _archive_stem(model, day_iso, slot)

    out_dir = Path(archive_root) / model
    json_path = out_dir / f"{stem}.json"
    md_path = out_dir / f"{stem}.md"

    envelope = {
        "schema": "course-model-archive-v1",
        "model": model,
        "trade_date": day_iso,
        "slot": slot,
        "archived_at": datetime.now(_SHANGHAI).isoformat(),
        "input_by": actor,
        "content_sha256": _canonical_json_sha256(report),
        "report": report,
    }
    if (report.get("schema") != f"course-model-{model}-v1" or report.get("trade_date") != day_iso
            or report.get("slot") != slot or report["model"] != model or report.get("status") not in ("partial", "source_failed", "complete", "empty")):
        raise ValueError("报告模型或日期不符")
    with lock(out_dir, stem):
        old = load_archived_course_model_report(model, day_iso, slot=slot, archive_root=archive_root) if json_path.exists() else None
        prior = old["report"] if old else {}
        # 分钟任务优先实采，日档优先收盘。失败请求只留尝试，参数不同或退化不覆盖。
        preferred_mode = "live" if slot else "post"
        prev_params = dict(prior.get("params") or {})
        next_params = dict(report.get("params") or {})
        prev_params.pop("mode", None)
        next_params.pop("mode", None)
        promote = (prev_params == next_params and prior.get("mode") != preferred_mode
                   and report.get("mode") == preferred_mode
                   and report["status"] in ("complete", "empty"))
        preserve = (prior.get("params") != report.get("params") or prior.get("mode") != report.get("mode")
                    or report["status"] == "partial")
        # 事后复核不能顶替原始盘中父池，即便从 partial 提升到 complete。
        retrospective_copy = report.get("factor_verifications") and old and not prior.get("factor_verifications")
        if report["status"] == "source_failed" or retrospective_copy or (old and preserve and not promote):
            folder = out_dir / "attempts" / day_iso
            json_path = folder / (envelope["content_sha256"] + ".json")
            md_path = json_path.with_suffix(".md")
        elif old and old["content_sha256"] != envelope["content_sha256"]:
            revision = out_dir / "revisions" / day_iso / old["content_sha256"]
            _atomic_write_text(revision.with_suffix(".json"), json_path.read_text(encoding="utf-8"))
            if md_path.exists():
                _atomic_write_text(revision.with_suffix(".md"), md_path.read_text(encoding="utf-8"))
        _atomic_write_text(md_path, markdown_text.rstrip() + "\n")
        _atomic_write_text(json_path, json.dumps(envelope, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    return {
        "model": model,
        "trade_date": day_iso,
        "slot": slot,
        "input_by": actor,
        "canonical": json_path.parent == out_dir,
        "json_path": str(json_path),
        "md_path": str(md_path),
        "content_sha256": envelope["content_sha256"],
    }


def load_archived_course_model_report(
    model: str,
    trade_date: str,
    *,
    slot: str | None = None,
    archive_root: Path = DEFAULT_ARCHIVE_ROOT,
) -> dict[str, Any]:
    """只读读取本地归档并校验 SHA-256 完整性。"""
    if model not in VALID_MODELS:
        raise ValueError(f"model 仅支持 {', '.join(VALID_MODELS)}")
    day_iso = normalize_trade_date(trade_date)
    if not day_iso:
        raise ValueError("trade_date 不能为空")
    stem = _archive_stem(model, day_iso, slot)
    json_path = Path(archive_root) / model / f"{stem}.json"
    if not json_path.exists():
        raise FileNotFoundError(f"未找到本地归档: {json_path}")
    data = json.loads(json_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("report"), dict):
        raise ValueError(f"归档格式损坏: {json_path}")
    if (data.get("schema") != "course-model-archive-v1" or data.get("model") != model
            or data.get("slot") != slot or data["report"].get("slot") != slot
            or data.get("trade_date") != day_iso or data["report"].get("trade_date") != day_iso
            or data["report"].get("schema") != f"course-model-{model}-v1" or data["report"].get("model") != model):
        raise ValueError("归档模型或日期与查询不符")
    expected = str(data.get("content_sha256") or "")
    if not _SHA256_RE.fullmatch(expected):
        raise ValueError(f"归档缺少合法 content_sha256: {json_path}")
    actual = _canonical_json_sha256(data["report"])
    if not hmac.compare_digest(expected, actual):
        raise ValueError(f"归档内容 SHA-256 校验失败: {json_path}")
    return data
