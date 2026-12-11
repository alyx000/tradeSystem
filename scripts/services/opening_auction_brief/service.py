"""09:25 盘前竞价速览编排：采集、原子落盘与幂等精简钉钉推送。"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
import time
from typing import Any

from pushers.dingtalk_pusher import DingTalkPusher
from services.intraday_summary.state import atomic_write_text
from .collector import TZ, collect
from .formatter import render_markdown

DEFAULT_ROOT = Path(__file__).resolve().parents[3] / "data/reports/opening-auction-brief"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def run(
    registry: Any,
    *,
    date: str,
    input_by: str,
    push: bool = False,
    dry_run: bool = False,
    wait_ready: bool = False,
    root: Path | str = DEFAULT_ROOT,
    db_path: Path | str | None = None,
    archive_root: Path | None = None,
    now: datetime | None = None,
    clock_fn=None,
    sleep_fn=time.sleep,
    pusher: Any = None,
) -> dict[str, Any]:
    actor = str(input_by or "").strip()
    if not actor:
        raise ValueError("--input-by 不能为空")

    kwargs: dict[str, Any] = {
        "db_path": db_path,
        "now": now,
        "clock_fn": clock_fn,
        "sleep_fn": sleep_fn,
        "wait_ready": wait_ready,
    }
    if archive_root is not None:
        kwargs["archive_root"] = archive_root

    report = collect(registry, date, **kwargs)
    report["input_by"] = actor

    if report["status"] == "skipped":
        return {
            "trade_date": date,
            "status": "skipped",
            "reason": report.get("reason"),
            "pushed": False,
            "delivery": "skipped",
            "dry_run": dry_run,
        }

    out_dir = Path(root)
    md_path = out_dir / f"{date}.md"
    json_path = out_dir / f"{date}.json"
    delivery_path = out_dir / f"{date}.delivery.json"

    _, full_md = render_markdown(report, compact=False)
    compact_title, compact_md = render_markdown(
        report,
        compact=True,
        report_path=str(md_path),
    )

    if not dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)
        payload_text = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        report["sha256"] = _sha256(payload_text)
        payload_text = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        atomic_write_text(md_path, full_md)
        atomic_write_text(json_path, payload_text)

    delivery_status = "not_requested"
    pushed = False
    if push and not dry_run:
        if report["mode"] != "same_day":
            delivery_status = "blocked_historical"
        elif report["status"] == "source_failed":
            delivery_status = "blocked_source_failed"
        else:
            content_sha = _sha256(compact_md)
            already_sent = False
            if delivery_path.is_file():
                try:
                    prev = json.loads(delivery_path.read_text(encoding="utf-8"))
                    if prev.get("status") == "accepted" and prev.get("content_sha256") == content_sha:
                        already_sent = True
                except (OSError, ValueError):
                    pass
            if already_sent:
                delivery_status = "deduplicated"
                pushed = True
            else:
                sender = pusher or DingTalkPusher()
                if not sender.initialize():
                    delivery_status = "unconfigured"
                else:
                    try:
                        ok = bool(sender.send_markdown(compact_title, compact_md))
                    except Exception:
                        ok = False
                    delivery_status = "accepted" if ok else "unconfirmed"
                    pushed = ok
                receipt = {
                    "trade_date": date,
                    "input_by": actor,
                    "status": delivery_status,
                    "title": compact_title,
                    "content_sha256": content_sha,
                    "recorded_at": (now or datetime.now(TZ)).astimezone(TZ).isoformat(),
                }
                atomic_write_text(delivery_path, json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")

    return {
        "trade_date": date,
        "mode": report.get("mode"),
        "status": report["status"],
        "pushed": pushed,
        "delivery": delivery_status,
        "dry_run": dry_run,
        "report_path": None if dry_run else str(md_path),
        "json_path": None if dry_run else str(json_path),
        "gaps": report.get("gaps", []),
        "compact_markdown": compact_md if dry_run else None,
        "summary": {
            "benchmark_count": (report.get("benchmark") or {}).get("count"),
            "prior_lu_status": (report.get("prior_limit_up") or {}).get("status"),
            "pool_total": (report.get("my_pool") or {}).get("total"),
            "pool_highlighted": (report.get("my_pool") or {}).get("highlighted_count"),
            "rare_status": (report.get("rare_signals") or {}).get("status"),
        },
    }
