"""已授权课程媒体的本地登记、读取、缓存导入与隔离归档复核。"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sqlite3
import sys
from urllib.parse import unquote

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import course_media as cm
from services import course_media_drive as drive
from tools import course_media_archive as archive
from tools import qq_index_evidence as evidence

qq, qa = archive.qq, archive.qa


def _rows(root, seals, days, recorded_root=None):
    index = qq.Catalogue(root, root / qq.INDEX, recorded_root=recorded_root)
    index.collect()
    payload = index.payload(seals)
    cm.require(not any(r["notices"] for r in payload["days"] if r["day"] in days))
    return [r for r in payload["rows"] if r["day"] in days]


def verify_copy(root, catalog, original_root, work, day=None):
    """只读。旧回执的绝对路径按原根解释，当前清单和全量字节只从待核目录取。"""
    root = qa.directory(root)
    days = {day} if day else set(catalog.evidence)
    cm.require(days and days.issubset(catalog.evidence))
    checks = {}
    for d in days:
        checks[d] = qa.verify(root / d)
        cm.require(checks[d]["manifest_sha256"] == catalog.evidence[d]["manifest_sha256"])
    sealed, _ = qq.final_proofs(root, work, root / qq.INDEX)
    translated = {}
    for d in days:
        record = catalog.evidence[d]
        entries, proofs, drift = sealed.get(d, ({}, [], ""))
        cm.require(not drift and entries)
        matching = []
        for digest, _, period, receipt in proofs:
            if digest != record["manifest_sha256"] or period != record["receipt_period"]:
                continue
            if evidence.sha(receipt) != record["receipt_sha256"]:
                continue
            doc = evidence.json_doc(receipt)
            scope = evidence.legacy_media_scope(doc, original_root, d, period)
            cm.require(evidence.sha(receipt) == record["receipt_sha256"])
            if scope is not None:
                cm.require(all(entries.get(rel) == h for rel, (h, _) in scope.items()))
            matching.append((digest, scope, period, receipt))
        cm.require(len(matching) == 1)
        translated[d] = entries, matching, drift
    direct = _rows(root, sealed, days)
    rows = _rows(root, translated, days, original_root)
    cm.require(rows and all(r["status"] == "已终审" and r["file"] for r in rows))
    files = Counter("tradeNote/" + unquote(r["file"]).removeprefix("../") for r in rows)
    expected = {k for k in catalog.files if k.startswith("tradeNote/") and k.split("/")[1] in days}
    cm.require(expected and all(files[k] == catalog.qq_counts[k] for k in expected))
    for key in expected:
        _, d, rel = key.split("/", 2)
        cm.require(translated[d][0].get(rel) == catalog.files[key].sha256)
    for d in days:
        cm.require(qa.verify(root / d) == checks[d])
    return dict(status="verified_copy", dates=len(days), matched_rows=len(rows),
                media_paths=len(expected), remapped_rows=len(rows) - sum(r["status"] == "已终审" for r in direct),
                index_written=False, new_final_review=False)


def register(pin):
    catalog = cm.load_catalog(cm.ARCHIVE, pin)
    reader = cm.Reader(catalog, cm.ROOTS, cm.STATE)
    for k in catalog.files:
        cm.require(reader.read(k).source == "local")
    refs = archive.bindings(cm.ROOT / "data/trade.db")
    for key, expected in catalog.teacher_links.items():
        rel = key.removeprefix("attachments/")
        links = "|".join(f"{k},{n}" for k, n in refs.get(rel, ()))
        cm.require(links and links == expected)
    verify_copy(cm.ROOTS["tradeNote"], catalog, qq.HOME, qq.WORK)
    cm.pin_catalog(cm.STATE, pin)
    return dict(status="registered", paths=len(catalog.files), objects=len(reader.aliases))


def status(reader):
    sources = Counter()
    for key in reader.catalog.files:
        try:
            found = reader.offline(key)
            sources[found.source if found else "unavailable"] += 1
        except (cm.IntegrityError, OSError):
            sources["conflict"] += 1
    return dict(status="partial" if sources["unavailable"] or sources["conflict"] else "available",
                paths=len(reader.catalog.files), objects=len(reader.aliases), sources=dict(sources),
                drive_configured=reader.fetch is not None, drive_access_tested=False)


def run(args):
    if args.action == "register":
        return register(args.snapshot_sha256)
    if args.action == "status" and not (cm.STATE / cm.PIN).exists():
        return dict(status="not_registered", drive_access_tested=False)
    catalog = cm.registered(cm.ARCHIVE, cm.STATE)
    if args.action == "verify-copy":
        return verify_copy(args.archive_root, catalog, qq.HOME, qq.WORK, args.date)
    reader = cm.Reader(catalog, cm.ROOTS, cm.STATE, drive.configured(catalog.folders))
    if args.action == "status":
        return status(reader)
    if args.action == "receive":
        if args.sha256 not in reader.aliases:
            raise KeyError
        size = catalog.files[reader.aliases[args.sha256][0]].size
        cm.require(not sys.stdin.isatty())
        result = reader.receive(args.sha256, sys.stdin.buffer.read(size + 1))
    else:
        result = reader.read(args.source + "/" + args.relative)
    return dict(status="verified", source=result.source, path=str(result.path),
                sha256=result.media.sha256, bytes=result.media.size, mime=result.media.mime)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    group = parser.add_subparsers(dest="action", required=True)
    commands = {}
    for verb in ("register", "status", "read", "receive", "verify-copy"):
        command = group.add_parser(verb, allow_abbrev=False)
        command.add_argument("--input-by", required=True, choices=["USER"])
        commands[verb] = command
    commands["register"].add_argument("--snapshot-sha256", required=True)
    commands["read"].add_argument("--source", choices=["attachments", "tradeNote"], required=True)
    commands["read"].add_argument("--relative", required=True)
    commands["receive"].add_argument("--sha256", required=True)
    commands["verify-copy"].add_argument("--archive-root", type=Path, required=True)
    commands["verify-copy"].add_argument("--date")
    args = parser.parse_args(argv)
    try:
        result = run(args)
    except cm.Unavailable:
        result = dict(status="archive_unavailable", retryable=True)
    except KeyError:
        result = dict(status="not_registered_path")
    except (ValueError, OSError, RuntimeError, TypeError, sqlite3.Error):
        result = dict(status="blocked", retryable=False)
    print(json.dumps(dict(action=args.action, input_by=args.input_by, **result), ensure_ascii=False))
    return {"blocked": 2, "partial": 3, "archive_unavailable": 3,
            "not_registered_path": 4}.get(result["status"], 0)


if __name__ == "__main__":
    raise SystemExit(main())
