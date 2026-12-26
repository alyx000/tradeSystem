import hashlib
import json
import os
import time
import wave
from argparse import Namespace

import pytest
from automations import archive_temp_cleanup as job
from automations import cache_cleanup as entry


@pytest.fixture
def env(tmp_path, monkeypatch):
    root, private, home = [tmp_path / s for s in ("repo", "temp", "formal")]
    for folder in (root, private, home):
        folder.mkdir(mode=0o700)
    now = time.time() + 10 * job.DAY
    monkeypatch.setattr(job, "PRIVATE", private)
    monkeypatch.setattr(entry, "ROOT", tmp_path)
    monkeypatch.setattr(job.qq, "HOME", home)
    def fake_render(path, work, *, slot, tiles):
        (work / "page-1.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(42))
        return dict(pages=1, render_files=[slot + "/page-1.png"], blank_pages=[])
    monkeypatch.setattr(job.qa, "inspect_pdf", fake_render)
    monkeypatch.setattr(job.time, "time", lambda: now)
    batches, audio = {}, {}
    monkeypatch.setattr(job, "evidence", lambda *_: (batches, audio))
    return Namespace(root=root, private=private, home=home, now=now, audio=audio, batches=batches)


def dump(path, data):
    path.write_text(json.dumps(data), encoding="utf8")


def run(env, out, expect=None, busy=set):
    def parent_fd(path, base):
        return entry.parent_fd((base / path).relative_to(env.root.parent))
    job.run(env.root, expect, busy, parent_fd)
    return json.loads(out.readouterr().out)


def make_batch(env):
    folder = env.private / "qq-20261209.AbCd1234"
    slot = folder / "media/z01"
    slot.mkdir(parents=True)
    review = folder / "scratch/qq-review-abc"
    (review / "z01").mkdir(parents=True)
    image = review / "z01/page-1.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(42))
    formal = env.home / "example.pdf"
    formal.write_bytes(b"%PDF-" + bytes(42))
    copy = slot / formal.name
    copy.write_bytes(formal.read_bytes())
    row = dict(filename=formal.name, bytes=formal.stat().st_size, sha256=job.sha(formal),
               validation=dict(format="PDF", visual_check=True, pages=1, rendered_pages=1))
    key = "batch", "2026-12-09", "z01"
    env.batches[key] = row, [formal]
    binding = dict(directory_identity=list(job.identity(slot.stat())[:2]), original_date=key[1])
    dump(folder / "plan.json", dict(batch_id=key[0], status="registered", input_by="automation:qq", stage=str(slot.parent),
         stage_identity=list(job.identity(slot.parent.stat())[:2]), slots={"z01": binding}))
    item = dict(slot="z01", path="z01/example.pdf", sha256=row["sha256"], original_date=key[1],
                status="visual_pending", bytes=row["bytes"], validation=dict(render_files=["z01/page-1.png"]))
    dump(folder / "inspection-ready.json", dict(batch_id=key[0], input_by="automation:qq", stage=str(slot.parent),
         review_dir=str(review), items=[item]))
    return formal, copy, image


def test_scoped_preview_binding_and_readback(env, capsys):
    original, copy, render = make_batch(env)
    result = run(env, capsys)
    assert result["kinds"] == {"QQ副本": 1, "渲染": 1}
    assert copy.exists() and render.exists()
    token = result["plan_sha256"]
    with pytest.raises(ValueError):
        run(env, capsys, token, lambda: {copy.stat().st_ino})
    assert copy.exists() and render.exists()
    assert run(env, capsys, token)["count"] == 2
    assert original.exists() and not copy.exists() and not render.exists()
    assert run(env, capsys)["count"] == 0


def test_age_and_missing_proof(env):
    formal, copy, render = make_batch(env)
    for days, expected in [(0, set()), (2, {render}), (4, {render, copy})]:
        plan = job.Plan(env.root, env.now - (10 - days) * job.DAY)
        plan.scan(env.home, env.private)
        assert set(plan.selected) == expected
    env.batches.clear()
    plan = job.Plan(env.root, env.now)
    plan.scan(env.home, env.private)
    assert not plan.selected


@pytest.mark.parametrize("mutation", ["changed", "hardlink", "symlink", "late", "proof"])
def test_fail_closed(env, capsys, mutation):
    original, copy, render = make_batch(env)
    token = run(env, capsys)["plan_sha256"]
    if mutation == "changed":
        copy.write_bytes(b"!" * original.stat().st_size)
    elif mutation == "hardlink":
        os.link(copy, env.home / "hard")
    elif mutation == "symlink":
        copy.unlink()
        copy.symlink_to(original)
    elif mutation == "late":
        render.write_bytes(b"replacement")
    else:
        env.batches.clear()
    with pytest.raises(ValueError):
        run(env, capsys, token)
    assert original.exists() and copy.exists() and render.exists()


def test_replaced_during_busy_check(env, capsys):
    original, copy, render = make_batch(env)
    token = run(env, capsys)["plan_sha256"]

    def busy():
        original.write_bytes(b"changed")
        return set()

    with pytest.raises(OSError):
        run(env, capsys, token, busy)
    assert copy.exists() and render.exists()


def test_wave_requires_complete_matching_pcm_and_bound_source(env):
    folder = env.private / "qq-independent-20261209.01234567/z01"
    folder.mkdir(parents=True)
    temp = folder / "pcm.wav"
    pcm = b"12" * 1000
    with wave.open(str(temp), "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", ""))
        f.writeframes(pcm)
    expected = len(pcm), hashlib.sha256(pcm).hexdigest(), 16000, 1, 16
    plan = job.Plan(env.root, env.now)
    plan.scan(env.home, env.private)
    assert not plan.selected  # loose independent WAV never supplies batch provenance
    plan.wave(temp, (*expected[:2], 8000, 2, 16), [])
    assert not plan.selected
    plan.wave(temp, expected, [])
    assert temp in plan.selected
    temp.write_bytes(temp.read_bytes() + b"unverified")
    assert job.pcm_identity(temp) is None


