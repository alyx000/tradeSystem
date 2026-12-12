"""Read-only evidence for the QQ index. A seal or a preliminary audit is not a final review."""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections import defaultdict
from datetime import date
from pathlib import Path, PurePosixPath
from urllib.parse import quote


HASH = re.compile(r"[0-9a-f]{64}")


def day_id(value):
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            pass
    return None


def relative(value):
    if not isinstance(value, str) or not value or "\\" in value or any(ord(c) < 32 for c in value):
        return None
    p = PurePosixPath(value)
    if p.is_absolute() or ".." in p.parts or not p.parts or p.as_posix() != value:
        return None
    return value


def regular(path):
    try:
        return not path.is_symlink() and path.is_file() and path.resolve() == path
    except (OSError, RuntimeError):
        return False


def href(path, output):
    return quote(os.path.relpath(path, output), safe="/")


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def json_doc(path):
    if not regular(path):
        raise ValueError(f"不是本地普通回执：{path}")
    doc = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(doc, dict):
        raise ValueError(f"回执格式不明：{path}")
    return doc


def manifest(folder):
    """Only a digest-bound final receipt warrants the expense of rechecking the entire date."""
    path = folder / "SHA256SUMS"
    if not regular(path):
        return {}, "没有正式清单"
    result = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64}) [ *](.+)", line)
        key = relative(match[2]) if match else None
        if not key or key in result or key == path.name:
            return {}, "清单条目不完整或重复"
        result[key] = match[1]
    actual = set()
    for p in folder.rglob("*"):
        if p.is_symlink():
            return {}, "目录含符号链接，待复核"
        if p.is_dir() or p == path:
            continue
        key = p.relative_to(folder).as_posix()
        if not p.is_file() or key not in result or sha(p) != result[key]:
            return {}, "正式目录与终审清单不一致"
        actual.add(key)
    if actual != set(result):
        return {}, "终审清单所列文件有缺失"
    return result, ""


def rejects_review(record):
    keys = ("final_pass", "final_readback_pass", "final_local_delivery_acceptance", "local_final_integrity_result",
            "local_archive_final_readback_status", "local_delivery_status", "final_readback_status",
            "status", "local_media_pass", "manifest_pass", "pass", "pass_check", "all_entries_match",
            "complete_unique_coverage", "format_pass", "media_pass", "validation_status", "media_acceptance_status")
    return any(v is False or isinstance(v, str) and
               re.search(r"fail|pending|invalid|damaged|corrupt|not_pass|not_run|blocked|未通过|待验|损坏", v.lower())
               for v in (record.get(k) for k in keys)) or any(
                   record.get(k) for k in ("errors", "repair_items", "blocking_findings", "failures"))


def compact_receipt(doc):
    media = doc.get("media")
    if (doc.get("schema") != "qq-index.final-readback.v1" or doc.get("final_readback_pass") is not True or rejects_review(doc)
            or not day_id(doc.get("original_date")) or not doc.get("reviewer")
            or not HASH.fullmatch(str(doc.get("manifest_sha256"))) or not isinstance(media, dict)
            or not media or any(not relative(k) or not HASH.fullmatch(str(v)) for k, v in media.items())):
        raise ValueError("终审回执必须绑定原日期、独立审查者、最终清单及逐件 SHA-256")
    return doc["original_date"], doc["manifest_sha256"], media


