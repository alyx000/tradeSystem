from __future__ import annotations

import base64
from types import SimpleNamespace

import pytest
import requests

from utils import openai_media


def _fake_response(status_code: int, payload: dict | None = None, text: str = ""):
    def _json():
        if payload is None:
            raise ValueError("not json")
        return payload

    return SimpleNamespace(status_code=status_code, json=_json, text=text)


def test_understand_document_image_and_pdf_requests(monkeypatch, tmp_path):
    img = tmp_path / "chart.png"
    img.write_bytes(b"\x89PNG\r\n")
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    seen = []

    def fake_post(url, headers=None, json=None, timeout=None, allow_redirects=True):
        seen.append((url, headers, json, timeout, allow_redirects))
        return _fake_response(
            200,
            {
                "status": "completed",
                "model": "gpt-6.3-astra",
                "output": [
                    {
                        "type": "message",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": "[事实] 解析完成"}],
                    }
                ],
            },
        )

    monkeypatch.setattr(openai_media.requests, "post", fake_post)

    assert openai_media.understand_document("sk-secret", img, prompt="请分析") == "[事实] 解析完成"
    assert openai_media.understand_document("sk-secret", pdf, prompt="请分析", raw_text="辅助正文") == "[事实] 解析完成"

    assert len(seen) == 2
    img_url, img_headers, img_body, _, img_redirects = seen[0]
    assert img_url == openai_media.RESPONSES_ENDPOINT
    assert img_headers == {"Authorization": "Bearer sk-secret"}
    assert img_redirects is False
    assert img_body["store"] is False
    img_part = img_body["input"][0]["content"][1]
    assert img_part["type"] == "input_image"
    assert img_part["image_url"] == "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n").decode("ascii")

    _, _, pdf_body, _, pdf_redirects = seen[1]
    assert pdf_redirects is False
    assert "辅助正文" in pdf_body["input"][0]["content"][0]["text"]
    pdf_part = pdf_body["input"][0]["content"][1]
    assert pdf_part["type"] == "input_file"
    assert pdf_part["filename"] == "report.pdf"
    assert pdf_part["file_data"].startswith("data:application/pdf;base64,")


@pytest.mark.parametrize(
    "status_code,expected_msg,retryable",
    [
        (401, "not authenticated", False),
        (403, "not authenticated", False),
        (429, "code 429", True),
        (503, "HTTP 503", True),
        (400, "HTTP 400", False),
    ],
)
def test_understand_document_sanitizes_http_errors(monkeypatch, tmp_path, status_code, expected_msg, retryable):
    img = tmp_path / "a.jpg"
    img.write_bytes(b"jpg")
    monkeypatch.setattr(
        openai_media.requests,
        "post",
        lambda *args, **kwargs: _fake_response(status_code, text="SENSITIVE_UPSTREAM_BODY sk-secret"),
    )
    with pytest.raises(openai_media.OpenAIMediaError, match=expected_msg) as exc:
        openai_media.understand_document("sk-secret", img, prompt="p")
    assert exc.value.retryable is retryable
    assert "SENSITIVE_UPSTREAM_BODY" not in str(exc.value)
    assert "sk-secret" not in str(exc.value)


def test_transcribe_audio_success_and_limits(monkeypatch, tmp_path):
    audio_file = tmp_path / "clip.mp3"
    audio_file.write_bytes(b"mp3-bytes")
    seen = {}

    def fake_post(url, headers=None, files=None, data=None, timeout=None, allow_redirects=True):
        seen["url"] = url
        seen["headers"] = headers
        seen["data"] = data
        seen["allow_redirects"] = allow_redirects
        seen["filename"] = files["file"][0]
        return _fake_response(200, {"text": "这是完整的简体中文转写正文。"})

    monkeypatch.setattr(openai_media.requests, "post", fake_post)
    text = openai_media.transcribe_audio("sk-audio-key", audio_file)
    assert text == "这是完整的简体中文转写正文。"
    assert seen["url"] == openai_media.TRANSCRIPTIONS_ENDPOINT
    assert seen["headers"] == {"Authorization": "Bearer sk-audio-key"}
    assert seen["allow_redirects"] is False
    assert seen["data"]["model"] == openai_media.DEFAULT_AUDIO_MODEL
    assert seen["data"]["language"] == "zh"
    assert seen["filename"] == "clip.mp3"


