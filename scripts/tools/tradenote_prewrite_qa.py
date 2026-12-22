#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import sys
import tempfile
import time
from pathlib import Path
from typing import Iterable


MANIFEST_HEADER = "sha256\tbytes\tpath"
MEDIA_SUFFIXES = {".pdf", ".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg", ".opus", ".mp4"}
ALLOWED_CONFIDENCE = {"高", "中", "低"}
ZERO_CANDIDATE_MARKER = "# zero-candidate: no db commands"
ALLOWED_PAYLOAD_PREAMBLE = {
    "#!/usr/bin/env bash",
    "set -euo pipefail",
    "cd /Users/alyx/tradeSystem/scripts",
}
AUDIO_TRANSCRIPT_ROOT = Path("/Users/alyx/tradeSystem/tmp/audio_transcripts")
DOCUMENT_INTAKE_ROOT = Path("/Users/alyx/tradeSystem/tmp/tradenote-intake")
PREWRITE_RAW_ROOT = Path("/Users/alyx/tradeSystem/tmp/tradenote-prewrite/raw")
ROOM_ARCHIVE_DIRNAME = "复盘哥_直播间历史记录"


class QaError(RuntimeError):
    pass


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def source_files(source_dir: Path, *, exclude_room: bool = False) -> list[Path]:
    if not source_dir.is_dir():
        raise QaError(f"source directory does not exist: {source_dir}")
    return sorted(
        (
            path
            for path in source_dir.rglob("*")
            if path.is_file()
            and not (
                exclude_room
                and path.relative_to(source_dir).parts
                and path.relative_to(source_dir).parts[0] == ROOM_ARCHIVE_DIRNAME
            )
        ),
        key=lambda path: path.relative_to(source_dir).as_posix().encode("utf-8"),
    )


def validate_room_archive(source_dir: Path) -> None:
    room_dir = source_dir / ROOM_ARCHIVE_DIRNAME
    if not room_dir.exists():
        return
    meta_path = room_dir / "fetch-meta.json"
    for required in (meta_path, room_dir / "messages.txt", room_dir / "fetch-audit.md"):
        if not required.is_file():
            raise QaError(f"room archive is incomplete: missing {required}")
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise QaError(f"invalid room archive metadata: {meta_path}") from exc
    if meta.get("status") != "success":
        raise QaError(f"room archive status is not success: {meta.get('status')}")
    if meta.get("target_date") != source_dir.name:
        raise QaError(f"room archive target_date mismatch: {meta.get('target_date')} != {source_dir.name}")


def manifest_text(source_dir: Path, files: list[Path]) -> str:
    lines = [MANIFEST_HEADER]
    for path in files:
        lines.append(f"{file_sha256(path)}\t{path.stat().st_size}\t{path.relative_to(source_dir).as_posix()}")
    return "\n".join(lines) + "\n"


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        handle.write(text)
        temp_path = Path(handle.name)
    os.replace(temp_path, path)


def seal_source(
    source_dir: Path,
    output: Path,
    min_stable_seconds: int,
    now_epoch: float | None = None,
    *,
    exclude_room: bool = False,
) -> dict:
    files = source_files(source_dir, exclude_room=exclude_room)
    if not files:
        raise QaError(f"source directory is empty: {source_dir}")
    if not exclude_room:
        validate_room_archive(source_dir)
    now = time.time() if now_epoch is None else now_epoch
    newest_mtime = max(path.stat().st_mtime for path in files)
    stable_age = now - newest_mtime
    if stable_age < min_stable_seconds:
        raise QaError(
            f"source directory is not stable: newest file age {stable_age:.1f}s < {min_stable_seconds}s"
        )
    text = manifest_text(source_dir, files)
    atomic_write(output, text)
    return {
        "status": "sealed",
        "source_dir": str(source_dir),
        "file_count": len(files),
        "stable_age_seconds": round(stable_age, 1),
        "manifest": str(output),
        "manifest_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "excluded_room": exclude_room,
    }


def parse_manifest(manifest: Path) -> list[tuple[str, int, str]]:
    lines = manifest.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0] != MANIFEST_HEADER:
        raise QaError(f"invalid manifest header: {manifest}")
    rows = []
    for line_number, line in enumerate(lines[1:], start=2):
        try:
            sha256, size, relative = line.split("\t", 2)
            rows.append((sha256, int(size), relative))
        except (ValueError, TypeError) as exc:
            raise QaError(f"invalid manifest row {line_number}: {line}") from exc
    return rows


