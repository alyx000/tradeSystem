import json
import os
from pathlib import Path

import pytest

from tools import tradenote_prewrite_qa as qa


def test_seal_rejects_recent_source(tmp_path):
    source_dir = tmp_path / "2026-08-04"
    source_dir.mkdir()
    source = source_dir / "note.md"
    source.write_text("content", encoding="utf-8")
    os.utime(source, (1000, 1000))

    with pytest.raises(qa.QaError, match="not stable"):
        qa.seal_source(source_dir, tmp_path / "manifest.tsv", 90, now_epoch=1050)


def test_seal_and_verify_manifest(tmp_path):
    source_dir = tmp_path / "2026-08-04"
    source_dir.mkdir()
    source = source_dir / "材料.md"
    source.write_text("content", encoding="utf-8")
    os.utime(source, (1000, 1000))
    manifest = tmp_path / "manifest.tsv"

    result = qa.seal_source(source_dir, manifest, 90, now_epoch=1200)
    assert result["file_count"] == 1
    assert qa.verify_manifest(source_dir, manifest)["file_count"] == 1

    source.write_text("changed", encoding="utf-8")
    with pytest.raises(qa.QaError, match="content changed"):
        qa.verify_manifest(source_dir, manifest)


def test_seal_excludes_failed_room_only_when_explicit(tmp_path):
    source_dir = tmp_path / "2026-08-10"
    source_dir.mkdir()
    source = source_dir / "teacher.png"
    source.write_bytes(b"teacher")
    room_dir = source_dir / qa.ROOM_ARCHIVE_DIRNAME
    room_dir.mkdir()
    (room_dir / "fetch-meta.json").write_text(
        json.dumps({"status": "failed_login", "target_date": "2026-08-10"}),
        encoding="utf-8",
    )
    (room_dir / "messages.txt").write_text("抓取失败", encoding="utf-8")
    (room_dir / "fetch-audit.md").write_text("FAIL", encoding="utf-8")

    with pytest.raises(qa.QaError, match="room archive status"):
        qa.seal_source(source_dir, tmp_path / "default.tsv", 0)

    manifest = tmp_path / "excluded.tsv"
    result = qa.seal_source(source_dir, manifest, 0, exclude_room=True)

    assert result["file_count"] == 1
    assert result["excluded_room"] is True
    assert qa.parse_manifest(manifest)[0][2] == "teacher.png"

    (room_dir / "messages.txt").write_text("失败说明变化", encoding="utf-8")
    assert qa.verify_manifest(source_dir, manifest, exclude_room=True)["file_count"] == 1


def build_prewrite_fixture(tmp_path: Path, sync_watchlist: bool = False):
    source_dir = tmp_path / "2026-08-04"
    source_dir.mkdir()
    raw = source_dir / "teacher.md"
    raw.write_text("老师原文" * 100, encoding="utf-8")
    attachment = source_dir / "teacher.mp3"
    attachment.write_bytes(b"audio")
    os.utime(raw, (1000, 1000))
    os.utime(attachment, (1000, 1000))
    manifest = tmp_path / "manifest.tsv"
    qa.seal_source(source_dir, manifest, 90, now_epoch=1200)
    sync_flag = " --sync-watchlist-from-stocks" if sync_watchlist else ""
    payload = tmp_path / "payload.sh"
    payload.write_text(
        "#!/usr/bin/env bash\n"
        "# 仅为待确认 payload；未经用户针对 N1-N1 / I1-I1 明示确认，不得执行。\n"
        "python3 main.py db add-note --teacher '老师' --date '2026-08-04' --title '有效标题' "
        "--core-view '这是完整核心观点。' --source-type mixed --input-by codex_automation "
        "--tags '[\"标签\"]' --sectors '[\"板块\"]' "
        "--key-points '[\"第一条完整要点。\",\"第二条完整要点。\",\"第三条完整要点。\",\"第四条完整要点。\",\"第五条完整要点。\"]' "
        f"--raw-content-file '{raw}' --attachment '{attachment}'{sync_flag}\n"
        "python3 main.py db add-industry --sector '行业' --date '2026-08-04' --content '行业完整内容。' "
        "--info-type '数据' --source '来源' --confidence '中' --tags '[\"标签\"]' --input-by codex_automation\n",
        encoding="utf-8",
    )
    confirmation = tmp_path / "confirmation.md"
    confirmation.write_text(
        "# 确认稿\n\n## 准备写入：老师观点 N1-N1\n\n关注池：否\n\n## 准备写入：行业信息 I1-I1\n",
        encoding="utf-8",
    )
    return source_dir, manifest, payload, confirmation


