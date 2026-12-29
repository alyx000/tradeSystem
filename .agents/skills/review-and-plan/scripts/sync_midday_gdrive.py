#!/usr/bin/env python3
"""将午间半场数据包（11:30 截点）采集并原地同步至本人私有 Google Drive。

供工作日 12:10 launchd 定时调用，作为约 12:15 Gemini 定时推送「午间复盘与午后作战卡」的云端中转源：
  1) 只读校验本地 SQLite 交易日历（非交易日自动跳过，零网络请求）
  2) 调用 collect_review_plan.py midday 采集 11:30 半场数据包（严格只读、不写业务表）
  3) 静态隐私门禁（零 TZZB 原始账户 ID）+ 核验目标 Drive 目录及已有文件仅本人可见
  4) 原地更新私有目录「交易复盘归档」中的固定文件 midday-snapshot-latest.md

运行入口（仓库根目录）：
  scripts/project-python .agents/skills/review-and-plan/scripts/sync_midday_gdrive.py \
    --input-by USER [--date YYYY-MM-DD] [--at-time 11:30] [--dry-run]
"""
from __future__ import annotations

import argparse
import hashlib
import os
import json
import re
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[3]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from sync_review_gdrive import (  # noqa: E402
    DEFAULT_FOLDER_ID,
    DEFAULT_FOLDER_NAME,
    SENSITIVE_ACCOUNT_PATTERNS,
    _check_patterns,
    _list_folder_files,
    _parse_json_output,
    _run_cli,
    _sync_one_drive_file,
    _verify_private_folder,
)

COLLECT_SCRIPT = SCRIPT_DIR / "collect_review_plan.py"
DB_PATH = REPO_ROOT / "data" / "trade.db"
LOCAL_CACHE_PATH = REPO_ROOT / "data" / "runs" / "midday-review" / "latest.md"
DEFAULT_REMOTE_NAME = "midday-snapshot-latest.md"
TZ_SHANGHAI = timezone(timedelta(hours=8))


def _private_to_me(info: dict[str, Any]) -> bool:
    """gdrive info 可能省略 shared=false，要求本人是唯一所有者且仅有这条权限。"""
    if "shared" in info and info["shared"] is not False:
        return False
    owners, permissions = info.get("owners"), info.get("permissions")
    if not isinstance(owners, list) or len(owners) != 1:
        return False
    if not isinstance(permissions, list) or len(permissions) != 1:
        return False
    owner, permission = owners[0], permissions[0]
    if not isinstance(owner, dict) or not isinstance(permission, dict):
        return False
    owner_id = owner.get("permissionId")
    return (
        owner.get("me") is True
        and isinstance(owner_id, str) and bool(owner_id.strip())
        and permission.get("id") == owner_id
        and permission.get("type") == "user" and permission.get("role") == "owner"
        and permission.get("deleted", False) is False
    )


def _today_shanghai() -> str:
    return datetime.now(TZ_SHANGHAI).strftime("%Y-%m-%d")


def _in_midday_window(day: str) -> bool:
    now = datetime.now(TZ_SHANGHAI)
    return now.date().isoformat() == day and "11:30" <= now.strftime("%H:%M") <= "12:45"


def _check_is_trading_day(date_str: str) -> tuple[bool, str]:
    """只读查询本地 SQLite trade_calendar；缺失记录时按自然日周一至周五降级放行。"""
    if DB_PATH.exists():
        uri = f"file:{DB_PATH}?mode=ro"
        try:
            conn = sqlite3.connect(uri, uri=True, timeout=5.0)
            try:
                row = conn.execute(
                    "SELECT is_open FROM trade_calendar WHERE date = ? AND exchange = 'SSE' LIMIT 1",
                    (date_str,),
                ).fetchone()
                if row is not None:
                    is_open = int(row[0]) == 1
                    return is_open, "sqlite_trade_calendar"
            finally:
                conn.close()
        except sqlite3.Error as exc:
            print(f"[warn] 读取本地交易日历失败，降级按工作日判断: {exc}", file=sys.stderr)

    weekday = datetime.strptime(date_str, "%Y-%m-%d").isoweekday()
    return weekday <= 5, "weekday_fallback"


