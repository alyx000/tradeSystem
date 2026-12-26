"""为四个原自动化压缩本地证据。只读，无补采、删除、模型或通知权限。"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import date, datetime, timedelta
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from zoneinfo import ZoneInfo

import yaml

ROOT = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "scripts"))

from db.connection import get_readonly_connection
from utils.post_archive import read_archive

TZ = ZoneInfo("Asia/Shanghai")
BLOCKS = ("indices", "total_volume", "breadth", "limit_up", "limit_down", "limit_step",
          "sector_industry", "sector_concept", "top_volume_stocks", "low_price_effect",
          "market_strength", "ipo_effect", "consecutive_pool", "consecutive_limit_down",
          "theme_launch", "board_break_feedback", "strong_stock_feedback")
PINS = {
    "cache_cleanup.py": "5cbbc129b8024a5429c5b60d67041570cac023a1f3a9dfb3f3d6e43a9830a4cf",
    "archive_temp_cleanup.py": "be3190b8c04f54ca6eb5770129339776efe380225953274aaf80550c514b7fa4",
}
PROBLEMS = (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError,
            sqlite3.Error, yaml.YAMLError, subprocess.SubprocessError, RecursionError)


def check(condition):
    if not condition:
        raise ValueError("证据不足")


def open_day(db, day):
    flags = db.execute("SELECT is_open FROM trade_calendar WHERE date=? AND exchange='SSE'", (day,)).fetchall()
    check(len(flags) == 1 and type(flags[0][0]) is int and flags[0][0] in (0, 1))
    return flags[0][0]


def stamp(value, day):
    instant = datetime.fromisoformat(value)
    local = instant.astimezone(TZ) if instant.tzinfo else instant.replace(tzinfo=TZ)
    check(local.date().isoformat() == day and local.hour >= 15 and local <= datetime.now(TZ))
    return local


def canonical(value):
    # 非有限数只参与内存对账，质量另行检查，禁止输出成合法 JSON 数值。
    return json.dumps(value, sort_keys=True, allow_nan=True, ensure_ascii=False,
                      default=lambda obj: obj.isoformat())


def state(block, day):
    if block is None:
        return "missing"
    if not block:
        return "empty_unverified"
    if isinstance(block, dict):
        if block.get("error"):
            return "source_failed"
        if "trade_date" in block and str(block["trade_date"]).replace("-", "") != day.replace("-", ""):
            return "date_mismatch"
        value = block.get("status")
        if value in ("partial", "missing_data", "skipped", "source_failed", "failed", "uncomputed"):
            return value
        if block.get("errors") or block.get("gaps"):
            return "has_gaps"
        if any(k in block and block[k] == [] for k in ("stocks", "data", "rows")):
            return "empty_unverified"
        if value not in (None, "complete", "ok", "success"):
            return "check_status"
    return "present"


def post(root, db, day):
    """对账按对象比较。仅列明仍需核对的字段，不从存在推断数据质量。"""
    path = root / "daily" / day / "post-market.yaml"
    original = path.stat()
    archive = read_archive(path)
    rows = db.execute("SELECT raw_data FROM daily_market WHERE date=?", (day,)).fetchall()
    check(len(rows) == 1)
    stored = json.loads(rows[0][0])
    for envelope in (stored, archive):
        check(envelope["date"] == envelope["raw_data"]["date"] == day)
        check(stamp(envelope["generated_at"], day).hour >= 16)
    pending = root / "data/pending_writes.json"
    entries = json.loads(pending.read_bytes()) if pending.exists() else []
    check(isinstance(entries, list))
    stale = sum(1 for item in entries if item["table"] == "daily_market" and item["data"]["date"] == day)
    raw = stored["raw_data"]
    flags = {key: state(raw.get(key), day) for key in BLOCKS}
    gaps = {k: v for k, v in flags.items() if v != "present"}
    low = raw.get("low_price_effect")
    coverage = (low or {}).get("coverage", {}) if isinstance(low, dict) else {}
    unique, ratio = coverage.get("unique_quote_count"), coverage.get("valid_quote_ratio")
    if not (type(unique) is int and unique >= 4000 and type(ratio) in (float, int) and 0.98 <= ratio <= 1):
        gaps.setdefault("low_price_effect", "coverage_unverified")
    same = canonical(archive) == canonical(stored)
    nonfinite = 0
    for key, value in raw.items():
        try:
            json.dumps(value, allow_nan=False, default=lambda item: item.isoformat())
        except ValueError:
            nonfinite += 1
            if key in BLOCKS or key == "dragon_tiger":
                gaps.setdefault(key, "nonfinite")
    if type(ratio) is float and not math.isfinite(ratio):
        ratio = None
    current = path.stat()
    check((original.st_ino, original.st_mtime_ns, original.st_size) ==
          (current.st_ino, current.st_mtime_ns, current.st_size))
    return dict(status="matched" if same and not stale and not gaps and not nonfinite else "partial", same=same,
                pending=stale, nonfinite_blocks=nonfinite, checked=len(flags), attention=gaps, generated_at=stored["generated_at"],
                low_price_unique=unique if type(unique) is int else None,
                low_price_ratio=ratio if type(ratio) in (float, int) else None,
                note="仅核对归档、日期与缺口标记。样本覆盖、空榜及各专项仍按原规则核验。")


def emotion(root, db, day):
    from services.emotion_leader.review_change import build
    reports = root / "data/reports/emotion-leader"
    def read_report(target):
        path = reports / (target + ".json")
        check(path.resolve() == path)
        content = path.read_bytes()
        data = json.loads(content)
        check(data["date"] == target and data["input_by"] == "codex_automation"
              and data["lookback_days"] == 90 and not data.get("historical_recalculation"))
        check(datetime.fromisoformat(data["generated_at"]).tzinfo is not None)
        stamp(data["generated_at"], target)
        return data, content

    current, original = read_report(day)
    if current["status"] == "source_failed":
        return dict(status="source_failed", note="当日情绪核心来源失败")
    check(current["status"] in ("ok", "partial") and (reports / (day+".md")).stat().st_size > 0)
    prior = date.fromisoformat(day)
    for _ in range(90):
        prior -= timedelta(days=1)
        if open_day(db, prior.isoformat()):
            break
    else:
        raise ValueError("严格上一开放日缺失")
    missing = dict(status="missing_data", note="无可比基线", expected_previous=prior.isoformat())
    try:
        previous, prior_content = read_report(prior.isoformat())
    except PROBLEMS:
        return missing
    if previous.get("status") not in ("ok", "partial"):
        return missing
    result = build(current, day, emotion_dir=reports, daily_dir=root/"daily")
    check((reports / (day+".json")).read_bytes() == original
          and (reports / (prior.isoformat()+".json")).read_bytes() == prior_content)
    if result.get("previous_date") != prior.isoformat():
        return missing
    if result.get("status") == "source_failed":
        return dict(status="source_failed", previous_date=prior.isoformat(),
                    note="两日市场事实、晋级依据或情绪核心结构缺口，须查原回执")
    transitions = result.get("transitions") or {}
    return {**{k: result.get(k) for k in ("status", "previous_date", "facts", "current_report_status",
                                          "previous_report_status", "height_fact", "source_error_count")},
            "base_count": transitions.get("base_count"), "missing": transitions.get("missing"),
            "board_status": (result.get("board") or {}).get("status"),
            "note": "程序只提供计算依据，原任务保留五段解读并核对缺口。"}


def _wide_identity(db, runs, folder, day, receipt, market):
    target = date.fromisoformat(day)
    check(target.isoformat() == day and receipt["run_date"] == day)
    current = open_day(db, day)
    tomorrow = open_day(db, (target + timedelta(days=1)).isoformat())
    check(current or tomorrow)
    check(date.fromisoformat(market).isoformat() == market and market <= day)
    check(open_day(db, market) == 1)
    cursor = date.fromisoformat(market)
    while cursor < target:
        cursor += timedelta(days=1)
        check(open_day(db, cursor.isoformat()) == 0)
    if "calendar_today" in receipt:
        check(receipt["calendar_today"] == str(current))
    if "calendar_next_day" in receipt:
        check(receipt["calendar_next_day"] == str(tomorrow))
    check(folder.resolve() == folder and folder.is_relative_to(runs / day))
    check(datetime.fromisoformat(receipt["verified_at"]).tzinfo is not None)
    stamp(receipt["verified_at"], day)
    actor, kind = receipt["input_by"], receipt["run_kind"]
    if folder == runs / day:
        check(actor == "automation-5" and (kind == "scheduled" or (kind == "pre_trading_eve" and not current)))
    else:
        check(folder.parent == runs / day and re.fullmatch(r"retry-[0-9]{6}", folder.name)
              and (actor, kind) in (("USER", "manual_retry"), ("automation-5", "scheduled")))
    if receipt["status"] == "source_failed":
        check(receipt["market_date_target"] == market)
    else:
        check(receipt["status"] in ("complete", "partial") and receipt["market_date"] == market
              and receipt["screen_rules"] == "ma30_v1")


def wide(root, db, day):
    """宽幅分支只确认本地证据与技术名单差分，不判定推送。"""
    from tools import tgb_wide_range_archive as archive
    from tools.tgb_wide_range_notify import read_candidates
    now = date.fromisoformat(day)
    tomorrow = (now + timedelta(days=1)).isoformat()
    flags = open_day(db, day), open_day(db, tomorrow)
    if not any(flags):
        return dict(status="skipped", reason="当日及下一自然日均休市")
    market = db.execute("SELECT MAX(date) FROM trade_calendar WHERE exchange='SSE' AND is_open=1 AND date<=?",
                        (day,)).fetchone()[0]
    check(market and date.fromisoformat(market) <= now)
    m = date.fromisoformat(market)
    for d in archive.civil_days(m, now):
        check(open_day(db, d.isoformat()) == int(d == m))
    runs = root / "data/reports/tgb-wide-range/runs"
    state, _, selected, _ = archive.archived_day(runs, day, market, *flags)
    base = dict(market_date=market, status=state, eve=not flags[0])
    if state not in ("collected", "eve_verified", "reused", "source_failed"):
        return base
    run = runs / selected
    try:
        receipt = archive.read_receipt(run)
        _wide_identity(db, runs, run, day, receipt, market)
        check((state == "source_failed") == (receipt["status"] == "source_failed"))
    except PROBLEMS:
        return dict(base, status="unverified")
    base["kind"] = receipt["run_kind"]
    if state == "source_failed":
        return base
    current = read_candidates(run, require_ma30=True)
    check(set(current) == archive.verified_codes(run, receipt))
    base.update(status=receipt["status"], candidates=len(current), comparison="unverified")
    try:
        prior = receipt["comparison_baseline_run"]
        prior_day = receipt["comparison_baseline_market"]
        relative = Path(receipt.get("comparison_baseline_archive", prior))
        folder = runs / relative
        check(folder.resolve() == folder and folder.is_relative_to(runs / prior)
              and date.fromisoformat(prior_day) <= min(m, date.fromisoformat(prior))
              and date.fromisoformat(prior) < now and open_day(db, prior_day) == 1)
        before = archive.read_receipt(folder)
        _wide_identity(db, runs, folder, prior, before, prior_day)
        check(before["status"] in ("partial", "complete"))
        archive.checked_artifact(folder, "report.md")
        previous = read_candidates(folder, require_ma30=True)
        check(set(previous) == archive.verified_codes(folder, before))
        added = current.keys() - previous.keys()
        removed = previous.keys() - current.keys()
        check(len(added) == int(receipt["candidates_added"]) and len(removed) == int(receipt["candidates_removed"]))
        base.update(comparison="ma30_v1", previous_market=prior_day, added=len(added), removed=len(removed),
                    note="仅为封存技术名单差分，风险剔除和通知以原发送入口为准。")
    except PROBLEMS:
        base["comparison"] = "unverified"
    return base


def preview(root, section, actor, day):
    """原任务按顺序调用。人工模式仅查原件身份，不运行清理。"""
    name = "cache_cleanup.py" if section == "cache" else "archive_temp_cleanup.py"
    target = root / "scripts/automations" / name
    check(target.resolve() == target and target.is_file() and not target.is_symlink())
    check(hashlib.sha256(target.read_bytes()).hexdigest() == PINS[name])
    if actor == "USER":
        return dict(status="identity_verified", section=section, preview="not_run")
    now = datetime.now(TZ)
    check(actor == "codex_automation" and root == Path.home() / "tradeSystem"
          and now.date().isoformat() == day and now.weekday() == 6 and now.strftime("%H%M") >= "1530")
    command = ["scripts/project-python", "-B", "scripts/automations/" + name]
    if section == "archive":
        command += ["--scope", "weekly", "--input-by", actor]
    result = subprocess.run(command, cwd=root, text=True, capture_output=True, timeout=600, check=True)
    check(not result.stderr.strip())
    output = result.stdout.strip()
    if section == "cache":
        match = re.fullmatch(r"预览候选 (\d+) 个，文件占用 (\d+) 字节，跳过 (\d+) 个", output)
        check(match)
        count, size, skipped = map(int, match.groups())
        return dict(status="preview", count=count, allocated_bytes=size, skipped=skipped)
    data = json.loads(output)
    check(data["action"] == "预览" and re.fullmatch("[a-f0-9]{64}", data["plan_sha256"]))
    check(all(type(v) is int and v >= 0 for v in (data["count"], data["allocated_bytes"],
              *data["skipped"].values(), *data["kinds"].values())))
    check(data["count"] == sum(data["kinds"].values()))
    return dict(status="preview", count=data["count"], allocated_bytes=data["allocated_bytes"],
                skipped=sum(data["skipped"].values()), kinds=data["kinds"], plan_sha256=data["plan_sha256"])


def inspect(root, task, day, actor):
    if task in ("cache", "archive"):
        return preview(root, task, actor, day)
    with closing(get_readonly_connection(root / "data/trade.db")) as db:
        db.execute("BEGIN")
        if task == "wide":
            return wide(root, db, day)
        if not open_day(db, day):
            return dict(status="skipped", reason="SSE 休市")
        return (post if task == "post" else emotion)(root, db, day)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("task", choices=("post", "emotion", "wide", "cache", "archive"))
    parser.add_argument("--date", required=True)
    parser.add_argument("--input-by", choices=("codex_automation", "automation-5", "USER"), required=True)
    parser.add_argument("--no-push", action="store_true", required=True)
    args = parser.parse_args(argv)
    try:
        now = datetime.now(TZ)
        check(date.fromisoformat(args.date).isoformat() == args.date and args.date <= now.date().isoformat())
        if args.input_by != "USER":
            check(args.input_by == ("automation-5" if args.task == "wide" else "codex_automation"))
            check(args.date == now.date().isoformat())
            if args.task == "post":
                check(now.weekday() < 5 and "2040" <= now.strftime("%H%M") < "2200")
        info = inspect(ROOT, args.task, args.date, args.input_by)
        body = json.dumps(info, ensure_ascii=False, allow_nan=False)
    except PROBLEMS as exc:
        print(json.dumps({"status": "unverified", "reason": type(exc).__name__, "task": args.task}))
        return 2
    print(body)
    return 0 if info["status"] not in ("invalid_receipt", "ambiguous_retries", "unverified", "source_failed") else 2


if __name__ == "__main__":
    raise SystemExit(main())
