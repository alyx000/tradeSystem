import json
import os
import sys
from pathlib import Path

import pytest

from tools import document_intake


def test_discover_inputs_keeps_supported_files_only(tmp_path):
    (tmp_path / "a.pdf").write_bytes(b"%PDF-1.4\n")
    (tmp_path / "b.PNG").write_bytes(b"image")
    (tmp_path / "note.txt").write_text("ignore", encoding="utf-8")
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "c.jpg").write_bytes(b"image")

    paths = document_intake.discover_inputs(tmp_path)

    assert [p.name for p in paths] == ["a.pdf", "b.PNG", "c.jpg"]


def test_local_mode_writes_raw_markdown_and_json(tmp_path, monkeypatch):
    source = tmp_path / "scan.pdf"
    source.write_bytes(b"%PDF-1.4\n")

    monkeypatch.setattr(document_intake, "extract_local_text", lambda path: "本地OCR原文")

    result = document_intake.process_file(
        source,
        mode="local",
        out_dir=tmp_path / "out",
    )

    assert result.raw_markdown.read_text(encoding="utf-8").endswith("本地OCR原文\n")
    assert result.metadata_json.exists()
    assert result.structured_markdown is None


def test_hybrid_mode_writes_raw_and_structured_outputs(tmp_path, monkeypatch):
    source = tmp_path / "teacher.png"
    source.write_bytes(b"image")

    monkeypatch.setattr(document_intake, "extract_local_text", lambda path: "截图原文")
    monkeypatch.setattr(
        document_intake,
        "run_gemini_document_understanding",
        lambda path, **kwargs: "[事实] 结构化结果",
    )

    result = document_intake.process_file(
        source,
        mode="hybrid",
        out_dir=tmp_path / "out",
        model="gemini-test",
    )

    assert result.raw_markdown.read_text(encoding="utf-8").endswith("截图原文\n")
    assert "[事实] 结构化结果" in result.structured_markdown.read_text(encoding="utf-8")
    assert result.metadata_json.exists()


def test_process_inputs_can_run_with_workers(tmp_path, monkeypatch):
    for name in ["a.pdf", "b.png", "c.jpg"]:
        (tmp_path / name).write_bytes(b"fixture")

    seen = []

    def fake_process_file(path, mode, out_dir, prompt=None, model=None, force=False, keep_remote_file=False):
        seen.append(path.name)
        return document_intake.ProcessResult(
            source=path,
            mode=mode,
            raw_markdown=out_dir / f"{path.stem}.raw.md",
            structured_markdown=None,
            metadata_json=out_dir / f"{path.stem}.metadata.json",
        )

    monkeypatch.setattr(document_intake, "process_file", fake_process_file)

    results = document_intake.process_inputs(
        tmp_path,
        mode="local",
        out_dir=tmp_path / "out",
        workers=2,
    )

    assert sorted(seen) == ["a.pdf", "b.png", "c.jpg"]
    assert sorted(result.source.name for result in results) == ["a.pdf", "b.png", "c.jpg"]


def test_process_file_skips_completed_hybrid_output(tmp_path, monkeypatch):
    source = tmp_path / "done.pdf"
    source.write_bytes(b"%PDF-1.4\n")
    out_dir = tmp_path / "out"
    raw, structured, metadata, _ = document_intake.output_paths(source, "hybrid", out_dir)
    doc_dir = raw.parent
    doc_dir.mkdir(parents=True)
    raw.write_text("raw", encoding="utf-8")
    structured.write_text("[事实] 这是已通过质量闸门的结构化内容，长度足够且不存在异常重复，可以安全复用缓存结果。", encoding="utf-8")
    metadata.write_text(
        document_intake.metadata_for(source, "hybrid", raw, structured, document_intake.DEFAULT_MODEL, None),
        encoding="utf-8",
    )

    def fail_if_called(path):
        raise AssertionError("completed files should be skipped")

    monkeypatch.setattr(document_intake, "extract_local_text", fail_if_called)

    result = document_intake.process_file(source, mode="hybrid", out_dir=out_dir)

    assert result.raw_markdown == raw
    assert result.structured_markdown == structured
    assert result.metadata_json == metadata


