import hashlib
import json
import subprocess
import sys
from argparse import Namespace
from pathlib import Path

import pytest

from scripts.tools import baidu_course_manuscript as job


@pytest.fixture
def args(tmp_path):
    source = tmp_path / "capture.txt"
    text = "First paragraph.\n\nSecond paragraph.\n"
    source.write_text(text, encoding="utf-8")
    count, fingerprint = job.visible_text_identity(text)
    return Namespace(archive_root=tmp_path / "archive", source_text=source,
                     source_path=f"{job.REMOTE_FOLDER}/course.mp4", file_id="17",
                     server_ctime=1796970337, server_mtime=None, source_size=420,
                     duration_seconds=40, panel_characters=count,
                     panel_fingerprint=fingerprint, input_by="test")


@pytest.mark.parametrize("folder", [
    job.REMOTE_FOLDER, "/财经/2023.8.12鞠磊线下课", "/财经/2023.4.8鞠磊线下课", "/财经/2024.3.23鞠磊线下课",
])
def test_exact_copy_and_retry(args, folder):
    args.source_path = f"{folder}/course.mp4"
    assert job.inspect_existing(args)["status"] == "missing"
    result = job.archive(args)
    package = job.package_path(args.archive_root, args.source_path, args.file_id, args.server_ctime)
    assert package.parent.name == "2026-12-11"
    assert set(p.name for p in package.iterdir()) == {job.MANUSCRIPT, job.RECEIPT}
    assert (package / job.MANUSCRIPT).read_bytes() == args.source_text.read_bytes()
    receipt = job.verify(package)
    assert result["status"] == "archived" and receipt["status"] == "ready"
    assert receipt["capture"]["timestamp_lines"] == 0
    assert receipt["source"]["path"] == args.source_path
    args.source_path = f"{folder}/renamed.mp4"
    assert job.inspect_existing(args)["status"] == "verified"
    assert job.archive(args)["status"] == "unchanged"
    assert job.verify(package) == receipt


def test_truncated_or_changed_text_is_not_published(args):
    args.source_text.write_text("Truncated.", encoding="utf-8")
    with pytest.raises(ValueError, match="does not match"):
        job.archive(args)
    assert not args.archive_root.exists()
    args.panel_characters, args.panel_fingerprint = job.visible_text_identity("Truncated.")
    job.archive(args)
    args.source_text.write_text("Different full text.", encoding="utf-8")
    args.panel_characters, args.panel_fingerprint = job.visible_text_identity("Different full text.")
    with pytest.raises(ValueError, match="already exists"):
        job.archive(args)


@pytest.mark.parametrize("folder", [
    "/other", "/财经", "/财经/2023.8.12鞠磊线下课副本", "/财经/2023.8.12鞠磊线下课/子目录",
    "/财经/2023.4.8鞠磊线下课副本", "/财经/2023.4.8鞠磊线下课/子目录",
    "/财经/2024.3.23鞠磊线下课副本", "/财经/2024.3.23鞠磊线下课/子目录",
])
def test_rejects_other_remote_directories(args, folder):
    args.source_path = f"{folder}/course.mp4"
    with pytest.raises(ValueError, match="authorized Netdisk folder"):
        job.archive(args)
    assert not args.archive_root.exists()


def test_readback_detects_tampering(args):
    job.archive(args)
    package = job.package_path(args.archive_root, args.source_path, args.file_id, args.server_ctime)
    (package / job.MANUSCRIPT).write_text("Changed", encoding="utf-8")
    with pytest.raises(ValueError, match="no longer matches"):
        job.inspect_existing(args)


@pytest.mark.parametrize("key", ["server_ctime", "source_size", "duration_seconds"])
def test_same_day_different_version_fails(args, key):
    job.archive(args)
    setattr(args, key, getattr(args, key) + 1)
    with pytest.raises(ValueError, match="source version"):
        job.archive(args)
    if key == "server_ctime":
        with pytest.raises(ValueError, match="source version"):
            job.inspect_existing(args)


def test_renamed_capture_race(tmp_path, args):
    from concurrent.futures import ThreadPoolExecutor
    from copy import copy
    other = copy(args)
    other.source_path = f"{job.REMOTE_FOLDER}/renamed.mp4"
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(job.archive, [args, other]))
    assert sorted(r["status"] for r in results) == ["archived", "unchanged"]
    assert len(list(args.archive_root.glob("*/*__17"))) == 1


def verify_cli(args, *options, error=None):
    cmd = [sys.executable, "-B", job.__file__, "verify", "--archive-root", str(args.archive_root),
           "--source-path", args.source_path, "--file-id", args.file_id,
           "--server-ctime", str(args.server_ctime), *options]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    if error:
        assert proc.returncode == 2 and error in proc.stderr and not proc.stdout, proc
        return
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_panel_matches_javascript_whitespace_and_code_points():
    # 期望值由说明中的 JS 独立计算。JS 排除 BOM，但保留 U+0085 和 U+001E。
    assert job.visible_text_identity("\ufeff00:01 课程 🧪\r\n第二段\r\n") == (11, 145102792)
    assert job.visible_text_identity("甲\u0085\u001e\ufeff\u3000乙") == (4, 963425161)


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_bom_retry_preserves_first_capture_and_detects_raw_change(args, encoding):
    text = "00:01 课程 🧪\r\n第二段\r\n"
    raw = text.encode(encoding)
    args.source_text.write_bytes(raw)
    args.panel_characters, args.panel_fingerprint = 11, 145102792
    result = job.archive(args)
    manuscript, receipt = Path(result["manuscript"]), Path(result["receipt"])
    before = receipt.read_bytes()
    capture = json.loads(before)["capture"]
    assert capture["characters"] == len(text) and capture["timestamp_lines"] == 1
    assert capture["sha256"] == hashlib.sha256(raw).hexdigest() and capture["bytes"] == len(raw)
    other = text.encode("utf-8" if encoding == "utf-8-sig" else "utf-8-sig")
    args.source_text.write_bytes(other)
    assert job.archive(args)["status"] == "unchanged"
    assert manuscript.read_bytes() == raw and receipt.read_bytes() == before
    manuscript.write_bytes(other)
    with pytest.raises(ValueError, match="no longer matches"):
        job.verify(manuscript.parent)