def verify_manifest(source_dir: Path, manifest: Path, *, exclude_room: bool = False) -> dict:
    rows = parse_manifest(manifest)
    files = source_files(source_dir, exclude_room=exclude_room)
    if len(rows) != len(files):
        raise QaError(f"source drift: manifest has {len(rows)} files but directory has {len(files)}")
    expected_paths = [path.relative_to(source_dir).as_posix() for path in files]
    manifest_paths = [relative for _, _, relative in rows]
    if manifest_paths != expected_paths:
        raise QaError("source drift: manifest paths differ from current directory")
    for sha256, size, relative in rows:
        path = source_dir / relative
        if path.stat().st_size != size or file_sha256(path) != sha256:
            raise QaError(f"source drift: content changed: {relative}")
    return {
        "file_count": len(rows),
        "manifest_sha256": file_sha256(manifest),
    }


def option(command: list[str], flag: str, default: str | None = None) -> str | None:
    if flag not in command:
        return default
    index = command.index(flag) + 1
    if index >= len(command) or command[index].startswith("--"):
        return default
    return command[index]


def option_values(command: list[str], flag: str) -> list[str]:
    values = []
    for index, token in enumerate(command):
        if token != flag:
            continue
        cursor = index + 1
        while cursor < len(command) and not command[cursor].startswith("--"):
            values.append(command[cursor])
            cursor += 1
    return values


def reject_duplicate_options(command: list[str], label: str) -> None:
    flags = [token for token in command if token.startswith("--")]
    duplicates = sorted({flag for flag in flags if flags.count(flag) > 1})
    if duplicates:
        raise QaError(f"{label} contains duplicate single-value options: {', '.join(duplicates)}")


def has_unquoted_shell_control(line: str) -> bool:
    quote: str | None = None
    escaped = False
    for character in line:
        if escaped:
            escaped = False
            continue
        if quote == "'":
            if character == "'":
                quote = None
            continue
        if quote is None and character == "'":
            quote = "'"
            continue
        if character == "\\":
            escaped = True
            continue
        if character == '"':
            quote = None if quote == '"' else '"'
            continue
        if quote is None and character in ";|&<>`$":
            return True
        if quote == '"' and character in "`$":
            return True
    return False


def require_options(command: list[str], flags: Iterable[str], label: str) -> None:
    missing = [flag for flag in flags if flag not in command or not option(command, flag)]
    if missing:
        raise QaError(f"{label} missing required options: {', '.join(missing)}")


def json_array(command: list[str], flag: str, label: str, required: bool = False) -> list:
    value = option(command, flag)
    if value is None:
        if required:
            raise QaError(f"{label} missing {flag}")
        return []
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        raise QaError(f"{label} has invalid JSON in {flag}") from exc
    if not isinstance(parsed, list):
        raise QaError(f"{label} {flag} must be a JSON array")
    return parsed


def payload_commands(payload: Path) -> tuple[str, list[list[str]]]:
    text = payload.read_text(encoding="utf-8")
    commands = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#!"):
            if line_number != 1 or line != "#!/usr/bin/env bash":
                raise QaError(f"payload contains a non-allowlisted shebang at line {line_number}")
            continue
        if stripped.startswith("#") or stripped in ALLOWED_PAYLOAD_PREAMBLE:
            continue
        if not stripped.startswith("python3 main.py db "):
            raise QaError(f"payload contains a non-allowlisted shell line at {line_number}: {stripped[:120]}")
        if has_unquoted_shell_control(stripped):
            raise QaError(f"payload contains shell control syntax at line {line_number}")
        try:
            commands.append(shlex.split(stripped))
        except ValueError as exc:
            raise QaError(f"payload shell parse failed at line {line_number}: {exc}") from exc
    return text, commands


def confirmation_integer_field(text: str, field: str) -> int:
    prefix = re.compile(rf"^\s*(?:#{{1,6}}\s+|[-*]\s+)?{re.escape(field)}\s*[：:]", re.MULTILINE)
    field_lines = [line for line in text.splitlines() if prefix.match(line)]
    if len(field_lines) != 1:
        raise QaError(f"confirmation must contain exactly one {field} field line")
    pattern = re.compile(
        rf"^\s*(?:#{{1,6}}\s+|[-*]\s+)?{re.escape(field)}\s*[：:]\s*(0|[1-9]\d*)\s*[。.]?\s*$",
    )
    match = pattern.fullmatch(field_lines[0])
    if not match:
        raise QaError(f"confirmation {field} field must use a canonical non-negative integer")
    return int(match.group(1))


