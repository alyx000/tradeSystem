import json
from argparse import Namespace
from contextlib import contextmanager, nullcontext
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import pytest

from scripts.tools import baidu_course_index as job
from scripts.tools import baidu_course_manuscript as archive
from scripts.tools import baidu_course_scan as scan

DAY = "2026-12-12"
TIME = int(datetime.fromisoformat(DAY + "T17:00:00+08:00").timestamp())


def video(fid=1, name="江琪1212.mp4", folder="/我的资源"):
    return dict(path=f"{folder}/{name}", fsid=fid, size=1024, server_ctime=TIME, server_mtime=TIME + 3)


def client(rows, *, pages=None, wrong=False):
    def call(name, **kw):
        if name == "file_keyword_search":
            assert kw["dir"] == "/我的资源"
            return dict(list=rows, has_more=0)
        if name == "file_meta":
            assert 0 < len(kw["fsids"]) <= 10
            return dict(data=dict(list=[] if wrong else [r for r in rows if r["fsid"] in kw["fsids"]]))
        assert name == "file_video_list" and kw["dir"] == "%2F%E6%88%91%E7%9A%84%E8%B5%84%E6%BA%90"
        page = kw["page"]
        return dict(data=dict(list=(pages or {1: rows}).get(page, [])))
    return call


def with_meta(rows, details, **kwargs):
    base = client(rows, **kwargs)

    def call(name, **kw):
        if name == "file_meta":
            return {"data": {"list": details}}
        return base(name, **kw)
    return call


@pytest.mark.parametrize("safe", ["", "/", "/+"])
def test_detail_path_decoded_once_against_original(safe):
    row = video(name="研报点金20261212：A+B 50% %2F.mp4")
    detail = {"fsid": 1, "size": row["size"], "path": quote(row["path"], safe=safe)}
    result = scan.discover(with_meta([row], [detail]), DAY, DAY, {})
    assert not result["issues"]
    assert result["items"]["1"] == scan.metadata(row)
    assert detail["path"] != row["path"]
    literal = video(name="鞠磊%20+%原名.mp4")
    assert not scan.discover(client([literal]), DAY, DAY, {})["issues"]


@pytest.mark.parametrize("case", [
    "nested", "traversal", "double", "wrong_id", "wrong_size", "duplicate", "invalid_utf8",
    "other_path", "unlisted", "malformed_escape", "plus_space", "literal_percent", "directory",
])
def test_detail_requires_unambiguous_listing_match(case):
    row = video(name="炜炜道来 A%.mp4")
    encoded = quote(row["path"], safe="")
    detail = {"fsid": 1, "size": row["size"], "path": encoded}
    details = [detail]
    pages = None
    if case == "nested":
        detail["path"] = quote("/我的资源/子目录/炜炜道来 A%.mp4", safe="")
    elif case == "traversal":
        detail["path"] = quote("/我的资源/../我的资源/炜炜道来 A%.mp4", safe="")
    elif case == "double":
        detail["path"] = quote(encoded, safe="")
    elif case == "wrong_id":
        detail["fsid"] += 1
    elif case == "wrong_size":
        detail["size"] += 1
    elif case == "duplicate":
        details = [dict(detail, size=32), row]
    elif case == "invalid_utf8":
        row = video(name="炜炜道来�.mp4")
        detail["path"] = quote(row["path"], safe="").replace("%EF%BF%BD", "%FF")
    elif case == "other_path":
        detail["path"] = quote("/我的资源/炜炜道来 B%.mp4", safe="")
    elif case == "unlisted":
        details = [row]
        pages = {1: [video(2, "其他.mp4")]}
    elif case == "malformed_escape":
        detail["path"] = encoded.replace("%25.", "%.")
    elif case == "plus_space":
        detail["path"] = encoded.replace("%20", "+")
    elif case == "literal_percent":
        row = video(name="炜炜道来%20A%.mp4")
    elif case == "directory":
        detail["isdir"] = 1
    report = scan.discover(with_meta([row], details, pages=pages), DAY, DAY, {})
    assert "metadata_pending" in report["issues"]
    assert report["items"]["1"]["reason"] == "metadata_pending"