def test_completed_result_rejects_modified_structured_cache(tmp_path):
    source = tmp_path / "done.pdf"
    source.write_bytes(b"%PDF-1.4\n")
    out_dir = tmp_path / "out"
    raw, structured, metadata, _ = document_intake.output_paths(source, "hybrid", out_dir)
    raw.parent.mkdir(parents=True)
    raw.write_text("raw", encoding="utf-8")
    structured.write_text("[事实] 这是原始有效的结构化内容，长度足够用于校验缓存文件哈希和质量规则版本。", encoding="utf-8")
    metadata.write_text(
        document_intake.metadata_for(source, "hybrid", raw, structured, document_intake.DEFAULT_MODEL, None),
        encoding="utf-8",
    )
    structured.write_text("tampered", encoding="utf-8")

    assert document_intake.completed_result(source, "hybrid", out_dir) is None


def test_completed_output_is_invalidated_when_model_changes(tmp_path, monkeypatch):
    source = tmp_path / "done.pdf"
    source.write_bytes(b"%PDF-1.4\n")
    out_dir = tmp_path / "out"
    raw, structured, metadata, _ = document_intake.output_paths(source, "hybrid", out_dir)
    raw.parent.mkdir(parents=True)
    raw.write_text("raw", encoding="utf-8")
    structured.write_text("old structured", encoding="utf-8")
    metadata.write_text(
        document_intake.metadata_for(source, "hybrid", raw, structured, "old-model", None),
        encoding="utf-8",
    )

    monkeypatch.setattr(document_intake, "extract_local_text", lambda path: "new raw")
    monkeypatch.setattr(
        document_intake,
        "run_gemini_document_understanding",
        lambda path, **kwargs: "new structured",
    )

    result = document_intake.process_file(source, mode="hybrid", out_dir=out_dir, model="new-model")

    assert result.structured_markdown.read_text(encoding="utf-8").endswith("new structured\n")


def test_completed_output_is_invalidated_when_content_hash_changes(tmp_path, monkeypatch):
    source = tmp_path / "done.pdf"
    source.write_bytes(b"aaaa")
    out_dir = tmp_path / "out"
    raw, structured, metadata, _ = document_intake.output_paths(source, "hybrid", out_dir)
    raw.parent.mkdir(parents=True)
    raw.write_text("raw", encoding="utf-8")
    structured.write_text("old structured", encoding="utf-8")
    metadata_text = document_intake.metadata_for(source, "hybrid", raw, structured, document_intake.DEFAULT_MODEL, None)
    metadata.write_text(metadata_text, encoding="utf-8")
    original_stat = source.stat()
    source.write_bytes(b"bbbb")
    os.utime(source, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))

    monkeypatch.setattr(document_intake, "extract_local_text", lambda path: "new raw")
    monkeypatch.setattr(
        document_intake,
        "run_gemini_document_understanding",
        lambda path, **kwargs: "new structured",
    )

    result = document_intake.process_file(source, mode="hybrid", out_dir=out_dir)

    assert result.structured_markdown.read_text(encoding="utf-8").endswith("new structured\n")


def test_same_stem_in_nested_directories_has_distinct_outputs(tmp_path):
    first = tmp_path / "a" / "report.pdf"
    second = tmp_path / "b" / "report.pdf"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_bytes(b"%PDF-1.4\n")
    second.write_bytes(b"%PDF-1.4\n")

    first_paths = document_intake.output_paths(first, "local", tmp_path / "out")
    second_paths = document_intake.output_paths(second, "local", tmp_path / "out")

    assert first_paths[0].parent != second_paths[0].parent


def test_output_paths_are_separated_by_mode(tmp_path):
    source = tmp_path / "report.pdf"
    source.write_bytes(b"%PDF-1.4\n")

    local_paths = document_intake.output_paths(source, "local", tmp_path / "out")
    hybrid_paths = document_intake.output_paths(source, "hybrid", tmp_path / "out")

    assert local_paths[0].parent != hybrid_paths[0].parent


def test_default_output_dir_is_repo_relative():
    expected = Path(__file__).resolve().parents[2] / "tmp" / "document_intake"

    assert document_intake.default_output_dir().parent == expected


