#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterable

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from utils.gemini_quota import (
    DEFAULT_MODEL,
    GeminiQuotaError,
    backup_key,
    generation_config,
    generation_text,
    model_metadata,
    open_gemini,
)

DEFAULT_WORKERS = 4
DEFAULT_MAX_ATTEMPTS = 3
CACHE_QUALITY_RULES_VERSION = 1
AUDIO_SUFFIXES = {".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg", ".opus", ".mp4"}
RETRYABLE_HTTP_CODES = {429, 500, 502, 503, 504}
PROMPT = """请将这段中文交易复盘/课程音频完整转写为简体中文。

要求：
1. 输出逐字稿，不要摘要。
2. 尽量保留 A股、港股、短线交易、指数、板块、资金流、情绪周期、老师观点等术语。
3. 如果能判断时间段，请按段落加 [MM:SS] 或 [HH:MM:SS] 时间戳；不能精确判断也不要编造。
4. 如果出现多位说话人，请用“说话人A/说话人B”区分；不能判断则不用强行区分。
5. 对听不清的内容标注 [听不清]。
6. 不要给买卖建议，不要把音频外的信息补进去。
"""


class TranscriptQualityError(RuntimeError):
    pass


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def prompt_hash() -> str:
    return hashlib.sha256(PROMPT.encode("utf-8")).hexdigest()


def output_paths(source: Path, out_dir: Path) -> tuple[Path, Path]:
    return out_dir / f"{source.stem}.gemini.md", out_dir / f"{source.stem}.gemini.metadata.json"


def expected_metadata(source: Path, model: str | None) -> dict:
    stat = source.stat()
    return {
        "source": str(source.resolve()),
        "source_size": stat.st_size,
        "source_mtime_ns": stat.st_mtime_ns,
        "source_sha256": file_sha256(source),
        **model_metadata(model or DEFAULT_MODEL),
        "prompt_hash": prompt_hash(),
    }


def completed_output(source: Path, out_dir: Path, model: str | None) -> Path | None:
    output, metadata = output_paths(source, out_dir)
    if not output.exists() or output.stat().st_size <= 200 or not metadata.exists():
        return None
    try:
        saved = json.loads(metadata.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    expected = expected_metadata(source, model)
    if any(saved.get(key) != value for key, value in expected.items()):
        return None
    if saved.get("quality_status") != "passed":
        return None
    if saved.get("quality_rules_version") != CACHE_QUALITY_RULES_VERSION:
        return None
    try:
        document = output.read_text(encoding="utf-8")
        if saved.get("output_sha256") != hashlib.sha256(document.encode("utf-8")).hexdigest():
            return None
        marker = "## Transcript\n\n"
        if marker not in document:
            return None
        validate_transcript(document.split(marker, 1)[1])
    except (OSError, UnicodeDecodeError, TranscriptQualityError):
        return None
    return output


def validate_transcript(text: str) -> None:
    stripped = text.strip()
    if len(stripped) < 200:
        raise TranscriptQualityError(f"transcript too short: {len(stripped)} chars")
    if re.search(r"(.)\1{199,}", stripped, flags=re.DOTALL):
        raise TranscriptQualityError("transcript contains a repeated-character loop")
    lines = [re.sub(r"\s+", " ", line).strip() for line in stripped.splitlines() if line.strip()]
    if len(lines) >= 20:
        duplicate_ratio = 1 - (len(set(lines)) / len(lines))
        if duplicate_ratio > 0.65:
            raise TranscriptQualityError(f"transcript repeated-line ratio too high: {duplicate_ratio:.0%}")


def request_json(request: urllib.request.Request, timeout: int) -> dict:
    with open_gemini(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def start_upload(api_key: str, source: Path, mime_type: str) -> str:
    body = json.dumps({"file": {"display_name": source.name}}, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        "https://generativelanguage.googleapis.com/upload/v1beta/files",
        data=body,
        headers={
            "Content-Type": "application/json",
            "X-Goog-Api-Key": api_key,
            "X-Goog-Upload-Protocol": "resumable",
            "X-Goog-Upload-Command": "start",
            "X-Goog-Upload-Header-Content-Length": str(source.stat().st_size),
            "X-Goog-Upload-Header-Content-Type": mime_type,
        },
        method="POST",
    )
    with open_gemini(request, timeout=60) as response:
        upload_url = response.headers.get("X-Goog-Upload-URL")
    if not upload_url:
        raise RuntimeError("Gemini upload did not return X-Goog-Upload-URL")
    return upload_url


def finish_upload(upload_url: str, source: Path) -> dict:
    data = source.read_bytes()
    request = urllib.request.Request(
        upload_url,
        data=data,
        headers={
            "Content-Length": str(len(data)),
            "X-Goog-Upload-Offset": "0",
            "X-Goog-Upload-Command": "upload, finalize",
        },
        method="POST",
    )
    return request_json(request, timeout=300)["file"]


def get_file(api_key: str, name: str) -> dict:
    request = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/{name}",
        headers={"X-Goog-Api-Key": api_key},
    )
    return request_json(request, timeout=60)


def wait_for_file(api_key: str, file_obj: dict) -> dict:
    for _ in range(30):
        state = file_obj.get("state")
        if state in (None, "ACTIVE"):
            return file_obj
        if state == "FAILED":
            raise RuntimeError(f"Gemini file processing failed: {file_obj.get('name')}")
        time.sleep(2)
        file_obj = get_file(api_key, file_obj["name"])
    raise TimeoutError(f"Gemini file processing timed out: {file_obj.get('name')}")


def delete_file(api_key: str, name: str) -> None:
    request = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/{name}",
        headers={"X-Goog-Api-Key": api_key},
        method="DELETE",
    )
    try:
        request_json(request, timeout=60)
    except Exception:
        pass