@pytest.mark.parametrize("key", ["server_ctime", "server_mtime"])
@pytest.mark.parametrize("value", [TIME + 42, None, "invalid"])
def test_detail_source_time_conflict_blocks_retry(tmp_path, monkeypatch, key, value):
    row = video()
    monkeypatch.setattr(scan, "connection", lambda: nullcontext(client([row], wrong=True)))
    assert not job.run(tmp_path, "scan", DAY, "test")["capture"]
    detail = {**row, "path": quote(row["path"], safe=""), key: value}
    monkeypatch.setattr(scan, "connection", lambda: nullcontext(with_meta([row], [detail])))
    retry = job.run(tmp_path, "scan", DAY, "test")
    assert not retry["capture"] and "metadata_pending" in retry["last_scan"]["issues"]
    state = json.loads((tmp_path / job.QUEUE).read_text())
    assert state["waiting"]["1"]["first_version"][key] == row[key]
    assert state["covered_through"] is None


def test_encoded_retry_preserves_queue_and_isolates_bad_detail(tmp_path, monkeypatch):
    rows = [video(1), video(2, "直播精选：周末.mp4")]
    monkeypatch.setattr(scan, "connection", lambda: nullcontext(client(rows, wrong=True)))
    assert not job.run(tmp_path, "scan", DAY, "test")["capture"]
    old = json.loads((tmp_path / job.QUEUE).read_text())["waiting"]
    details = [dict(rows[1], path="%FF"), dict(rows[0], path=quote(rows[0]["path"], safe=""))]
    monkeypatch.setattr(scan, "connection", lambda: nullcontext(with_meta(rows, details)))
    result = job.run(tmp_path, "scan", DAY, "test")
    assert [r["file_id"] for r in result["capture"]] == ["1"]
    assert result["capture"][0]["first_version"] == old["1"]["first_version"]
    assert result["capture"][0]["path"] == rows[0]["path"]
    state = json.loads((tmp_path / job.QUEUE).read_text())
    assert state["waiting"]["2"] == old["2"] and state["covered_through"] is None
    save(tmp_path, rows[0])
    assert job.run(tmp_path, "refresh", DAY, "test")["added"] == [rows[0]["path"].split("/")[-1]]
    assert not job.run(tmp_path, "refresh", DAY, "test")["added"]


def save(root, row):
    text = "第一段\n第二段\n"
    src = root.parent / "capture.txt"
    src.write_text(text, "utf-8")
    count, fingerprint = archive.visible_text_identity(text)
    result = archive.archive(Namespace(
        archive_root=root, source_path=row["path"], file_id=str(row["fsid"]), source_text=src,
        server_ctime=row["server_ctime"], server_mtime=row["server_mtime"], source_size=row["size"],
        duration_seconds=12, input_by="test", panel_characters=count, panel_fingerprint=fingerprint))
    return Path(result["manuscript"])


def test_paging_and_scope():
    rows = [video(n) for n in range(1, 14)] + [
        video(14, folder="/我的资源/其他"), video(15, name="收盘总结.mp4"),
        video(16, name="12.8量化解盘.mp4"), video(17, name="其他.mp4")]
    call = client(rows, pages={1: rows[:10], 2: rows[10:]})
    result = scan.discover(call, DAY, DAY, {})
    assert not result["issues"] and result["pages"] == 2
    assert len(result["items"]) == 14 and "16" in result["items"]
    assert "page_limit" in scan.discover(call, DAY, DAY, {}, max_pages=1)["issues"]
    assert "overlapping_pages" in scan.discover(
        client(rows, pages={1: rows, 2: rows}), DAY, DAY, {})["issues"]


def test_gap_and_date_window(tmp_path):
    state = job.initial(tmp_path)
    assert job.lower_bound(state, "2026-12-23") == DAY
    state["covered_through"] = "2026-12-22"
    assert job.lower_bound(state, "2026-12-23") == "2026-12-17"
    result = scan.discover(client([video()], wrong=True), DAY, DAY, {})
    index = job.reconcile(tmp_path, state, {}, DAY, result)
    assert index["covered_through"] == "2026-12-22"
    assert index["pending"][0]["reason"] == "metadata_pending"
    assert not scan.discover(client([video()]), "2026-12-20", "2026-12-21", {})["items"]
    assert scan.discover(client([video()]), "2026-12-20", "2026-12-21", state["waiting"])["items"]


def test_retry_and_handoff(tmp_path, monkeypatch):
    root = tmp_path / "root"
    row = video(name="江琪<img>#%.mp4")
    monkeypatch.setattr(scan, "connection", lambda: nullcontext(client([row])))
    assert job.run(root, "scan", DAY, "test")["capture"][0]["file_id"] == "1"
    job.run(root, "defer", DAY, "test", "1", "locked")
    assert not job.run(root, "scan", DAY, "test")["capture"]
    retry = job.run(root, "scan", "2026-12-20", "test")
    assert retry["capture"][0]["attempts"] == 1
    data = save(root, row)
    before = {p: p.read_bytes() for p in data.parent.iterdir()}
    assert job.run(root, "refresh", "2026-12-20", "test")["pending"] == 0
    entry = json.loads((root / "index.json").read_text())["items"][0]
    assert entry["kind"] == "补存" and entry["series"] == "江琪"
    assert root / entry["manuscript"] == data
    html = (root / "index.html").read_text()
    assert "<img>" not in html and "%23%25" in html
    assert not job.run(root, "refresh", "2026-12-20", "test")["added"]
    assert all(p.read_bytes() == raw for p, raw in before.items())
    data.write_text("changed")
    assert job.run(root, "refresh", DAY, "test")["ready"] == 0