def test_validate_prewrite_passes_complete_payload(tmp_path):
    args = build_prewrite_fixture(tmp_path)
    result = qa.validate_prewrite(*args)
    assert result["status"] == "passed"
    assert result["notes"][0]["key_points"] == 5
    assert result["watchlist_sync"] is False


def test_validate_prewrite_passes_explicit_zero_candidate_payload(tmp_path):
    source_dir = tmp_path / "2026-08-04"
    source_dir.mkdir()
    source = source_dir / "archive.md"
    source.write_text("无可录入业务正文", encoding="utf-8")
    os.utime(source, (1000, 1000))
    manifest = tmp_path / "manifest.tsv"
    qa.seal_source(source_dir, manifest, 90, now_epoch=1200)
    payload = tmp_path / "payload.sh"
    payload.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "cd /Users/alyx/tradeSystem/scripts\n"
        f"{qa.ZERO_CANDIDATE_MARKER}\n",
        encoding="utf-8",
    )
    confirmation = tmp_path / "confirmation.md"
    confirmation.write_text(
        "# 确认稿\n\n老师观点草稿数：0\n\n行业信息草稿数：0\n\n关注池：否\n",
        encoding="utf-8",
    )

    result = qa.validate_prewrite(source_dir, manifest, payload, confirmation)

    assert result["status"] == "passed"
    assert result["zero_candidate"] is True
    assert result["notes"] == []
    assert result["industries"] == []


def test_validate_prewrite_rejects_unmarked_zero_candidate_payload(tmp_path):
    source_dir = tmp_path / "2026-08-04"
    source_dir.mkdir()
    source = source_dir / "archive.md"
    source.write_text("无可录入业务正文", encoding="utf-8")
    os.utime(source, (1000, 1000))
    manifest = tmp_path / "manifest.tsv"
    qa.seal_source(source_dir, manifest, 90, now_epoch=1200)
    payload = tmp_path / "payload.sh"
    payload.write_text("#!/usr/bin/env bash\nset -euo pipefail\n", encoding="utf-8")
    confirmation = tmp_path / "confirmation.md"
    confirmation.write_text(
        "老师观点草稿数：0\n行业信息草稿数：0\n关注池：否\n",
        encoding="utf-8",
    )

    with pytest.raises(qa.QaError, match="explicit marker exactly once"):
        qa.validate_prewrite(source_dir, manifest, payload, confirmation)


@pytest.mark.parametrize(
    "payload_text",
    [
        "#!/usr/bin/env -S bash -c 'echo unsafe'\n# zero-candidate: no db commands\n",
        "#!/usr/bin/env bash\n# zero-candidate: no db commands extra\n",
        "#!/usr/bin/env bash\n# zero-candidate: no db commands\n# zero-candidate: no db commands\n",
    ],
)
def test_validate_prewrite_rejects_unsafe_zero_candidate_markers(tmp_path, payload_text):
    source_dir = tmp_path / "2026-08-04"
    source_dir.mkdir()
    source = source_dir / "archive.md"
    source.write_text("无可录入业务正文", encoding="utf-8")
    os.utime(source, (1000, 1000))
    manifest = tmp_path / "manifest.tsv"
    qa.seal_source(source_dir, manifest, 90, now_epoch=1200)
    payload = tmp_path / "payload.sh"
    payload.write_text(payload_text, encoding="utf-8")
    confirmation = tmp_path / "confirmation.md"
    confirmation.write_text("老师观点草稿数：0\n行业信息草稿数：0\n关注池：否\n", encoding="utf-8")

    with pytest.raises(qa.QaError):
        qa.validate_prewrite(source_dir, manifest, payload, confirmation)


