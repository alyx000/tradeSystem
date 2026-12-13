import json
import os

import pytest

from tools import transcribe_tradenote_audio as audio


def test_completed_output_requires_matching_hash(tmp_path):
    source = tmp_path / "teacher.mp3"
    source.write_bytes(b"aaaa")
    output, metadata = audio.output_paths(source, tmp_path / "out")
    output.parent.mkdir()
    transcript = "\n".join(f"[00:{index:02d}] 这是缓存完整性校验的第{index}段有效转写。" for index in range(30))
    document = f"# teacher\n\n## Transcript\n\n{transcript}\n"
    output.write_text(document, encoding="utf-8")
    metadata.write_text(
        json.dumps(
            audio.expected_metadata(source, audio.DEFAULT_MODEL)
            | {
                "quality_status": "passed",
                "quality_rules_version": audio.CACHE_QUALITY_RULES_VERSION,
                "output_sha256": audio.hashlib.sha256(document.encode("utf-8")).hexdigest(),
            }
        ),
        encoding="utf-8",
    )

    assert audio.completed_output(source, output.parent, audio.DEFAULT_MODEL) == output
    original = source.stat()
    source.write_bytes(b"bbbb")
    os.utime(source, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert audio.completed_output(source, output.parent, audio.DEFAULT_MODEL) is None


def test_completed_output_rejects_modified_transcript(tmp_path):
    source = tmp_path / "teacher.mp3"
    source.write_bytes(b"audio")
    output, metadata = audio.output_paths(source, tmp_path / "out")
    output.parent.mkdir()
    transcript = "\n".join(f"[00:{index:02d}] 这是缓存完整性校验的第{index}段有效转写。" for index in range(30))
    document = f"# teacher\n\n## Transcript\n\n{transcript}\n"
    output.write_text(document, encoding="utf-8")
    metadata.write_text(
        json.dumps(
            audio.expected_metadata(source, audio.DEFAULT_MODEL)
            | {
                "quality_status": "passed",
                "quality_rules_version": audio.CACHE_QUALITY_RULES_VERSION,
                "output_sha256": audio.hashlib.sha256(document.encode("utf-8")).hexdigest(),
            }
        ),
        encoding="utf-8",
    )
    output.write_text(document + "被修改", encoding="utf-8")

    assert audio.completed_output(source, output.parent, audio.DEFAULT_MODEL) is None


def test_transcribe_one_writes_metadata_and_reuses_cache(tmp_path, monkeypatch):
    source = tmp_path / "teacher.mp3"
    source.write_bytes(b"audio")
    transcript = "\n".join(f"[00:{index:02d}] 这是第{index}段有效转写内容。" for index in range(30))
    calls = []
    monkeypatch.setattr(audio, "transcribe_attempt", lambda api_key, path, model: calls.append(path) or transcript)

    _, status, output = audio.transcribe_one("secret", source, tmp_path / "out", None, 3)
    assert status.startswith("WROTE")
    saved = json.loads(audio.output_paths(source, output.parent)[1].read_text())
    assert saved["quality_status"] == "passed"
    assert saved["model"] == "gemini-4-neon" and saved["thinking_level"] == "HIGH"
    assert "backup_default" not in saved

    _, status, _ = audio.transcribe_one("secret", source, tmp_path / "out", audio.DEFAULT_MODEL, 3)
    assert status == "SKIPPED"
    assert calls == [source]


def test_transcribe_one_retries_quality_failure(tmp_path, monkeypatch):
    source = tmp_path / "teacher.mp3"
    source.write_bytes(b"audio")
    valid = "\n".join(f"[00:{index:02d}] 这是第二次生成的第{index}段有效转写。" for index in range(30))
    responses = iter(["短", valid])
    monkeypatch.setattr(audio, "transcribe_attempt", lambda api_key, path, model: next(responses))
    monkeypatch.setattr(audio.time, "sleep", lambda seconds: None)

    _, status, output = audio.transcribe_one("secret", source, tmp_path / "out", audio.DEFAULT_MODEL, 3)
    assert "attempt=2" in status
    assert json.loads(audio.output_paths(source, output.parent)[1].read_text())["attempt_count"] == 2


def test_validate_transcript_rejects_repeated_character_loop():
    with pytest.raises(audio.TranscriptQualityError, match="repeated-character"):
        audio.validate_transcript("啊" * 300)


def test_discover_audio_rejects_same_stem_collision(tmp_path):
    (tmp_path / "lesson.mp3").write_bytes(b"a")
    (tmp_path / "lesson.m4a").write_bytes(b"b")

    with pytest.raises(ValueError, match="collision"):
        audio.discover_audio(tmp_path)


def test_transcribe_attempt_deletes_remote_file_when_wait_fails(monkeypatch, tmp_path):
    source = tmp_path / "lesson.mp3"
    source.write_bytes(b"audio")
    deleted = []
    monkeypatch.setattr(audio, "start_upload", lambda api_key, path, mime: "upload-url")
    monkeypatch.setattr(
        audio,
        "finish_upload",
        lambda upload_url, path: {"name": "files/abc", "uri": "gemini://abc", "state": "PROCESSING"},
    )
    monkeypatch.setattr(
        audio,
        "wait_for_file",
        lambda api_key, file_obj: (_ for _ in ()).throw(TimeoutError("wait")),
    )
    monkeypatch.setattr(audio, "delete_file", lambda api_key, name: deleted.append((api_key, name)))

    with pytest.raises(TimeoutError, match="wait"):
        audio.transcribe_attempt("secret", source, audio.DEFAULT_MODEL)
    assert deleted == [("secret", "files/abc")]


@pytest.mark.parametrize("budget,keys", [(1, ["first"]), (3, ["first", "second"])])
def test_audio_quota_switch_respects_attempt_limit(tmp_path, monkeypatch, budget, keys):
    import io
    from urllib.error import HTTPError

    monkeypatch.setenv("GEMINI_API_KEY_BACK", "second")
    source = tmp_path / "teacher.mp3"
    source.write_bytes(b"audio")
    attempts = []

    def open_request(request, timeout):
        attempts.append(request.get_header("X-goog-api-key"))
        raise HTTPError("url", 429, "quota", {}, io.BytesIO(b'{"error":{"message":"daily quota"}}'))

    monkeypatch.setattr(audio.urllib.request, "urlopen", open_request)
    monkeypatch.setattr(audio.time, "sleep", lambda n: None)
    with pytest.raises(RuntimeError, match="quota"):
        audio.transcribe_one("first", source, tmp_path / "out", audio.DEFAULT_MODEL, budget)
    assert attempts == keys


@pytest.mark.parametrize("override", [None, "gemini-2.5-flash", "custom-model"])
def test_audio_switch_only_after_daily_quota(tmp_path, monkeypatch, override):
    import io
    from urllib.error import HTTPError

    monkeypatch.setenv("GEMINI_API_KEY_BACK", "backup-secret")
    monkeypatch.setattr(audio.time, "sleep", lambda n: None)
    source = tmp_path / "teacher.mp3"
    source.write_bytes(b"audio")
    calls, deleted = [], []
    transcript = "\n".join(f"这是第 {index} 段音频转写的有效内容。" for index in range(30))

    def upload(key, path, mime):
        calls.append(key)
        return str(len(calls))

    def respond(request, timeout):
        selected = override or "gemini-4-neon"
        assert request.full_url.endswith(f"/{selected}:generateContent")
        cfg = json.loads(request.data)["generationConfig"]
        assert cfg["maxOutputTokens"] == 65536
        if selected == "gemini-4-neon":
            assert cfg["thinkingConfig"] == {"thinkingLevel": "HIGH"}
            assert "temperature" not in cfg
        else:
            assert cfg["temperature"] == 0 and "thinkingConfig" not in cfg
        if len(calls) <= 2:
            period = "per minute" if len(calls) == 1 else "per day"
            body = json.dumps({"error": {"message": "quota exceeded " + period}}).encode()
            raise HTTPError("url", 429, "quota", {}, io.BytesIO(body))
        assert request.get_header("X-goog-api-key") == "backup-secret"
        return io.BytesIO(json.dumps({"candidates": [{"content": {"parts": [{"text": transcript}]}}]}).encode())

    monkeypatch.setattr(audio, "start_upload", upload)
    monkeypatch.setattr(audio, "finish_upload", lambda url, path: {"name": "files/" + url, "uri": url})
    monkeypatch.setattr(audio.urllib.request, "urlopen", respond)
    monkeypatch.setattr(audio, "delete_file", lambda key, name: deleted.append((key, name)))
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    requested = audio.build_parser().parse_args(["--model", override] if override else []).model
    _, status, output = audio.transcribe_one("main-secret", source, tmp_path / "out", requested, 3)
    meta = json.loads(audio.output_paths(source, output.parent)[1].read_text())
    assert meta["model"] == (override or "gemini-4-neon")
    assert audio.completed_output(source, output.parent, requested) == output
    if not override:
        assert meta["thinking_level"] == "HIGH"
        assert "- model: gemini-4-neon" in output.read_text()
        assert meta["backup_default"] is True
        assert audio.completed_output(source, output.parent, "gemini-2.5-flash") is None
    else:
        assert audio.completed_output(source, output.parent, None) is None
    assert calls == ["main-secret", "main-secret", "backup-secret"]
    assert deleted == list(zip(calls, ["files/1", "files/2", "files/3"], strict=True))
    assert "attempt=3" in status
    for path in audio.output_paths(source, output.parent):
        assert "secret" not in path.read_text()