def test_version_or_duplicate_is_not_readable(tmp_path):
    root = tmp_path / "root"
    save(root, video())
    changed = dict(video(), server_mtime=TIME + 100)
    state = job.initial(root)
    index = job.reconcile(root, state, {}, DAY, scan.discover(client([changed]), DAY, DAY, {}))
    assert not index["items"] and index["pending"][0]["reason"] == "version_review"
    save(root, dict(video(), server_ctime=TIME + 86400))
    assert all(p["reason"] == "duplicate_id" for p in job.local_records(root)[1])
    assert not job.local_records(root)[0]


def test_queue_loss_and_links(tmp_path):
    job.run(tmp_path, "refresh", DAY, "test")
    (tmp_path / job.QUEUE).unlink()
    with pytest.raises(ValueError):
        job.run(tmp_path, "refresh", DAY, "test")
    (tmp_path / job.QUEUE).symlink_to(tmp_path / "index.json")
    with pytest.raises(ValueError):
        job.run(tmp_path, "refresh", DAY, "test")


def test_local_history_is_separate_and_strict(tmp_path):
    root = tmp_path / "root"
    save(root, video(2, name="1.mp4", folder=archive.ALLOWED_REMOTE_FOLDERS[1]))
    save(root, video(3, name="other.mp4"))
    path = save(root, video()).parent / archive.RECEIPT
    record = json.loads(path.read_text())
    record["capture"]["raw_verbatim"] = "false"
    path.write_text(json.dumps(record))
    index = job.reconcile(root, job.initial(root), {}, DAY)
    assert not index["items"] and index["history"][0]["file_id"] == "2"
    assert index["pending"][0]["reason"] == "invalid_package"


def test_review_survives_transient_metadata_failure(tmp_path):
    state = job.initial(tmp_path)
    index = {}
    for i, wrong in enumerate([False, False, True, False]):
        changed = dict(video(), size=1024 if i == 0 else 2048)
        report = scan.discover(client([changed], wrong=wrong), DAY, DAY, state["waiting"])
        index = job.reconcile(tmp_path, state, index, DAY, report)
        assert state["waiting"]["1"]["reason"] == ("missing" if not i else "version_review")


def test_old_change_invalid_time_and_search_cap(tmp_path):
    save(tmp_path, video())
    known, _ = job.local_records(tmp_path)
    changed = dict(video(), size=4096)
    report = scan.discover(client([changed]), "2026-12-20", "2026-12-23", {}, known=known)
    assert "1" in report["items"]
    bad = dict(video(), server_mtime=10**100)
    result = scan.discover(client([bad]), DAY, DAY, {})
    assert result["issues"] and not result["items"]
    base = client([video()])

    def hit_cap(name, **kw):
        if name == "file_keyword_search":
            return dict(list=[video()] * 51, has_more=0)
        return base(name, **kw)

    assert "search_truncated" in scan.discover(hit_cap, DAY, DAY, {})["notes"]


def test_listing_shift_invalidates_coverage():
    calls = 0

    def unstable(name, **kw):
        nonlocal calls
        if name == "file_video_list" and kw["page"] == 1:
            calls += 1
            return dict(data=dict(list=[video(calls)]))
        return client([video()])(name, **kw)

    assert "listing_changed" in scan.discover(unstable, DAY, DAY, {})["issues"]


@pytest.mark.parametrize("field", ["server_ctime", "server_mtime", "size"])
def test_first_version_survives_failure_change_and_reversion(tmp_path, monkeypatch, field):
    root = tmp_path / "root"
    changed = dict(video())
    changed[field] += 12
    for i, (row, fail) in enumerate([(video(), False), (video(), True), (changed, False), (video(), False)]):
        monkeypatch.setattr(scan, "connection", lambda: nullcontext(client([row], wrong=fail)))
        result = job.run(root, "scan", DAY, "test")
        assert bool(result["capture"]) == (i == 0)
        saved = json.loads((root / job.QUEUE).read_text())["waiting"]["1"]
        assert saved["first_version"][field] == video()[field]
        if i >= 2:
            assert saved["reason"] == "version_review" and saved["conflict_version"][field] == changed[field]
    save(root, video())
    assert job.run(root, "refresh", DAY, "test")["ready"] == 0