def transcribe_attempt(api_key: str, source: Path, model: str) -> str:
    mime_type = mimetypes.guess_type(source.name)[0] or "application/octet-stream"
    upload_url = start_upload(api_key, source, mime_type)
    file_obj: dict = {}
    try:
        file_obj = finish_upload(upload_url, source)
        file_obj = wait_for_file(api_key, file_obj)
        payload = {
            "contents": [{"role": "user", "parts": [{"text": PROMPT}, {"file_data": {"mime_type": mime_type, "file_uri": file_obj["uri"]}}]}],
            "generationConfig": generation_config(model, 65536),
        }
        request = urllib.request.Request(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Goog-Api-Key": api_key},
            method="POST",
        )
        text = generation_text(request_json(request, timeout=600), model)
        if not text:
            raise RuntimeError("Gemini returned an empty transcript")
        return text
    finally:
        if file_obj.get("name"):
            delete_file(api_key, file_obj["name"])


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        handle.write(text)
        temp_path = Path(handle.name)
    os.replace(temp_path, path)


def transcribe_one(api_key: str, source: Path, out_dir: Path, model: str | None, max_attempts: int) -> tuple[str, str, Path]:
    cached = completed_output(source, out_dir, model)
    if cached:
        return source.name, "SKIPPED", cached

    output, metadata_path = output_paths(source, out_dir)
    initial_metadata = expected_metadata(source, model)
    errors: list[str] = []
    backup = backup_key(api_key)
    used_backup = False
    selected = model or DEFAULT_MODEL
    started = time.time()
    for attempt in range(1, max_attempts + 1):
        try:
            text = transcribe_attempt(api_key, source, selected)
            validate_transcript(text)
            if expected_metadata(source, model) != initial_metadata:
                raise RuntimeError(f"source file changed during transcription: {source}")
            document = (
                f"# {source.stem}\n\n- source: {source}\n- model: {selected}\n"
                f"- generated_by: Gemini API Files API\n- attempt_count: {attempt}\n\n## Transcript\n\n{text}\n"
            )
            metadata = initial_metadata | {
                "quality_status": "passed",
                "quality_rules_version": CACHE_QUALITY_RULES_VERSION,
                "output_sha256": hashlib.sha256(document.encode("utf-8")).hexdigest(),
                "attempt_count": attempt,
                "generated_at": datetime.now(timezone.utc).isoformat(),
            }
            if used_backup and not model:
                metadata["backup_default"] = True
            atomic_write_text(output, document)
            atomic_write_text(metadata_path, json.dumps(metadata, ensure_ascii=False, indent=2) + "\n")
            return source.name, f"WROTE in {time.time() - started:.1f}s attempt={attempt}", output
        except Exception as exc:
            errors.append(f"attempt {attempt}: {type(exc).__name__}: {exc}")
            if isinstance(exc, GeminiQuotaError) and backup and attempt < max_attempts:
                api_key, backup = backup, None
                used_backup = True
                continue
            retryable = isinstance(exc, (TranscriptQualityError, TimeoutError, urllib.error.URLError))
            if isinstance(exc, urllib.error.HTTPError):
                retryable = exc.code in RETRYABLE_HTTP_CODES
            if attempt >= max_attempts or not retryable:
                raise RuntimeError("; ".join(errors)) from exc
            time.sleep(min(attempt, 2))
    raise AssertionError("unreachable")


