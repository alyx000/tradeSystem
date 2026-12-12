import csv
import hashlib
import json
import re
import sys
from pathlib import Path
from urllib.parse import unquote

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from qq_archive_index import INDEX, Catalogue, build
from qq_index_evidence import final_proofs


D1, D2 = "2026-12-05", "2026-12-06"


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(value, dict):
        value = json.dumps(value, ensure_ascii=False)
    path.write_bytes(value if isinstance(value, bytes) else value.encode("utf-8"))
    return path


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def seal(folder):
    lines = [f"{digest(p)}  {p.relative_to(folder)}\n" for p in sorted(folder.rglob("*"))
             if p.is_file() and p.name != "SHA256SUMS"]
    return write(folder / "SHA256SUMS", "".join(lines))


def media(day, rel, tm="17:38", source="沈淳", pos=1):
    p = write(day / rel, b"original")
    return dict(source=source, original_date=day.name, qq_time_anchor=tm, filename=p.name, path=rel,
                sha256=digest(p), bytes=p.stat().st_size, position_in_group=pos)


def view(root, work=None, extra=None):
    c = Catalogue(root, root / INDEX)
    c.collect()
    proofs, _ = final_proofs(root, work or root / "unused", root / INDEX, extra)
    return c.payload(proofs)


def attest(day, files, path):
    return write(path, dict(schema="qq-index.final-readback.v1", original_date=day.name,
                            final_readback_pass=True, reviewer="independent", manifest_sha256=digest(seal(day)),
                            media={f["path"]: f["sha256"] for f in files}))


def test_original_date_and_local_links_not_filename_or_run_date(tmp_path):
    root = tmp_path / "note"
    day = root / D1
    a = media(day, "QQ/沈淳/12.6 #&资料.png")
    b = media(day, "补存/沈淳/12.6 #&资料.png", tm="22:00")
    p = write(day / "QQ归档_首.json", {"run_date": D1, "saved": [a]})
    s = write(day / "QQ补存_续.json", {"run_date": D2, "saved": [b]})
    write(root / D2 / "QQ归档_今日.json", {"run_date": D2, "saved": [b]})
    rows = view(root)["rows"]
    assert len(rows) == 2 and {r["mode"] for r in rows} == {"首存", "补存"}
    assert {(r["day"], r["group"]) for r in rows} == {(D1, "沈淳")}
    for r in rows:
        assert "%23" in r["file"] and "%26" in r["file"]
        assert (root / INDEX / unquote(r["file"])).parent.name == "沈淳"
        assert (p if r["mode"] == "首存" else s).name in unquote(r["receipts"][0])


def test_final_requires_current_seal_reviewer_and_exact_item(tmp_path):
    root = tmp_path / "note"
    day = root / D2
    a, b = media(day, "QQ/沈淳/a.png"), media(day, "QQ/沈淳/b.png", pos=2)
    write(day / "QQ归档_当日.json", {"saved": [a, b], "independent_initial_pass": True, "status": "complete"})
    seal(day)
    assert {r["status"] for r in view(root)["rows"]} == {"待验收"}
    proof = attest(day, [a], tmp_path / "extract.json")
    stats = build(root, "USER", tmp_path / "runs", proof)
    assert stats["statuses"] == {"已终审": 1, "待验收": 1}
    assert view(root)["rows"][0]["proof"]
    assert (root / INDEX / unquote(view(root)["rows"][0]["proof"])).is_file()
    write(day / a["path"], b"changed!")
    assert all(r["status"] == "待验收" for r in view(root)["rows"])
    with pytest.raises(ValueError):
        build(root, "USER", tmp_path / "runs", proof)