@pytest.mark.parametrize(
    "confirmation_text",
    [
        "老师观点草稿数：0\n老师观点草稿数：2\n行业信息草稿数：0\n关注池：否\n",
        "老师观点草稿数：0\n老师观点草稿数：2（修正）\n行业信息草稿数：0\n关注池：否\n",
        "老师观点草稿数：01\n行业信息草稿数：0\n关注池：否\n",
        "老师观点草稿数：0\n关注池：否\n",
        "老师观点草稿数：0\n行业信息草稿数：0\n关注池：是\n",
        "老师观点草稿数：0\n行业信息草稿数：0\n关注池：否\n关注池：是\n",
    ],
)
def test_validate_prewrite_rejects_ambiguous_zero_candidate_confirmation(tmp_path, confirmation_text):
    source_dir = tmp_path / "2026-08-04"
    source_dir.mkdir()
    source = source_dir / "archive.md"
    source.write_text("无可录入业务正文", encoding="utf-8")
    os.utime(source, (1000, 1000))
    manifest = tmp_path / "manifest.tsv"
    qa.seal_source(source_dir, manifest, 90, now_epoch=1200)
    payload = tmp_path / "payload.sh"
    payload.write_text("#!/usr/bin/env bash\n# zero-candidate: no db commands\n", encoding="utf-8")
    confirmation = tmp_path / "confirmation.md"
    confirmation.write_text(confirmation_text, encoding="utf-8")

    with pytest.raises(qa.QaError):
        qa.validate_prewrite(source_dir, manifest, payload, confirmation)


def test_validate_prewrite_rejects_zero_candidate_marker_with_db_commands(tmp_path):
    source, manifest, payload, confirmation = build_prewrite_fixture(tmp_path)
    payload.write_text(
        payload.read_text(encoding="utf-8") + f"{qa.ZERO_CANDIDATE_MARKER}\n",
        encoding="utf-8",
    )

    with pytest.raises(qa.QaError, match="must not appear"):
        qa.validate_prewrite(source, manifest, payload, confirmation)


def test_validate_prewrite_blocks_watchlist_sync(tmp_path):
    args = build_prewrite_fixture(tmp_path, sync_watchlist=True)
    with pytest.raises(qa.QaError, match="must not sync watchlist"):
        qa.validate_prewrite(*args)


def test_reject_duplicate_attachment_flags():
    command = ["cmd", "--attachment", "/a.pdf", "--attachment", "/b.png"]
    with pytest.raises(qa.QaError, match="duplicate"):
        qa.reject_duplicate_options(command, "N1")


def test_validate_rejects_action_word_only_in_title(tmp_path):
    source, manifest, payload, confirmation = build_prewrite_fixture(tmp_path)
    payload.write_text(
        "python3 main.py db unknown --title add-note --date 2026-08-04\n",
        encoding="utf-8",
    )
    with pytest.raises(qa.QaError, match="unsupported"):
        qa.validate_prewrite(source, manifest, payload, confirmation)


def test_payload_parser_rejects_extra_shell_line(tmp_path):
    payload = tmp_path / "payload.sh"
    payload.write_text("set -euo pipefail\necho unsafe\n", encoding="utf-8")
    with pytest.raises(qa.QaError, match="non-allowlisted"):
        qa.payload_commands(payload)


