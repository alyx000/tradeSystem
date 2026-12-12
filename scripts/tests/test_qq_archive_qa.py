import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import wave
from pathlib import Path

import pytest

from tools import qq_archive_av as av
from tools import qq_archive_qa as qa


def stage_folders(tmp_path):
    stage, scratch = tmp_path / "staged", tmp_path / "review"
    stage.mkdir()
    scratch.mkdir()
    return stage, scratch


def wave_bytes(path):
    with wave.open(str(path), "wb") as pcm:
        pcm.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        pcm.writeframes(b"\x01\x00" * 480)
    return path.read_bytes()


def test_expected_slot_missing_temp_and_mislabeled_pcm(tmp_path):
    stage, scratch = stage_folders(tmp_path)
    for name in ("first", "temp", "zero"):
        (stage / name).mkdir()
    pcm = stage / "first" / "odd.jpg"
    original = wave_bytes(pcm)
    (stage / "temp" / "pending.pdf.part").write_bytes(b"still downloading")
    (stage / "zero" / "zero.pdf").touch()
    result = qa.inspect_batch(stage, scratch, ["first", "temp", "zero", "missing"], 0, "test")
    passed = result["items"][0]
    assert result["pending"] == 3 and result["status"] == "partial"
    assert result["source_full_coverage"] is False and result["independent_review"] is False
    assert passed["status"] == "machine_pass"
    assert passed["validation"]["format"] == "WAVE" and passed["validation"]["extension_mismatch"]
    assert passed["validation"]["pcm_frames"] == 480 and passed["validation"]["pcm_bytes"] == 960
    assert pcm.read_bytes() == original


def test_truncated_pcm_does_not_hide_good_slot(tmp_path):
    stage, scratch = stage_folders(tmp_path)
    for slot in ("broken", "valid"):
        (stage / slot).mkdir()
    bad = stage / "broken" / "a.wav"
    original = wave_bytes(bad)
    bad.write_bytes(original[:-11])
    wave_bytes(stage / "valid" / "a.wav")
    rows = qa.inspect_batch(stage, scratch, ["broken", "valid"], 0, "test")["items"]
    assert [r["status"] for r in rows] == ["validation_pending", "machine_pass"]
    assert "RIFF length" in rows[0]["reason"]


def test_unexpected_staging_rejected(tmp_path):
    stage, scratch = stage_folders(tmp_path)
    (stage / "unexpected").mkdir()
    with pytest.raises(qa.ArchiveError, match="unexpected staged entries"):
        qa.inspect_batch(stage, scratch, ["expected"], 0, "test")
    with pytest.raises(qa.ArchiveError, match="safe and unique"):
        qa.inspect_batch(stage, scratch, ["../outside"], 0, "test")


def test_tool_failure_is_distinct_from_media_integrity(tmp_path, monkeypatch):
    stage, scratch = stage_folders(tmp_path)
    (stage / "mpeg").mkdir()
    source = stage / "mpeg" / "sample.mp3"
    source.write_bytes(b"ID3fixture")

    def blocked(*args):
        raise av.MediaError("tool_failed", "afconvert cfmt")

    monkeypatch.setattr(av, "inspect_mp3", blocked)
    result = qa.inspect_batch(stage, scratch, ["mpeg"], 0, "test")
    assert result["items"] == [{
        "slot": "mpeg", "path": "mpeg/sample.mp3", "filename": "sample.mp3", **qa.fingerprint(source),
        "status": "tool_failed", "reason": "afconvert cfmt",
    }]