def _collect_midday_packet(date_str: str, at_time: str) -> str:
    cmd = [
        sys.executable,
        str(COLLECT_SCRIPT),
        "midday",
        "--date",
        date_str,
        "--at-time",
        at_time,
    ]
    proc = subprocess.run(cmd, cwd=str(REPO_ROOT), capture_output=True, text=True)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(f"collect_review_plan.py midday 失败 (rc={proc.returncode}): {err[:600]}")
    output = proc.stdout.strip()
    if not output:
        raise RuntimeError("collect_review_plan.py midday 返回空内容")
    return output


def _build_snapshot_markdown(raw_packet: str, *, date_str: str, at_time: str, generated_at: str) -> str:
    header = (
        f"# 午间半场数据包 {date_str} {at_time}\n\n"
        f"> 生成时间：{generated_at} ｜ 事实日期：{date_str} ｜ 采集截点：{at_time}（仅作午间复盘与午后作战卡数据源，非晚间完整复盘定稿）\n\n"
    )
    return header + raw_packet.rstrip() + "\n"


def _save_private(path, text):
    if path.is_symlink() or any(parent.is_symlink() for parent in path.parents):
        raise ValueError("缓存路径存在链接")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.parent.resolve() != path.parent or path.parent.stat().st_mode & 0o022:
        raise ValueError("缓存目录不安全")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(text.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def _private_file(file_id, args, expected=None):
    if not isinstance(file_id, str) or not re.fullmatch("[A-Za-z0-9_-]+", file_id):
        raise ValueError("缺少文件标识")
    raw = _run_cli("gdrive", ["readonly", "info", file_id, "--json"], max_retries=args.max_retries)
    info = _parse_json_output(raw, "midday file")
    if (not _private_to_me(info) or info.get("id") != file_id or info.get("name") != args.remote_name
            or info.get("mimeType") != "text/markdown" or info.get("trashed", False) is not False
            or info.get("parents") != [args.folder_id]):
        raise RuntimeError("未核实目标私有文件")
    if expected is not None and (str(info.get("size")) != str(len(expected))
                                 or info.get("sha256Checksum") != hashlib.sha256(expected).hexdigest()):
        raise RuntimeError("文件内容未核验")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="采集 11:30 午间半场数据包并原地同步至本人私有 Google Drive"
    )
    parser.add_argument("--date", default="", help="目标交易日 YYYY-MM-DD（默认北京时间今天）")
    parser.add_argument("--at-time", default="11:30", help="半场采集截点 HH:MM（默认 11:30）")
    parser.add_argument("--folder-id", default=DEFAULT_FOLDER_ID, help="目标私有 Google Drive 文件夹 ID")
    parser.add_argument("--remote-name", default=DEFAULT_REMOTE_NAME, help="云端固定文件名")
    parser.add_argument("--skip-calendar-guard", action="store_true", help="跳过非交易日守卫（仅调试用）")
    parser.add_argument("--dry-run", action="store_true", help="只读预演：采集并校验隐私，不写入云端")
    parser.add_argument("--skip-drive", action="store_true", help="仅本地采集并写入缓存，不调用 gdrive")
    parser.add_argument("--max-retries", type=int, default=3, help="gdrive 遇限流时最大重试次数")
    parser.add_argument("--input-by", required=True, choices=("USER", "launchd"))
    args = parser.parse_args()
    if not args.skip_drive and (args.folder_id != DEFAULT_FOLDER_ID or args.remote_name != DEFAULT_REMOTE_NAME):
        parser.error("午间同步仅允许指定私有目录及固定文件名")
    if args.input_by == "launchd" and (args.date or args.skip_calendar_guard or args.at_time != "11:30"):
        parser.error("定时任务仅允许按当日开放日历采集 11:30 快照")

    date_str = args.date.strip() or _today_shanghai()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_str):
        print(f"ERROR: --date 须为 YYYY-MM-DD，收到: {date_str}", file=sys.stderr)
        return 2
    if not re.fullmatch(r"\d{2}:\d{2}", args.at_time):
        print(f"ERROR: --at-time 须为 HH:MM，收到: {args.at_time}", file=sys.stderr)
        return 2

    now_iso = datetime.now(TZ_SHANGHAI).isoformat(timespec="seconds")

    if not args.skip_calendar_guard:
        is_open, cal_source = _check_is_trading_day(date_str)
        if cal_source != "sqlite_trade_calendar":
            print("MIDDAY CALENDAR FAILED: SSE calendar unavailable", file=sys.stderr)
            return 1
        if not is_open:
            print(
                json.dumps(
                    {
                        "status": "skipped_non_trading_day",
                        "input_by": args.input_by,
                        "date": date_str,
                        "calendar_source": cal_source,
                        "checked_at": now_iso,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0

    if not args.skip_drive:
        if args.skip_calendar_guard or args.at_time != "11:30" or not _in_midday_window(date_str):
            print("MIDDAY SYNC BLOCKED: expected today's 11:30 snapshot during 11:30-12:45 Asia/Shanghai", file=sys.stderr)
            return 1
        try:
            folder_info = _verify_private_folder(args.folder_id, max_retries=args.max_retries)
            if not _private_to_me(folder_info) or folder_info.get("name") != DEFAULT_FOLDER_NAME:
                raise RuntimeError("无法确认目标私有目录")
        except Exception as exc:
            print(f"MIDDAY GDRIVE PREFLIGHT FAILED: {type(exc).__name__} (check gdrive auth status and private folder)", file=sys.stderr)
            return 1

    try:
        raw_packet = _collect_midday_packet(date_str, args.at_time)
        if f"目标日 {date_str} (切片 {args.at_time})" not in raw_packet:
            raise RuntimeError("采集日期或截点不符")
        md_text = _build_snapshot_markdown(
            raw_packet,
            date_str=date_str,
            at_time=args.at_time,
            generated_at=now_iso,
        )
        _check_patterns(md_text, args.remote_name, SENSITIVE_ACCOUNT_PATTERNS)
    except Exception as exc:
        print(f"MIDDAY COLLECT/PRIVACY FAILED: {type(exc).__name__}", file=sys.stderr)
        return 1

    if not args.dry_run:
        try:
            _save_private(LOCAL_CACHE_PATH, md_text)
        except (OSError, ValueError):
            print("午间私有缓存写入失败，未同步", file=sys.stderr)
            return 1

    if args.skip_drive:
        print(
            json.dumps(
                {
                    "input_by": args.input_by,
                    "status": "local_only_dry_run" if args.dry_run else "local_only",
                    "date": date_str,
                    "at_time": args.at_time,
                    "generated_at": now_iso,
                    "local_cache": str(LOCAL_CACHE_PATH),
                    "size_bytes": len(md_text.encode("utf-8")),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    try:
        existing = _list_folder_files(args.folder_id, max_retries=args.max_retries, strict=True)
        matches = existing.get(args.remote_name, [])
        if len(matches) > 1:
            raise RuntimeError("存在同名快照")
        if matches:
            _private_file(matches[0]["id"], args)
        with tempfile.TemporaryDirectory(prefix="midday-gdrive-") as tmp_dir:
            staged_path = Path(tmp_dir) / args.remote_name
            staged_path.write_text(md_text, encoding="utf-8")
            if not _in_midday_window(date_str):
                raise RuntimeError("已超过午间同步窗口")
            file_receipt = _sync_one_drive_file(
                local_path=staged_path,
                remote_name=args.remote_name,
                mime_type="text/markdown",
                folder_id=args.folder_id,
                existing_by_name=existing,
                require_receipt_id=True,
                dry_run=args.dry_run,
                max_retries=args.max_retries,
            )
            if not args.dry_run:
                file_id = file_receipt.get("file_id")
                if matches and matches[0]["id"] != file_id:
                    raise RuntimeError("回执文件标识不符")
                _private_file(file_id, args, md_text.encode("utf-8"))
    except Exception as exc:
        print(f"MIDDAY GDRIVE SYNC UNVERIFIED: {type(exc).__name__} (check gdrive auth status and private folder)", file=sys.stderr)
        return 1

    receipt: dict[str, Any] = {
        "status": "dry_run" if args.dry_run else "synced",
        "input_by": args.input_by,
        "date": date_str,
        "at_time": args.at_time,
        "synced_at": datetime.now(TZ_SHANGHAI).isoformat(timespec="seconds"),
        "folder_id": args.folder_id,
        "folder_name": folder_info.get("name", DEFAULT_FOLDER_NAME),
        "folder_url": f"https://drive.google.com/drive/folders/{args.folder_id}",
        "shared_verified": False,
        "content_verified": not args.dry_run,
        "file": file_receipt,
    }
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