def test_process_inputs_raises_when_any_file_fails_by_default(tmp_path, monkeypatch):
    for name in ["ok.pdf", "bad.png"]:
        (tmp_path / name).write_bytes(b"fixture")

    def fake_process_file(path, mode, out_dir, prompt=None, model=None, force=False, keep_remote_file=False):
        if path.name == "bad.png":
            raise RuntimeError("broken image")
        return document_intake.ProcessResult(
            source=path,
            mode=mode,
            raw_markdown=out_dir / "ok.raw.md",
            structured_markdown=None,
            metadata_json=out_dir / "ok.metadata.json",
        )

    monkeypatch.setattr(document_intake, "process_file", fake_process_file)

    with pytest.raises(document_intake.PartialProcessingError) as exc:
        document_intake.process_inputs(tmp_path, mode="local", out_dir=tmp_path / "out", workers=2)

    assert len(exc.value.results) == 1
    assert len(exc.value.failures) == 1


def test_process_inputs_can_allow_partial_failures(tmp_path, monkeypatch):
    for name in ["ok.pdf", "bad.png"]:
        (tmp_path / name).write_bytes(b"fixture")

    def fake_process_file(path, mode, out_dir, prompt=None, model=None, force=False, keep_remote_file=False):
        if path.name == "bad.png":
            raise RuntimeError("broken image")
        return document_intake.ProcessResult(
            source=path,
            mode=mode,
            raw_markdown=out_dir / "ok.raw.md",
            structured_markdown=None,
            metadata_json=out_dir / "ok.metadata.json",
        )

    monkeypatch.setattr(document_intake, "process_file", fake_process_file)

    results = document_intake.process_inputs(
        tmp_path,
        mode="local",
        out_dir=tmp_path / "out",
        workers=2,
        allow_partial=True,
    )

    assert [result.source.name for result in results] == ["ok.pdf"]


def test_serialize_summary_includes_failures(tmp_path):
    result = document_intake.ProcessResult(
        source=tmp_path / "ok.pdf",
        mode="local",
        raw_markdown=tmp_path / "ok.raw.md",
        structured_markdown=None,
        metadata_json=tmp_path / "ok.metadata.json",
    )
    failure = document_intake.ProcessFailure(
        source=tmp_path / "bad.png",
        error_json=tmp_path / "bad.error.json",
        error="broken image",
    )

    payload = json.loads(document_intake.serialize_summary([result], [failure]))

    assert payload["status"] == "partial"
    assert payload["summary"] == {"succeeded": 1, "failed": 1}
    assert payload["failures"][0]["error_json"].endswith("bad.error.json")


def test_swift_error_message_is_condensed():
    stderr = """Swift/ErrorType.swift:254: Fatal error: Error raised at top level: Error Domain=com.apple.Vision Code=13 "bad image"
Stack dump:
0 swift-frontend
1 swift-frontend
"""

    assert document_intake.condense_swift_error(stderr) == 'Error Domain=com.apple.Vision Code=13 "bad image"'


def test_image_ocr_has_platform_guard(monkeypatch, tmp_path):
    image = tmp_path / "image.png"
    image.write_bytes(b"image")
    monkeypatch.setattr(document_intake.sys, "platform", "linux")

    with pytest.raises(RuntimeError, match="macOS Vision OCR requires macOS"):
        document_intake.extract_image_text(image)


def test_gemini_requests_use_header_key(monkeypatch, tmp_path):
    source = tmp_path / "report.pdf"
    source.write_bytes(b"%PDF-1.4\n")
    seen = {}

    def fake_urlopen(request, timeout=0):
        seen["full_url"] = request.full_url
        seen["headers"] = dict(request.header_items())

        class Response:
            headers = {"X-Goog-Upload-URL": "https://upload.example.test/session"}

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def read(self):
                return b"{}"

        return Response()

    monkeypatch.setattr(document_intake.urllib.request, "urlopen", fake_urlopen)

    document_intake.start_gemini_upload("secret-key", source, "application/pdf")

    assert "secret-key" not in seen["full_url"]
    assert seen["headers"]["X-goog-api-key"] == "secret-key"


def test_gemini_remote_file_deleted_after_generation(monkeypatch, tmp_path):
    source = tmp_path / "report.pdf"
    source.write_bytes(b"%PDF-1.4\n")
    deleted = []

    monkeypatch.setenv("GEMINI_API_KEY", "secret")
    monkeypatch.setattr(
        document_intake,
        "upload_gemini_file",
        lambda api_key, path: ({"name": "files/abc", "uri": "gemini://abc"}, "application/pdf"),
    )
    monkeypatch.setattr(document_intake, "delete_gemini_file", lambda api_key, name: deleted.append((api_key, name)))
    expected = "[事实] 这是足够长且可用的结构化结果，用于验证远程文件在生成后会被删除，同时确认质量闸门不会误伤正常输出。"
    monkeypatch.setattr(document_intake, "request_json", lambda request, timeout: {"candidates": [{"content": {"parts": [{"text": expected}]}}]})

    assert document_intake.run_gemini_document_understanding(source) == expected
    assert deleted == [("secret", "files/abc")]