def test_full_pdf_and_image_render_leave_visual_gate(tmp_path):
    image = pytest.importorskip("PIL.Image")
    pytest.importorskip("pypdf")
    canvas = pytest.importorskip("reportlab.pdfgen.canvas")
    if not all(shutil.which(tool) for tool in ("pdfinfo", "pdftoppm")):
        pytest.skip("local PDF rendering tools unavailable")
    stage, scratch = stage_folders(tmp_path)
    for slot in ("pdf", "png", "blank", "badpdf"):
        (stage / slot).mkdir()
    path = stage / "pdf" / "two.pdf"
    source = canvas.Canvas(str(path), pagesize=(120, 120))
    for n in (1, 2):
        source.drawString(10, 60, f"Page {n}")
        source.showPage()
    source.save()
    tile = image.new("RGB", (12, 8), "white")
    tile.putpixel((1, 3), (0, 0, 0))
    tile.save(stage / "png" / "a.png")
    image.new("RGB", (12, 8), "white").save(stage / "blank" / "b.png")
    (stage / "badpdf" / "c.pdf").write_bytes(b"%PDF-1.7\ntruncated")
    result = qa.inspect_batch(stage, scratch, ["pdf", "png", "blank", "badpdf"], 0, "test")
    pdf, png, blank, bad = result["items"]
    assert pdf["status"] == png["status"] == "visual_pending"
    assert pdf["validation"]["pages"] == pdf["validation"]["rendered_pages"] == 2
    assert pdf["validation"]["blank_pages"] == [] and png["validation"]["complete_decode"]
    assert blank["status"] == bad["status"] == "validation_pending"
    assert all((Path(result["review_dir"]) / p).stat().st_size > 0 for p in result["review_sheets"])


def baseline_fixture(root, output, expected, *, batch="ab" * 16):
    plan = {"batch_id": batch, "stage": "fixture", "slots": {s: {"original_date": root.name} for s in expected}}
    inspection = {"batch_id": batch, "stage": "fixture", "items": [
        dict(slot=slot, original_date=root.name, status="machine_pass", filename=name,
             bytes=len(content), sha256=hashlib.sha256(content).hexdigest())
        for slot, (name, content) in expected.items()
    ]}
    payload = qa.take_baseline(root, "test", plan, inspection)
    qa.write_json(output, payload)
    return payload


def write_audit(root, archive, audit, batch="ab" * 16):
    digest = qa.fingerprint(root / archive)["sha256"]
    (root / audit).write_text(f"independent first audit fixture\nQQ_ARCHIVE_BATCH {batch} {root.name} {digest}\n",
                              encoding="utf-8")


def put_records(root, new_path, *, archive="archive.json", audit="audit.md", batch="ab" * 16, pending=None):
    qa.write_json(root / archive, {
        "batch_id": batch,
        "original_date": root.name,
        "saved": [{"slot": "aaa", "path": new_path.relative_to(root).as_posix(), "original_date": root.name,
                   **qa.fingerprint(new_path)}],
        "pending_slots": pending or [],
    })
    write_audit(root, archive, audit, batch)


def test_seal_preserves_old_bytes_and_is_idempotent(tmp_path):
    root = tmp_path / "2026-11-25"
    root.mkdir()
    kept = root / "old.txt"
    kept.write_bytes(b"previous verified record")
    old = f"{qa.fingerprint(kept)['sha256']}  {kept.name}\n".encode("utf-8")
    (root / qa.SUMS).write_bytes(old)
    baseline = tmp_path / "baseline.json"
    before = baseline_fixture(root, baseline, {"aaa": ("new.pdf", b"archived content fixture")})
    new = root / "new.pdf"
    new.write_bytes(b"archived content fixture")
    put_records(root, new)
    seal = qa.seal(root, baseline, "archive.json", "audit.md", "test")
    assert seal["write_result"] == "sealed" and seal["entries"] == 6
    assert seal["independent_review"] is False
    assert (root / qa.backup_name(before["files"][qa.SUMS])).read_bytes() == old
    assert kept.read_bytes() == b"previous verified record"
    no_op = qa.seal(root, baseline, "archive.json", "audit.md", "test")
    assert no_op["write_result"] == "unchanged" and no_op["manifest_sha256"] == seal["manifest_sha256"]
    new.write_bytes(b"other content fixture")
    with pytest.raises(qa.ArchiveError, match="differs from actual files"):
        qa.verify(root, baseline)


