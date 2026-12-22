"""OpenAI 多模态文档理解与音频转写兜底客户端；不泄露密钥或上游原始响应。"""
from __future__ import annotations

import base64
import mimetypes
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import requests

from utils import openai_responses

RESPONSES_ENDPOINT = openai_responses.ENDPOINT
TRANSCRIPTIONS_ENDPOINT = "https://api.openai.com/v1/audio/transcriptions"
DEFAULT_DOCUMENT_MODEL = openai_responses.ASTRA_MODEL
DEFAULT_AUDIO_MODEL = "gpt-4o-transcribe"
MAX_AUDIO_UPLOAD_BYTES = 25 * 1024 * 1024
DIRECT_IMAGE_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
DIRECT_IMAGE_SUFFIXES = set(DIRECT_IMAGE_MIME)
CONVERTIBLE_IMAGE_SUFFIXES = {".heic", ".tif", ".tiff"}
SUPPORTED_AUDIO_SUFFIXES = {".mp3", ".mp4", ".mpeg", ".mpga", ".m4a", ".wav", ".webm", ".ogg", ".flac"}
AUDIO_GUIDANCE_PROMPT = "简体中文A股港股短线交易复盘与课程逐字转写，保留指数、板块、个股、资金流与交易术语，不要摘要。"


class OpenAIMediaError(RuntimeError):
    """仅携带可安全记录的固定诊断信息，避免上游响应或密钥进入日志。"""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


def openai_api_key() -> str | None:
    key = (os.getenv("OPENAI_API_KEY") or "").strip()
    return key or None


def default_document_model() -> str:
    return (os.getenv("OPENAI_DOCUMENT_MODEL") or DEFAULT_DOCUMENT_MODEL).strip() or DEFAULT_DOCUMENT_MODEL


def default_audio_model() -> str:
    return (os.getenv("OPENAI_AUDIO_MODEL") or DEFAULT_AUDIO_MODEL).strip() or DEFAULT_AUDIO_MODEL


def _convert_image_to_png_bytes(path: Path) -> bytes:
    if sys.platform != "darwin" or not shutil.which("sips"):
        raise OpenAIMediaError(f"unsupported_format: OpenAI image input requires PNG/JPEG/WEBP/GIF ({path.suffix})")
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as handle:
        out_path = Path(handle.name)
    try:
        try:
            proc = subprocess.run(
                ["sips", "-s", "format", "png", str(path.resolve()), "--out", str(out_path)],
                check=False,
                capture_output=True,
                text=True,
                timeout=60,
            )
        except (subprocess.TimeoutExpired, OSError):
            raise OpenAIMediaError("unsupported_format: failed to convert image to PNG for OpenAI") from None
        if proc.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
            raise OpenAIMediaError("unsupported_format: failed to convert image to PNG for OpenAI")
        return out_path.read_bytes()
    finally:
        out_path.unlink(missing_ok=True)


def _media_input_part(path: Path) -> dict:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        return {
            "type": "input_file",
            "filename": path.name,
            "file_data": f"data:application/pdf;base64,{encoded}",
        }
    if suffix in DIRECT_IMAGE_MIME:
        mime_type = DIRECT_IMAGE_MIME[suffix]
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        return {
            "type": "input_image",
            "image_url": f"data:{mime_type};base64,{encoded}",
        }
    if suffix in CONVERTIBLE_IMAGE_SUFFIXES:
        encoded = base64.b64encode(_convert_image_to_png_bytes(path)).decode("ascii")
        return {
            "type": "input_image",
            "image_url": f"data:image/png;base64,{encoded}",
        }
    raise OpenAIMediaError(f"unsupported_format: unsupported OpenAI media file type ({suffix})")


def _raise_for_http_status(status_code: int) -> None:
    if status_code in (401, 403):
        raise OpenAIMediaError("not authenticated: OpenAI access denied", retryable=False)
    if status_code == 429:
        raise OpenAIMediaError("code 429: OpenAI quota or rate limit exceeded", retryable=True)
    if status_code in (500, 502, 503, 504):
        raise OpenAIMediaError(f"source_failed: OpenAI HTTP {status_code}", retryable=True)
    raise OpenAIMediaError(f"source_failed: OpenAI HTTP {status_code}", retryable=False)


