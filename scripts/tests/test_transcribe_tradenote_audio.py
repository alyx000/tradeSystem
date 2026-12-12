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

    _, status, output = audio.transcribe_one("secret", source, tmp_path / "out", audio.DEFAULT_MODEL, 3)
    assert status.startswith("WROTE")
    assert json.loads(audio.output_paths(source, output.parent)[1].read_text())["quality_status"] == "passed"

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