def test_gemini_image_output_rejects_abnormal_length(monkeypatch, tmp_path):
    source = tmp_path / "screenshot.png"
    source.write_bytes(b"image")
    deleted = []

    monkeypatch.setenv("GEMINI_API_KEY", "secret")
    monkeypatch.setattr(
        document_intake,
        "upload_gemini_file",
        lambda api_key, path: ({"name": "files/abc", "uri": "gemini://abc"}, "image/png"),
    )
    monkeypatch.setattr(document_intake, "delete_gemini_file", lambda api_key, name: deleted.append((api_key, name)))
    monkeypatch.setattr(
        document_intake,
        "request_json",
        lambda request, timeout: {"candidates": [{"content": {"parts": [{"text": "不" * 20001}]}}]},
    )

    with pytest.raises(document_intake.GeminiOutputQualityError, match="too long"):
        document_intake.run_gemini_document_understanding(source)
    assert deleted == [("secret", "files/abc")]


def test_gemini_pdf_allows_longer_structured_output(monkeypatch, tmp_path):
    source = tmp_path / "report.pdf"
    source.write_bytes(b"%PDF-1.4\n")
    text = "[事实] " + ("有效内容" * 6000)

    monkeypatch.setenv("GEMINI_API_KEY", "secret")
    monkeypatch.setattr(
        document_intake,
        "upload_gemini_file",
        lambda api_key, path: ({"name": "files/abc", "uri": "gemini://abc"}, "application/pdf"),
    )
    monkeypatch.setattr(document_intake, "delete_gemini_file", lambda api_key, name: None)
    monkeypatch.setattr(
        document_intake,
        "request_json",
        lambda request, timeout: {"candidates": [{"content": {"parts": [{"text": text}]}}]},
    )

    assert document_intake.run_gemini_document_understanding(source) == text


@pytest.mark.parametrize("fail_at", ["generate", "wait", "delete", "both"])
def test_document_quota_switch_keeps_files_separate(monkeypatch, tmp_path, fail_at, capsys):
    import io
    from urllib.error import HTTPError

    monkeypatch.setenv("GEMINI_API_KEY", "first")
    monkeypatch.setenv("GEMINI_API_KEY_BACK", "second")
    source = tmp_path / "sample.pdf"
    source.write_bytes(b"pdf")
    uploads, deleted = [], []
    expected = "[事实] " + "这是一段正常的结构化内容。" * 6

    def start(key, path, mime):
        uploads.append(key)
        return key

    def open_request(request, timeout):
        key = request.get_header("X-goog-api-key")
        stage = {"DELETE": "delete", "GET": "wait", "POST": "generate"}[request.get_method()]
        if stage == "delete":
            deleted.append(key)
        if stage == "generate":
            assert json.loads(request.data)["contents"][0]["parts"][1]["file_data"]["file_uri"] == key
        else:
            assert request.full_url.endswith("files/" + key)
        if key == "first" and (stage == fail_at or fail_at == "both"):
            raise HTTPError("url", 402, "quota", {}, io.BytesIO())
        return io.BytesIO(json.dumps({"candidates": [{"content": {"parts": [{"text": expected}]}}]}).encode())

    monkeypatch.setattr(document_intake, "start_gemini_upload", start)
    monkeypatch.setattr(document_intake, "finish_gemini_upload", lambda key, path: {
        "name": "files/" + key, "uri": key, "state": "PROCESSING" if fail_at == "wait" and key == "first" else "ACTIVE"})
    monkeypatch.setattr(document_intake.time, "sleep", lambda n: None)
    monkeypatch.setattr(document_intake.urllib.request, "urlopen", open_request)
    if fail_at == "delete":
        with pytest.raises(HTTPError):
            document_intake.run_gemini_document_understanding(source)
        assert uploads == deleted == ["first"]
    else:
        assert document_intake.run_gemini_document_understanding(source) == expected
        assert uploads == deleted == ["first", "second"]
    if fail_at == "both":
        warning = capsys.readouterr().err
        assert "清理失败" in warning and "first" not in warning