def test_bom_and_whitespace_only_not_archived(args):
    args.source_text.write_bytes(" \r\n\ufeff\t".encode("utf-8-sig"))
    args.panel_characters, args.panel_fingerprint = 0, 2166136261
    with pytest.raises(ValueError, match="empty"):
        job.archive(args)
    assert not args.archive_root.exists()


def test_legacy_bom_receipt_verified_without_rewrite(args):
    args.source_text.write_bytes("甲乙".encode("utf-8-sig"))
    args.panel_characters, args.panel_fingerprint = 2, 4012102244
    receipt = Path(job.archive(args)["receipt"])
    record = json.loads(receipt.read_bytes())
    # 旧 v1 按包含 BOM 的正文计数和计算指纹。
    record["capture"].update(characters=3, matched_panel_identity=[3, 216019863])
    receipt.write_text(json.dumps(record), encoding="utf-8")
    before = receipt.read_bytes()
    assert job.verify(receipt.parent) == record
    assert verify_cli(args, "--panel-characters", "2", "--panel-fingerprint", "4012102244")["status"] == "verified"
    assert receipt.read_bytes() == before


def test_verify_cli_old_invocation_and_fresh_metadata(args):
    assert verify_cli(args)["status"] == "missing"
    args.server_mtime = args.server_ctime + 9
    job.archive(args)
    args.source_path = f"{job.REMOTE_FOLDER}/renamed.mp4"
    old = verify_cli(args)
    assert old["status"] == "verified" and old["remote_checks"] == []
    checked = verify_cli(args, "--server-mtime", str(args.server_mtime), "--source-size", "420",
                         "--duration-seconds", "40")
    assert checked["status"] == "verified"
    assert set(checked["remote_checks"]) == {"server_mtime", "source_size", "duration_seconds"}


@pytest.mark.parametrize("key", ["server_mtime", "source_size", "duration_seconds"])
def test_remote_metadata_change_refuses_verify_and_rearchive(args, key):
    args.server_mtime = args.server_ctime + 9
    result = job.archive(args)
    files = [Path(result[k]) for k in ("manuscript", "receipt")]
    before = [f.read_bytes() for f in files]
    setattr(args, key, getattr(args, key) + 1)
    verify_cli(args, "--" + key.replace("_", "-"), str(getattr(args, key)), error=key)
    with pytest.raises(ValueError, match="source version"):
        job.archive(args)
    assert [f.read_bytes() for f in files] == before


def test_verify_missing_old_mtime_cannot_prove_remote_version(args):
    job.archive(args)
    assert verify_cli(args, "--source-size", "420")["status"] == "verified"
    verify_cli(args, "--server-mtime", str(args.server_ctime), error="server_mtime")


def test_same_metadata_updated_manuscript_is_detected(args):
    args.source_text.write_bytes("甲乙".encode())
    args.panel_characters, args.panel_fingerprint = 2, 4012102244
    result = job.archive(args)
    matched = verify_cli(args, "--panel-characters", "2", "--panel-fingerprint", "4012102244",
                         "--source-text", str(args.source_text))
    assert set(matched["remote_checks"]) == {"panel_identity", "source_text"}
    verify_cli(args, "--panel-characters", "2", "--panel-fingerprint", "790902564", error="panel")
    args.source_text.write_bytes("甲丙".encode("utf-8-sig"))
    verify_cli(args, "--source-text", str(args.source_text), error="source_text")
    assert Path(result["manuscript"]).read_bytes() == "甲乙".encode()


def test_fresh_copy_still_compares_whitespace_even_if_panel_matches(args):
    archived = job.archive(args)
    original = args.source_text.read_bytes()
    args.source_text.write_bytes(original.replace(b"\n", b"\r\n"))
    panel = ("--panel-characters", str(args.panel_characters), "--panel-fingerprint", str(args.panel_fingerprint))
    assert verify_cli(args, *panel)["remote_checks"] == ["panel_identity"]
    verify_cli(args, *panel, "--source-text", str(args.source_text), error="source_text")
    with pytest.raises(ValueError, match="already exists"):
        job.archive(args)
    assert Path(archived["manuscript"]).read_bytes() == original


@pytest.mark.parametrize("flag,value", [
    ("--server-mtime", "0"), ("--source-size", "0"), ("--duration-seconds", "-1"),
    ("--panel-characters", "2"), ("--panel-fingerprint", "0"),
])
def test_invalid_remote_evidence_not_treated_as_missing(args, flag, value):
    verify_cli(args, flag, value, error=flag[2:].replace("-", "_"))
    assert not args.archive_root.exists()


@pytest.mark.parametrize("key", ["source_size", "duration_seconds"])
@pytest.mark.parametrize("value", [None, True, 1.5])
def test_archive_requires_positive_integer_metadata_before_publication(args, key, value):
    setattr(args, key, value)
    with pytest.raises(ValueError, match=key):
        job.archive(args)
    assert not args.archive_root.exists()