def test_seal_rejects_changed_history_and_wrong_date_mapping(tmp_path):
    root = tmp_path / "2026-11-26"
    root.mkdir()
    old = root / "old.json"
    old.write_bytes(b"keep")
    baseline = tmp_path / "before.json"
    baseline_fixture(root, baseline, {"aaa": ("new.png", b"new fixture")})
    item = root / "new.png"
    item.write_bytes(b"new fixture")
    put_records(root, item)
    old.write_bytes(b"edit")
    with pytest.raises(qa.ArchiveError, match="old archive bytes changed"):
        qa.seal(root, baseline, "archive.json", "audit.md", "test")
    old.write_bytes(b"keep")
    record = root / "archive.json"
    payload = json.loads(record.read_text(encoding="utf-8"))
    payload["saved"][0]["original_date"] = "2026-11-25"
    record.write_text(json.dumps(payload), encoding="utf-8")
    write_audit(root, "archive.json", "audit.md")
    with pytest.raises(qa.ArchiveError, match="misdated slot"):
        qa.seal(root, baseline, "archive.json", "audit.md", "test")
    assert not (root / qa.SUMS).exists()


def test_seal_rejects_mislabeled_counts(tmp_path):
    root = tmp_path / "2026-11-26"
    root.mkdir()
    baseline = tmp_path / "before.json"
    baseline_fixture(root, baseline, {"aaa": ("new.png", b"new fixture")})
    item = root / "new.png"
    item.write_bytes(b"new fixture")
    put_records(root, item)
    record = root / "archive.json"
    payload = json.loads(record.read_text(encoding="utf-8"))
    payload.update(copies=1, unique=1, attachments=1, images=0)
    payload["saved"][0]["image"] = True
    record.write_text(json.dumps(payload), encoding="utf-8")
    write_audit(root, "archive.json", "audit.md")
    with pytest.raises(qa.ArchiveError, match="counts disagree"):
        qa.seal(root, baseline, "archive.json", "audit.md", "test")
    assert not (root / qa.SUMS).exists()


@pytest.mark.parametrize("filename", ["../x", "nested/../x", "/abs", "./x", "x\\y", "SHA256SUMS"])
def test_manifest_rejects_unsafe_paths(filename):
    with pytest.raises(qa.ArchiveError):
        qa.parse_manifest(f"{'a' * 64}  {filename}\n".encode())


def test_inventory_exact_set_and_temp_files(tmp_path):
    root = tmp_path / "2026-11-27"
    root.mkdir()
    payload = root / "record.md"
    payload.write_bytes(b"bytes")
    line = f"{qa.fingerprint(payload)['sha256']}  record.md\n"
    current = root / qa.SUMS
    current.write_text(line * 2, encoding="utf-8")
    with pytest.raises(qa.ArchiveError, match="duplicate"):
        qa.verify(root)
    current.write_text(line, encoding="utf-8")
    (root / "extra").write_bytes(b"new unhashed record")
    with pytest.raises(qa.ArchiveError, match="differs from actual"):
        qa.verify(root)
    (root / "stale.download").mkdir()
    with pytest.raises(qa.ArchiveError, match="temporary"):
        qa.verify(root)


def atom(tag, payload):
    return struct.pack(">I4s", len(payload) + 8, tag) + payload