@pytest.mark.parametrize("override", [None, "gemini-2.5-flash", "custom-model"])
def test_backup_document_model_and_cache(monkeypatch, tmp_path, override):
    source = tmp_path / "test.png"
    source.write_bytes(b"image")
    out = tmp_path / "out"
    args = ["--input", str(source)] + (["--model", override] if override else [])
    requested = document_intake.build_parser().parse_args(args).model
    monkeypatch.setenv("GEMINI_API_KEY", "first")
    monkeypatch.setenv("GEMINI_API_KEY_BACK", "second")
    monkeypatch.setattr(document_intake, "upload_gemini_file", lambda key, path: ({"uri": key}, "image/png"))
    calls = []

    def generate(request, timeout):
        config = json.loads(request.data)["generationConfig"]
        calls.append((request.full_url.split("/")[-1], config))
        if len(calls) == 1:
            raise document_intake.GeminiQuotaError("quota")
        return {"candidates": [{"content": {"parts": [{"text": "[事实] " + "这里是有效的图表内容。" * 8}]}}]}

    monkeypatch.setattr(document_intake, "request_json", generate)
    result = document_intake.process_file(source, "gemini", out, model=requested)
    first, second = calls
    assert first == second
    selected = override or "gemini-4-neon"
    assert second[0] == selected + ":generateContent"
    meta = json.loads(result.metadata_json.read_text())
    assert meta["model"] == selected
    assert f"- model: {selected}" in result.structured_markdown.read_text()
    assert document_intake.completed_result(source, "gemini", out, model=requested)
    if override:
        assert first[1]["temperature"] == 0 and "thinkingConfig" not in first[1]
        assert not document_intake.completed_result(source, "gemini", out)
    else:
        assert meta["backup_default"] is True
        assert second[1]["thinkingConfig"] == {"thinkingLevel": "HIGH"}
        assert "temperature" not in second[1]
        assert meta["thinking_level"] == "HIGH"
        assert not document_intake.completed_result(source, "gemini", out, model="gemini-2.5-flash")
        meta["thinking_level"] = "LOW"
        result.metadata_json.write_text(json.dumps(meta))
        assert not document_intake.completed_result(source, "gemini", out)


def test_document_auto_fallback_to_openai_when_gemini_keys_exhausted(monkeypatch, tmp_path):
    source = tmp_path / "chart.png"
    source.write_bytes(b"\x89PNG\r\n")
    out = tmp_path / "out"
    monkeypatch.setenv("GEMINI_API_KEY", "gem-primary")
    monkeypatch.setenv("GEMINI_API_KEY_BACK", "gem-backup")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-secret")

    gem_calls, openai_calls = [], []

    def fail_gemini(api_key, *args, **kwargs):
        gem_calls.append(api_key)
        raise document_intake.GeminiQuotaError("quota_exhausted (HTTP 429)")

    def ok_openai(api_key, path, **kwargs):
        openai_calls.append((api_key, path.name, kwargs["model"]))
        return "[事实] " + "这是由 OpenAI 兜底生成的完整有效结构化文档内容。" * 4

    monkeypatch.setattr(document_intake, "_understand_document", fail_gemini)
    monkeypatch.setattr(document_intake, "openai_understand_document", ok_openai)

    result = document_intake.process_file(source, "gemini", out)
    assert gem_calls == ["gem-primary", "gem-backup"]
    assert openai_calls == [("sk-openai-secret", "chart.png", "gpt-6.3-astra")]

    meta = json.loads(result.metadata_json.read_text(encoding="utf-8"))
    assert meta["provider"] == "openai"
    assert meta["model"] == "gpt-6.3-astra"
    assert meta["fallback_from"] == "gemini"
    assert "thinking_level" not in meta
    assert "backup_default" not in meta
    assert "sk-openai-secret" not in result.metadata_json.read_text(encoding="utf-8")
    assert "sk-openai-secret" not in result.structured_markdown.read_text(encoding="utf-8")

    # auto 与 openai 模式均可复用缓存，但仅 gemini 模式与更换 openai 模型不复用
    assert document_intake.completed_result(source, "gemini", out, provider="auto") is not None
    assert document_intake.completed_result(source, "gemini", out, provider="openai") is not None
    assert document_intake.completed_result(source, "gemini", out, provider="gemini") is None
    assert document_intake.completed_result(source, "gemini", out, provider="auto", openai_model="gpt-5.4") is None


