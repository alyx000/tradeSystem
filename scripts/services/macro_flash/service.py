"""macro-flash 编排:锁 → 采集 → 筛选 → 原子归档 → manifest → 推送。

manifest.json 是唯一 run receipt;所有写盘走临时文件 + os.replace 原子替换;
同日已有 complete manifest 默认幂等跳过(--force-refresh / --repush 显式覆盖)。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Callable, Optional
from zoneinfo import ZoneInfo

import requests

from services.macro_flash import collector, formatter, summary
from services.macro_flash import filter as flash_filter
from services.macro_flash.archive import (
    SCHEMA_VERSION, ChecksumMismatch, read_verified_file, read_verified_raw,
)
from utils.post_archive import atomic_text

logger = logging.getLogger(__name__)

TZ = ZoneInfo("Asia/Shanghai")
DEFAULT_LOOKBACK_HOURS = 24
WINDOW_END_TIME = time(20, 0)  # --date 补跑时窗口终点(工作日盘后档);周日档补跑用 --lookback-hours 调整
CANDIDATE_TEXT_LIMIT = 120
REPO_ROOT = Path(__file__).resolve().parents[3]
BASE_DIR = REPO_ROOT / "data" / "runs" / "macro-flash"

EXIT_CODES = {
    collector.STATUS_COMPLETE: 0,
    "skipped_existing": 0,
    "repushed": 0,
    "repush_missing": 2,
    collector.STATUS_FAILED: 3,
    collector.STATUS_TRUNCATED: 4,
    collector.STATUS_STALLED: 5,
    collector.STATUS_DRIFT: 6,
    "lock_contention": 7,
    "push_failed": 8,   # 采集 complete 但推送失败:非零让 launchd 日志可见,--repush 补推
    "run_error": 1,     # 编排层意外异常(collector 契约外)
    "repush_not_complete": 2,   # repush 只支持 complete 归档;非 complete 拒绝(usage error)
    "archive_corrupt": 9,       # 归档 sha 与 manifest 不符(疑似撕裂写),数据完整性错误
}


@dataclass
class RunOutcome:
    status: str
    exit_code: int
    manifest: Optional[dict] = None
    digest_md: Optional[str] = None
    push_md: Optional[str] = None


class _LockContention(Exception):
    """目录 .lock 已被占用(另一进程持锁中)。"""

    def __init__(self, lock_path: Path):
        self.lock_path = lock_path
        super().__init__(str(lock_path))


@contextmanager
def _locked(day_dir: Path):
    """获取目录级 .lock(O_CREAT|O_EXCL)防并发;占用时抛 _LockContention。

    repush 与正式采集共用同一把锁(day_dir/.lock),保证 manifest.json 的
    任何写入者互斥,避免并发覆盖。
    """
    lock_path = day_dir / ".lock"
    try:
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise _LockContention(lock_path) from None
    try:
        yield
    finally:
        os.close(lock_fd)
        lock_path.unlink(missing_ok=True)


def resolve_window(date_str: Optional[str], lookback_hours: int,
                   now: Optional[datetime] = None):
    """窗口终点:--date 指定日取 20:00(工作日档),否则取当前时刻;均为 naive 上海时间。"""
    now_sh = (now or datetime.now(TZ)).replace(tzinfo=None)
    end = (datetime.combine(date.fromisoformat(date_str), WINDOW_END_TIME)
           if date_str else now_sh)
    return end - timedelta(hours=lookback_hours), end


def read_manifest(date_str: str, base_dir: Optional[Path] = None) -> Optional[dict]:
    path = Path(base_dir or BASE_DIR) / date_str / "manifest.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _regular_file(path: Path) -> bool:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(mode):
        raise ValueError("快讯归档文件类型异常")
    return True


def _existing_archive(day_dir: Path) -> dict | None:
    """仅在原锁内调用。区分首次运行、已知失败及无法确定是否安全重采的归档。"""
    if not _regular_file(day_dir / "manifest.json"):
        if any(_regular_file(day_dir / name) for name in ("digest.md", "flash_raw.json")):
            raise ValueError("已有快讯正文但缺少清单")
        return None
    existing = read_manifest(day_dir.name, day_dir.parent)
    if (not isinstance(existing, dict) or existing.get("run_date") != day_dir.name
            or type(existing.get("schema_version")) is not int
            or existing["schema_version"] not in (1, SCHEMA_VERSION)):
        raise ValueError("快讯归档清单日期或版本异常")
    status = existing.get("source_status")
    present = [_regular_file(day_dir / name) for name in ("digest.md", "flash_raw.json")]
    # v1 原文没有来源状态，不能只因清单被改成失败就放行重采。
    if status != collector.STATUS_COMPLETE and (
        type(existing.get("exit_code")) is not int or existing["exit_code"] != EXIT_CODES.get(status)
    ):
        raise ValueError("快讯来源状态与退出码不一致")
    if status == "run_error":
        # 编排异常只写失败清单，不应有正文。残留正文可能属于上一代。
        if ("files" in existing or any(present)
                or not isinstance(existing.get("error"), str)
                or (existing["schema_version"] == SCHEMA_VERSION
                    and existing.get("coverage", {}).get("source_status") != status)):
            raise ValueError("快讯异常回执与文件不一致")
        return None
    if status not in (collector.STATUS_COMPLETE, collector.STATUS_FAILED, collector.STATUS_STALLED,
                      collector.STATUS_TRUNCATED, collector.STATUS_DRIFT):
        raise ValueError("快讯归档状态未知")
    if not all(present):
        raise ValueError("快讯归档缺少文件")
    try:
        _verified_archive(existing, day_dir)
    except ChecksumMismatch as exc:
        if status != collector.STATUS_COMPLETE:
            raise ValueError("未完成的快讯归档存在哈希冲突") from exc
        raise
    return existing if status == collector.STATUS_COMPLETE else None


def doctor() -> dict:
    """live 探测金十:拉 1 页并校验必需字段。部署验证与日常排障入口。"""
    try:
        page = collector._fetch_page(requests.Session(), "")
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": formatter.safe_error(exc)}
    sample = page[0] if page else {}
    data = sample.get("data") or {}
    return {
        "ok": True,
        "rows": len(page),
        "required_fields_ok": bool(sample.get("id") and sample.get("time")
                                   and (data.get("content") or data.get("title"))),
        "sample_time": sample.get("time"),
    }


def run(config: dict, *, date_str: Optional[str] = None,
        lookback_hours: int = DEFAULT_LOOKBACK_HOURS,
        dry_run: bool = False, no_push: bool = False,
        force_refresh: bool = False, repush: bool = False,
        base_dir: Optional[Path] = None,
        collect_fn: Optional[Callable] = None,
        push_fn: Optional[Callable[[str, str], bool]] = None,
        now: Optional[datetime] = None) -> RunOutcome:
    base = Path(base_dir) if base_dir else BASE_DIR
    collect = collect_fn or collector.collect_window
    push = push_fn if push_fn is not None else _push_dingtalk

    window_start, window_end = resolve_window(date_str, lookback_hours, now)
    run_date = window_end.date().isoformat()
    day_dir = base / run_date
    manifest_path = day_dir / "manifest.json"
    digest_path = day_dir / "digest.md"
    title = f"宏观快讯速读 · {run_date}"

    if no_push and repush:
        raise ValueError("--no-push 与 --repush 互斥")
    if not repush or dry_run:
        keywords = flash_filter.load_keyword_config(config)

    if dry_run:
        # dry-run 是纯预览:必须先于 repush/幂等跳过逻辑返回,不受既有归档影响,
        # 兑现"--dry-run 不写不推,仅打印速读"契约(即使当日已有 complete 归档)。
        result = collect(window_start, window_end)
        candidates = flash_filter.filter_items(result.items, keywords)
        digest_md, _, _, _ = _render_archive(
            result, candidates, window_start, window_end, list(keywords), digest_path)
        print(digest_md)
        return RunOutcome(status=result.status,
                          exit_code=EXIT_CODES.get(result.status, 1),
                          digest_md=digest_md)

    if repush:
        # repush 也是 manifest.json 的写入者,必须与调度 run 互斥同一把 .lock。
        # 只有从未跑过(day_dir 都不存在)才是真 missing;目录已存在则先进锁再判,
        # 避免首次 run 持锁但文件尚未落地时把并发 repush 误判为 missing(应报 lock_contention)。
        if not day_dir.exists():
            print(f"{run_date} 无既有归档,无法 --repush", file=sys.stderr)
            return RunOutcome(status="repush_missing", exit_code=EXIT_CODES["repush_missing"])
        try:
            with _locked(day_dir):
                # 持锁后重读最新落地的 manifest 与 digest,避免用锁外旧快照覆盖
                try:
                    latest = read_manifest(run_date, base)
                    if latest is not None and not isinstance(latest, dict):
                        raise ValueError("无效的快讯归档清单")
                except (OSError, ValueError):
                    return RunOutcome(status="archive_corrupt", exit_code=EXIT_CODES["archive_corrupt"])
                if not latest or not digest_path.exists():
                    print(f"{run_date} 无既有归档,无法 --repush", file=sys.stderr)
                    return RunOutcome(status="repush_missing",
                                      exit_code=EXIT_CODES["repush_missing"])
                if latest.get("source_status") != collector.STATUS_COMPLETE:
                    print(f"{run_date} 归档状态 {latest.get('source_status')} 非 complete,"
                          f"不支持 --repush(仅重推完整归档;失败日请 --force-refresh 重采)。",
                          file=sys.stderr)
                    return RunOutcome(status="repush_not_complete",
                                      exit_code=EXIT_CODES["repush_not_complete"], manifest=latest)
                try:
                    raw = _verified_archive(latest, day_dir)
                    push_md = _archived_push(latest, raw, digest_path)
                except (OSError, KeyError, TypeError, ValueError):
                    print(f"{run_date} 归档或推送文本校验失败，拒绝 --repush。", file=sys.stderr)
                    return RunOutcome(status="archive_corrupt",
                                      exit_code=EXIT_CODES["archive_corrupt"], manifest=latest)
                latest["push_status"], latest["pushed_at"] = _send(push, title, push_md)
                # 持久化退出码:成功清除可能残留的旧 push_failed=8,失败置 8 让调用方感知
                latest["exit_code"] = 0 if latest["push_status"] == "success" else EXIT_CODES["push_failed"]
                _atomic_write(manifest_path, _dumps(latest))
                return RunOutcome(status="repushed", exit_code=latest["exit_code"],
                                  manifest=latest, push_md=push_md)
        except _LockContention as exc:
            print(f"{run_date} 已有进行中的 run({exc.lock_path});确认为残留锁可删除后重试。",
                  file=sys.stderr)
            return RunOutcome(status="lock_contention", exit_code=EXIT_CODES["lock_contention"])

    day_dir.mkdir(parents=True, exist_ok=True)
    try:
        with _locked(day_dir):
            # 持锁后才做幂等判断，避免另一进程在判断后、取锁前完成归档。
            if not force_refresh:
                try:
                    existing = _existing_archive(day_dir)
                    if existing is not None:
                        print(f"{run_date} 已有 complete 归档,幂等跳过(--force-refresh 重采 / --repush 重推)。")
                        return RunOutcome(status="skipped_existing", exit_code=0, manifest=existing)
                except ChecksumMismatch:
                    logger.warning("[macro-flash] %s 归档文件哈希不符，重新采集修复", run_date)
                except (OSError, KeyError, TypeError, ValueError, AttributeError):
                    logger.warning("[macro-flash] %s 既有归档无法核实，保留现场，停止采集", run_date)
                    return RunOutcome(status="archive_corrupt", exit_code=EXIT_CODES["archive_corrupt"])
            push_status, pushed_at = "skipped", None
            try:
                result = collect(window_start, window_end)
                candidates = flash_filter.filter_items(result.items, keywords)
                digest_md, planned_push, coverage, archive_summary = _render_archive(
                    result, candidates, window_start, window_end, list(keywords), digest_path)
                raw_payload = _dumps({
                    "schema_version": SCHEMA_VERSION,
                    "source_status": result.status,
                    "window_start": str(window_start), "window_end": str(window_end),
                    "items": result.items,
                    "push_digest": planned_push,
                })
                manifest = {
                    "schema_version": SCHEMA_VERSION,
                    "run_date": run_date,
                    "window_start": str(window_start),
                    "window_end": str(window_end),
                    "lookback_hours": lookback_hours,
                    "source_status": result.status,
                    "error": archive_summary["error"],
                    "raw_count": result.raw_count,
                    "dropped_count": result.dropped_count,
                    "matched_count": len(candidates),
                    "window_count": len(result.items),
                    "selected_count": coverage["selected_count"],
                    "omitted_count": coverage["omitted_count"],
                    "coverage": coverage,
                    "summary": archive_summary,
                    "pages": result.pages,
                    "files": {
                        "flash_raw": {"path": "flash_raw.json", "sha256": _sha256(raw_payload)},
                        "digest": {"path": "digest.md", "sha256": _sha256(digest_md)},
                    },
                    "candidates": [_candidate_row(c) for c in candidates],
                    # 生成时定格主题顺序:repush 用归档代语义重建推送,不受后续词表调整影响
                    "topic_order": list(keywords),
                    "generated_at": _now_iso(),
                }
                push_md = None
                if not no_push and planned_push is None:
                    push_status = "failed"
                elif not no_push:
                    push_md = planned_push
                    push_status, pushed_at = _send(push, title, push_md)
                manifest.update(push_status=push_status, pushed_at=pushed_at)
                exit_code = EXIT_CODES.get(result.status, 1)
                if exit_code == 0 and push_status in ("failed", "unknown"):
                    exit_code = EXIT_CODES["push_failed"]  # 归档成功推送失败:不静默,同日补推走 --repush
                manifest["exit_code"] = exit_code
                # 提交点:所有慢速工作(采集+推送)完成后,三个最终文件连续 os.replace 落地
                # (内容文件在前、manifest 作为 commit marker 最后写),把撕裂写窗口从"横跨整个
                # 推送"收窄到三次连续 os.replace 的微秒级;推送中途崩溃则旧一代文件保持完整不被触碰。
                _atomic_write(day_dir / "flash_raw.json", raw_payload)
                _atomic_write(digest_path, digest_md)
                _atomic_write(manifest_path, _dumps(manifest))
                return RunOutcome(status=result.status, exit_code=exit_code,
                                  manifest=manifest, digest_md=digest_md, push_md=push_md)
            except Exception as exc:  # noqa: BLE001 — 编排层意外异常也落 manifest,兑现"唯一 run receipt"
                error = formatter.safe_error(exc)
                logger.error("[macro-flash] run 异常 %s", type(exc).__name__)
                err_manifest = {
                    "schema_version": SCHEMA_VERSION, "run_date": run_date,
                    "window_start": str(window_start), "window_end": str(window_end),
                    "lookback_hours": lookback_hours,
                    "source_status": "run_error", "error": error,
                    "raw_count": None, "window_count": None, "matched_count": None,
                    "selected_count": None, "omitted_count": None,
                    "coverage": {"source_status": "run_error", "error": error,
                                 "topics": None},
                    "push_status": push_status, "pushed_at": pushed_at,
                    "exit_code": EXIT_CODES["run_error"], "generated_at": _now_iso(),
                }
                _atomic_write(manifest_path, _dumps(err_manifest))
                return RunOutcome(status="run_error", exit_code=EXIT_CODES["run_error"],
                                  manifest=err_manifest)
    except _LockContention as exc:
        print(f"{run_date} 已有进行中的 run({exc.lock_path});确认为残留锁可删除后重试。",
              file=sys.stderr)
        return RunOutcome(status="lock_contention", exit_code=EXIT_CODES["lock_contention"])


def _render_archive(result, candidates, window_start, window_end, topic_order, digest_path):
    # 与即将原子归档的 flash_raw.json.items 使用同一个完整快照，绝不传精选列表。
    archive_summary = summary.build_summary(
        result.items, source_status=result.status, error=result.error)
    try:
        push_md, coverage = formatter.build_push_plan(
            candidates, window_start=window_start, window_end=window_end,
            source_status=result.status, raw_count=result.raw_count, window_count=len(result.items),
            topic_order=topic_order, archive_hint=_rel(digest_path), error=result.error,
            summary_md=summary.render_summary(archive_summary, compact=True))
    except formatter.PushBudgetExceeded as exc:
        # 归档仍然有效。没有生成计划时不能把未计算的数量写成 0。
        push_md = None
        coverage = {"raw_count": result.raw_count, "window_count": len(result.items),
                    "matched_count": len(candidates), "selected_count": None, "omitted_count": None,
                    "topics": None, "source_status": result.status, "error": archive_summary["error"],
                    "plan_error": str(exc)}
    digest_md = formatter.build_digest_markdown(
        candidates, window_start=window_start, window_end=window_end,
        source_status=result.status, raw_count=result.raw_count, topic_order=topic_order)
    digest_md += "\n" + summary.render_summary(archive_summary)
    return digest_md, push_md, coverage, archive_summary


def _candidate_row(cand) -> dict:
    data = cand.item.get("data") or {}
    text = (data.get("title") or data.get("content") or "")[:CANDIDATE_TEXT_LIMIT]
    return {"id": cand.item.get("id"), "time": cand.item.get("time"),
            "topic": cand.topic, "important": bool(cand.item.get("important")),
            "text": text}


def _send(push, title, body):
    try:
        status = "success" if push(title, body) else "failed"
    except Exception as exc:
        logger.error("[macro-flash] 发送未取得回执 %s", type(exc).__name__)
        status = "unknown"
    return status, _now_iso()


def _push_dingtalk(title: str, content: str) -> bool:
    """与 volume_watch 同模式:token/secret 由 pusher.initialize() 从 env 读。"""
    from pushers.dingtalk_pusher import DingTalkPusher
    pusher = DingTalkPusher(config={})
    if not pusher.initialize():
        logger.error("[macro-flash] DingTalk pusher 未启用(缺 env),跳过推送")
        return False
    ok = pusher.send_markdown(title=title, content=content)
    logger.info("[macro-flash] 推送 %s", "成功" if ok else "失败")
    return ok


def _atomic_write(path: Path, content: str) -> None:
    atomic_text(path, content)


def _dumps(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _verified_archive(manifest: dict, day_dir: Path) -> dict:
    try:
        read_verified_file(day_dir, manifest, "digest", "digest.md")
    except ChecksumMismatch:
        # 摘要撕裂时仍须核对原文。若原文无法读取或解释，不能自动覆盖。
        read_verified_raw(day_dir, manifest)
        raise
    return read_verified_raw(day_dir, manifest)


def _archived_push(manifest: dict, raw: dict, digest_path: Path) -> str:
    """v2 只重放校验过的同代文本，只有 v1 使用归档主题重建。"""
    if raw["schema_version"] == 2:
        text = raw["push_digest"]
        if (not isinstance(text, str) or not text.strip()
                or len(text.encode("utf-8")) > formatter.PUSH_BODY_MAX_BYTES):
            raise ValueError("推送快照无效或超限")
        return text

    items = raw["items"]
    raw_by_id = {row["id"]: row for row in items}
    candidates = [flash_filter.FlashCandidate(item=raw_by_id[c["id"]], topic=c["topic"])
                  for c in manifest["candidates"]]
    if len(candidates) != manifest["matched_count"]:
        raise ValueError("旧版归档候选数不符")
    archived_summary = summary.build_summary(
        items, source_status=manifest["source_status"], error=manifest.get("error"))
    push_md, coverage = formatter.build_push_plan(
        candidates, window_start=datetime.fromisoformat(manifest["window_start"]),
        window_end=datetime.fromisoformat(manifest["window_end"]),
        source_status=manifest["source_status"], raw_count=manifest["raw_count"],
        window_count=len(items), topic_order=manifest.get("topic_order") or [],
        archive_hint=_rel(digest_path), error=manifest.get("error"),
        summary_md=summary.render_summary(archived_summary, compact=True))
    manifest.update(coverage=coverage, summary=archived_summary, window_count=len(items),
                    selected_count=coverage["selected_count"], omitted_count=coverage["omitted_count"])
    return push_md


def _rel(path: Path) -> str:
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def _now_iso() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")
