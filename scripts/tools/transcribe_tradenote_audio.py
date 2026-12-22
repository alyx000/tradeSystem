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
from utils.openai_media import (
    AUDIO_GUIDANCE_PROMPT,
    OpenAIMediaError,
    default_audio_model as default_openai_audio_model,
    openai_api_key,
    transcribe_audio as openai_transcribe_audio,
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


def _gemini_api_key() -> str:
    return (os.environ.get("GEMINI_API_KEY") or "").strip() or (os.environ.get("GOOGLE_API_KEY") or "").strip()


def _resolve_openai_model(openai_model: str | None) -> str:
    return (openai_model or "").strip() or default_openai_audio_model()


def _normalized_requested_model(model: str | None) -> str:
    return (model or "").strip() or DEFAULT_MODEL


def output_paths(source: Path, out_dir: Path, *, provider: str = "gemini") -> tuple[Path, Path]:
    suffix = "openai" if provider == "openai" else "gemini"
    return out_dir / f"{source.stem}.{suffix}.md", out_dir / f"{source.stem}.{suffix}.metadata.json"


def openai_prompt_hash() -> str:
    return hashlib.sha256(AUDIO_GUIDANCE_PROMPT.encode("utf-8")).hexdigest()


def expected_metadata(
    source: Path,
    model: str | None,
    *,
    provider: str = "gemini",
    fallback_from: str | None = None,
    requested_model: str | None = None,
) -> dict:
    stat = source.stat()
    base = {
        "source": str(source.resolve()),
        "source_size": stat.st_size,
        "source_mtime_ns": stat.st_mtime_ns,
        "source_sha256": file_sha256(source),
    }
    if provider == "openai":
        meta = base | {
            "provider": "openai",
            "model": _resolve_openai_model(model),
            "prompt_hash": openai_prompt_hash(),
        }
        if fallback_from:
            meta["fallback_from"] = fallback_from
            meta["requested_model"] = _normalized_requested_model(requested_model)
        return meta
    return base | {
        **model_metadata(model or DEFAULT_MODEL),
        "prompt_hash": prompt_hash(),
    }


def _completed_output_for_provider(
    source: Path,
    out_dir: Path,
    model: str | None,
    *,
    provider: str,
    fallback_from: str | None = None,
    requested_model: str | None = None,
) -> Path | None:
    output, metadata = output_paths(source, out_dir, provider=provider)
    if not output.exists() or output.stat().st_size <= 200 or not metadata.exists():
        return None
    try:
        saved = json.loads(metadata.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    expected = expected_metadata(
        source,
        model,
        provider=provider,
        fallback_from=fallback_from,
        requested_model=requested_model,
    )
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


def completed_output(
    source: Path,
    out_dir: Path,
    model: str | None,
    *,
    provider: str = "auto",
    openai_model: str | None = None,
) -> Path | None:
    resolved_openai = _resolve_openai_model(openai_model)
    if provider == "openai":
        return _completed_output_for_provider(
            source,
            out_dir,
            resolved_openai,
            provider="openai",
        )
    gemini_hit = _completed_output_for_provider(source, out_dir, model, provider="gemini")
    if gemini_hit or provider == "gemini":
        return gemini_hit
    return _completed_output_for_provider(
        source,
        out_dir,
        resolved_openai,
        provider="openai",
        fallback_from="gemini",
        requested_model=_normalized_requested_model(model),
    )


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


def transcribe_openai_attempt(api_key: str, source: Path, model: str) -> str:
    return openai_transcribe_audio(
        api_key,
        source,
        prompt=AUDIO_GUIDANCE_PROMPT,
        model=model,
        timeout=600,
    )


def _write_transcript_output(
    *,
    source: Path,
    out_dir: Path,
    provider: str,
    model: str | None,
    selected_model: str,
    text: str,
    attempt_count: int,
    initial_fingerprint: tuple[int, int, str],
    used_backup: bool = False,
    fallback_from: str | None = None,
) -> Path:
    current_fingerprint = (
        source.stat().st_size,
        source.stat().st_mtime_ns,
        file_sha256(source),
    )
    if current_fingerprint != initial_fingerprint:
        raise RuntimeError(f"source file changed during transcription: {source}")
    output, metadata_path = output_paths(source, out_dir, provider=provider)
    if provider == "openai":
        base_meta = expected_metadata(
            source,
            selected_model,
            provider="openai",
            fallback_from=fallback_from,
            requested_model=_normalized_requested_model(model) if fallback_from else None,
        )
        fallback_line = f"- fallback_from: {fallback_from}\n" if fallback_from else ""
        document = (
            f"# {source.stem}\n\n- source: {source}\n- provider: openai\n- model: {selected_model}\n"
            f"{fallback_line}- generated_by: OpenAI Audio Transcriptions API\n- attempt_count: {attempt_count}\n\n"
            f"## Transcript\n\n{text}\n"
        )
    else:
        base_meta = expected_metadata(source, model, provider="gemini")
        document = (
            f"# {source.stem}\n\n- source: {source}\n- model: {selected_model}\n"
            f"- generated_by: Gemini API Files API\n- attempt_count: {attempt_count}\n\n## Transcript\n\n{text}\n"
        )
    metadata = base_meta | {
        "quality_status": "passed",
        "quality_rules_version": CACHE_QUALITY_RULES_VERSION,
        "output_sha256": hashlib.sha256(document.encode("utf-8")).hexdigest(),
        "attempt_count": attempt_count,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    if provider == "gemini" and used_backup and not model:
        metadata["backup_default"] = True
    atomic_write_text(output, document)
    atomic_write_text(metadata_path, json.dumps(metadata, ensure_ascii=False, indent=2) + "\n")
    return output


def transcribe_one(
    api_key: str | None,
    source: Path,
    out_dir: Path,
    model: str | None,
    max_attempts: int,
    *,
    provider: str = "auto",
    openai_model: str | None = None,
) -> tuple[str, str, Path]:
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")
    cached = completed_output(source, out_dir, model, provider=provider, openai_model=openai_model)
    if cached:
        return source.name, "SKIPPED", cached

    gemini_key = (api_key or "").strip()
    backup = backup_key(gemini_key) if gemini_key else None
    openai_key = openai_api_key()
    selected_gemini = model or DEFAULT_MODEL
    selected_openai = _resolve_openai_model(openai_model)

    if provider == "openai":
        if not openai_key:
            raise RuntimeError("OPENAI_API_KEY is missing")
        run_gemini = False
        fallback_from: str | None = None
    elif provider == "gemini":
        if not gemini_key:
            raise RuntimeError("GEMINI_API_KEY/GOOGLE_API_KEY is missing")
        run_gemini = True
        fallback_from = None
    else:
        if gemini_key:
            run_gemini = True
            fallback_from = None
        elif openai_key:
            run_gemini = False
            fallback_from = "gemini"
        else:
            raise RuntimeError("GEMINI_API_KEY/GOOGLE_API_KEY is missing")

    initial_fingerprint = (
        source.stat().st_size,
        source.stat().st_mtime_ns,
        file_sha256(source),
    )
    errors: list[str] = []
    used_backup = False
    started = time.time()
    total_attempts = 0
    should_fallback_openai = not run_gemini

    if run_gemini:
        last_exc: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            total_attempts += 1
            try:
                text = transcribe_attempt(gemini_key, source, selected_gemini)
                validate_transcript(text)
                output = _write_transcript_output(
                    source=source,
                    out_dir=out_dir,
                    provider="gemini",
                    model=model,
                    selected_model=selected_gemini,
                    text=text,
                    attempt_count=total_attempts,
                    initial_fingerprint=initial_fingerprint,
                    used_backup=used_backup,
                )
                return source.name, f"WROTE in {time.time() - started:.1f}s attempt={total_attempts}", output
            except Exception as exc:
                last_exc = exc
                errors.append(f"attempt {total_attempts}: {type(exc).__name__}: {exc}")
                if isinstance(exc, GeminiQuotaError):
                    if backup and attempt < max_attempts:
                        gemini_key, backup = backup, None
                        used_backup = True
                        continue
                    if provider == "auto" and openai_key and max_attempts >= 2:
                        should_fallback_openai = True
                        fallback_from = "gemini"
                        break
                    raise RuntimeError("; ".join(errors)) from exc
                retryable = isinstance(exc, (TranscriptQualityError, TimeoutError, urllib.error.URLError))
                if isinstance(exc, urllib.error.HTTPError):
                    retryable = exc.code in RETRYABLE_HTTP_CODES
                if attempt >= max_attempts or not retryable:
                    raise RuntimeError("; ".join(errors)) from exc
                time.sleep(min(attempt, 2))
        if not should_fallback_openai:
            raise RuntimeError("; ".join(errors)) from last_exc

    assert openai_key is not None
    for oa_attempt in range(1, max_attempts + 1):
        total_attempts += 1
        try:
            text = transcribe_openai_attempt(openai_key, source, selected_openai)
            validate_transcript(text)
            output = _write_transcript_output(
                source=source,
                out_dir=out_dir,
                provider="openai",
                model=model,
                selected_model=selected_openai,
                text=text,
                attempt_count=total_attempts,
                initial_fingerprint=initial_fingerprint,
                fallback_from=fallback_from,
            )
            return source.name, f"WROTE in {time.time() - started:.1f}s attempt={total_attempts}", output
        except Exception as exc:
            errors.append(f"attempt {total_attempts}: {type(exc).__name__}: {exc}")
            retryable = isinstance(exc, TranscriptQualityError) or (
                isinstance(exc, OpenAIMediaError) and exc.retryable
            )
            if oa_attempt >= max_attempts or not retryable:
                raise RuntimeError("; ".join(errors)) from exc
            time.sleep(min(oa_attempt, 2))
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
    parser = argparse.ArgumentParser(description="Hash-cached parallel Gemini/OpenAI transcription for tradeNote audio.")
    today = date.today().isoformat()
    parser.add_argument("--date", default=os.environ.get("TRADENOTE_DATE", today))
    parser.add_argument("--input-dir", type=Path)
    parser.add_argument("--out-dir", type=Path)
    parser.add_argument("--model", default=os.environ.get("GEMINI_MODEL"), help="指定 Gemini 主备共用模型，主备均默认使用 Gemini 4 Neon High")
    parser.add_argument(
        "--provider",
        choices=["auto", "gemini", "openai"],
        default="auto",
        help="转写提供方：auto=优先Gemini主备并在配额耗尽时自动兜底OpenAI，gemini=仅Gemini，openai=仅OpenAI",
    )
    parser.add_argument(
        "--openai-model",
        default=os.environ.get("OPENAI_AUDIO_MODEL"),
        help="指定 OpenAI 音频转写模型（默认 gpt-4o-transcribe）",
    )
    parser.add_argument("--workers", type=int, default=int(os.environ.get("GEMINI_TRANSCRIBE_WORKERS", DEFAULT_WORKERS)))
    parser.add_argument("--max-attempts", type=int, default=DEFAULT_MAX_ATTEMPTS)
    return parser


def _load_scripts_dotenv() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)


def main(argv: Iterable[str] | None = None) -> int:
    _load_scripts_dotenv()
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    if args.max_attempts < 1:
        print("ERROR: --max-attempts must be >= 1", file=sys.stderr)
        return 2
    input_dir = args.input_dir or Path("/Users/alyx/tradeNote") / args.date
    out_dir = args.out_dir or Path("/Users/alyx/tradeSystem/tmp/audio_transcripts") / args.date
    api_key = _gemini_api_key()
    has_openai = bool(openai_api_key())
    if args.provider == "gemini" and not api_key:
        print("ERROR: GEMINI_API_KEY/GOOGLE_API_KEY is missing", file=sys.stderr)
        return 2
    if args.provider == "openai" and not has_openai:
        print("ERROR: OPENAI_API_KEY is missing", file=sys.stderr)
        return 2
    if args.provider == "auto" and not api_key and not has_openai:
        print("ERROR: GEMINI_API_KEY/GOOGLE_API_KEY and OPENAI_API_KEY are all missing", file=sys.stderr)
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
            executor.submit(
                transcribe_one,
                api_key,
                source,
                out_dir,
                args.model,
                args.max_attempts,
                provider=args.provider,
                openai_model=args.openai_model,
            ): source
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