def test_remote_initial_and_unbound_results_never_final(tmp_path):
    root, work = tmp_path / "note", tmp_path / "runs"
    day = root / D1
    record = media(day, "QQ/沈淳/a.png")
    write(day / "QQ归档_1.json", {"run_date": D1, "saved": [record]})
    sums = seal(day)
    final = work / f"qq-archive-{D1}/independent/final-readback.json"
    proof = {"final_pass": True, "dates": {D1: {"manifest_sha256": digest(sums)}},
             "accepted_media": [{"relative_path": record["path"], "sha256": record["sha256"]}]}
    write(final.with_name("initial.json"), proof)
    assert view(root, work)["rows"][0]["status"] == "待验收"
    write(final, {**proof, "repair_items": ["not finished"]})
    assert view(root, work)["rows"][0]["status"] == "待验收"
    for other in ({"status": "pass", "final_readback_status": "failed"}, {"stage": "independent_initial"},
                  {"media_acceptance_status": "not_run_no_new_downloaded_media"}, {"accepted_media": []}):
        write(final, {**proof, **other})
        assert view(root, work)["rows"][0]["status"] == "待验收"
    write(final, {k: v for k, v in proof.items() if k != "accepted_media"})
    assert view(root, work)["rows"][0]["status"] == "待验收"
    write(final, proof)
    assert view(root, work)["rows"][0]["status"] == "已终审"
    write(day / "extra.tmp", "interrupted")
    assert view(root, work)["rows"][0]["status"] == "待验收"


def test_damaged_and_not_landed_are_distinct_and_have_receipts(tmp_path):
    root, day = tmp_path / "note", tmp_path / "note" / D1
    bad = media(day, "补存/沈淳/damaged.pdf")
    late = dict(source="沈淳", original_date=D1, qq_time_anchor="21:14", kind="image",
                ordinals=[1], status="partial")
    write(day / "QQ归档_1.json", {"landed_validation_pending": [dict(bad, validation={
        "status": "validation_pending", "reason": "压缩流损坏"})]})
    write(root / D2 / "QQ归档_2.json", {"known_pending": [late], "pending": [
        dict(source="其他", status="source_failed", unknown_media_count=None)]})
    receipt = attest(day, [bad], tmp_path / "extract.json")
    rows = view(root, extra=receipt)["rows"]
    assert len(rows) == 2
    retained, missing = sorted(rows, key=lambda r: r["status"], reverse=True)
    assert retained["name"] == "damaged.pdf" and retained["file"] and retained["status"] == "待验收"
    assert missing["day"] == D1 and missing["file"] is None and missing["status"] == "待补"
    assert D2 in missing["receipts"][0] and missing["time"] == "21:14"


def test_pending_resolves_only_to_its_own_source_minute_and_kind(tmp_path):
    root, day = tmp_path / "note", tmp_path / "note" / D1
    q = dict(source="沈淳", original_date=D1, qq_time_anchor="17:38", kind="image", ordinals=[1, 2])
    write(root / D2 / "QQ归档_2.json", {"known_pending": [q, dict(q, source="祝超", ordinals=[1]),
                                                   dict(q, qq_time_anchor="17:39", ordinals=[1])]})
    write(day / "QQ补存_1.json", {"saved": [media(day, "补存/沈淳/a.mp3"),
                                         media(day, "补存/沈淳/b.png", pos=2),
                                         media(day, "补存/沈淳/c.png", pos=3)]})
    rows = view(root)["rows"]
    assert len(rows) == 5
    assert {(r["group"], r["time"]) for r in rows if r["status"] == "待补"} == {("祝超", "17:38"), ("沈淳", "17:39")}
    assert all(len(r["receipts"]) == 2 for r in rows if r["kind"] == "图片" and r["file"])


def test_history_and_unrelated_content_never_folded_into_qq(tmp_path):
    root, day = tmp_path / "note", tmp_path / "note" / D1
    write(day / "QQ归档记录.md", """## 已归档图片
- 沈淳 10:11：2 张
  - one.png
  - two.png
## 已归档文件
- 鞠磊：three.pdf
- 革 匊 老 天天向上：three.pdf
## 网盘分享
- 沈淳：skip.mp4
""")
    for name in ("one.png", "two.png", "three.pdf", "skip.mp4", "unrelated.pdf", "_intake/private.png"):
        write(day / name, b"x")
    rows = view(root)["rows"]
    assert len(rows) == 4 and {r["name"] for r in rows} == {"one.png", "two.png", "three.pdf"}
    assert {(r["group"], r["time"]) for r in rows if r["kind"] == "图片"} == {("沈淳", "10:11")}
    assert {r["group"] for r in rows if r["name"] == "three.pdf"} == {"鞠磊", "革 匊 老 天天向上"}


