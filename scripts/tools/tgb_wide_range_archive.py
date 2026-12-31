"""Sealed report reads and a date-by-date reconciliation with the local SSE calendar."""

import csv
import hashlib
import io
import os
import re
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile


def checked_bytes(run, name, *, optional=False, draft=False):
    if draft:
        if (run / "SHA256SUMS").exists():
            raise ValueError("已封存的日期不能按草稿读取")
        if optional and not (run / name).exists():
            return None
    else:
        manifest = dict(line.split("  ", 1)[::-1] for line in (run / "SHA256SUMS").read_text().splitlines())
        if optional and name not in manifest:
            return None
    raw = (run / name).read_bytes()
    if not draft and hashlib.sha256(raw).hexdigest() != manifest.get(name):
        raise ValueError("归档校验失败")
    return raw


def checked_artifact(run, name, *, draft=False):
    return checked_bytes(run, name, draft=draft).decode("utf-8")


def read_receipt(run, *, draft=False):
    return dict(line.split("=", 1) for line in checked_artifact(run, "verification.txt", draft=draft).splitlines() if line)


def atomic_write(path, body):
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        staging = Path(tmp.name)
        try:
            tmp.write(body)
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            staging.unlink(missing_ok=True)
            raise
    try:
        staging.replace(path)
    finally:
        staging.unlink(missing_ok=True)


def civil_days(start, end):
    while start <= end:
        yield start
        start += timedelta(days=1)


def calendar_flags(database, start, end):
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        previous, = conn.execute("SELECT MAX(date) FROM trade_calendar WHERE exchange='SSE' AND is_open=1 AND date<=?",
                                 (start.isoformat(),)).fetchone()
        first = date.fromisoformat(previous) if previous else start
        raw = conn.execute("SELECT date, is_open FROM trade_calendar WHERE exchange='SSE' AND date BETWEEN ? AND ?",
                           (first.isoformat(), (end + timedelta(days=1)).isoformat())).fetchall()
    flags = {}
    for day, flag in raw:
        flags[day] = flag if type(flag) is int and flag in (0, 1) and day not in flags else None
    return first, flags


def verify_delivery_date(database, run_date, market_date):
    day = date.fromisoformat(run_date)
    prior, flags = calendar_flags(database, day, day)
    tomorrow = day + timedelta(days=1)
    if (any(flags.get(d.isoformat()) is None for d in civil_days(prior, tomorrow))
            or flags.get(prior.isoformat()) != 1 or not (flags[run_date] or flags[tomorrow.isoformat()])
            or market_date != prior.isoformat()):
        raise ValueError("运行日与SSE日历锁定的行情日不符")


def verified_codes(folder, item):
    reader = csv.DictReader(io.StringIO(checked_artifact(folder, "candidates.csv")))
    if "code" not in (reader.fieldnames or []):
        raise ValueError("候选表缺少代码")
    codes = [r["code"] for r in reader]
    if any(not c for c in codes) or len(codes) != len(set(codes)) or len(codes) != int(item["candidates"]):
        raise ValueError("候选数量与回执不符")
    return set(codes)