def test_document_provider_gemini_blocks_openai_fallback(monkeypatch, tmp_path):
    source = tmp_path / "doc.pdf"
    source.write_bytes(b"%PDF-1.4\n")
    monkeypatch.setenv("GEMINI_API_KEY", "gem-primary")
    monkeypatch.delenv("GEMINI_API_KEY_BACK", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-secret")
    monkeypatch.setattr(
        document_intake,
        "_understand_document",
        lambda *args, **kwargs: (_ for _ in ()).throw(document_intake.GeminiQuotaError("quota")),
    )
    monkeypatch.setattr(
        document_intake,
        "openai_understand_document",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("should not call openai")),
    )
    with pytest.raises(document_intake.GeminiQuotaError):
        document_intake.process_file(source, "gemini", tmp_path / "out", provider="gemini")


def test_document_provider_openai_direct_and_quality_gate(monkeypatch, tmp_path):
    source = tmp_path / "note.png"
    source.write_bytes(b"png")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-direct")

    monkeypatch.setattr(document_intake, "openai_understand_document", lambda *args, **kwargs: "太短")
    with pytest.raises(document_intake.GeminiOutputQualityError, match="too short"):
        document_intake.process_file(source, "gemini", tmp_path / "out", provider="openai")

    valid_text = "[事实] " + "这是 OpenAI 直连生成的有效结构化图表解析结果。" * 4
    monkeypatch.setattr(document_intake, "openai_understand_document", lambda *args, **kwargs: valid_text)
    result = document_intake.process_file(
        source,
        "gemini",
        tmp_path / "out",
        provider="openai",
        openai_model="gpt-5.4",
    )
    meta = json.loads(result.metadata_json.read_text(encoding="utf-8"))
    assert meta["provider"] == "openai"
    assert meta["model"] == "gpt-5.4"
    assert "fallback_from" not in meta
    assert document_intake.completed_result(source, "gemini", tmp_path / "out", provider="auto") is None
    assert document_intake.completed_result(
        source,
        "gemini",
        tmp_path / "out",
        provider="openai",
        openai_model="gpt-5.4",
    ) is not None


def test_document_auto_blank_gemini_key_fallback_hybrid_retry_and_cache_normalization(monkeypatch, tmp_path):
    source = tmp_path / "scan.png"
    source.write_bytes(b"\x89PNG\r\n")
    out = tmp_path / "out"
    monkeypatch.setenv("GEMINI_API_KEY", "   ")
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-key")
    monkeypatch.setattr(document_intake.time, "sleep", lambda n: None)
    monkeypatch.setattr(document_intake, "extract_local_text", lambda p: "本地辅助文字")

    valid_text = "[事实] " + "这是 OpenAI 重试后成功返回的混合模式结构化解析结果。" * 4
    calls = []

    def flaky_openai(api_key, path, **kwargs):
        calls.append((kwargs["raw_text"], kwargs["model"]))
        if len(calls) == 1:
            raise document_intake.OpenAIMediaError("code 429", retryable=True)
        return valid_text

    monkeypatch.setattr(document_intake, "openai_understand_document", flaky_openai)

    result = document_intake.process_file(source, "hybrid", out, openai_model="   ")
    assert len(calls) == 2
    assert calls[0] == ("本地辅助文字", "gpt-6.3-astra")
    meta = json.loads(result.metadata_json.read_text(encoding="utf-8"))
    assert meta["requested_model"] == document_intake.DEFAULT_MODEL
    # None 与显式 DEFAULT_MODEL 缓存互通，换其他 Gemini 模型则失效
    assert document_intake.completed_result(source, "hybrid", out, model=document_intake.DEFAULT_MODEL) is not None
    assert document_intake.completed_result(source, "hybrid", out, model="gemini-2.5-flash") is None


def test_document_auto_does_not_fallback_on_non_quota_gemini_error(monkeypatch, tmp_path):
    source = tmp_path / "doc.pdf"
    source.write_bytes(b"%PDF-1.4\n")
    monkeypatch.setenv("GEMINI_API_KEY", "gem-key")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-key")
    monkeypatch.setattr(
        document_intake,
        "_understand_document",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("upstream 500")),
    )
    monkeypatch.setattr(
        document_intake,
        "openai_understand_document",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not fallback on non-quota error")),
    )
    with pytest.raises(RuntimeError, match="upstream 500"):
        document_intake.process_file(source, "gemini", tmp_path / "out")