def understand_document(
    api_key: str,
    path: Path,
    *,
    prompt: str,
    raw_text: str | None = None,
    model: str | None = None,
    max_output_tokens: int = 8192,
    timeout: int = 420,
) -> str:
    key = api_key.strip()
    if not key:
        raise OpenAIMediaError("not authenticated: OPENAI_API_KEY missing")
    selected = (model or default_document_model()).strip()
    if not selected or timeout <= 0:
        raise OpenAIMediaError("misconfigured: OpenAI model and positive timeout required")
    full_prompt = prompt
    if raw_text:
        full_prompt += "\n\n下面是本地抽取到的原文，作为辅助证据；请优先以文件视觉内容为准：\n" + raw_text[:30000]
    body = {
        "model": selected,
        "input": [
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": full_prompt},
                    _media_input_part(path),
                ],
            }
        ],
        "store": False,
        "max_output_tokens": max_output_tokens,
    }
    try:
        # 固定官方 HTTPS 且禁用重定向，防止凭据外泄。
        response = requests.post(
            RESPONSES_ENDPOINT,
            headers={"Authorization": f"Bearer {key}"},
            json=body,
            timeout=timeout,
            allow_redirects=False,
        )
    except requests.Timeout:
        raise OpenAIMediaError("timeout: OpenAI request timed out", retryable=True) from None
    except requests.RequestException:
        raise OpenAIMediaError("source_failed: OpenAI network error", retryable=True) from None
    if response.status_code != 200:
        _raise_for_http_status(response.status_code)
    try:
        payload = response.json()
    except ValueError:
        raise OpenAIMediaError("source_failed: invalid OpenAI JSON response") from None
    try:
        return openai_responses.response_text(payload, model=selected)
    except openai_responses.ResponseFailure as exc:
        raise OpenAIMediaError(str(exc)) from None


def transcribe_audio(
    api_key: str,
    source: Path,
    *,
    prompt: str | None = None,
    model: str | None = None,
    timeout: int = 600,
) -> str:
    key = api_key.strip()
    if not key:
        raise OpenAIMediaError("not authenticated: OPENAI_API_KEY missing")
    selected = (model or default_audio_model()).strip()
    if not selected or timeout <= 0:
        raise OpenAIMediaError("misconfigured: OpenAI audio model and positive timeout required")
    suffix = source.suffix.lower()
    if suffix not in SUPPORTED_AUDIO_SUFFIXES:
        raise OpenAIMediaError(f"unsupported_format: OpenAI audio transcription does not support {suffix or 'unknown'}")
    size = source.stat().st_size
    if size > MAX_AUDIO_UPLOAD_BYTES:
        raise OpenAIMediaError(
            f"file_too_large: audio exceeds OpenAI 25 MiB limit ({size} > {MAX_AUDIO_UPLOAD_BYTES} bytes)"
        )
    mime_type = mimetypes.guess_type(source.name)[0] or "application/octet-stream"
    data = {
        "model": selected,
        "language": "zh",
        "response_format": "json",
    }
    guidance = (prompt if prompt is not None else AUDIO_GUIDANCE_PROMPT).strip()
    if guidance:
        data["prompt"] = guidance
    try:
        with source.open("rb") as handle:
            response = requests.post(
                TRANSCRIPTIONS_ENDPOINT,
                headers={"Authorization": f"Bearer {key}"},
                files={"file": (source.name, handle, mime_type)},
                data=data,
                timeout=timeout,
                allow_redirects=False,
            )
    except requests.Timeout:
        raise OpenAIMediaError("timeout: OpenAI audio transcription timed out", retryable=True) from None
    except requests.RequestException:
        raise OpenAIMediaError("source_failed: OpenAI audio network error", retryable=True) from None
    if response.status_code != 200:
        _raise_for_http_status(response.status_code)
    try:
        payload = response.json()
    except ValueError:
        raise OpenAIMediaError("source_failed: invalid OpenAI audio JSON response") from None
    text = payload.get("text") if isinstance(payload, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise OpenAIMediaError("source_failed: OpenAI returned an empty transcript")
    return text.strip()