def test_transcribe_audio_rejects_oversized_and_timeout(monkeypatch, tmp_path):
    big = tmp_path / "huge.mp3"
    big.write_bytes(b"0")
    monkeypatch.setattr(openai_media, "MAX_AUDIO_UPLOAD_BYTES", 0)
    with pytest.raises(openai_media.OpenAIMediaError, match="25 MiB"):
        openai_media.transcribe_audio("sk-key", big)

    monkeypatch.setattr(openai_media, "MAX_AUDIO_UPLOAD_BYTES", 1024)
    monkeypatch.setattr(
        openai_media.requests,
        "post",
        lambda *args, **kwargs: (_ for _ in ()).throw(requests.Timeout("slow")),
    )
    with pytest.raises(openai_media.OpenAIMediaError, match="timed out") as exc:
        openai_media.transcribe_audio("sk-key", big)
    assert exc.value.retryable is True


def test_transcribe_audio_rejects_unsupported_format_empty_and_http_errors(monkeypatch, tmp_path):
    aac = tmp_path / "clip.aac"
    aac.write_bytes(b"aac")
    with pytest.raises(openai_media.OpenAIMediaError, match="unsupported_format"):
        openai_media.transcribe_audio("sk-key", aac)

    mp3 = tmp_path / "clip.mp3"
    mp3.write_bytes(b"mp3")
    monkeypatch.setattr(openai_media.requests, "post", lambda *a, **kw: _fake_response(200, {"text": "   "}))
    with pytest.raises(openai_media.OpenAIMediaError, match="empty transcript"):
        openai_media.transcribe_audio("sk-key", mp3)

    monkeypatch.setattr(openai_media.requests, "post", lambda *a, **kw: _fake_response(401, text="SECRET"))
    with pytest.raises(openai_media.OpenAIMediaError, match="not authenticated") as exc:
        openai_media.transcribe_audio("sk-key", mp3)
    assert "SECRET" not in str(exc.value) and exc.value.retryable is False


def test_convert_image_heic_handles_timeout_and_platform_guard(monkeypatch, tmp_path):
    heic = tmp_path / "-weird.heic"
    heic.write_bytes(b"heic")

    monkeypatch.setattr(openai_media.sys, "platform", "linux")
    with pytest.raises(openai_media.OpenAIMediaError, match="unsupported_format"):
        openai_media._media_input_part(heic)

    monkeypatch.setattr(openai_media.sys, "platform", "darwin")
    monkeypatch.setattr(openai_media.shutil, "which", lambda name: "/usr/bin/sips")
    seen_cmd = {}

    def fake_run(cmd, **kwargs):
        seen_cmd["argv"] = cmd
        raise openai_media.subprocess.TimeoutExpired(cmd, 60)

    monkeypatch.setattr(openai_media.subprocess, "run", fake_run)
    with pytest.raises(openai_media.OpenAIMediaError, match="failed to convert"):
        openai_media._media_input_part(heic)
    assert seen_cmd["argv"][4] == str(heic.resolve())


def test_understand_document_propagates_refusal_and_env_model_defaults(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_DOCUMENT_MODEL", "   ")
    monkeypatch.setenv("OPENAI_AUDIO_MODEL", "gpt-transcribe")
    assert openai_media.default_document_model() == openai_media.DEFAULT_DOCUMENT_MODEL
    assert openai_media.default_audio_model() == "gpt-transcribe"

    webp = tmp_path / "shot.webp"
    webp.write_bytes(b"RIFF")
    seen = {}

    def fake_post(url, headers=None, json=None, timeout=None, allow_redirects=True):
        seen["image_url"] = json["input"][0]["content"][1]["image_url"]
        return _fake_response(
            200,
            {
                "status": "completed",
                "model": "gpt-6.3-astra",
                "output": [{"type": "message", "status": "completed", "content": [{"type": "refusal", "refusal": "no"}]}],
            },
        )

    monkeypatch.setattr(openai_media.requests, "post", fake_post)
    with pytest.raises(openai_media.OpenAIMediaError, match="refusal"):
        openai_media.understand_document("sk-key", webp, prompt="p")
    assert seen["image_url"].startswith("data:image/webp;base64,")