def simple_mp4(path, *, bad_offset=False):
    head, media = atom(b"ftyp", b"isom\0\0\0\0"), atom(b"mdat", b"one!two!")

    def words(*values):
        return struct.pack(f">{len(values)}I", *values)

    table = (
        atom(b"stsd", words(0, 1) + atom(b"mp4a", b""))
        + atom(b"stsz", words(0, 4, 2))
        + atom(b"stts", words(0, 1, 2, 1024))
        + atom(b"stsc", words(0, 1, 1, 2, 1))
        + atom(b"stco", words(0, 1, len(head) + (7 if bad_offset else 8)))
    )
    mdia = atom(b"hdlr", words(0, 0) + b"soun") + atom(b"mdhd", words(0, 0, 0, 48000))
    mdia += atom(b"minf", atom(b"stbl", table))
    trak = atom(b"tkhd", words(0, 0, 0, 9)) + atom(b"mdia", mdia)
    path.write_bytes(head + media + atom(b"moov", atom(b"trak", trak)))


def test_mp4_index_checks_exact_mdat_ranges(tmp_path):
    path = tmp_path / "mislabeled.mp3"
    simple_mp4(path)
    (track,) = av.mp4_index(path)
    assert (track["kind"], track["packets"], track["compressed_bytes"], track["duration_ticks"]) == ("audio", 2, 8, 2048)
    simple_mp4(path, bad_offset=True)
    with pytest.raises(av.MediaError, match="outside mdat"):
        av.mp4_index(path)


def test_mp4_wrong_extension_does_not_rename_original(tmp_path, monkeypatch):
    path = tmp_path / "mislabeled.mp3"
    simple_mp4(path)
    original = path.read_bytes()
    work = tmp_path / "qa"
    work.mkdir()
    monkeypatch.setattr(av, "afinfo", lambda p: {
        "file_type": "m4af", "codec": "aac", "data_offset": 24, "packets": 2, "compressed_bytes": 8,
        "rate": 48000, "decoded_frames": 2048, "full_packet_samples": 2048, "gapless_trim": None,
    })

    def decoded(p, *_args):
        assert p.suffix == ".m4a" and p.read_bytes() == original
        return {"pcm_frames": 2048, "pcm_read_eof": True}

    monkeypatch.setattr(av, "decode_native", decoded)
    result = av.inspect_av(path, work, original[:64])
    assert result["format"] == "M4A" and result["extension_mismatch"]
    assert result["tracks"][0]["pcm_read_eof"] and path.read_bytes() == original


def test_manifest_symlink_is_not_followed(tmp_path):
    root = tmp_path / "2026-11-28"
    root.mkdir()
    payload = tmp_path / "external"
    payload.write_bytes(b"must not be part of the archive")
    (root / "alias").symlink_to(payload)
    with pytest.raises(qa.ArchiveError, match="not a nonzero regular file"):
        baseline_fixture(root, tmp_path / "before.json", {"aaa": ("stub", b"stub")})


def test_registered_batch_rejects_stale_slot_and_link_alias(tmp_path):
    stage, scratch = stage_folders(tmp_path)
    plan = qa.register(stage, ["first=2026-11-27", "same=2026-11-27", "replaced=2026-11-27"], "test")
    first = stage / "first" / "a.wav"
    wave_bytes(first)
    os.link(first, stage / "same" / "a.wav")
    (stage / "replaced").rename(tmp_path / "old-slot")
    (stage / "replaced").mkdir()
    wave_bytes(stage / "replaced" / "a.wav")
    result = qa.inspect_batch(stage, scratch, list(plan["slots"]), 0, "test", plan)
    assert result["pending"] == 3 and result["batch_id"] == plan["batch_id"]
    assert "linked" in result["items"][0]["reason"] and "replaced" in result["items"][2]["reason"]
    with pytest.raises(qa.ArchiveError, match="fresh empty"):
        qa.register(stage, ["again=2026-11-27"], "test")