def test_legacy_csv_and_text_only_receipt(tmp_path):
    root, day = tmp_path / "note", tmp_path / "note" / D1
    one = media(day, "补存/联合会话/a.pdf")
    table = day / "补存媒体清单.csv"
    with table.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["来源会话", "原消息日期", "原消息时间", "文件名", "正式相对路径", "SHA256"])
        w.writerow(["联合会话", D1, "11:24批次", "a.pdf", one["path"], one["sha256"]])
    doc = write(root / D2 / "QQ归档中断_当日.md", "来源不可读，数量未知")
    result = view(root)
    assert len(result["rows"]) == 1
    assert result["rows"][0]["group"] == "炜炜道来、研报点金、直播精选"
    assert unquote(result["days"][0]["docs"][0]).endswith(doc.name)


def test_safe_paths_encoded_data_and_no_changes_to_any_date(tmp_path):
    root, day = tmp_path / "note", tmp_path / "note" / D1
    one = media(day, "QQ/沈淳/one.pdf", source="</script><iframe>")
    escaped = write(tmp_path / "outside.pdf", b"outside")
    (day / "link.pdf").symlink_to(escaped)
    write(day / "QQ归档_1.json", {"saved": [one, dict(one, path="../outside.pdf"),
             dict(one, path=str(escaped)), dict(one, path="link.pdf", filename="link.pdf")]})
    sums = seal(day)
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in day.rglob("*") if p.is_file()}
    build(root, "USER", tmp_path / "work")
    html = (root / INDEX / "index.html").read_text()
    raw = re.search(r'<script id="catalog" type="application/json">(.*?)</script>', html, re.S)[1]
    assert "</script>" not in raw and json.loads(raw)["rows"][0]["group"] == "</script><iframe>"
    assert len([r for r in json.loads(raw)["rows"] if r["file"]]) == 1
    build(root, "USER", tmp_path / "work")
    assert sums in before and before == {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in day.rglob("*") if p.is_file()}
    with pytest.raises(ValueError):
        build(day, "USER")


def test_output_collision_or_redirect_and_dry_run(tmp_path):
    root = tmp_path / "note"
    write(root / D1 / "QQ归档记录.md", "历史记录")
    assert build(root, "USER", tmp_path, dry_run=True)["entries"] == 0
    assert not (root / INDEX).exists()
    (root / INDEX).symlink_to(root / D1, target_is_directory=True)
    with pytest.raises(ValueError):
        build(root, "USER", tmp_path)
    (root / INDEX).unlink()
    foreign = write(root / INDEX / "index.html", "原有用户页面")
    with pytest.raises(ValueError):
        build(root, "USER", tmp_path)
    assert foreign.read_text() == "原有用户页面"


@pytest.mark.parametrize("damage", ["validation_pending", "damaged", "format_failed"])
def test_conflicting_source_claim_and_named_damaged_item_never_pass(tmp_path, damage):
    root = tmp_path / "note"
    day = root / D1
    a = media(day, "QQ/沈淳/a.pdf")
    b = media(day, "b.pdf", tm="14:16")
    write(day / "QQ归档_1.json", {"saved": [a, dict(a, source="祝超"), b]})
    write(root / D2 / "QQ归档_2.json", {"historical_pending": [
        dict(source="沈淳", original_date=D1, filename="b.pdf", original_time="14:16",
             status=damage, note="保留损坏原件")]})
    rows = view(root, extra=attest(day, [a, b], tmp_path / "review.json"))["rows"]
    assert len(rows) == 3 and {r["status"] for r in rows} == {"待验收"}
    assert {r["reason"] for r in rows if r["name"] == "a.pdf"} == {"同一原件的来源会话记录不一致，待核对来源回执"}
    assert next(r["reason"] for r in rows if r["name"] == "b.pdf") == "保留损坏原件"


@pytest.mark.parametrize("cites_path", [False, True])
def test_same_name_different_slot_keeps_pending_and_explicit_supplement_kind(tmp_path, cites_path):
    root = tmp_path / "note"
    day = root / D1
    a = media(day, "沈淳/a.pdf")
    write(day / ("QQ归档_1.json" if cites_path else "QQ补存_1.json"), {"run_date": D2, "saved": [a]})
    pending = dict(source="沈淳", original_date=D1, filename="a.pdf", original_time="17:38", ordinals=[2])
    if cites_path:
        pending["path"] = a["path"]
    write(root / D2 / "QQ补存_2.json", {"known_pending": [pending]})
    rows = view(root)["rows"]
    assert {(r["order"], r["mode"], bool(r["file"])) for r in rows} == {
        ("1", "首存" if cites_path else "补存", True), ("2", "待补存", False)}