def confirmation_disables_watchlist(text: str) -> bool:
    prefix = re.compile(r"^\s*(?:#{1,6}\s+|[-*]\s+)?关注池\s*[：:]")
    field_lines = [line for line in text.splitlines() if prefix.match(line)]
    if len(field_lines) != 1:
        return False
    return bool(re.fullmatch(r"\s*(?:#{1,6}\s+|[-*]\s+)?关注池\s*[：:]\s*否\s*[。.]?\s*", field_lines[0]))


def path_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def validate_generated_raw(raw_path: Path, source_dir: Path, manifest_sources: set[Path], label: str) -> None:
    audio_root = (AUDIO_TRANSCRIPT_ROOT / source_dir.name).resolve()
    intake_root = (DOCUMENT_INTAKE_ROOT / source_dir.name).resolve()
    prewrite_raw_root = (PREWRITE_RAW_ROOT / source_dir.name).resolve()
    if path_within(raw_path, audio_root):
        if raw_path.name.endswith(".gemini.md"):
            audio_suffix = ".gemini"
        elif raw_path.name.endswith(".openai.md"):
            audio_suffix = ".openai"
        else:
            raise QaError(f"{label} audio transcript has unsupported filename suffix: {raw_path}")
        source_stem = raw_path.name.removesuffix(f"{audio_suffix}.md")
        candidates = [source for source in manifest_sources if source.stem == source_stem]
        if not candidates:
            raise QaError(f"{label} audio transcript has no matching source in sealed manifest: {raw_path}")
        metadata_path = raw_path.with_name(f"{source_stem}{audio_suffix}.metadata.json")
    elif path_within(raw_path, intake_root):
        metadata_candidates = list(raw_path.parent.glob("*.metadata.json"))
        if len(metadata_candidates) != 1:
            raise QaError(f"{label} document output must have exactly one metadata file: {raw_path}")
        metadata_path = metadata_candidates[0]
    elif path_within(raw_path, prewrite_raw_root):
        metadata_path = raw_path.with_name(raw_path.name.removesuffix(".raw.md") + ".metadata.json")
    else:
        raise QaError(f"{label} generated raw path is outside approved date roots: {raw_path}")

    if not metadata_path.is_file():
        raise QaError(f"{label} generated raw metadata does not exist: {metadata_path}")
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise QaError(f"{label} generated raw metadata is invalid: {metadata_path}") from exc
    metadata_source = Path(str(metadata.get("source", ""))).resolve()
    if metadata_source not in manifest_sources:
        raise QaError(f"{label} generated raw metadata points outside sealed manifest: {metadata_source}")
    expected_sha = metadata.get("source_sha256")
    if expected_sha and file_sha256(metadata_source) != expected_sha:
        raise QaError(f"{label} generated raw source hash mismatch: {metadata_source}")
    if path_within(raw_path, audio_root):
        if metadata.get("quality_status") != "passed" or metadata.get("quality_rules_version") != 1:
            raise QaError(f"{label} audio transcript metadata did not pass current quality rules: {metadata_path}")
        meta_provider = metadata.get("provider")
        if audio_suffix == ".openai" and meta_provider != "openai":
            raise QaError(f"{label} openai audio transcript metadata provider mismatch: {metadata_path}")
        if audio_suffix == ".gemini" and meta_provider not in (None, "gemini"):
            raise QaError(f"{label} gemini audio transcript metadata provider mismatch: {metadata_path}")
        output_sha = metadata.get("output_sha256")
    elif path_within(raw_path, prewrite_raw_root):
        if metadata.get("quality_status") != "passed" or metadata.get("quality_rules_version") != 1:
            raise QaError(f"{label} verified raw metadata did not pass current quality rules: {metadata_path}")
        raw_field = metadata.get("raw_markdown")
        if not raw_field or Path(raw_field).resolve() != raw_path:
            raise QaError(f"{label} verified raw metadata does not name the payload raw path: {raw_path}")
        output_sha = metadata.get("raw_sha256")
    else:
        if metadata.get("quality_rules_version") != 1:
            raise QaError(f"{label} document metadata did not pass current quality rules: {metadata_path}")
        raw_field = metadata.get("raw_markdown")
        structured_field = metadata.get("structured_markdown")
        if structured_field and Path(structured_field).resolve() == raw_path:
            output_sha = metadata.get("structured_sha256")
        elif raw_field and Path(raw_field).resolve() == raw_path:
            output_sha = metadata.get("raw_sha256")
        else:
            raise QaError(f"{label} document metadata does not name the payload raw path: {raw_path}")
    if not output_sha or file_sha256(raw_path) != output_sha:
        raise QaError(f"{label} generated raw output hash mismatch: {raw_path}")