def test_latest_report_denies_earlier_pass(env, capsys):
    original, copy, render = make_batch(env)
    folder = copy.parents[2]
    report = json.loads((folder / "inspection-ready.json").read_text())
    report["items"][0]["status"] = "validation_pending"
    dump(folder / "retry.json", report)
    assert not run(env, capsys)["count"]
    assert copy.exists() and render.exists() and original.exists()


def test_newly_busy_candidate_stops_deletion(env, capsys):
    original, copy, render = make_batch(env)
    token = run(env, capsys)["plan_sha256"]
    snapshots = iter([set(), {copy.stat().st_ino, render.stat().st_ino}])
    with pytest.raises(OSError):
        run(env, capsys, token, lambda: next(snapshots))
    assert original.exists() and copy.exists() and render.exists()


def test_new_failure_report_during_apply(env, capsys):
    original, copy, render = make_batch(env)
    token = run(env, capsys)["plan_sha256"]
    calls = 0

    def check():
        nonlocal calls
        calls += 1
        if calls == 2:
            dump(copy.parents[2] / "retry.json", {"status": "failed"})
        return set()

    with pytest.raises(OSError):
        run(env, capsys, token, check)
    assert json.loads(capsys.readouterr().out)["action"] == "执行中止"
    assert original.exists() and copy.exists() and render.exists()


def test_text_requires_exact_copy_and_no_pending(env, capsys):
    folder = env.private / "baidu-course-capture.ABCd1234"
    folder.mkdir()
    p = folder / "capture-1.txt"
    p.write_text("文稿示例")
    (folder / "capture-2.txt").write_bytes(p.read_bytes())
    (folder / "part0.txt").write_bytes(p.read_bytes())
    root = env.home / "网盘课程文稿"
    count, fingerprint = job.course.visible_text_identity(p.read_text())
    item = job.course.archive(Namespace(
        archive_root=root, source_path="/我的资源/江琪1211.mp4", file_id="1", source_text=p,
        source_size=1024, server_ctime=1796990832, server_mtime=None, duration_seconds=20,
        input_by="test", panel_characters=count, panel_fingerprint=fingerprint))
    for field in ("manuscript", "receipt"):
        item[field] = str(job.Path(item[field]).relative_to(root))
    item.update(status="ready", historical=False, read_key="1:" + item["sha256"], filename="江琪1211.mp4",
                archive_date=job.course.local_time(1796990832)[:10], server_ctime=1796990832, size=1024, modified_at=None)
    dump(root / "index.json", dict(items=[item], pending=[], last_scan={"issues":[]}))
    queue = root / "待处理.json"
    dump(queue, dict(waiting={"1": {}}, local_issues=[]))
    assert run(env, capsys)["count"] == 0
    dump(queue, dict(waiting={}, local_issues=[], last_scan={"issues":[]}))
    assert run(env, capsys)["kinds"] == {"文稿副本": 1}
    plan = job.Plan(env.root, env.now, "baidu", folder.name)
    plan.scan(env.home, env.private)
    assert set(plan.selected) == {p}
    p.write_text("未验收")
    assert run(env, capsys)["count"] == 0