def listing_gap_note(run, receipt, current, *, draft=False):
    if not receipt.get("ipo_factor_gap_codes") and receipt.get("factor_coverage") != "partial":
        return ""
    day = date.fromisoformat(receipt["market_date"]).isoformat()
    codes = receipt["ipo_factor_gap_codes"].split(",")
    total, matched = int(receipt["market_rows"]), int(receipt["matched_rows"])
    raw = checked_artifact(run, f"listing-gaps-{day}.csv", draft=draft)
    rows = list(csv.DictReader(io.StringIO(raw)))
    if (receipt["status"] != "partial" or receipt.get("factor_coverage") != "partial"
            or not all(re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", code) for code in codes)
            or set(codes).intersection(current) or matched < 4000 or total - matched != len(set(codes))
            or codes != sorted(set(codes)) or [r["ts_code"] for r in rows] != codes
            or any(r["trade_date"] != day or r["list_date"] != day or r["status"] != "sample_insufficient"
                   or r["factor_status"] != "missing" or r["reference_status"] != "empty" for r in rows)):
        raise ValueError("首日新股样本与复权因子覆盖回执不符")
    return (f"全市场复权因子覆盖不完整，匹配 {matched}/{total}。"
            f"{'、'.join(codes)} 当日上市，缺因子，按样本不足单列。其余行情均已匹配。")


def verify_reuse(runs, receipt, codes, market):
    base_day = receipt["comparison_baseline_run"]
    relative = Path(receipt.get("comparison_baseline_archive", base_day))
    base = (runs / relative).resolve()
    if (not relative.parts or relative.parts[0] != base_day or ".." in relative.parts
            or not base.is_relative_to((runs / base_day).resolve()) or not base.is_relative_to(runs.resolve())
            or not market <= base_day < receipt["run_date"] or receipt["comparison_baseline_market"] != market):
        raise ValueError("复用来源日期或目录不符")
    prior = read_receipt(base)
    if (prior["run_date"] != base_day or prior["market_date"] != market or prior["status"] not in ("partial", "complete")
            or prior.get("screen_rules") != receipt.get("screen_rules")):
        raise ValueError("复用来源回执不符")
    if verified_codes(base, prior) != codes:
        raise ValueError("同一行情日复用的名单不同")
    if prior.get("archive_reused") == "true":
        base, prior = verify_reuse(runs, prior, codes, market)
    if listing_gap_note(base, prior, codes):
        keys = ("market_rows", "matched_rows", "factor_coverage", "ipo_factor_gap_codes")
        if receipt["status"] != "partial" or any(receipt[k] != prior[k] for k in keys if k in receipt):
            raise ValueError("复用的首日新股覆盖与来源不一致")
    elif receipt.get("ipo_factor_gap_codes") or receipt.get("factor_coverage") == "partial":
        raise ValueError("复用来源无首日新股缺口")
    return base, prior


def archived_day(runs, run_day, market_day, today, tomorrow):
    """A heartbeat alone is not a completed run. Keep first failures alongside retries."""
    root = runs / run_day
    if not root.is_dir():
        return ("missing_receipt" if today or tomorrow else "closed_no_receipt", "", "", "")
    found = []
    # A receipt under a dated directory may also be a sealed successful retry.
    for path in sorted(root.rglob("verification.txt")):
        archive = path.parent
        relative = archive.relative_to(runs).as_posix()
        actual = ""
        try:
            receipt = read_receipt(archive)
            checked_artifact(archive, "report.md")
            if receipt["run_date"] != run_day:
                raise ValueError("回执运行日不符")
            if any(key in receipt and receipt[key] != str(flag) for key, flag in
                   (("calendar_today", today), ("calendar_next_day", tomorrow))):
                raise ValueError("回执开放标记不符")
            status = receipt["status"]
            actual = receipt.get("market_date", "") if status in ("partial", "complete") else ""
            if status in ("complete", "partial"):
                if not (today or tomorrow) or actual != market_day:
                    raise ValueError("回执行情日不符")
                codes = verified_codes(archive, receipt)
                status = "collected" if today else "eve_verified"
                if not today and receipt.get("archive_reused") == "true":
                    verify_reuse(runs, receipt, codes, market_day)
                    status = "reused"
                else:
                    listing_gap_note(archive, receipt, codes)
            elif status == "skipped":
                if today or tomorrow:
                    raise ValueError("应运行日期被跳过")
            elif status != "source_failed":
                raise ValueError("未知回执状态")
            found.append((status, actual, relative))
        except (OSError, ValueError, KeyError):
            found.append(("invalid_receipt", actual, relative))
    if not found:
        return ("missing_receipt" if today or tomorrow else "closed_no_receipt", "", "", "")
    score = {"collected": 3, "reused": 3, "eve_verified": 3, "skipped": 2, "source_failed": 1, "invalid_receipt": 0}
    attempts = " | ".join(f"{p}={s}" for s, _, p in found)
    completed = [row for row in found if score[row[0]] == 3]
    if len(completed) > 1 and all(row[2] != run_day for row in completed):
        return "ambiguous_retries", market_day, "", attempts
    best = max(found, key=lambda row: (score[row[0]], row[2] == run_day))
    return (*best, attempts)


def audit_calendar(reports, database, start, end, input_by):
    if start > end or not input_by.strip():
        raise ValueError("日历核对范围或请求者无效")
    first, flags = calendar_flags(database, start, end)
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("run_date", "calendar_today", "calendar_next_day", "expected_market_date",
                     "receipt_market_date", "status", "archive", "attempts", "input_by"))
    counts = Counter()
    last_open = ""
    for day in civil_days(first, end):
        stamp = day.isoformat()
        today, tomorrow = flags.get(stamp), flags.get((day + timedelta(days=1)).isoformat())
        if today is None or today == 1:
            last_open = stamp if today == 1 else ""
        if day < start:
            continue
        if today is None or tomorrow is None or ((today or tomorrow) and not last_open):
            state, actual, folder, attempts = "calendar_missing", "", "", ""
        else:
            state, actual, folder, attempts = archived_day(reports / "runs", stamp, last_open, today, tomorrow)
        writer.writerow((stamp, today, tomorrow, last_open if today or tomorrow else "", actual, state, folder, attempts, input_by))
        counts[state] += 1
    data = output.getvalue().encode()
    directory = reports / "calendar-audits"
    directory.mkdir(exist_ok=True)
    path = directory / f"{start}--{end}-{hashlib.sha256(data).hexdigest()[:16]}.csv"
    if not path.exists():
        atomic_write(path, data)
    elif path.read_bytes() != data:
        raise ValueError("日历核对附件校验失败")
    return {"file": str(path), "counts": dict(counts)}