def discover_audio(input_dir: Path) -> list[Path]:
    if not input_dir.is_dir():
        raise FileNotFoundError(input_dir)
    files = sorted(path for path in input_dir.iterdir() if path.is_file() and path.suffix.lower() in AUDIO_SUFFIXES)
    stems: dict[str, list[str]] = {}
    for path in files:
        stems.setdefault(path.stem, []).append(path.name)
    collisions = [names for names in stems.values() if len(names) > 1]
    if collisions:
        raise ValueError(f"audio output name collision: {collisions}")
    return files


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Hash-cached parallel Gemini transcription for tradeNote audio.")
    today = date.today().isoformat()
    parser.add_argument("--date", default=os.environ.get("TRADENOTE_DATE", today))
    parser.add_argument("--input-dir", type=Path)
    parser.add_argument("--out-dir", type=Path)
    parser.add_argument("--model", default=os.environ.get("GEMINI_MODEL"), help="指定主备共用模型，主备均默认使用 Gemini 4 Neon High")
    parser.add_argument("--workers", type=int, default=int(os.environ.get("GEMINI_TRANSCRIBE_WORKERS", DEFAULT_WORKERS)))
    parser.add_argument("--max-attempts", type=int, default=DEFAULT_MAX_ATTEMPTS)
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    input_dir = args.input_dir or Path("/Users/alyx/tradeNote") / args.date
    out_dir = args.out_dir or Path("/Users/alyx/tradeSystem/tmp/audio_transcripts") / args.date
    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        print("ERROR: GEMINI_API_KEY/GOOGLE_API_KEY is missing", file=sys.stderr)
        return 2
    files = discover_audio(input_dir)
    if not files:
        print(json.dumps({"status": "empty", "files": 0}, ensure_ascii=False))
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    failures = []
    results = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as executor:
        futures = {
            executor.submit(transcribe_one, api_key, source, out_dir, args.model, args.max_attempts): source
            for source in files
        }
        for future in as_completed(futures):
            source = futures[future]
            try:
                name, status, output = future.result()
                results.append({"source": name, "status": status, "output": str(output)})
                print(f"{status}: {name} -> {output}", file=sys.stderr, flush=True)
            except Exception as exc:
                failures.append({"source": str(source), "error": str(exc)})
                print(f"FAILED: {source.name}: {exc}", file=sys.stderr, flush=True)
    print(json.dumps({"status": "ok" if not failures else "partial", "results": results, "failures": failures}, ensure_ascii=False, indent=2))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
