"""过大阴跨日跟踪本地不可变存储：按日快照、全链 SHA-256 校验、防覆盖锁与只读查询。"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from datetime import date
from pathlib import Path
from typing import Any

from services.board_break_intraday.store import lock
from services.course_model_scanner import DEFAULT_ARCHIVE_ROOT

from .rules import SCHEMA_VERSION

DEFAULT_TRACKER_ROOT = DEFAULT_ARCHIVE_ROOT / "yin-break-tracker"


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as tmp:
        tmp_path = Path(tmp.name)
        try:
            tmp.write(text)
            tmp.flush()
            os.fsync(tmp.fileno())
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
    os.replace(tmp_path, path)


def compute_snapshot_sha256(snapshot: dict[str, Any]) -> str:
    body = {k: v for k, v in snapshot.items() if k != "content_sha256"}
    encoded = json.dumps(
        body, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _semantic_payload(snapshot: dict[str, Any]) -> dict[str, Any]:
    """排除仅因生成时刻或请求者不同的字段，用于判断同日重复保存是否语义一致。"""
    return {
        k: v
        for k, v in snapshot.items()
        if k not in ("content_sha256", "generated_at", "input_by")
    }


def stamp_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    stamped = dict(snapshot)
    stamped["content_sha256"] = compute_snapshot_sha256(stamped)
    return stamped


def verify_snapshot(snapshot: dict[str, Any], *, expected_date: str | None = None) -> dict[str, Any]:
    if not isinstance(snapshot, dict):
        raise ValueError("快照内容不是合法 JSON 对象")
    if snapshot.get("schema") != SCHEMA_VERSION:
        raise ValueError(f"快照版本不符: {snapshot.get('schema')}")
    if expected_date and snapshot.get("trade_date") != expected_date:
        raise ValueError(
            f"快照交易日不符: 期望 {expected_date}，实际 {snapshot.get('trade_date')}"
        )
    recorded = snapshot.get("content_sha256")
    actual = compute_snapshot_sha256(snapshot)
    if not recorded or recorded != actual:
        raise ValueError("快照 SHA-256 校验失败，原件可能已损坏")
    return snapshot


def snapshot_path(trade_date: str, *, root: Path = DEFAULT_TRACKER_ROOT) -> Path:
    return Path(root) / "snapshots" / f"{trade_date}.json"


def report_md_path(trade_date: str, *, root: Path = DEFAULT_TRACKER_ROOT) -> Path:
    return Path(root) / "reports" / f"{trade_date}.md"


def view_html_path(trade_date: str, *, root: Path = DEFAULT_TRACKER_ROOT) -> Path:
    return Path(root) / "views" / f"{trade_date}.html"


def _is_snapshot_date(day: object) -> bool:
    if not isinstance(day, str) or len(day) != 10:
        return False
    try:
        return date.fromisoformat(day).isoformat() == day
    except ValueError:
        return False


def list_snapshot_dates(*, root: Path = DEFAULT_TRACKER_ROOT) -> list[str]:
    snap_dir = Path(root) / "snapshots"
    if not snap_dir.exists():
        return []
    return sorted(p.stem for p in snap_dir.glob("*.json") if _is_snapshot_date(p.stem))


def _read_single_snapshot(trade_date: str, *, root: Path) -> dict[str, Any]:
    path = snapshot_path(trade_date, root=root)
    if not path.exists():
        raise FileNotFoundError(f"未找到 {trade_date} 的跟踪快照: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    return verify_snapshot(data, expected_date=trade_date)


def load_snapshot(
    trade_date: str,
    *,
    root: Path = DEFAULT_TRACKER_ROOT,
    verify_prev_link: bool = False,
) -> dict[str, Any]:
    """加载并验签快照；开启 verify_prev_link 时沿前驱摘要完整追溯至合法重建/冷启动起点。"""
    root_path = Path(root)
    verified = _read_single_snapshot(trade_date, root=root_path)
    if not verify_prev_link:
        return verified

    visited: set[str] = {trade_date}
    cursor = verified
    while cursor.get("prev_snapshot_sha256"):
        prev_day = str(cursor.get("prev_trade_date") or "").strip()
        expected_sha = str(cursor.get("prev_snapshot_sha256") or "")
        if not prev_day or prev_day in visited:
            raise ValueError(f"{cursor.get('trade_date')} 的前驱链存在环或缺失日期")
        visited.add(prev_day)
        try:
            prev_snap = _read_single_snapshot(prev_day, root=root_path)
        except FileNotFoundError as exc:
            raise ValueError(f"{cursor.get('trade_date')} 引用的前驱快照 {prev_day} 已缺失") from exc
        if prev_snap["content_sha256"] != expected_sha:
            raise ValueError(
                f"{cursor.get('trade_date')} 与前驱快照 {prev_day} 的 SHA-256 历史链不匹配"
            )
        cursor = prev_snap
    return verified


def read_latest_pointer(latest_file: Path) -> dict[str, Any]:
    pointer = json.loads(latest_file.read_text(encoding="utf-8"))
    if not isinstance(pointer, dict):
        raise ValueError("latest.json 不是合法 JSON 对象")
    day = pointer.get("trade_date")
    if not _is_snapshot_date(day):
        raise ValueError("latest.json 缺少有效 trade_date")
    return pointer


def load_latest_snapshot(*, root: Path = DEFAULT_TRACKER_ROOT) -> dict[str, Any] | None:
    root_path = Path(root)
    latest_file = root_path / "latest.json"
    dates = list_snapshot_dates(root=root_path)
    if latest_file.exists():
        pointer = read_latest_pointer(latest_file)
        day = pointer["trade_date"]
        snap = load_snapshot(day, root=root_path, verify_prev_link=True)
        if pointer.get("content_sha256") and pointer["content_sha256"] != snap["content_sha256"]:
            raise ValueError("latest.json 与快照 SHA-256 不一致")
        if not dates or day >= dates[-1]:
            return snap
    # 写完日档后可能在更新指针前中断。只读查询仅返回通过完整前驱链校验的最新日档。
    if not dates:
        return None
    return load_snapshot(dates[-1], root=root_path, verify_prev_link=True)


def _write_latest_pointer(
    *,
    root_path: Path,
    stamped: dict[str, Any],
    actor: str,
    snap_file: Path,
    md_file: Path,
    html_file: Path,
    html_text: str,
) -> None:
    index_file = root_path / "index.html"
    latest_file = root_path / "latest.json"
    atomic_write_text(index_file, html_text)
    pointer = {
        "schema": SCHEMA_VERSION,
        "trade_date": stamped["trade_date"],
        "origin": stamped.get("origin"),
        "status": stamped.get("status"),
        "input_by": actor,
        "generated_at": stamped.get("generated_at"),
        "content_sha256": stamped["content_sha256"],
        "snapshot_path": str(snap_file),
        "report_path": str(md_file),
        "view_path": str(html_file),
        "index_path": str(index_file),
    }
    atomic_write_text(
        latest_file,
        json.dumps(pointer, ensure_ascii=False, indent=2, allow_nan=False),
    )


def save_tracker_bundle(
    snapshot: dict[str, Any],
    markdown_text: str,
    html_text: str,
    *,
    root: Path = DEFAULT_TRACKER_ROOT,
    input_by: str,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """按日不可变原子保存：拒绝封存 source_failed、锁内防并发冷启动覆盖、校验完整历史链并支持幂等修复派生视图。"""
    actor = str(input_by or "").strip()
    if not actor:
        raise ValueError("保存跟踪归档时必须提供非空 input_by")
    if snapshot.get("chain_broken"):
        raise ValueError("跟踪链前驱快照缺失，拒绝写入以防覆盖既有跟踪池")
    if snapshot.get("status") == "source_failed":
        raise ValueError("来源失败（source_failed）批次禁止封存为不可变日档，待行情恢复后可重新生成")

    root_path = Path(root)
    day = snapshot.get("trade_date")
    if not _is_snapshot_date(day):
        raise ValueError(f"非法 trade_date: {day}")

    stamped = stamp_snapshot({**snapshot, "input_by": actor})
    snap_file = snapshot_path(day, root=root_path)
    md_file = report_md_path(day, root=root_path)
    html_file = view_html_path(day, root=root_path)
    index_file = root_path / "index.html"
    latest_file = root_path / "latest.json"

    with lock(root_path, "yin-break-tracker"):
        if cancel_event is not None and cancel_event.is_set():
            raise TimeoutError("跟踪任务已超时取消，中止写盘")

        existing_dates = list_snapshot_dates(root=root_path)
        try:
            pointer = read_latest_pointer(latest_file)
        except (FileNotFoundError, ValueError):
            pointer = {}
        # 历史补写与同日重试共用锁内的日期上限，指针缺失、损坏或滞后也不能回退首页。
        latest_day = max(existing_dates[-1] if existing_dates else "", pointer.get("trade_date", ""))
        should_update = day >= latest_day
        prev_day = stamped.get("prev_trade_date")
        prev_sha = stamped.get("prev_snapshot_sha256")

        # 1) 锁内校验前驱链（防止并发期间前驱被改或无前驱冷启动误覆盖新建历史池）
        if prev_day and prev_sha:
            prev_snap = load_snapshot(str(prev_day), root=root_path, verify_prev_link=True)
            if prev_snap["content_sha256"] != prev_sha:
                raise ValueError(f"前驱快照 {prev_day} 在锁内已发生变化，中止本次保存")
        elif stamped.get("origin") != "rebuilt" and not snap_file.exists():
            earlier_in_lock = [d for d in existing_dates if d < day]
            if earlier_in_lock or latest_file.exists():
                raise ValueError(
                    "锁内检测到已有历史快照或最新指针，拒绝保存无前驱摘要的冷启动增量快照"
                )

        # 2) 校验所有后续日期对该日的前驱绑定
        def _verify_later_bindings(target_sha: str) -> None:
            for later_day in existing_dates:
                if later_day <= day:
                    continue
                later_snap = _read_single_snapshot(later_day, root=root_path)
                if (
                    later_snap.get("prev_trade_date") == day
                    and later_snap.get("prev_snapshot_sha256")
                    and later_snap["prev_snapshot_sha256"] != target_sha
                ):
                    raise FileExistsError(
                        f"后续快照 {later_day} 已绑定不同的 {day} 前驱摘要，拒绝写入破坏历史链"
                    )

        # 3) 同日不可变校验：先核完整历史链与后续绑定，同语义幂等复用并修复缺失派生文件/最新指针
        if snap_file.exists():
            existing = load_snapshot(day, root=root_path, verify_prev_link=True)
            _verify_later_bindings(existing["content_sha256"])
            if _semantic_payload(existing) == _semantic_payload(stamped):
                if not md_file.exists():
                    atomic_write_text(md_file, markdown_text)
                if not html_file.exists():
                    atomic_write_text(html_file, html_text)
                repaired_latest = False
                if should_update and (
                    not index_file.exists()
                    or pointer.get("trade_date") != day
                    or pointer.get("content_sha256") != existing["content_sha256"]
                ):
                    _write_latest_pointer(
                        root_path=root_path,
                        stamped=existing,
                        actor=str(existing.get("input_by") or actor),
                        snap_file=snap_file,
                        md_file=md_file,
                        html_file=html_file,
                        html_text=html_text,
                    )
                    repaired_latest = True
                return {
                    "trade_date": day,
                    "content_sha256": existing["content_sha256"],
                    "snapshot_path": str(snap_file),
                    "report_path": str(md_file),
                    "view_path": str(html_file),
                    "index_path": str(index_file) if index_file.exists() else None,
                    "updated_latest": repaired_latest,
                    "reused": True,
                }
            raise FileExistsError(
                f"{day} 跟踪快照已存在且内容不一致（原 SHA-256={existing['content_sha256'][:12]}），拒绝覆盖不可变归档"
            )

        _verify_later_bindings(stamped["content_sha256"])

        atomic_write_text(
            snap_file,
            json.dumps(stamped, ensure_ascii=False, indent=2, allow_nan=False),
        )
        atomic_write_text(md_file, markdown_text)
        atomic_write_text(html_file, html_text)

        if should_update:
            _write_latest_pointer(
                root_path=root_path,
                stamped=stamped,
                actor=actor,
                snap_file=snap_file,
                md_file=md_file,
                html_file=html_file,
                html_text=html_text,
            )

    return {
        "trade_date": day,
        "content_sha256": stamped["content_sha256"],
        "snapshot_path": str(snap_file),
        "report_path": str(md_file),
        "view_path": str(html_file),
        "index_path": str(index_file) if should_update else None,
        "updated_latest": should_update,
        "reused": False,
    }