def test_recovery_is_not_new(tmp_path, monkeypatch):
    root = tmp_path / "root"
    save(root, video())
    assert job.run(root, "refresh", DAY, "test")["added"] == ["江琪1212.mp4"]
    for fail in (True, False):
        monkeypatch.setattr(scan, "connection", lambda: nullcontext(client([video()], wrong=fail)))
        result = job.run(root, "scan", DAY, "test")
        assert not result["added"]
    assert result["recovered"] == ["江琪1212.mp4"]


def test_exact_lookups_continue_after_budget():
    rows = [video(n, name=f"江琪{n}.mp4") for n in range(1, 34)]
    looked_up = set()

    def sparse(name, **kw):
        if name == "file_keyword_search":
            if kw["key"].endswith(".mp4"):
                looked_up.add(kw["key"])
            return dict(list=[], has_more=0)
        return client(rows)(name, **kw)

    first = scan.discover(sparse, DAY, DAY, {})
    assert len(looked_up) == 20 and "lookup_limit" in first["issues"]
    scan.discover(sparse, DAY, DAY, {}, lookup_after=first["lookup_after"])
    assert len(looked_up) == 33


def test_retry_same_page_with_new_bridge(monkeypatch):
    calls, closed, pauses = [], [], []
    rows = [video(), video(2, "江琪1213.mp4")]
    base = client(rows, pages={1: rows[:1], 2: rows[1:]})

    @contextmanager
    def bridge():
        generation = len(closed)

        def call(name, **kw):
            if name == "file_video_list":
                calls.append((generation, kw["page"]))
                if kw["page"] == 2 and not generation:
                    raise TimeoutError("private text")
            return base(name, **kw)

        try:
            yield call
        finally:
            closed.append(generation)

    monkeypatch.setattr(scan, "_bridge", bridge)
    monkeypatch.setattr("time.sleep", pauses.append)
    with scan.connection() as read:
        result = scan.discover(read, DAY, DAY, {})
    assert calls == [(0, 1), (0, 2), (1, 2), (1, 3), (1, 1)]
    assert closed == [0, 1] and pauses == [1]
    assert not result["issues"] and len(result["items"]) == 2
    assert result["diagnostics"] == [dict(stage="listing", page=2, retries=1,
                                          error="timeout", recovered=True)]


def test_incomplete_listing_preserves_only_matching_previous(tmp_path, monkeypatch):
    root = tmp_path / "root"
    save(root, video())
    save(root, video(2))
    save(root, video(3))
    job.run(root, "refresh", DAY, "test")
    rows = [video(), dict(video(2), size=3333), video(3), video(4)]
    base = with_meta(rows, [rows[0], rows[1], rows[3]], pages={1: [video(8, "其他.mp4")]})
    pages, pauses = [], []

    def broken(name, **kw):
        if name == "file_video_list":
            pages.append(kw["page"])
            if kw["page"] == 2:
                raise ConnectionError("private text")
        return base(name, **kw)

    monkeypatch.setattr("time.sleep", pauses.append)
    monkeypatch.setattr(scan, "connection", lambda: nullcontext(broken))
    result = job.run(root, "scan", DAY, "test")
    assert pages == [1, 2, 2, 2, 2] and pauses == [1, 2, 4]
    assert not result["capture"] and result["ready"] == 1
    state = json.loads((root / job.QUEUE).read_text())
    assert state["covered_through"] is None and "private text" not in json.dumps(state)
    assert state["last_scan"]["diagnostics"] == [dict(stage="listing", page=2, retries=3,
                                                     error="transport", recovered=False)]
    assert state["last_scan"]["unlisted_local_ids"] == ["1"]
    assert {k: v["reason"] for k, v in state["waiting"].items()} == {
        "2": "version_review", "3": "metadata_pending", "4": "metadata_pending"}
    assert state["waiting"]["2"]["first_version"]["size"] == 1024
    assert state["waiting"]["2"]["conflict_version"]["size"] == 3333
    assert job.run(root, "refresh", DAY, "test")["ready"] == 1


def test_overlap_after_retry_cannot_advance(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _: None)
    base = client([video()], pages={1: [video()], 2: [video()]})
    attempts = []

    def flaky(name, **kw):
        if name == "file_video_list" and kw["page"] == 2:
            attempts.append(2)
            if len(attempts) == 1:
                raise ValueError("MCP unavailable")
        return base(name, **kw)

    result = scan.discover(flaky, DAY, DAY, {})
    assert attempts == [2, 2] and "overlapping_pages" in result["issues"]