def test_payload_parser_rejects_shell_control_suffix(tmp_path):
    payload = tmp_path / "payload.sh"
    payload.write_text(
        "python3 main.py db add-industry --sector x --date 2026-08-04; echo unsafe\n",
        encoding="utf-8",
    )
    with pytest.raises(qa.QaError, match="shell control"):
        qa.payload_commands(payload)


def test_validate_rejects_duplicate_date_option(tmp_path):
    source, manifest, payload, confirmation = build_prewrite_fixture(tmp_path)
    text = payload.read_text(encoding="utf-8").replace(
        "--date '2026-08-04' --title",
        "--date '2026-08-04' --date '2026-08-03' --title",
        1,
    )
    payload.write_text(text, encoding="utf-8")
    with pytest.raises(qa.QaError, match="duplicate"):
        qa.validate_prewrite(source, manifest, payload, confirmation)


def test_validate_rejects_attachment_outside_sealed_manifest(tmp_path):
    source, manifest, payload, confirmation = build_prewrite_fixture(tmp_path)
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(b"%PDF")
    text = payload.read_text(encoding="utf-8").replace(
        str(source / "teacher.mp3"),
        str(outside),
    )
    payload.write_text(text, encoding="utf-8")
    with pytest.raises(qa.QaError, match="outside sealed source manifest"):
        qa.validate_prewrite(source, manifest, payload, confirmation)


def test_validate_excluded_room_cannot_supply_raw_or_attachment(tmp_path):
    source, manifest, payload, confirmation = build_prewrite_fixture(tmp_path)
    room_dir = source / qa.ROOM_ARCHIVE_DIRNAME
    room_dir.mkdir()
    room_raw = room_dir / "messages.txt"
    room_raw.write_text("排除目录中的内容", encoding="utf-8")

    original = payload.read_text(encoding="utf-8")
    payload.write_text(original.replace(str(source / "teacher.md"), str(room_raw)), encoding="utf-8")
    confirmation.write_text(confirmation.read_text(encoding="utf-8") + "\n证据行：1-1\n", encoding="utf-8")
    with pytest.raises(qa.QaError, match="raw content is outside sealed source manifest"):
        qa.validate_prewrite(source, manifest, payload, confirmation, exclude_room=True)

    payload.write_text(
        original.replace(str(source / "teacher.mp3"), str(room_raw)),
        encoding="utf-8",
    )
    with pytest.raises(qa.QaError, match="attachment is outside sealed source manifest"):
        qa.validate_prewrite(source, manifest, payload, confirmation, exclude_room=True)


def test_generated_audio_raw_requires_matching_output_hash(tmp_path, monkeypatch):
    source_dir = tmp_path / "2026-08-04"
    source_dir.mkdir()
    source = source_dir / "lesson.mp3"
    source.write_bytes(b"audio")
    audio_root = tmp_path / "audio_transcripts"
    monkeypatch.setattr(qa, "AUDIO_TRANSCRIPT_ROOT", audio_root)
    raw = audio_root / source_dir.name / "lesson.gemini.md"
    raw.parent.mkdir(parents=True)
    raw.write_text("# lesson\n\n## Transcript\n\n有效转写内容。\n", encoding="utf-8")
    metadata = raw.with_name("lesson.gemini.metadata.json")
    metadata.write_text(
        json.dumps(
            {
                "source": str(source.resolve()),
                "source_sha256": qa.file_sha256(source),
                "quality_status": "passed",
                "quality_rules_version": 1,
                "output_sha256": qa.file_sha256(raw),
            }
        ),
        encoding="utf-8",
    )
    manifest_sources = {source.resolve()}

    qa.validate_generated_raw(raw.resolve(), source_dir, manifest_sources, "N1")
    raw.write_text("tampered", encoding="utf-8")
    with pytest.raises(qa.QaError, match="output hash mismatch"):
        qa.validate_generated_raw(raw.resolve(), source_dir, manifest_sources, "N1")