def test_unrelated_indexes_not_touched(env, capsys):
    folder = env.private / "course-scan.ABCde123"
    folder.mkdir()
    for name in ("index.json", "待处理.json", "index.html"):
        (folder / name).write_text("untouched")
    assert run(env, capsys)["count"] == 0


@pytest.mark.parametrize("args", [
    ["--scope", "history", "--input-by", "USER", "--apply"],
    ["--scope", "weekly", "--input-by", "USER"],
    ["--scope", "qq", "--input-by", "automation:qq"],
    ["--scope", "qq", "--input-by", "automation:qq", "--session", "../qq-20261209.AbCd1234"],
    ["--scope", "baidu", "--input-by", "automation:baidu-course-manuscripts", "--session", "qq-20261209.AbCd1234"],
])
def test_archive_mode_requires_scoped_preview(args):
    with pytest.raises(SystemExit):
        job.main(args)


def test_daily_only_this_session_and_exact_render(env):
    original, copy, render = make_batch(env)
    render.write_bytes(render.read_bytes() + b"unaccepted")
    plan = job.Plan(env.root, time.time(), "qq", "qq-20261209.AbCd1234")
    plan.scan(env.home, env.private)
    assert set(plan.selected) == {copy}
    assert original.exists() and render.exists()
    plan = job.Plan(env.root, time.time(), "qq", "qq-20261209.XyZa1234")
    plan.scan(env.home, env.private)
    assert not plan.selected


def test_only_sealed_record_can_supply_pcm(tmp_path):
    batch = "a" * 32
    folder = tmp_path / "2026-12-18"
    folder.mkdir()
    row = dict(path="QQ/x/a.mp3", slot="x01", sha256="a"*64,
               validation=dict(pcm_read_eof=True, pcm_sha256="b"*64))
    record = folder / "QQ归档_2026-12-18.json"
    audit = folder / "QQ独立对抗校验_2026-12-18.md"
    doc = dict(saved=[row], batch_id=batch, original_date=folder.name, input_by="automation:qq",
               pending_slots=[], status="partial", copies=1)
    dump(record, doc)
    dump(folder / "QQ归档中断.json", dict(doc, saved=[dict(row, validation=dict(pcm_sha256="f"*64))]))
    entries = lambda: {p.name: job.sha(p) for p in folder.iterdir()}
    assert not list(job.sealed_records(folder, entries()))
    audit.write_text(f"QQ_ARCHIVE_BATCH {batch} {folder.name} {job.sha(record)}")
    checkpoint = folder / f"QQ-archive-seal-{batch}.json"
    seal = dict(batch_id=batch, original_date=folder.name, archive_record=record.name,
                archive_record_sha256=job.sha(record), audit_record=audit.name, audit_record_sha256=job.sha(audit))
    dump(checkpoint, seal)
    assert [rows for _, rows, _ in job.sealed_records(folder, entries())] == [[row]]
    audit.write_text("unbound")
    dump(checkpoint, dict(seal, audit_record_sha256=job.sha(audit)))
    assert not list(job.sealed_records(folder, entries()))


def test_pending_records_never_supply_proof():
    row = {"sha256": "a" * 64, "path": "audio.mp3", "pcm_eof": True}
    assert not list(job.saved_items({"pending": [row], "pending_slots": [row]}))
    for bad in ({"status": "partial"}, {"validation": {"status": "validation_pending"}},
                {"validation_status": "failed"}, {"media_pass": False}):
        assert not list(job.saved_items({"saved": [dict(row, **bad)]}))


def test_renamed_replacement_is_not_unlinked(tmp_path, monkeypatch):
    path = tmp_path / "test.wav"
    path.write_bytes(b"previewed")
    before = job.stamp(path)
    rename = os.rename

    def swap(*args, **kwargs):
        rename(path, tmp_path / "old")
        path.write_bytes(b"unverified")
        rename(*args, **kwargs)
        path.write_bytes(b"new")

    monkeypatch.setattr(job.os, "rename", swap)
    monkeypatch.setattr(entry, "ROOT", tmp_path)
    with entry.parent_fd(job.Path(path.name)) as fd, pytest.raises(OSError):
        job.remove_checked(fd, path.name, before)
    assert (tmp_path / "old").read_bytes() == b"previewed"
    assert path.read_bytes() == b"new"
    assert next(tmp_path.glob(".cache-cleanup-*/checked")).read_bytes() == b"unverified"