def test_response_deadline_covers_partial_line(monkeypatch):
    import os

    clock = iter([0, 1, 41])
    r, w = os.pipe()
    with os.fdopen(r, "rb") as stream, os.fdopen(w, "wb") as writer, monkeypatch.context() as m:
        writer.write(b"{")
        writer.flush()
        m.setattr(scan.time, "monotonic", lambda: next(clock))
        with pytest.raises(TimeoutError):
            scan._response(stream)


def test_bridge_kills_stalled_child(monkeypatch):
    from io import BytesIO
    from unittest.mock import Mock

    proc = Mock(stdin=BytesIO(), stdout=BytesIO())
    proc.poll.return_value = None
    proc.wait.side_effect = [scan.subprocess.TimeoutExpired("node", 5), 0]
    monkeypatch.setattr(scan.subprocess, "Popen", lambda *a, **kw: proc)
    monkeypatch.setattr(scan, "_response", lambda stream: {"id": 999, "result": {}})
    with pytest.raises(ValueError, match="response error"), scan.connection() as call:
        call("file_video_list", page=1)
    proc.terminate.assert_called_once()
    proc.kill.assert_called_once()
    assert proc.wait.call_count == 2 and proc.stdin.closed and proc.stdout.closed


@pytest.mark.parametrize("overlap", [True, False])
def test_anomalous_page_cannot_hide_changed_local(tmp_path, monkeypatch, overlap):
    root = tmp_path / "root"
    save(root, video())
    job.run(root, "refresh", DAY, "test")
    other = video(5, "其他.mp4")
    changed = dict(video(), size=2048)
    base = client([video()], pages={1: [other]})
    pages = []

    def unstable(name, **kw):
        if name == "file_video_list":
            pages.append(kw["page"])
            if len(pages) == (2 if overlap else 3):
                return dict(data=dict(list=[other, changed]))
        return base(name, **kw)

    monkeypatch.setattr(scan, "connection", lambda: nullcontext(unstable))
    result = job.run(root, "scan", DAY, "test")
    state = json.loads((root / job.QUEUE).read_text())
    assert not result["capture"] and not result["ready"] and not state["covered_through"]
    assert not result["last_scan"]["unlisted_local_ids"]
    assert state["waiting"]["1"]["conflict_version"]["size"] == 2048


def test_two_observations_in_one_scan_stay_blocked(tmp_path):
    state = job.initial(tmp_path)
    original = video()
    other = dict(original, size=2048)
    report = scan.discover(client([original, other, original], pages={1: [original]}), DAY, DAY, {})
    job.reconcile(tmp_path, state, {}, DAY, report)
    report = scan.discover(client([original]), DAY, DAY, state["waiting"])
    job.reconcile(tmp_path, state, {}, DAY, report)
    item = state["waiting"]["1"]
    assert item["reason"] == "version_review"
    assert item["first_version"]["size"] == 1024
    assert item["conflict_version"]["size"] == 2048


def test_verified_rename_keeps_local_name_and_remote_evidence(tmp_path, monkeypatch):
    save(tmp_path, video())
    row = video(name="江琪1212新版名称.mp4")
    monkeypatch.setattr(scan, "connection", lambda: nullcontext(client([row])))
    result = job.run(tmp_path, "scan", DAY, "test")
    assert not result["capture"] and result["ready"] == 1
    assert result["last_scan"]["verified_renames"] == {"1": row["path"]}
    assert json.loads((tmp_path / "index.json").read_text())["items"][0]["filename"] == "江琪1212.mp4"


def test_malformed_row_does_not_erase_adjacent_conflict(tmp_path, monkeypatch):
    root = tmp_path / "root"
    save(root, video())
    save(root, video(2))
    job.run(root, "refresh", DAY, "test")
    other = video(5, "其他.mp4")
    pages = {1: [other], 2: [other, dict(video(), size=2048), {"fsid": 2, "path": video(2)["path"]}]}
    monkeypatch.setattr(scan, "connection", lambda: nullcontext(client([video(), video(2)], pages=pages)))
    result = job.run(root, "scan", DAY, "test")
    state = json.loads((root / job.QUEUE).read_text())
    assert not result["capture"] and not result["ready"] and not state["covered_through"]
    assert "invalid_listing_row" in result["last_scan"]["issues"]
    assert state["waiting"]["1"]["conflict_version"]["size"] == 2048
    assert state["waiting"]["2"]["reason"] == "metadata_pending"