def validate_note(
    command: list[str], index: int, expected_date: str, source_dir: Path, manifest_sources: set[Path]
) -> dict:
    label = f"N{index}"
    reject_duplicate_options(command, label)
    require_options(
        command,
        ("--teacher", "--date", "--title", "--core-view", "--source-type", "--input-by", "--key-points", "--raw-content-file"),
        label,
    )
    if option(command, "--date") != expected_date:
        raise QaError(f"{label} date mismatch: {option(command, '--date')} != {expected_date}")
    if option(command, "--input-by") != "codex_automation":
        raise QaError(f"{label} input_by must be codex_automation")
    if "--sync-watchlist-from-stocks" in command:
        raise QaError(f"{label} must not sync watchlist before separate confirmation")
    key_points = json_array(command, "--key-points", label, required=True)
    if not 2 <= len(key_points) <= 8 or any(not isinstance(point, str) or len(point.strip()) < 8 for point in key_points):
        raise QaError(f"{label} key-points must contain 2-8 substantive strings")
    tags = json_array(command, "--tags", label)
    sectors = json_array(command, "--sectors", label)
    stocks = json_array(command, "--stocks", label)
    raw_path = Path(option(command, "--raw-content-file") or "").resolve()
    attachments = [Path(value) for value in option_values(command, "--attachment")]
    for path in [raw_path, *attachments]:
        if not path.is_file():
            raise QaError(f"{label} source/attachment does not exist: {path}")
    resolved_source_dir = source_dir.resolve()
    for attachment in attachments:
        resolved_attachment = attachment.resolve()
        if not path_within(resolved_attachment, resolved_source_dir) or resolved_attachment not in manifest_sources:
            raise QaError(f"{label} attachment is outside sealed source manifest: {attachment}")
    if path_within(raw_path, resolved_source_dir):
        if raw_path not in manifest_sources:
            raise QaError(f"{label} raw content is outside sealed source manifest: {raw_path}")
    else:
        validate_generated_raw(raw_path, source_dir, manifest_sources, label)
    long_material = any(path.suffix.lower() in MEDIA_SUFFIXES for path in attachments) or "audio_transcripts" in str(raw_path)
    if long_material and len(key_points) < 5:
        raise QaError(f"{label} long-form material requires at least 5 key-points")
    return {
        "title": option(command, "--title"),
        "teacher": option(command, "--teacher"),
        "key_points": len(key_points),
        "tags": len(tags),
        "sectors": len(sectors),
        "stocks": len(stocks),
        "shared_room_raw": raw_path.name == "messages.txt",
    }


def validate_industry(command: list[str], index: int, expected_date: str) -> dict:
    label = f"I{index}"
    reject_duplicate_options(command, label)
    require_options(
        command,
        ("--sector", "--date", "--content", "--info-type", "--source", "--confidence", "--tags", "--input-by"),
        label,
    )
    if option(command, "--date") != expected_date:
        raise QaError(f"{label} date mismatch")
    if option(command, "--input-by") != "codex_automation":
        raise QaError(f"{label} input_by must be codex_automation")
    if option(command, "--confidence") not in ALLOWED_CONFIDENCE:
        raise QaError(f"{label} confidence must be one of 高/中/低")
    json_array(command, "--tags", label, required=True)
    return {"sector": option(command, "--sector"), "confidence": option(command, "--confidence")}