def test_cli_batch_register_through_final_readback(tmp_path):
    stage, scratch = stage_folders(tmp_path)
    date_dir = tmp_path / "2026-11-27"
    date_dir.mkdir()
    plan, inspection, before = (tmp_path / name for name in ("plan.json", "inspection.json", "before.json"))

    def run(*args):
        call = subprocess.run([sys.executable, qa.__file__, *map(str, args)], capture_output=True, text=True)
        assert call.returncode == 0, call.stderr or call.stdout
        return json.loads(call.stdout)

    registration = run("register", "--stage", stage, "--expect-slot", "aaa=2026-11-27",
                       "--output", plan, "--input-by", "test")
    payload = wave_bytes(stage / "aaa" / "fixture.wav")
    report = run("inspect", "--plan", plan, "--scratch", scratch, "--output", inspection, "--input-by", "test",
                 "--min-stable-seconds", 0)
    assert report["batch_id"] == registration["batch_id"] and report["status"] == "machine_checked"
    run("baseline", "--date-dir", date_dir, "--plan", plan, "--inspection", inspection,
        "--output", before, "--input-by", "test")
    item = date_dir / "fixture.wav"
    item.write_bytes(payload)
    put_records(date_dir, item, batch=registration["batch_id"])
    seal = run("seal", "--date-dir", date_dir, "--baseline", before, "--archive-record", "archive.json",
               "--audit-record", "audit.md", "--input-by", "test")
    check = run("verify", "--date-dir", date_dir, "--baseline", before)
    assert seal["entries"] == check["entries"] == 4 and seal["manifest_sha256"] == check["manifest_sha256"]
    assert not check["independent_review"]


def test_seal_requires_all_slots_and_rejects_unregistered_extra(tmp_path):
    root = tmp_path / "2026-11-27"
    root.mkdir()
    baseline = tmp_path / "before.json"
    baseline_fixture(root, baseline, {"aaa": ("new.mp3", b"new fixture"), "bbb": ("miss.pdf", b"other")})
    item = root / "new.mp3"
    item.write_bytes(b"new fixture")
    put_records(root, item)
    with pytest.raises(qa.ArchiveError, match="omitted registered slots"):
        qa.seal(root, baseline, "archive.json", "audit.md", "test")
    archive = root / "archive.json"
    record = json.loads(archive.read_text(encoding="utf-8"))
    record["pending_slots"] = [dict(slot="bbb", original_date=root.name, status="source_failed", reason="expired")]
    archive.write_text(json.dumps(record), encoding="utf-8")
    write_audit(root, "archive.json", "audit.md")
    loose = root / "extra.mp3"
    loose.write_bytes(b"not in the source record")
    with pytest.raises(qa.ArchiveError, match="unregistered new files"):
        qa.seal(root, baseline, "archive.json", "audit.md", "test")
    loose.unlink()
    assert qa.seal(root, baseline, "archive.json", "audit.md", "test")["write_result"] == "sealed"
    assert qa.verify(root, baseline)["entries"] == 4


def test_missing_manifest_does_not_allow_replay_of_first_baseline(tmp_path):
    root = tmp_path / "2026-11-28"
    root.mkdir()
    baseline = tmp_path / "before.json"
    baseline_fixture(root, baseline, {"aaa": ("new.pdf", b"new")})
    item = root / "new.pdf"
    item.write_bytes(b"new")
    put_records(root, item)
    qa.seal(root, baseline, "archive.json", "audit.md", "test")
    (root / qa.SUMS).unlink()
    with pytest.raises(qa.ArchiveError, match="previous seal is present"):
        qa.seal(root, baseline, "archive.json", "audit.md", "test")


def test_reused_or_unbound_audit_record_fails(tmp_path):
    root = tmp_path / "2026-11-28"
    root.mkdir()
    baseline = tmp_path / "before.json"
    (root / "old.md").write_text("previous audit\n", encoding="utf-8")
    baseline_fixture(root, baseline, {"aaa": ("new.pdf", b"new")})
    item = root / "new.pdf"
    item.write_bytes(b"new")
    put_records(root, item)
    with pytest.raises(qa.ArchiveError, match="reused"):
        qa.seal(root, baseline, "archive.json", "old.md", "test")
    write_audit(root, "archive.json", "audit.md", batch="cf" * 16)
    with pytest.raises(qa.ArchiveError, match="not bound"):
        qa.seal(root, baseline, "archive.json", "audit.md", "test")


def test_manifest_publication_failure_not_reported_as_no_write(tmp_path, monkeypatch):
    root = tmp_path / "2026-11-28"
    root.mkdir()
    baseline = tmp_path / "before.json"
    baseline_fixture(root, baseline, {"aaa": ("new.pdf", b"new")})
    item = root / "new.pdf"
    item.write_bytes(b"new")
    put_records(root, item)
    finish = qa.verify_locked

    def inject_concurrent_edit(*args):
        (root / "unexpected.txt").write_bytes(b"new after publication")
        return finish(*args)

    monkeypatch.setattr(qa, "verify_locked", inject_concurrent_edit)
    with pytest.raises(qa.PublishedUnverified, match="was published"):
        qa.seal(root, baseline, "archive.json", "audit.md", "test")
    assert (root / qa.SUMS).exists()


def test_readback_detects_changed_audit_even_if_manifest_was_rebuilt(tmp_path):
    root = tmp_path / "2026-11-28"
    root.mkdir()
    baseline = tmp_path / "before.json"
    baseline_fixture(root, baseline, {"aaa": ("new.pdf", b"new")})
    item = root / "new.pdf"
    item.write_bytes(b"new")
    put_records(root, item)
    qa.seal(root, baseline, "archive.json", "audit.md", "test")
    (root / "audit.md").write_text("changed independent review\n", encoding="utf-8")
    manifest = "".join(f"{sha}  {path}\n" for path, sha in qa.manifest_hashes(qa.inventory(root)).items())
    (root / qa.SUMS).write_text(manifest, encoding="utf-8")
    with pytest.raises(qa.ArchiveError, match="record changed after sealing"):
        qa.verify(root, baseline)


def test_inventory_detects_file_added_mid_scan(tmp_path, monkeypatch):
    root = tmp_path / "2026-11-28"
    root.mkdir()
    old = root / "old.md"
    old.write_bytes(b"existing")
    fingerprint = qa.fingerprint

    def add_unexpected(path, **kwargs):
        if path == old:
            (root / "other").write_bytes(b"late")
        return fingerprint(path, **kwargs)

    monkeypatch.setattr(qa, "fingerprint", add_unexpected)
    with pytest.raises(qa.ArchiveError, match="changed during inventory"):
        qa.inventory(root)


def test_wave_tail_must_be_structurally_complete(tmp_path):
    path = tmp_path / "sample.wav"
    payload = bytearray(wave_bytes(path)) + struct.pack("<4sI", b"LIST", 12) + b"short!"
    struct.pack_into("<I", payload, 4, len(payload) - 8)
    path.write_bytes(payload)
    with pytest.raises(av.MediaError, match="truncated RIFF chunk"):
        av.pcm_wave(path)


def test_ffmpeg_track_rejects_incomplete_decoded_audio_coverage(tmp_path, monkeypatch):
    marker = tmp_path / "container.mp4"
    simple_mp4(marker)
    tracks = av.mp4_index(marker)
    monkeypatch.setattr(av.shutil, "which", lambda name: name)

    def fake_probe(*argv):
        if "-count_packets" in argv:
            return json.dumps({"streams": [dict(id="0x9", index=0, codec_type="audio", codec_name="aac",
                                                nb_read_packets="2", channels=1, sample_rate="48000")]}).encode()
        if "-show_frames" in argv:
            return b'{"frames":[{"stream_index":0,"nb_samples":1024}]}'
        pytest.fail("incomplete track must be rejected before final decode")

    monkeypatch.setattr(av, "local_command", fake_probe)
    with pytest.raises(av.MediaError, match="does not cover the MP4 timebase"):
        av.decode_mp4_ffmpeg(marker, tmp_path, tracks)