def test_csv_uses_its_source_receipt_run_not_the_media_date(tmp_path):
    root, work = tmp_path / "note", tmp_path / "runs"
    day = root / D1
    a = media(day, "补存/沈淳/a.pdf")
    final = work / f"qq-archive-{D2}/independent/final-readback.json"
    table = write(day / "补存媒体清单.csv", "source,original_date,relative_path,sha256\n"
                  f"沈淳,{D1},{a['path']},{a['sha256']}\n")
    source = write(day / "来源边界_1.json", dict(run_date=D2, saved_this_date=[a],
                   independent_final_readback_receipt=str(final)))
    write(final, {"final_readback_status": "pass", "dates": {D1: {"manifest_sha256": digest(seal(day))}},
                  "initial_audit_scope": "逐件格式验收与同批原件绑定", "counts": {"by_date": {D1: 1}}})
    (r,) = view(root, work)["rows"]
    assert r["day"] == D1 and r["status"] == "已终审"
    assert {Path(unquote(h)).name for h in r["receipts"]} == {table.name, source.name}
    assert Path(unquote(r["proof"])).name == final.name


@pytest.mark.parametrize("case", ["failed_day", "failed_item", "wrong_source", "pass"])
def test_final_requires_day_item_and_source_to_agree(tmp_path, case):
    root, work = tmp_path / "note", tmp_path / "runs"
    a = media(root / D1, "a.pdf")
    write(root / D1 / "QQ归档_1.json", {"saved": [a]})
    h = digest(seal(root / D1))
    entry = {"path": a["path"], "sha256": a["sha256"], "source": a["source"]}
    report = {"final_pass": True, "manifest_sha256": h, "dates": {D1: {"manifest_sha256": h}},
              "media_results": [entry]}
    if case == "failed_day":
        report["dates"][D1]["final_readback_pass"] = False
    if case == "failed_item":
        report["media_readback"] = [dict(entry, status="failed")]
    if case == "wrong_source":
        entry["source"] = "祝超"
    write(work / f"qq-archive-{D1}/independent/final-readback.json", report)
    assert view(root, work)["rows"][0]["status"] == ("已终审" if case == "pass" else "待验收")


def test_conditional_refresh_follows_changes_not_counts_or_requester(tmp_path):
    root, work = tmp_path / "note", tmp_path / "runs"
    day = root / D1
    a = media(day, "沈淳/a.pdf")
    b = media(day, "补存/沈淳/b.pdf", pos=2)
    proof_file = tmp_path / "review.json"
    target = root / INDEX / "index.html"

    def refresh(**kwargs):
        return build(root, "automation:qq", work, if_changed=True, **kwargs)

    def frozen():
        return {p: (p.stat().st_ino, p.stat().st_mtime_ns, digest(p)) for p in day.rglob("*") if p.is_file()}

    write(day / "QQ归档_1.json", {"saved": [a]})
    assert refresh(dry_run=True)["index_action"] == "would_update" and not target.exists()
    build(root, "USER", work)
    first = target.stat()
    assert refresh()["index_action"] == "unchanged"
    assert (target.stat().st_ino, target.stat().st_mtime_ns) == (first.st_ino, first.st_mtime_ns)
    write(day / "QQ补存_2.json", {"run_date": D2, "saved": [b]})
    assert refresh()["statuses"] == {"待验收": 2}
    # The independent result arrives later, with no new download or increase in item count.
    proof = attest(day, [a, b], proof_file)
    before = frozen()
    assert refresh(extra=proof)["statuses"] == {"已终审": 2}
    stamped = target.stat().st_mtime_ns
    assert refresh(extra=proof)["index_action"] == "unchanged" and target.stat().st_mtime_ns == stamped
    assert frozen() == before
    write(day / a["path"], b"changed")
    before = frozen()
    assert refresh(dry_run=True)["index_action"] == "would_update" and target.stat().st_mtime_ns == stamped
    assert refresh()["statuses"] == {"待验收": 2}
    assert frozen() == before
    # A change in a row matters even with identical totals and identical status counts.
    write(day / "QQ归档_1.json", {"saved": [dict(a, qq_time_anchor="18:44")]})
    before = frozen()
    result = refresh()
    assert result["index_action"] == "updated" and result["statuses"] == {"待验收": 2}
    assert "18:44" in target.read_text() and frozen() == before