def validate_prewrite(
    source_dir: Path,
    manifest: Path,
    payload: Path,
    confirmation: Path,
    *,
    exclude_room: bool = False,
) -> dict:
    manifest_result = verify_manifest(source_dir, manifest, exclude_room=exclude_room)
    manifest_sources = {
        path.resolve() for path in source_files(source_dir, exclude_room=exclude_room)
    }
    payload_text, commands = payload_commands(payload)
    confirmation_text = confirmation.read_text(encoding="utf-8")
    payload_lines = [line.strip() for line in payload_text.splitlines()]
    marker_count = sum(line == ZERO_CANDIDATE_MARKER for line in payload_lines)
    marker_mentions = sum(ZERO_CANDIDATE_MARKER in line for line in payload_lines)
    if not commands:
        if marker_count != 1 or marker_mentions != 1:
            raise QaError("zero-candidate payload must contain the explicit marker exactly once as a standalone line")
        if confirmation_integer_field(confirmation_text, "老师观点草稿数") != 0:
            raise QaError("zero-candidate confirmation must state 老师观点草稿数：0")
        if confirmation_integer_field(confirmation_text, "行业信息草稿数") != 0:
            raise QaError("zero-candidate confirmation must state 行业信息草稿数：0")
        if not confirmation_disables_watchlist(confirmation_text):
            raise QaError("zero-candidate confirmation must explicitly state 关注池：否")
    elif marker_mentions:
        raise QaError("zero-candidate marker must not appear in a payload with db commands")
    note_commands = [
        command
        for command in commands
        if len(command) > 3 and command[:3] == ["python3", "main.py", "db"] and command[3] == "add-note"
    ]
    industry_commands = [
        command
        for command in commands
        if len(command) > 3 and command[:3] == ["python3", "main.py", "db"] and command[3] == "add-industry"
    ]
    supported_ids = {id(command) for command in [*note_commands, *industry_commands]}
    unsupported = [command for command in commands if id(command) not in supported_ids]
    if unsupported:
        raise QaError("payload contains unsupported db commands")
    notes = [
        validate_note(command, index, source_dir.name, source_dir, manifest_sources)
        for index, command in enumerate(note_commands, start=1)
    ]
    industries = [validate_industry(command, index, source_dir.name) for index, command in enumerate(industry_commands, start=1)]
    titles = [note["title"] for note in notes]
    if len(set(titles)) != len(titles):
        raise QaError("payload contains duplicate note titles")

    scope = re.search(r"未经用户针对 N1-N(\d+) / I1-I(\d+) 明示确认", payload_text)
    if scope and (int(scope.group(1)), int(scope.group(2))) != (len(notes), len(industries)):
        raise QaError("payload authorization comment does not match command counts")

    if notes:
        if f"老师观点 N1-N{len(notes)}" not in confirmation_text:
            raise QaError("confirmation note range does not match payload")
    elif confirmation_integer_field(confirmation_text, "老师观点草稿数") != 0:
        raise QaError("confirmation must state 老师观点草稿数：0")
    if industries and f"行业信息 I1-I{len(industries)}" not in confirmation_text:
        raise QaError("confirmation industry range does not match payload")
    if not industries and confirmation_integer_field(confirmation_text, "行业信息草稿数") != 0:
        raise QaError("confirmation must state 行业信息草稿数：0")
    if not confirmation_disables_watchlist(confirmation_text):
        raise QaError("confirmation must explicitly state 关注池：否")
    shared_room_count = sum(note["shared_room_raw"] for note in notes)
    if shared_room_count and confirmation_text.count("证据行") < shared_room_count:
        raise QaError("shared room messages.txt notes require per-teacher evidence line ranges")

    return {
        "status": "passed",
        "date": source_dir.name,
        "manifest": manifest_result,
        "payload_sha256": file_sha256(payload),
        "confirmation_sha256": file_sha256(confirmation),
        "notes": notes,
        "industries": industries,
        "zero_candidate": not commands,
        "watchlist_sync": False,
        "excluded_room": exclude_room,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Seal and mechanically validate tradeNote prewrite artifacts.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    seal = subparsers.add_parser("seal")
    seal.add_argument("--source-dir", required=True, type=Path)
    seal.add_argument("--output", required=True, type=Path)
    seal.add_argument("--min-stable-seconds", type=int, default=90)
    seal.add_argument(
        "--exclude-room",
        action="store_true",
        help="仅在用户明确授权本次排除复盘哥目录时使用",
    )
    seal.add_argument("--now-epoch", type=float, help=argparse.SUPPRESS)

    validate = subparsers.add_parser("validate")
    validate.add_argument("--source-dir", required=True, type=Path)
    validate.add_argument("--manifest", required=True, type=Path)
    validate.add_argument("--payload", required=True, type=Path)
    validate.add_argument("--confirmation", required=True, type=Path)
    validate.add_argument(
        "--exclude-room",
        action="store_true",
        help="按封版时相同口径排除复盘哥目录",
    )
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    try:
        if args.command == "seal":
            result = seal_source(
                args.source_dir,
                args.output,
                args.min_stable_seconds,
                args.now_epoch,
                exclude_room=args.exclude_room,
            )
        else:
            result = validate_prewrite(
                args.source_dir,
                args.manifest,
                args.payload,
                args.confirmation,
                exclude_room=args.exclude_room,
            )
    except (QaError, OSError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