def legacy_seals(doc, run):
    # Only the final reviewer's measured manifests, never baseline/expected/initial digests.
    bool_fields = ("final_readback_pass", "final_pass", "final_local_delivery_acceptance")
    status_fields = ("local_final_integrity_result", "local_archive_final_readback_status",
                     "final_local_delivery_acceptance", "local_delivery_status", "final_readback_status")
    passed = (any(doc.get(k) is True for k in bool_fields) or any(doc.get(k) == "pass" for k in status_fields)
              or doc.get("status") in ("pass", "formal_local_integrity_pass_source_partial"))
    stage = " ".join(str(doc.get(k, "")) for k in ("phase", "stage", "review_stage", "audit_stage", "audit_phase")).strip().lower()
    if (not passed or rejects_review(doc) or doc.get("run_date", run) != run
            or stage and not re.search(r"final|终", stage) and re.search(r"initial|prelim|初审", stage)):
        return
    candidates, rejected = set(), set()
    for key in ("dates", "final_dates", "directories", "manifests", "final_manifests",
                "manifest_summary", "manifest_entries_by_date", "per_date", "current_manifest", "manifest"):
        block = doc.get(key)
        if isinstance(block, list):
            blocks = [("", v) for v in block]
        elif isinstance(block, dict):
            blocks = list(block.items()) if any(day_id(d) for d in block) else [("", block)]
        else:
            continue
        for day, value in blocks:
            if not isinstance(value, dict):
                continue
            day = day_id(day) or day_id(value.get("date")) or day_id(value.get("original_date"))
            location = Path(str(value.get("manifest_path") or value.get("path") or value.get("root") or ""))
            if not day:
                day = day_id(location.parent.name if location.name == "SHA256SUMS" else location.name)
            embedded = value.get("manifest")
            if rejects_review(value) or isinstance(embedded, dict) and rejects_review(embedded):
                rejected.add(day or run)
                continue
            digest = value.get("manifest_sha256") or value.get("sha256")
            if not digest and isinstance(embedded, dict):
                digest = embedded.get("sha256")
            if day and HASH.fullmatch(str(digest)):
                candidates.add((day, digest))
    digest = (doc.get("manifest_sha256_actual") or doc.get("manifest_sha256")
              or doc.get("SHA256SUMS_sha256") or doc.get("manifest_self_sha256"))
    day = Path(str(doc.get("formal_root") or doc.get("formal_directory") or "")).name
    if HASH.fullmatch(str(digest)) and day_id(day or run):
        candidates.add((day or run, digest))
    yield from (result for result in candidates if result[0] not in rejected)


def legacy_media_scope(doc, root, day, run):
    """Prefer the reviewer's item list; a successful inventory alone is not a media review."""
    scope, denied, enumerated = {}, set(), False
    for key in ("accepted_media", "media", "new_media", "media_readback", "new_media_proofs", "media_results",
                "media_checks", "media_mapping", "media_unchanged_from_initial_audit", "media_originals"):
        rows = doc.get(key)
        if not isinstance(rows, list):
            continue
        enumerated = True
        for row in rows:
            if not isinstance(row, dict):
                continue
            raw = row.get("path") or row.get("relative_path")
            if not isinstance(raw, str):
                continue
            if Path(raw).is_absolute():
                try:
                    raw = Path(raw).relative_to(root / day).as_posix()
                except ValueError:
                    continue
            elif row.get("original_date", run) != day:
                continue
            if (row.get("original_date", day) != day or rejects_review(row) or row.get("status") == "partial"
                    or isinstance(row.get("validation"), dict) and rejects_review(row["validation"])
                    or isinstance(row.get("final"), dict) and rejects_review(row["final"])
                    or any(row.get(k) is False for k in ("unchanged", "matches_initial_audit",
                           "initial_bytes_sha256_equal", "frozen_qa_matches", "all_record_fields_match"))):
                denied.add(raw)
                continue
            digest = row.get("actual_sha256") or row.get("sha256") or row.get("final_sha256")
            if not digest and isinstance(row.get("final"), dict):
                digest = row["final"].get("sha256")
            if relative(raw) and HASH.fullmatch(str(digest)):
                source = row.get("source") or row.get("conversation") or row.get("来源会话") or ""
                prior = scope.get(raw)
                if prior and (prior[0] != digest or source and prior[1] and prior[1] != source):
                    denied.add(raw)
                scope[raw] = digest, source or (prior[1] if prior else "")
    if enumerated:
        return {rel: claim for rel, claim in scope.items() if rel not in denied}
    # Several old final reports bind a whole run's frozen source records instead of listing each file.
    detail = (doc.get("directories") or {}).get(day, {}) if isinstance(doc.get("directories"), dict) else {}
    records = doc.get("records") if isinstance(doc.get("records"), dict) else {}
    counts = doc.get("counts") if isinstance(doc.get("counts"), dict) else {}
    aggregate = (detail.get("media_equal_to_initial_verified_set") is True
                 or records.get("original_date_mapping_pass") is True and records.get("original_files")
                 or doc.get("originals_verified") or doc.get("originals_checked")
                 or isinstance(doc.get("media_by_original_date"), dict) and doc["media_by_original_date"].get(day)
                 or doc.get("initial_audit_scope") and isinstance(counts.get("by_date"), dict) and counts["by_date"].get(day)
                 or doc.get("local_media_pass") is True and (
                     counts.get("initial_media_without_drift") or doc.get("frozen_record_delta")))
    return None if aggregate else {}


def final_proofs(root, work, output, extra=None):
    proofs = defaultdict(list)
    existing = defaultdict(list)
    local = output / "终审回执"
    imported = None
    if local.is_symlink():
        raise ValueError("索引回执目录不可为链接")
    inputs = [(p, False) for p in sorted(local.glob("*.json"))]
    if extra:
        inputs.append((extra, True))
    for path, importing in inputs:
        if importing:
            if not regular(path):
                raise ValueError("导入回执不是本地普通文件")
            source_bytes = path.read_bytes()
            doc = json.loads(source_bytes.decode("utf-8-sig"))
            if not isinstance(doc, dict):
                raise ValueError("终审回执格式不明")
        else:
            doc = json_doc(path)
        day, digest, items = compact_receipt(doc)
        target = path
        if importing:
            prior = existing[day, digest]
            same = next((p for p, other in prior if doc == other), None)
            if same:
                target = same
            elif not prior:
                target = local / f"{day}-{digest}.json"
            else:
                known = {rel: h for _, other in prior for rel, h in other["media"].items()}
                if not (items.keys() - known.keys()) or any(rel in known and known[rel] != h for rel, h in items.items()):
                    raise ValueError("同一最终清单已有不同回执且未增加相符的逐件证据，拒绝覆盖")
                receipt_hash = hashlib.sha256(source_bytes).hexdigest()
                target = local / f"{day}-{digest}.supplement-{receipt_hash}.json"
            imported = target, source_bytes, day, digest, items
        else:
            existing[day, digest].append((path, doc))
        proofs[day].append((digest, {rel: (h, "") for rel, h in items.items()}, "", target))
    # Use the same ordering before and after publishing a supplemental receipt.
    for records in proofs.values():
        records.sort(key=lambda record: record[3])
    for path in sorted(work.glob("qq-*/independent/final-readback.json")):
        match = re.fullmatch(r"qq-(?:archive|evening|retry)-(\d{4}-\d{2}-\d{2})(?:-continuation)?",
                             path.parent.parent.name)
        if match and regular(path):
            doc = json_doc(path)
            for day, digest in set(legacy_seals(doc, match[1])):
                proofs[day].append((digest, legacy_media_scope(doc, root, day, match[1]), match[1], path))
    sealed = {}
    for day, records in proofs.items():
        folder = root / day
        path = folder / "SHA256SUMS"
        if not regular(path):
            continue
        digest = sha(path)
        matches = [p for p in records if p[0] == digest]
        if matches:
            entries, reason = manifest(folder)
            if sha(path) != digest:
                entries, reason = {}, "生成索引时正式清单发生变化"
            sealed[day] = entries, matches, reason
    if imported:
        _, _, day, digest, items = imported
        entries, _, reason = sealed.get(day, ({}, [], "当前日期清单与终审回执不符"))
        if reason or any(entries.get(rel) != h for rel, h in items.items()):
            raise ValueError(reason or "终审回执所列原件与当前清单不符")
    return sealed, imported[:2] if imported else None