def test_refresh_failure_keeps_last_index_and_historical_manifest(tmp_path):
    root, work = tmp_path / "note", tmp_path / "runs"
    day = root / D1
    a = media(day, "沈淳/a.pdf")
    write(day / "QQ归档_1.json", {"saved": [a]})
    proof = attest(day, [a], tmp_path / "review.json")
    build(root, "USER", work, extra=proof)
    target, sums = root / INDEX / "index.html", day / "SHA256SUMS"
    old = (target.read_bytes(), target.stat().st_mtime_ns, sums.read_bytes(), sums.stat().st_mtime_ns)
    write(proof, dict(json.loads(proof.read_bytes()), reviewer="different"))
    with pytest.raises(ValueError, match="拒绝覆盖"):
        build(root, "automation:qq", work, extra=proof, if_changed=True)
    with pytest.raises(ValueError, match="拒绝覆盖"):
        build(root, "automation:qq", work, extra=proof, dry_run=True)
    assert (target.read_bytes(), target.stat().st_mtime_ns, sums.read_bytes(), sums.stat().st_mtime_ns) == old


def test_additive_final_reviews_preserve_first_receipt_and_frozen_directory(tmp_path):
    root, work = tmp_path / "note", tmp_path / "runs"
    day = root / D1
    a, b = media(day, "沈淳/a.pdf"), media(day, "沈淳/b.pdf", pos=2)
    write(day / "QQ归档_1.json", {"saved": [a, b]})
    first = attest(day, [a], tmp_path / "first.json")
    orig = {p: (digest(p), p.stat().st_mtime_ns) for p in day.rglob("*") if p.is_file()}
    assert build(root, "USER", work, extra=first)["statuses"] == {"已终审": 1, "待验收": 1}
    evidence_dir = root / INDEX / "终审回执"
    (original_receipt,) = evidence_dir.glob("*.json")
    original_sig = original_receipt.stat().st_mtime_ns, digest(original_receipt)
    second = write(tmp_path / "second.json", dict(json.loads(first.read_bytes()), media={
        a["path"]: a["sha256"], b["path"]: b["sha256"]}))
    for dry, expected in [(True, "would_update"), (False, "updated"), (False, "unchanged")]:
        stats = build(root, "automation:qq", work, extra=second, if_changed=True, dry_run=dry)
        assert stats["index_action"] == expected and stats["statuses"] == {"已终审": 2}
        assert len(list(evidence_dir.glob("*.json"))) == (1 if dry else 2)
    refs = {r["name"]: root / INDEX / unquote(r["proof"]) for r in view(root, work)["rows"]}
    assert refs["a.pdf"] == original_receipt and refs["b.pdf"].read_bytes() == second.read_bytes()
    assert original_sig == (original_receipt.stat().st_mtime_ns, digest(original_receipt))
    assert build(root, "automation:qq", work, if_changed=True)["index_action"] == "unchanged"
    assert orig == {p: (digest(p), p.stat().st_mtime_ns) for p in day.rglob("*") if p.is_file()}


def test_interrupted_publish_can_retry_without_rearchiving(tmp_path, monkeypatch):
    root, work = tmp_path / "note", tmp_path / "runs"
    day = root / D1
    a = media(day, "沈淳/a.pdf")
    write(day / "QQ归档_1.json", {"saved": [a]})
    build(root, "USER", work)
    target = root / INDEX / "index.html"
    old_page = target.read_bytes()
    receipt = attest(day, [a], tmp_path / "review.json")
    original = {p: (digest(p), p.stat().st_mtime_ns) for p in day.rglob("*") if p.is_file()}

    def fail_replace(src, dst):
        assert dst == target
        raise OSError("模拟索引发布失败")

    with monkeypatch.context() as m:
        m.setattr("qq_archive_index.os.replace", fail_replace)
        with pytest.raises(OSError, match="发布失败"):
            build(root, "automation:qq", work, extra=receipt, if_changed=True)
    assert target.read_bytes() == old_page
    assert {p.name for p in target.parent.iterdir()} == {"终审回执", "index.html"}
    result = build(root, "automation:qq", work, if_changed=True)
    assert result["index_action"] == "updated" and result["statuses"] == {"已终审": 1}
    assert original == {p: (digest(p), p.stat().st_mtime_ns) for p in day.rglob("*") if p.is_file()}
