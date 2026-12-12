#!/usr/bin/env python3
"""Local QQ archive checks; this entrypoint does not operate QQ or copy originals."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import time
import uuid
import wave
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from datetime import date
from pathlib import Path, PurePosixPath

if __package__:
    from . import qq_archive_av as av
else:
    import qq_archive_av as av


SUMS = "SHA256SUMS"
SLOT = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}")
SHA = re.compile(r"[a-f0-9]{64}")
BATCH = re.compile(r"[a-f0-9]{32}")
CHECKPOINT_PREFIX = "QQ-archive-seal-"
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
TEMP_EXT = {".tmp", ".temp", ".part", ".partial", ".download", ".crdownload", ".filepart"}


class ArchiveError(ValueError):
    pass


class PublishedUnverified(ArchiveError):
    pass


def directory(path: Path) -> Path:
    path = Path(os.path.abspath(path))
    if path.resolve(strict=True) != path or not path.is_dir():
        raise ArchiveError(f"expected a real directory, not a symlink: {path}")
    return path


def date_directory(path: Path) -> Path:
    path = directory(path)
    if date.fromisoformat(path.name).isoformat() != path.name:
        raise ArchiveError("expected an original-message YYYY-MM-DD directory")
    return path


def relative_path(value: str) -> str:
    if (not isinstance(value, str) or not value or "\\" in value
            or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ArchiveError(f"invalid relative path: {value!r}")
    path = PurePosixPath(value)
    if path.is_absolute() or value == "." or ".." in path.parts or value != path.as_posix():
        raise ArchiveError(f"invalid relative path: {value!r}")
    return value


def no_temporary_name(path: Path) -> None:
    name = path.name.lower()
    if name in TEMP_EXT or path.suffix.lower() in TEMP_EXT or name.startswith(("~$", ".sha-stage-", ".qq-seal-")):
        raise ArchiveError(f"temporary file or directory: {path}")


def fingerprint(path: Path, *, min_age: float = 0) -> dict:
    no_temporary_name(path)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_size <= 0:
        raise ArchiveError(f"not a nonzero regular file: {path}")
    if time.time() - before.st_mtime < min_age:
        raise ArchiveError(f"file not stable yet: {path}")
    with path.open("rb") as handle:
        opened = os.fstat(handle.fileno())
        if stamp(opened) != stamp(before):
            raise ArchiveError(f"file changed before reading: {path}")
        sha = hashlib.file_digest(handle, "sha256").hexdigest()
    if stamp(path.lstat()) != stamp(before):
        raise ArchiveError(f"file changed while hashing: {path}")
    return dict(bytes=before.st_size, sha256=sha)


def stamp(st) -> tuple:
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def write_json(path: Path, payload: dict) -> None:
    with path.open("x", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def within_directory(existing: Path, root: Path) -> bool:
    return any(parent.samefile(root) for parent in (existing, *existing.parents))


def outside(path: Path, root: Path) -> Path:
    path = directory(path.parent) / path.name
    if within_directory(path.parent, root):
        raise ArchiveError(f"QA output must be outside inputs: {path}")
    return path


def read_json(path: Path) -> dict:
    payload = json.loads(artifact_bytes(path, fingerprint(path)))
    if not isinstance(payload, dict):
        raise ArchiveError(f"expected a JSON object: {path}")
    return payload


def original_day(value: str) -> str:
    if date.fromisoformat(value).isoformat() != value:
        raise ArchiveError(f"invalid original date: {value}")
    return value


def identity(path: Path) -> list:
    st = path.stat()
    return [st.st_dev, st.st_ino]


def register(stage: Path, assignments: list[str], input_by: str) -> dict:
    stage = directory(stage)
    if any(stage.iterdir()):
        raise ArchiveError("register requires a fresh empty stage")
    dates = {}
    for assignment in assignments:
        slot, _, day = assignment.partition("=")
        if not SLOT.fullmatch(slot) or slot in dates:
            raise ArchiveError(f"invalid or duplicate slot: {slot}")
        dates[slot] = original_day(day)
    created_ns = time.time_ns()
    slots = {}
    for slot, day in dates.items():
        folder = stage / slot
        folder.mkdir(mode=0o700)
        slots[slot] = dict(original_date=day, directory_identity=identity(folder))
    return dict(schema=1, status="registered", batch_id=uuid.uuid4().hex, stage=str(stage), stage_identity=identity(stage),
                input_by=input_by, created_ns=created_ns, slots=slots)


def read_plan(path: Path) -> dict:
    plan = read_json(path)
    stage = directory(Path(plan["stage"]))
    if (plan["schema"] != 1 or not BATCH.fullmatch(plan["batch_id"]) or plan["stage_identity"] != identity(stage)
            or type(plan["created_ns"]) is not int or not plan["slots"]):
        raise ArchiveError("stage registration is missing or no longer matches the directory")
    for slot, binding in plan["slots"].items():
        if not SLOT.fullmatch(slot):
            raise ArchiveError(f"invalid registered slot: {slot}")
        original_day(binding["original_date"])
    return plan


def image_story(path: Path, *, tile_prefix: str, tiles: list, expected: str | None = None) -> dict:
    from PIL import Image, ImageChops

    with Image.open(path) as source:
        source.verify()
    frames, flat, widths, heights = 0, [], set(), set()
    with Image.open(path) as source:
        kind = source.format
        av.require(kind and (expected is None or kind == expected), "unexpected image format")
        for i in range(source.n_frames if hasattr(source, "n_frames") else 1):
            source.seek(i)
            source.load()
            widths.add(source.width)
            heights.add(source.height)
            rgba = source.convert("RGBA")
            rgb = Image.alpha_composite(Image.new("RGBA", rgba.size, "white"), rgba).convert("RGB")
            if not ImageChops.difference(rgb, Image.new("RGB", rgb.size, rgb.getpixel((0, 0)))).getbbox():
                flat.append(i + 1)
            rgb.thumbnail((280, 214))
            tiles.append((tile_prefix if i == 0 else f"{tile_prefix} frame {i + 1}", rgb))
            frames += 1
    return dict(format=kind, frames=frames, widths=sorted(widths), heights=sorted(heights),
                flat_frames=flat, complete_decode=True)


def render_environment(work: Path) -> dict[str, str]:
    cache = work / ".font-cache"
    cache.mkdir(exist_ok=True, mode=0o700)
    env = {"XDG_CACHE_HOME": str(cache)}
    if sys.platform == "darwin":
        config = work / "fontconfig.xml"
        if not config.exists():
            # Do not let bundled Poppler scan system asset caches or use unwritable build-host paths.
            root = ET.Element("fontconfig")
            for fonts in (Path("/System/Library/Fonts"), Path("/Library/Fonts"), Path.home() / "Library/Fonts"):
                if fonts.is_dir():
                    ET.SubElement(root, "dir").text = str(fonts)
            ET.SubElement(root, "cachedir").text = str(cache)
            ET.ElementTree(root).write(config, encoding="utf-8", xml_declaration=True)
        env["FONTCONFIG_FILE"] = str(config)
    return env


def inspect_pdf(path: Path, work: Path, *, slot: str, tiles: list) -> dict:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        with path.open("rb") as handle:
            reader = PdfReader(handle, strict=True)
            av.require(not reader.is_encrypted and len(reader.pages) > 0, "empty or encrypted PDF")
            pages = len(reader.pages)
            for page in reader.pages:
                stream = page.get_contents()
                if stream is not None:
                    stream.get_data()
                for image in page.images:
                    av.require(image.data, "empty embedded PDF image")
    except PyPdfError as exc:
        raise av.MediaError("validation_pending", f"PDF parse: {exc}") from exc
    metadata = av.local_command("pdfinfo", str(path)).decode("utf-8", "replace")
    count = re.search(r"(?m)^Pages:\s+(\d+)\s*$", metadata)
    av.require(count and int(count[1]) == pages, "PDF page counts differ")
    av.local_command("pdftoppm", "-scale-to", "1400", "-png", str(path), str(work / "page"),
                     environment=render_environment(work.parent))
    renders = sorted(work.glob("page-*.png"), key=lambda p: int(p.stem.rsplit("-", 1)[1]))
    av.require([int(p.stem.rsplit("-", 1)[1]) for p in renders] == list(range(1, pages + 1)),
               "PDF render did not cover every page")
    blank = []
    for idx, page in enumerate(renders, 1):
        page_info = image_story(page, tile_prefix=f"{slot} page {idx}", tiles=tiles, expected="PNG")
        if page_info["flat_frames"]:
            blank.append(idx)
    return dict(format="PDF", pages=pages, rendered_pages=len(renders), blank_pages=blank,
                render_files=[f"{slot}/{p.name}" for p in renders], strict_parse=True)


def review_sheets(work: Path, tiles: list) -> list[str]:
    from PIL import Image, ImageDraw

    outputs = []
    for i in range(0, len(tiles), 16):
        canvas = Image.new("RGB", (1160, 960), "white")
        draw = ImageDraw.Draw(canvas)
        for j, (label, tile) in enumerate(tiles[i:i + 16]):
            x, y = (j % 4) * 290, (j // 4) * 240
            draw.text((x + 5, y + 3), label, fill="black")
            canvas.paste(tile, (x + (290 - tile.width) // 2, y + 20))
        name = f"review-{i // 16 + 1:03d}.jpg"
        canvas.save(work / name, quality=90)
        outputs.append(name)
    return outputs


def inspect_slot(stage: Path, work: Path, slot: str, stable_seconds: float, tiles: list,
                 plan: dict | None = None) -> dict:
    folder = directory(stage / slot)
    if plan and identity(folder) != plan["slots"][slot]["directory_identity"]:
        raise ArchiveError("registered slot directory was replaced")
    paths = list(folder.iterdir())
    if len(paths) != 1:
        raise ArchiveError(f"expected exactly one saved file, found {len(paths)}")
    path = paths[0]
    relative_path(path.relative_to(stage).as_posix())
    before = path.lstat()
    if before.st_nlink != 1 or (plan and before.st_ctime_ns < plan["created_ns"]):
        raise ArchiveError("file is linked or predates stage registration")
    original = fingerprint(path, min_age=stable_seconds)
    with path.open("rb") as handle:
        head = handle.read(64)
    work = work / slot
    work.mkdir(mode=0o700)
    visual = []
    try:
        if head.startswith(b"%PDF-"):
            result = inspect_pdf(path, work, slot=slot, tiles=visual)
        elif av.signature(head):
            result = av.inspect_av(path, work, head)
        elif (head.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8", b"GIF87a", b"GIF89a"))
              or head[:4] == b"RIFF" and head[8:12] == b"WEBP" or path.suffix.lower() in IMAGE_EXT):
            result = image_story(path, tile_prefix=slot, tiles=visual)
            av.require(len(result["flat_frames"]) < result["frames"], "blank image")
        else:
            result = av.inspect_av(path, work, head)
        outcome = dict(status="visual_pending" if visual else "machine_pass", validation=result)
    except av.MediaError as exc:
        outcome = dict(status=exc.status, reason=str(exc))
    except (ImportError, KeyError, TypeError) as exc:
        outcome = dict(status="tool_failed", reason=f"{type(exc).__name__}: {exc}")
    except (OSError, ValueError, RuntimeError, EOFError, SyntaxError, wave.Error) as exc:
        outcome = dict(status="validation_pending", reason=f"{type(exc).__name__}: {exc}")
    if fingerprint(path) != original or stamp(path.lstat()) != stamp(before):
        raise ArchiveError("source file changed during validation")
    if list(folder.iterdir()) != paths:
        raise ArchiveError("save directory changed during validation")
    if outcome["status"] == "visual_pending":
        tiles.extend(visual)
    return dict(slot=slot, path=path.relative_to(stage).as_posix(), filename=path.name, **original, **outcome)


def inspect_batch(stage: Path, scratch: Path, slots: list[str], stable_seconds: float, input_by: str,
                  plan: dict | None = None) -> dict:
    stage, scratch = directory(stage), directory(scratch)
    if within_directory(scratch, stage) or len(set(slots)) != len(slots) or not all(SLOT.fullmatch(s) for s in slots):
        raise ArchiveError("scratch must be outside stage; slot names must be safe and unique")
    unexpected = sorted(p.name for p in stage.iterdir() if p.name not in slots)
    if unexpected:
        raise ArchiveError(f"unexpected staged entries: {unexpected}")
    work = Path(tempfile.mkdtemp(prefix="qq-review-", dir=scratch))
    rows, tiles = [], []
    for slot in slots:
        try:
            row = inspect_slot(stage, work, slot, stable_seconds, tiles, plan)
        except (OSError, ValueError) as exc:
            row = dict(slot=slot, status="validation_pending", reason=f"{type(exc).__name__}: {exc}")
        if plan:
            row["original_date"] = plan["slots"][slot]["original_date"]
        rows.append(row)
    pending = sum(r["status"] not in {"machine_pass", "visual_pending"} for r in rows)
    visual_pending = sum(r["status"] == "visual_pending" for r in rows)
    status = "partial" if pending else ("visual_review_required" if visual_pending else "machine_checked")
    return dict(schema=1, batch_id=plan["batch_id"] if plan else None, input_by=input_by, stage=str(stage),
                review_dir=str(work), status=status, source_full_coverage=False, independent_review=False,
                pending=pending, visual_pending=visual_pending, items=rows,
                review_sheets=review_sheets(work, tiles) if tiles else [])


def inventory(root: Path, *, private_stage: Path | None = None) -> dict:
    entries = {}
    stamps = {}

    def scan(folder: Path):
        before = folder.lstat()
        if not stat.S_ISDIR(before.st_mode):
            raise ArchiveError(f"not a real directory: {folder}")
        stamps[folder] = stamp(before)
        for path in folder.iterdir():
            if path == private_stage:
                continue
            key = relative_path(path.relative_to(root).as_posix())
            no_temporary_name(path)
            st = path.lstat()
            if stat.S_ISDIR(st.st_mode):
                scan(path)
            else:
                stamps[path] = stamp(st)
                entries[key] = fingerprint(path)

    scan(root)
    if any(stamp(path.lstat()) != before for path, before in stamps.items()):
        raise ArchiveError("archive changed during inventory")
    return entries


def parse_manifest(payload: bytes) -> dict:
    entries = {}
    for line in payload.decode("utf-8").removesuffix("\n").split("\n"):
        match = re.fullmatch(r"([0-9a-f]{64}) [ *](.+)", line)
        if not match:
            raise ArchiveError("malformed SHA256SUMS entry")
        sha, key = match.groups()
        key = relative_path(key)
        if key == SUMS or key in entries:
            raise ArchiveError(f"self or duplicate SHA256SUMS entry: {key}")
        entries[key] = sha
    return entries


def artifact_bytes(path: Path, expected: dict) -> bytes:
    payload = path.read_bytes()
    if len(payload) != expected["bytes"] or hashlib.sha256(payload).hexdigest() != expected["sha256"]:
        raise ArchiveError(f"file changed before structured read: {path}")
    return payload


def manifest_hashes(entries: dict) -> dict:
    return {key: entry["sha256"] for key, entry in entries.items() if key != SUMS}


def prior_manifest(root: Path, entries: dict) -> bytes | None:
    if SUMS in entries:
        return artifact_bytes(root / SUMS, entries[SUMS])
    if any(PurePosixPath(k).name.startswith((CHECKPOINT_PREFIX, f"{SUMS}.before.", "\u5386\u53f2\u6821\u9a8c\u6e05\u5355_"))
           for k in entries):
        raise ArchiveError("previous seal is present but SHA256SUMS is missing")
    return None


def take_baseline(root: Path, input_by: str, plan: dict, inspection: dict) -> dict:
    root = date_directory(root)
    if inspection["batch_id"] != plan["batch_id"] or inspection["stage"] != plan["stage"]:
        raise ArchiveError("inspection is for a different registered batch")
    items = inspection["items"]
    slots = {row["slot"]: row for row in items}
    if (len(slots) != len(items) or set(slots) != set(plan["slots"])
            or any(row["original_date"] != plan["slots"][slot]["original_date"] for slot, row in slots.items())):
        raise ArchiveError("inspection omitted or changed registered slots")
    expected = {k: v for k, v in slots.items() if v["original_date"] == root.name}
    if not expected:
        raise ArchiveError("no registered slot for this date")
    entries = inventory(root)
    prior = prior_manifest(root, entries)
    if prior is None and any(PurePosixPath(k).name.startswith(("QQ\u5f52\u6863_", "QQ\u8865\u5b58_")) for k in entries):
        raise ArchiveError("historical QQ records exist without a manifest; recover or review that baseline first")
    if prior is not None:
        old = parse_manifest(prior)
        actual = manifest_hashes(entries)
        if any(actual.get(key) != digest for key, digest in old.items()):
            raise ArchiveError("previous SHA256SUMS disagrees with existing files")
        if any(key.startswith(CHECKPOINT_PREFIX) and key not in old for key in entries):
            raise ArchiveError("current manifest does not cover the latest seal checkpoint")
    return dict(schema=2, date_dir=str(root), original_date=root.name, input_by=input_by, files=entries,
                batch_id=plan["batch_id"], expected_slots=expected)


def read_baseline(path: Path, root: Path) -> dict:
    path = outside(path, root)
    baseline = read_json(path)
    if (baseline["schema"] != 2 or baseline["date_dir"] != str(root) or baseline["original_date"] != root.name
            or not BATCH.fullmatch(baseline["batch_id"]) or not baseline["expected_slots"]):
        raise ArchiveError("baseline is for a different date directory or schema")
    files = baseline["files"]
    for key, value in files.items():
        relative_path(key)
        if type(value["bytes"]) is not int or value["bytes"] <= 0 or not SHA.fullmatch(value["sha256"]):
            raise ArchiveError(f"invalid baseline entry: {key}")
    return baseline


def backup_name(entry: dict) -> str:
    return f"{SUMS}.before.{entry['sha256']}.sha256"


def check_old(entries: dict, previous: dict, *, sealed: bool) -> None:
    for key, expected in previous.items():
        if sealed and key == SUMS and expected != entries.get(SUMS):
            key = backup_name(expected)
        if entries.get(key) != expected:
            raise ArchiveError(f"old archive bytes changed or are missing: {key}")
    if not sealed and entries.get(SUMS) != previous.get(SUMS):
        raise ArchiveError("SHA256SUMS changed since baseline")


def check_records(root: Path, entries: dict, baseline: dict, archive_record: str, audit_record: str) -> set:
    old, batch = baseline["files"], baseline["batch_id"]
    for name in (archive_record, audit_record):
        relative_path(name)
        if name == SUMS or name in old or name not in entries or name.startswith(CHECKPOINT_PREFIX):
            raise ArchiveError(f"missing or reused archive/audit record: {name}")
    if archive_record == audit_record:
        raise ArchiveError("archive and independent-audit records must be separate")
    record = json.loads(artifact_bytes(root / archive_record, entries[archive_record]))
    audit = artifact_bytes(root / audit_record, entries[audit_record]).decode("utf-8")
    binding = f"QQ_ARCHIVE_BATCH {batch} {root.name} {entries[archive_record]['sha256']}"
    if (record["original_date"] != root.name or record["batch_id"] != batch
            or audit.splitlines().count(binding) != 1):
        raise ArchiveError("archive or audit record is not bound to this batch and archive bytes")
    saved = record["saved"]
    pending = record.get("pending_slots", [])
    if not isinstance(saved, list) or not saved or not isinstance(pending, list):
        raise ArchiveError("seal requires at least one verified original and an explicit pending-slot list")
    expected_slots = baseline["expected_slots"]
    seen_slots, seen_files = set(), {archive_record, audit_record}
    for rows, incomplete in ((saved, False), (pending, True)):
        for row in rows:
            slot = row["slot"]
            if slot not in expected_slots or slot in seen_slots or row["original_date"] != root.name:
                raise ArchiveError(f"unregistered, repeated, or misdated slot: {slot}")
            seen_slots.add(slot)
            if incomplete and (row.get("status") not in {"partial", "source_failed", "validation_pending", "tool_failed"}
                               or not isinstance(row.get("reason"), str) or not row["reason"].strip()):
                raise ArchiveError(f"pending slot needs a failure status and reason: {slot}")
            if incomplete and not row.get("path"):
                continue
            path = relative_path(row["path"])
            prior = expected_slots[slot]
            fingerprint_from_record = dict(bytes=row["bytes"], sha256=row["sha256"])
            if (type(row["bytes"]) is not int or path == SUMS or path in old or path in seen_files
                    or PurePosixPath(path).name != prior.get("filename")
                    or entries.get(path) != fingerprint_from_record
                    or any(prior.get(k) != v for k, v in fingerprint_from_record.items())):
                raise ArchiveError(f"archive record disagrees with staged or formal file: {path}")
            seen_files.add(path)
    if seen_slots != set(expected_slots):
        raise ArchiveError("archive record omitted registered slots")
    totals = {"copies": len(saved), "unique": len({r["sha256"] for r in saved})}
    if "attachments" in record or "images" in record:
        if any(type(row.get("image")) is not bool for row in saved):
            raise ArchiveError("picture count requires a boolean image flag per row")
        totals.update(attachments=sum(not row["image"] for row in saved), images=sum(row["image"] for row in saved))
    if any(type(record[k]) is not int or record[k] != v for k, v in totals.items() if k in record):
        raise ArchiveError("archive record counts disagree with saved entries")
    return seen_files


@contextmanager
def directory_lock(root: Path, *, exclusive: bool):
    lock = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield
    finally:
        os.close(lock)


def verify_locked(root: Path, baseline: dict | None = None) -> dict:
    entries = inventory(root)
    current = entries.get(SUMS)
    if not current or parse_manifest(artifact_bytes(root / SUMS, current)) != manifest_hashes(entries):
        raise ArchiveError("SHA256SUMS is missing, incomplete, or differs from actual files")
    if baseline is not None:
        previous = baseline["files"]
        check_old(entries, previous, sealed=True)
        checkpoint = checkpoint_name(baseline)
        if checkpoint not in entries:
            raise ArchiveError("final manifest is not bound to the requested batch")
        proof = json.loads(artifact_bytes(root / checkpoint, entries[checkpoint]))
        if (proof["batch_id"] != baseline["batch_id"] or proof["original_date"] != root.name
                or proof["previous_manifest"] != previous.get(SUMS)):
            raise ArchiveError("seal checkpoint disagrees with batch or previous manifest")
        for label in ("archive_record", "audit_record"):
            name = relative_path(proof[label])
            if entries.get(name, {}).get("sha256") != proof[f"{label}_sha256"]:
                raise ArchiveError(f"record changed after sealing: {name}")
        added = check_records(root, entries, baseline, proof["archive_record"], proof["audit_record"])
        check_additions(entries, baseline, added)
    return dict(status="manifest_verified", date_dir=str(root), entries=len(entries) - 1,
                manifest_sha256=current["sha256"], baseline_compared=baseline is not None, independent_review=False)


def verify(root: Path, baseline: Path | None = None) -> dict:
    root = date_directory(root)
    with directory_lock(root, exclusive=False):
        return verify_locked(root, read_baseline(baseline, root) if baseline else None)


def checkpoint_name(baseline: dict) -> str:
    return f"{CHECKPOINT_PREFIX}{baseline['batch_id']}.json"


def check_additions(entries: dict, baseline: dict, added: set) -> None:
    old = baseline["files"]
    allowed = set(old) | {SUMS, checkpoint_name(baseline)}
    if SUMS in old:
        allowed.add(backup_name(old[SUMS]))
    unbound = (set(entries) - allowed) ^ added
    if unbound:
        raise ArchiveError(f"unregistered new files or missing records: {sorted(unbound)}")


def exclusive_bytes(path: Path, payload: bytes) -> None:
    with path.open("xb") as output:
        output.write(payload)
        output.flush()
        os.fsync(output.fileno())


def seal(root: Path, baseline: Path, archive_record: str, audit_record: str, input_by: str) -> dict:
    root = date_directory(root)
    base = read_baseline(baseline, root)
    previous = base["files"]
    checkpoint = checkpoint_name(base)
    with directory_lock(root, exclusive=True):
        entries = inventory(root)
        current = entries.get(SUMS)
        existing = prior_manifest(root, entries)
        added = check_records(root, entries, base, archive_record, audit_record)
        checkpoint_bytes = (json.dumps(dict(batch_id=base["batch_id"], original_date=root.name,
                                           previous_manifest=previous.get(SUMS),
                                           archive_record=archive_record, audit_record=audit_record,
                                           archive_record_sha256=entries[archive_record]["sha256"],
                                           audit_record_sha256=entries[audit_record]["sha256"]),
                                       sort_keys=True) + "\n").encode("utf-8")
        checkpoint_entry = dict(bytes=len(checkpoint_bytes), sha256=hashlib.sha256(checkpoint_bytes).hexdigest())
        old_manifest = previous.get(SUMS)
        backup = backup_name(old_manifest) if old_manifest else None
        check_additions(entries, base, added)
        if checkpoint in entries and existing and parse_manifest(existing) == manifest_hashes(entries):
            if entries[checkpoint] != checkpoint_entry:
                raise ArchiveError("existing seal belongs to a different batch or record")
            return dict(verify_locked(root, base), write_result="unchanged", input_by=input_by)
        check_old(entries, previous, sealed=False)
        if checkpoint in entries:
            raise ArchiveError("unconfirmed seal checkpoint; review previous manifest publication before retrying")
        if existing is not None:
            if backup not in entries:
                exclusive_bytes(root / backup, existing)
                entries[backup] = current
            if entries[backup] != current:
                raise ArchiveError("old manifest backup disagrees with original")
        entries[checkpoint] = checkpoint_entry
        payload = "".join(f"{digest}  {path}\n" for path, digest in sorted(manifest_hashes(entries).items()))
        fd, name = tempfile.mkstemp(dir=root, prefix=".qq-seal-")
        stage = Path(name)
        created_checkpoint = False
        published = False
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            exclusive_bytes(root / checkpoint, checkpoint_bytes)
            created_checkpoint = True
            if inventory(root, private_stage=stage) != entries:
                raise ArchiveError("directory changed before manifest publication")
            if current:
                if fingerprint(root / SUMS) != current:
                    raise ArchiveError("SHA256SUMS changed during sealing")
                os.replace(stage, root / SUMS)
            else:
                os.link(stage, root / SUMS)
            published = True
        finally:
            stage.unlink(missing_ok=True)
            if created_checkpoint and not published and fingerprint(root / checkpoint) == checkpoint_entry:
                (root / checkpoint).unlink()
        try:
            return dict(verify_locked(root, base), write_result="sealed", input_by=input_by)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise PublishedUnverified(f"SHA256SUMS was published but readback failed: {exc}") from exc


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("register", help="Pre-register one fresh slot per QQ message item before Save As")
    plan.add_argument("--stage", required=True, type=Path)
    plan.add_argument("--expect-slot", action="append", required=True, metavar="SLOT=YYYY-MM-DD")
    plan.add_argument("--output", required=True, type=Path)
    plan.add_argument("--input-by", required=True)
    inspect = commands.add_parser("inspect", help="Check explicit QQ Save As slots; renders and decoded output stay in scratch")
    inspect.add_argument("--plan", required=True, type=Path)
    inspect.add_argument("--scratch", required=True, type=Path)
    inspect.add_argument("--min-stable-seconds", type=int, default=2, choices=range(0, 61), metavar="0..60")
    inspect.add_argument("--output", type=Path)
    inspect.add_argument("--input-by", required=True)
    baseline = commands.add_parser("baseline", help="Record the original date directory before writing any new files")
    baseline.add_argument("--date-dir", required=True, type=Path)
    baseline.add_argument("--plan", required=True, type=Path)
    baseline.add_argument("--inspection", required=True, type=Path)
    baseline.add_argument("--output", required=True, type=Path)
    baseline.add_argument("--input-by", required=True)
    seal_parser = commands.add_parser("seal", help="Rebuild SHA256SUMS after the archive and independent audit are on disk")
    seal_parser.add_argument("--date-dir", required=True, type=Path)
    seal_parser.add_argument("--baseline", required=True, type=Path)
    seal_parser.add_argument("--archive-record", required=True)
    seal_parser.add_argument("--audit-record", required=True)
    seal_parser.add_argument("--input-by", required=True)
    check = commands.add_parser("verify", help="Read the exact final set and SHA256SUMS with no writes")
    check.add_argument("--date-dir", required=True, type=Path)
    check.add_argument("--baseline", type=Path)
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    os.umask(0o077)
    try:
        if args.command == "register":
            target = outside(args.output, directory(args.stage))
            if target.exists() or target.is_symlink():
                raise ArchiveError("registration output already exists")
            result = register(args.stage, args.expect_slot, args.input_by)
            write_json(target, result)
        elif args.command == "inspect":
            plan = read_plan(args.plan)
            stage = Path(plan["stage"])
            output = outside(args.output, stage) if args.output else None
            result = inspect_batch(stage, args.scratch, list(plan["slots"]), args.min_stable_seconds, args.input_by, plan)
            if output:
                write_json(output, result)
        elif args.command == "baseline":
            day = date_directory(args.date_dir)
            target = outside(args.output, day)
            with directory_lock(day, exclusive=False):
                result = take_baseline(day, args.input_by, read_plan(args.plan), read_json(args.inspection))
            write_json(target, result)
            result = dict(status="baseline_saved", date_dir=result["date_dir"], entries=len(result["files"]),
                          batch_id=result["batch_id"], output=str(target))
        elif args.command == "seal":
            result = seal(args.date_dir, args.baseline, args.archive_record, args.audit_record, args.input_by)
        else:
            result = verify(args.date_dir, args.baseline)
    except PublishedUnverified as exc:
        print(json.dumps(dict(status="published_unverified", reason=str(exc)), ensure_ascii=False), file=sys.stderr)
        return 5
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps(dict(status="blocked", reason=str(exc)), ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return {"partial": 3, "visual_review_required": 4}.get(result["status"], 0)


if __name__ == "__main__":
    raise SystemExit(main())
