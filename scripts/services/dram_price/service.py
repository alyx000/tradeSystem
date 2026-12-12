"""DRAM 价格监控编排：采集、差异、原子快照、报告和可选推送。"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from services.dram_price import chart, collector, renderer


TZ = ZoneInfo("Asia/Shanghai")
REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_RUN_DIR = REPO_ROOT / "data" / "runs" / "dram-price"
DEFAULT_REPORT_DIR = REPO_ROOT / "data" / "reports" / "dram-price"


@dataclass(frozen=True)
class RunOutcome:
    status: str
    exit_code: int
    event: str
    snapshot: dict[str, Any]
    changes: list[dict[str, Any]]
    report_path: str | None = None
    chart_path: str | None = None
    artifact_status: str = "not_generated"
    artifact_error: str | None = None
    push_status: str = "not_requested"

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "exit_code": self.exit_code,
            "event": self.event,
            "changes": self.changes,
            "change_count": len(self.changes),
            "report_path": self.report_path,
            "chart_path": self.chart_path,
            "artifact_status": self.artifact_status,
            "artifact_error": self.artifact_error,
            "push_status": self.push_status,
            "snapshot": self.snapshot,
        }


def load_latest(run_dir: Path | None = None) -> dict[str, Any] | None:
    path = Path(run_dir or DEFAULT_RUN_DIR) / "latest.json"
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if payload.get("status") == "complete" else None


def diff_snapshots(previous: dict[str, Any] | None, current: dict[str, Any]) -> list[dict[str, Any]]:
    if not previous:
        return []
    before = {item["product_id"]: item for item in previous.get("quotes") or []}
    after = {item["product_id"]: item for item in current.get("quotes") or []}
    changes: list[dict[str, Any]] = []
    for product_id in sorted(after.keys() - before.keys()):
        quote = after[product_id]
        changes.append({"kind": "product_added", "product_id": product_id, "product": quote["product"], "after": quote["current_price_usd"]})
    for product_id in sorted(before.keys() - after.keys()):
        quote = before[product_id]
        changes.append({"kind": "product_removed", "product_id": product_id, "product": quote["product"], "before": quote["current_price_usd"]})
    for product_id in sorted(before.keys() & after.keys()):
        old = before[product_id]
        new = after[product_id]
        old_price = Decimal(old["current_price_usd"])
        new_price = Decimal(new["current_price_usd"])
        if old_price != new_price:
            pct = (new_price / old_price - Decimal("1")) * Decimal("100") if old_price else Decimal("0")
            changes.append(
                {
                    "kind": "price_changed",
                    "product_id": product_id,
                    "product": new["product"],
                    "before": str(old_price),
                    "after": str(new_price),
                    "change_pct": str(pct.quantize(Decimal("0.01"))),
                }
            )
    old_index = previous.get("dram_index") or {}
    new_index = current.get("dram_index") or {}
    if old_index.get("value") and new_index.get("value") and old_index["value"] != new_index["value"]:
        old_value = Decimal(old_index["value"])
        new_value = Decimal(new_index["value"])
        pct = (new_value / old_value - Decimal("1")) * Decimal("100") if old_value else Decimal("0")
        changes.append(
            {
                "kind": "index_changed",
                "before": str(old_value),
                "after": str(new_value),
                "change_pct": str(pct.quantize(Decimal("0.01"))),
            }
        )
    return changes


def run(
    *,
    dry_run: bool = False,
    push: bool = False,
    run_dir: Path | None = None,
    report_dir: Path | None = None,
    collect_fn: Callable[[], dict[str, Any]] = collector.collect_snapshot,
    push_fn: Callable[[str, str], bool] | None = None,
) -> RunOutcome:
    run_base = Path(run_dir or DEFAULT_RUN_DIR)
    report_base = Path(report_dir or DEFAULT_REPORT_DIR)
    previous = load_latest(run_base)
    try:
        snapshot = collect_fn()
    except collector.SourceError as exc:
        now = datetime.now(TZ).isoformat()
        snapshot = {
            "schema_version": collector.SCHEMA_VERSION,
            "status": "source_failed",
            "source": {"name": "CFM闪存市场", "price_url": collector.PRICE_URL, "index_url": collector.INDEX_URL, "fetched_at": now},
            "quote_count": None,
            "quotes": [],
            "dram_index": None,
            "errors": [str(exc)],
        }
    status = snapshot["status"]
    changes = diff_snapshots(previous, snapshot) if snapshot.get("quotes") else []
    event = "source_failed" if status == "source_failed" else "partial" if status == "partial" else "baseline" if previous is None else "changed" if changes else "no_change"
    report_path: Path | None = None
    chart_path: Path | None = None
    artifact_status = "skipped_dry_run" if dry_run else "not_generated_incomplete"
    artifact_error: str | None = None
    if not dry_run:
        run_base.mkdir(parents=True, exist_ok=True)
        if status == "complete":
            source_day = snapshot["source"]["source_updated_at"][:10]
            report_path = report_base / f"{source_day}.md"
            chart_path = report_base / f"{source_day}-trend.png"
            report_base.mkdir(parents=True, exist_ok=True)
            history = run_base / "history" / f"{source_day}.json"
            history.parent.mkdir(parents=True, exist_ok=True)
            staged_files: list[tuple[Path, Path]] = []
            try:
                trend_snapshots = chart.load_recent_complete_snapshots(
                    run_base / "history", snapshot
                )
                staged_chart = _reserve_stage_path(chart_path, suffix=".png")
                staged_files.append((staged_chart, chart_path))
                chart.render_trend_chart(trend_snapshots, staged_chart)
                report = renderer.render_report(
                    snapshot,
                    changes,
                    chart_filename=chart_path.name,
                    trend_points=len(trend_snapshots),
                )
                success_receipt = {
                    "event": event,
                    "changes": changes,
                    "report_path": str(report_path),
                    "chart_path": str(chart_path),
                    "artifact_status": "success",
                    "artifact_error": None,
                    "snapshot": snapshot,
                }
                staged_files.append((_stage_text(report_path, report), report_path))
                staged_files.append((_stage_json(history, snapshot), history))
                staged_files.append(
                    (_stage_json(run_base / "latest.json", snapshot), run_base / "latest.json")
                )
                staged_files.append(
                    (
                        _stage_json(run_base / "last_run.json", success_receipt),
                        run_base / "last_run.json",
                    )
                )
                _publish_staged_files(staged_files)
                artifact_status = "success"
            except Exception as exc:
                for staged, _ in staged_files:
                    staged.unlink(missing_ok=True)
                artifact_status = "failed"
                artifact_error = f"{type(exc).__name__}: {exc}"
                event = "artifact_failed"
                report_path = None
                chart_path = None
                _atomic_json(
                    run_base / "last_run.json",
                    {
                        "event": event,
                        "changes": changes,
                        "report_path": None,
                        "chart_path": None,
                        "artifact_status": artifact_status,
                        "artifact_error": artifact_error,
                        "snapshot": snapshot,
                    },
                )
        else:
            _atomic_json(
                run_base / "last_run.json",
                {
                    "event": event,
                    "changes": changes,
                    "report_path": None,
                    "chart_path": None,
                    "artifact_status": artifact_status,
                    "artifact_error": None,
                    "snapshot": snapshot,
                },
            )

    push_status = "not_requested"
    exit_code = 5 if event == "artifact_failed" else 0 if status == "complete" else 2 if status == "partial" else 3
    if push and not dry_run and event in {"changed", "partial", "source_failed", "artifact_failed"}:
        send = push_fn or _push_dingtalk
        title = f"CFM DRAM 价格监控 · {event}"
        body = renderer.render_push(
            snapshot,
            changes,
            str(report_path or "未生成可信报告"),
            artifact_error=artifact_error,
        )
        push_status = "success" if send(title, body) else "failed"
        if push_status == "failed":
            exit_code = 4
    elif push and event in {"baseline", "no_change"}:
        push_status = "skipped_no_change"

    return RunOutcome(
        status=status,
        exit_code=exit_code,
        event=event,
        snapshot=snapshot,
        changes=changes,
        report_path=str(report_path) if report_path else None,
        chart_path=str(chart_path) if chart_path else None,
        artifact_status=artifact_status,
        artifact_error=artifact_error,
        push_status=push_status,
    )


def _push_dingtalk(title: str, body: str) -> bool:
    from pushers.dingtalk_pusher import DingTalkPusher

    pusher = DingTalkPusher(config={})
    return bool(pusher.initialize() and pusher.send_markdown(title, body))


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    _atomic_text(path, json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def _stage_json(path: Path, payload: dict[str, Any]) -> Path:
    return _stage_text(
        path,
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )


def _stage_text(path: Path, text: str) -> Path:
    staged = _reserve_stage_path(path)
    try:
        with staged.open("w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        return staged
    except Exception:
        staged.unlink(missing_ok=True)
        raise


def _reserve_stage_path(path: Path, *, suffix: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(
        prefix=f".{path.name}.stage.", suffix=suffix, dir=path.parent
    )
    os.close(fd)
    return Path(name)


def _publish_staged_files(staged_files: list[tuple[Path, Path]]) -> None:
    """发布报告、图、基线和收据；正常异常时回滚到发布前版本。"""
    backups: list[tuple[Path, Path | None]] = []
    published: list[Path] = []
    publish_succeeded = False
    rollback_succeeded = False
    try:
        for staged, target in staged_files:
            backup: Path | None = None
            if target.exists():
                backup = _reserve_stage_path(target, suffix=".bak")
                backup.unlink()
                os.replace(target, backup)
            backups.append((target, backup))
            os.replace(staged, target)
            published.append(target)
        publish_succeeded = True
    except BaseException as publish_error:
        rollback_errors: list[str] = []
        for target in reversed(published):
            try:
                target.unlink(missing_ok=True)
            except OSError as exc:
                rollback_errors.append(f"删除新文件失败 {target}: {exc}")
        for target, backup in reversed(backups):
            if backup and backup.exists():
                try:
                    os.replace(backup, target)
                except OSError as exc:
                    rollback_errors.append(f"恢复备份失败 {backup} -> {target}: {exc}")
        if rollback_errors:
            preserved = [str(backup) for _, backup in backups if backup and backup.exists()]
            detail = "；".join(rollback_errors)
            if preserved:
                detail += "；保留备份=" + ",".join(preserved)
            raise RuntimeError(f"产物发布失败且回滚不完整：{detail}") from publish_error
        rollback_succeeded = True
        raise
    finally:
        for staged, _ in staged_files:
            staged.unlink(missing_ok=True)
        if publish_succeeded or rollback_succeeded:
            for _, backup in backups:
                if backup:
                    backup.unlink(missing_ok=True)


def _atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise
