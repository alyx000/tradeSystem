"""课程与老师附件一期。只使用临时资料、临时库和合成回执。"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from tools import course_media_archive as cli
from tools import course_media_offline as sim

DAY = "2026-10-26"
AS_OF = date(2026, 12, 13)


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, dict):
        data = json.dumps(data, ensure_ascii=False).encode()
    path.write_bytes(data)
    return path


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def snapshot(root):
    return {p.relative_to(root): (sha(p), p.stat().st_mtime_ns)
            for p in root.rglob("*") if p.is_file() and not p.is_symlink()}


def seal(notes, day, files, *, pending=False):
    folder = notes / day
    records = []
    for name, data in files.items():
        p = write(folder / name, data)
        records.append(dict(source="沈淳", original_date=day, filename=p.name, path=name,
                            bytes=len(data), sha256=sha(p)))
    payload = {"run_date": day, "saved": records}
    if pending:
        payload["pending_slots"] = [dict(source="沈淳", original_date=day, filename="缺口.png",
                                         status="partial", reason="待核")]
    write(folder / "QQ归档_测试.json", payload)
    manifest = "".join(f"{sha(p)}  {p.relative_to(folder)}\n" for p in sorted(folder.rglob("*"))
                       if p.is_file() and p.name != "SHA256SUMS")
    digest = sha(write(folder / "SHA256SUMS", manifest.encode()))
    receipt = dict(schema="qq-index.final-readback.v1", original_date=day,
                   final_readback_pass=True, reviewer="independent-test", manifest_sha256=digest,
                   media={r["path"]: r["sha256"] for r in records})
    return write(notes / "QQ归档索引" / "终审回执" / f"{day}.json", receipt)


@pytest.fixture
def sample(tmp_path):
    notes = tmp_path / "notes"
    attachments = tmp_path / "attachments"
    db = tmp_path / "test.db"
    work = tmp_path / "work"
    work.mkdir()
    seal(notes, DAY, {"QQ/沈淳/讲义 #%.pdf": b"lesson", "补存/沈淳/副本.pdf": b"lesson",
                      "QQ/沈淳/音频.mp3": b"sound"})
    write(attachments / DAY / "课件.pdf", b"lesson")
    write(attachments / DAY / "未绑定.png", b"unknown")
    write(attachments / DAY / "单独.jpg", b"photo")
    write(attachments / DAY / "保留.md", b"notes")
    with sqlite3.connect(db) as conn:
        conn.executescript("""
            CREATE TABLE teacher_notes (id INTEGER PRIMARY KEY);
            INSERT INTO teacher_notes VALUES (1),(2);
            CREATE TABLE note_attachments (id INTEGER PRIMARY KEY, note_id INTEGER, file_path TEXT);
        """)
        conn.executemany("INSERT INTO note_attachments(note_id,file_path) VALUES (?,?)",
                         [(i, f"data/attachments/{DAY}/{name}") for i, name in
                          [(1, "课件.pdf"), (2, "课件.pdf"), (2, "课件.pdf"), (2, "单独.jpg"), (1, "保留.md")]])
    return notes, attachments, db, work


def inventory(sample, as_of=AS_OF):
    return cli.inventory(*sample, as_of=as_of)


def test_inventory_keeps_every_path_and_binding_without_writing(sample, tmp_path):
    before = snapshot(tmp_path)
    result = inventory(sample)
    assert snapshot(tmp_path) == before
    summary = result.summary()
    assert summary["teacher"] == dict(rows=5, notes=2, paths=3, missing=0, unbound=1)
    assert summary["qq_statuses"] == {"已终审": 3}
    assert summary["verified_days"] == [DAY]
    assert summary["media"]["paths"] == 6
    assert summary["candidates"] == dict(paths=4, objects=2, bytes=11, teacher_links=3, notes=2)
    assert summary["teacher_only"]["objects"] == 1
    assert summary["external_transfer_allowed"] is False
    assert len(result.candidates) == 4
    assert len({i.key for i in result.candidates}) == 4
    assert "讲义" not in json.dumps(summary, ensure_ascii=False)


def test_pending_day_and_same_bytes_in_recent_date_are_not_promoted(sample):
    notes, _, _, _ = sample
    seal(notes, "2026-12-11", {"QQ/沈淳/新.pdf": b"lesson"})
    result = inventory(sample).summary(DAY)
    assert result["candidates"]["objects"] == 1
    assert result["candidates"]["teacher_links"] == 0
    seal(notes, "2026-09-03", {"QQ/沈淳/旧.mp3": b"sound"}, pending=True)
    result = inventory(sample).summary()
    assert "2026-09-03" not in result["verified_days"]
    assert result["candidates"]["objects"] == 0
    assert result["qq_statuses"]["待补"] == 1


def test_no_final_proof_no_candidates_and_no_rescue_by_teacher_copy(sample):
    notes, *_ = sample
    receipt = next((notes / "QQ归档索引" / "终审回执").glob("*.json"))
    receipt.unlink()
    report = inventory(sample).summary()
    assert report["qq_statuses"] == {"待验收": 3}
    assert report["candidates"]["objects"] == 0
    assert report["teacher_only"]["objects"] == 1


def test_strictly_over_30_days_and_damaged_manifest(sample):
    assert inventory(sample, date(2026, 11, 25)).summary()["candidates"]["objects"] == 0
    assert inventory(sample, date(2026, 11, 26)).summary()["candidates"]["objects"] == 2
    write(sample[0] / DAY / "extra.txt", b"drift")
    summary = inventory(sample).summary()
    assert summary["verified_days"] == []
    assert summary["candidates"]["objects"] == 0


def test_conflicting_names_are_frozen_across_both_roots(sample):
    notes, *_ = sample
    seal(notes, DAY, {"QQ/沈淳/课件.pdf": b"lesson", "补存/沈淳/课件.pdf": b"different"})
    result = inventory(sample).summary()
    assert result["conflict_groups"] == 1
    assert result["candidates"]["objects"] == 0
    assert result["teacher_only"]["objects"] == 1


def test_missing_reference_is_not_zero_or_success(sample):
    (sample[1] / DAY / "课件.pdf").unlink()
    report = inventory(sample).summary()
    assert report["teacher"]["missing"] == 1
    assert report["status"] == "partial"
    assert report["candidates"] is None and report["teacher_only"] is None
    assert report["selection_blocked"] == "missing_attachment"


def test_readonly_db_refuses_noncanonical_paths_and_missing_db(sample):
    with sqlite3.connect(sample[2]) as db:
        db.execute("INSERT INTO note_attachments VALUES (6,1,'data/attachments/../escape.pdf')")
    with pytest.raises(ValueError):
        inventory(sample)
    sample[2].unlink()
    with pytest.raises((OSError, sqlite3.Error, ValueError)):
        inventory(sample)
    assert not sample[2].exists()


def test_symlink_does_not_count_as_attachment(sample):
    target = sample[1] / DAY / "课件.pdf"
    target.unlink()
    target.symlink_to(sample[0] / DAY / "QQ/沈淳/讲义 #%.pdf")
    report = inventory(sample).summary()
    assert report["teacher"]["missing"] == 1
    assert report["candidates"] is None and report["candidate_days"] is None


def test_offline_rehearsal_uses_only_synthetic_bytes(monkeypatch, tmp_path):
    def fail(*args, **kwargs):
        pytest.fail("演练不应连接网络或读取业务库")

    monkeypatch.setattr("socket.socket.connect", fail)
    monkeypatch.setattr(sqlite3, "connect", fail)
    monkeypatch.setattr(cli, "inventory", fail)
    monkeypatch.setattr(sim, "TEMP_BASE", tmp_path)
    result = sim.rehearse()
    assert result["status"] == "simulated"
    assert result["synthetic_only"] and not result["external_transfer_allowed"]
    assert (result["objects"], result["paths"], result["teacher_links"], result["notes"]) == (26, 42, 21, 8)
    assert result["repeat_uploads"] == 0 and result["restored"] == 42
    assert result["rollback_passed"]
    assert not list(tmp_path.iterdir())


@pytest.fixture
def batch(tmp_path, monkeypatch):
    monkeypatch.setattr(sim, "TEMP_BASE", tmp_path)
    return sim.synthetic(tmp_path / "source"), sim.MemoryDrive()


def test_retry_after_commit_timeout_is_idempotent(batch):
    items, drive = batch
    drive.timeout_after_write = True
    original = snapshot(items.root)
    first = sim.backup(items, drive)
    second = sim.backup(items, drive)
    assert first == second and len(drive.files) == 26
    assert drive.writes == 26
    assert snapshot(items.root) == original
    assert [entry.key for entry in first.entries] == [entry.key for entry in items.entries]
    assert sum(len(e.links) for e in first.entries) == 21
    assert len({i for e in first.entries for i, _ in e.links}) == 21


def test_missing_network_and_partial_failure_do_not_commit_or_duplicate(batch, monkeypatch):
    items, drive = batch
    initial = snapshot(items.root)
    create = drive.create

    def fail_third(*args):
        if drive.writes == 2:
            raise OSError("模拟断网")
        return create(*args)

    monkeypatch.setattr(drive, "create", fail_third)
    with pytest.raises(OSError):
        sim.backup(items, drive)
    assert drive.writes == 2
    assert snapshot(items.root) == initial
    monkeypatch.setattr(drive, "create", create)
    assert len(sim.backup(items, drive).objects) == drive.writes == 26


@pytest.mark.parametrize("change", [
    {"shared": True}, {"owner": False}, {"parent": "other"}, {"trashed": True},
    {"sha256": None}, {"size": 1}, {"data": b"corrupt"}, {"version": 2},
])
def test_failed_restore_rolls_back_whole_batch_preserves_previous_copy(batch, tmp_path, change):
    items, drive = batch
    receipt = sim.backup(items, drive)
    with sim.restored(receipt, drive) as first:
        original = snapshot(first)
        assert original == snapshot(items.root)
        listing = set(tmp_path.iterdir())
        last = receipt.objects[receipt.entries[-1].sha256]
        drive.files[last.file_id] = replace(drive.files[last.file_id], **change)
        with pytest.raises(ValueError), sim.restored(receipt, drive):
            pytest.fail("不允许交付部分恢复结果")
        assert set(tmp_path.iterdir()) == listing
        assert snapshot(first) == original
        assert snapshot(items.root) == original
    assert not first.exists()


def test_restore_rejects_invalid_keys_and_duplicate_destinations(batch, tmp_path):
    items, drive = batch
    original = sim.backup(items, drive)
    for path in ("../../outside.pdf", "/outside.pdf", "a/./file", "a//file", "a\\file"):
        bad = replace(original.entries[0], relative=path)
        with pytest.raises(ValueError), sim.restored(replace(original, entries=(bad,)), drive):
            pytest.fail("恢复路径应受限")
    collision = replace(original, entries=original.entries + (original.entries[0],))
    with pytest.raises(ValueError), sim.restored(collision, drive):
        pytest.fail("禁止覆盖")
    assert list(tmp_path.iterdir()) == [items.root]


def test_ambiguous_copy_and_changed_source_never_publish(batch):
    items, drive = batch
    receipt = sim.backup(items, drive)
    obj = next(iter(drive.files.values()))
    drive.files["ambiguous"] = replace(obj, file_id="ambiguous")
    with pytest.raises(ValueError):
        sim.backup(items, drive)
    del drive.files["ambiguous"]
    write(items.root / receipt.entries[-1].key, b"unexpected")
    with pytest.raises(ValueError):
        sim.backup(items, drive)
    assert drive.writes == 26


def test_cli_has_no_production_transfer_or_delete_mode():
    tool = Path(cli.__file__)
    args = [sys.executable, "-B", str(tool)]
    out = subprocess.run([*args, "rehearse", "--input-by", "USER"], capture_output=True, check=True)
    data = json.loads(out.stdout)
    assert data["action"] == "rehearse" and data["synthetic_only"]
    for bad in [["upload"], ["restore"], ["rehearse", "--apply"], ["rehearse", "--source", "/tmp"]]:
        p = subprocess.run([*args, *bad, "--input-by", "USER"], capture_output=True)
        assert p.returncode == 2 and not p.stdout



def test_preserves_prior_year_records_and_distinguishes_missing_day(sample):
    _, attachments, db, _ = sample
    name = "2024-08-11/更早.pdf"
    write(attachments / name, b"early")
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO note_attachments VALUES(6,1,?)", ("data/attachments/" + name,))
    result = inventory(sample)
    assert result.summary()["teacher_only"]["objects"] == 2
    assert result.summary()["candidate_days"] == [DAY]
    assert result.summary("2024-08-11")["teacher_only"]["bytes"] == 5
    assert result.summary("2024-08-12")["status"] == "missing_data"
    assert result.summary("2024-08-12")["candidates"] is None


def test_stale_index_cannot_turn_missing_terminal_evidence_into_candidates(sample):
    notes, *_ = sample
    write(notes / cli.qq.INDEX / "index.html", b"not a trusted index")
    assert inventory(sample).summary()["candidates"]["paths"] == 4
    proof = next((notes / cli.qq.INDEX / "终审回执").glob("*.json"))
    proof.unlink()
    assert inventory(sample).summary()["candidates"]["paths"] == 0


def test_proof_change_during_scan_blocks_instead_of_reporting_ready(sample, monkeypatch):
    proof = next((sample[0] / cli.qq.INDEX / "终审回执").glob("*.json"))
    original = cli._same

    def change(a, b):
        proof.write_bytes(b"{}")
        return original(a, b)

    monkeypatch.setattr(cli, "_same", change)
    with pytest.raises(ValueError):
        inventory(sample)


def test_modified_attachment_and_source_changes_during_scan(sample, monkeypatch):
    original = cli._same

    def change(a, b):
        result = original(a, b)
        a.write_bytes(b"changed")
        return result

    monkeypatch.setattr(cli, "_same", change)
    with pytest.raises(ValueError):
        inventory(sample)


def test_ineligible_linked_alias_does_not_release_a_shared_digest(sample):
    target = sample[1] / DAY / "未绑定.png"
    target.write_bytes(b"lesson")
    result = inventory(sample).summary()
    assert result["candidates"]["paths"] == 1
    assert result["candidates"]["teacher_links"] == 0


def test_rehearsal_refuses_changed_metadata_mid_batch(batch, monkeypatch):
    items, drive = batch
    original = drive.create

    def change_after_first(entry, data):
        obj = original(entry, data)
        if drive.writes == 3:
            path = items.root / items.entries[0].key
            os.utime(path, ns=(1, 1))
        return obj

    monkeypatch.setattr(drive, "create", change_after_first)
    with pytest.raises(ValueError):
        sim.backup(items, drive)


def test_unknown_result_no_blind_retry_and_normal_recovery(batch, monkeypatch):
    items, drive = batch
    original = drive.create
    calls = []

    def timeout(*args):
        calls.append(1)
        raise TimeoutError("本次未落盘")

    monkeypatch.setattr(drive, "create", timeout)
    with pytest.raises(TimeoutError):
        sim.backup(items, drive)
    assert calls == [1]
    monkeypatch.setattr(drive, "create", original)
    assert len(sim.backup(items, drive).objects) == 26


def test_integrity_check_detects_missing_or_rebound_refs(batch):
    items, drive = batch
    receipt = sim.backup(items, drive)
    old = receipt.entries[-1]
    for changed in (replace(old, links=()), replace(old, links=((1, 100),)),
                    replace(old, relative=f"{DAY}/附件/新名字.pdf")):
        tampered = replace(receipt, entries=(*receipt.entries[:-1], changed))
        with pytest.raises(ValueError), sim.restored(tampered, drive):
            pytest.fail("不能静默改变路径或历史绑定")



@pytest.mark.parametrize("filename", ["QQ补存_损坏.json", "来源边界_损坏.json"])
def test_corrupt_receipt_blocks_entire_day_even_when_checksum_matches(sample, filename):
    notes, *_ = sample
    write(notes / DAY / filename, b"{broken")
    seal(notes, DAY, {"QQ/沈淳/讲义 #%.pdf": b"lesson", "补存/沈淳/副本.pdf": b"lesson",
                      "QQ/沈淳/音频.mp3": b"sound"})
    report = inventory(sample).summary()
    assert report["qq_statuses"] == {"已终审": 3}
    assert report["status"] == "partial" and report["failed_days"] == [DAY]
    assert report["candidate_days"] == [] and report["candidates"]["paths"] == 0
    assert filename not in json.dumps(report, ensure_ascii=False)


@pytest.mark.parametrize("change", [{"sha256": None}, {"version": 2}, {"shared": True}, None])
def test_retry_rechecks_known_identity_even_when_lookup_misses(batch, change):
    sample, drive = batch
    sim.backup(sample, drive)
    key = next(iter(drive.files))
    if change is None:
        del drive.files[key]
    else:
        drive.files[key] = replace(drive.files[key], **change)
    with pytest.raises(ValueError):
        sim.backup(sample, drive)
    assert drive.writes == 26


@pytest.mark.parametrize("fault", ["shared", "duplicate", "version"])
def test_late_object_change_never_issues_batch_receipt(batch, monkeypatch, fault):
    sample, drive = batch
    original = drive.create

    def mutate_earlier(entry, data):
        obj = original(entry, data)
        if drive.writes == 26:
            # 任意更改一个只在前半批出现、后半批没有重复路径的对象。
            earlier = list(drive.files)[17]
            if fault == "duplicate":
                drive.files["other"] = replace(drive.files[earlier], file_id="other")
            else:
                changes = {"shared": True} if fault == "shared" else {"version": 2}
                drive.files[earlier] = replace(drive.files[earlier], **changes)
        return obj

    monkeypatch.setattr(drive, "create", mutate_earlier)
    with pytest.raises(ValueError):
        sim.backup(sample, drive)



def test_restore_catches_new_privacy_failure_before_handoff(batch, monkeypatch):
    items, drive = batch
    receipt = sim.backup(items, drive)
    read = drive.read
    changed = False

    def later_read(entry, identity):
        nonlocal changed
        data = read(entry, identity)
        if not changed and entry == receipt.entries[-1]:
            earlier = receipt.objects[receipt.entries[17].sha256].file_id
            drive.files[earlier] = replace(drive.files[earlier], shared=True)
            changed = True
        return data

    monkeypatch.setattr(drive, "read", later_read)
    with pytest.raises(sim.ReadbackError), sim.restored(receipt, drive):
        pytest.fail("交付前必须复核全批对象当前状态")


def test_live_inventory_disallows_database_writes_and_network(sample, monkeypatch):
    def forbid(*args, **kwargs):
        pytest.fail("清点不允许联网")

    monkeypatch.setattr("socket.socket.connect", forbid)
    connect = cli.get_readonly_connection
    calls = []

    def check_read_only(path):
        db = connect(path)
        assert db.execute("PRAGMA query_only").fetchone()[0] == 1
        calls.append(path)
        return db

    monkeypatch.setattr(cli, "get_readonly_connection", check_read_only)
    assert inventory(sample).summary()["status"] == "inspected"
    assert calls == [sample[2], sample[2]]


def test_blocked_cli_does_not_leak_exception_paths(monkeypatch, capsys):
    def fail(*args, **kwargs):
        raise PermissionError("/personal/private/teacher/name")

    monkeypatch.setattr(cli, "inventory", fail)
    assert cli.main(["inventory", "--input-by", "USER"]) == 2
    text = capsys.readouterr().out
    assert "personal" not in text
    assert json.loads(text)["external_transfer_allowed"] is False


def test_cli_output_exposes_missed_connection_and_recovery_checks():
    result = sim.rehearse()
    assert result["offline_blocked"] is True
    assert result["timeout_reconciled"] is True
    assert result["first_copy_writes"] == 26
    assert result["verified_recovery"] is True