def test_generated_openai_audio_raw_is_validated_and_unknown_suffix_rejected(tmp_path, monkeypatch):
    source_dir = tmp_path / "2026-08-04"
    source_dir.mkdir()
    source = source_dir / "lesson.mp3"
    source.write_bytes(b"audio")
    audio_root = tmp_path / "audio_transcripts"
    monkeypatch.setattr(qa, "AUDIO_TRANSCRIPT_ROOT", audio_root)
    raw = audio_root / source_dir.name / "lesson.openai.md"
    raw.parent.mkdir(parents=True)
    raw.write_text("# lesson\n\n## Transcript\n\nOpenAI 兜底有效转写内容。\n", encoding="utf-8")
    metadata = raw.with_name("lesson.openai.metadata.json")
    metadata.write_text(
        json.dumps(
            {
                "source": str(source.resolve()),
                "source_sha256": qa.file_sha256(source),
                "provider": "openai",
                "model": "gpt-4o-transcribe",
                "quality_status": "passed",
                "quality_rules_version": 1,
                "output_sha256": qa.file_sha256(raw),
            }
        ),
        encoding="utf-8",
    )
    manifest_sources = {source.resolve()}

    qa.validate_generated_raw(raw.resolve(), source_dir, manifest_sources, "N1")
    raw.write_text("tampered", encoding="utf-8")
    with pytest.raises(qa.QaError, match="output hash mismatch"):
        qa.validate_generated_raw(raw.resolve(), source_dir, manifest_sources, "N1")

    unknown = audio_root / source_dir.name / "lesson.unknown.md"
    unknown.write_text("bad", encoding="utf-8")
    with pytest.raises(qa.QaError, match="unsupported filename suffix"):
        qa.validate_generated_raw(unknown.resolve(), source_dir, manifest_sources, "N1")

    # 校验 provider 与后缀一致性
    raw.write_text("# lesson\n\n## Transcript\n\nOpenAI 兜底有效转写内容。\n", encoding="utf-8")
    metadata.write_text(
        json.dumps(
            {
                "source": str(source.resolve()),
                "source_sha256": qa.file_sha256(source),
                "provider": "gemini",
                "quality_status": "passed",
                "quality_rules_version": 1,
                "output_sha256": qa.file_sha256(raw),
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(qa.QaError, match="provider mismatch"):
        qa.validate_generated_raw(raw.resolve(), source_dir, manifest_sources, "N1")


def test_generated_openai_document_intake_is_validated(tmp_path, monkeypatch):
    source_dir = tmp_path / "2026-08-04"
    source_dir.mkdir()
    source = source_dir / "note.png"
    source.write_bytes(b"png")
    intake_root = tmp_path / "tradenote-intake"
    monkeypatch.setattr(qa, "DOCUMENT_INTAKE_ROOT", intake_root)
    doc_dir = intake_root / source_dir.name / "gemini" / "note-abc"
    doc_dir.mkdir(parents=True)
    structured = doc_dir / "note.structured.md"
    structured.write_text("[事实] OpenAI 兜底文档理解结果。\n", encoding="utf-8")
    metadata = doc_dir / "note.metadata.json"
    metadata.write_text(
        json.dumps(
            {
                "source": str(source.resolve()),
                "source_sha256": qa.file_sha256(source),
                "mode": "gemini",
                "provider": "openai",
                "model": "gpt-6.3-astra",
                "fallback_from": "gemini",
                "structured_markdown": str(structured.resolve()),
                "structured_sha256": qa.file_sha256(structured),
                "quality_rules_version": 1,
            }
        ),
        encoding="utf-8",
    )
    manifest_sources = {source.resolve()}

    qa.validate_generated_raw(structured.resolve(), source_dir, manifest_sources, "N1")
    structured.write_text("tampered", encoding="utf-8")
    with pytest.raises(qa.QaError, match="output hash mismatch"):
        qa.validate_generated_raw(structured.resolve(), source_dir, manifest_sources, "N1")
