"""Evidence-bound temporary files only. No path or deletion list from the command line."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import struct
import sys
import tempfile
import time
import uuid
import wave
from collections import Counter
from contextlib import ExitStack, contextmanager
from pathlib import Path
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from automations import cache_cleanup as cache
import baidu_course_manuscript as course
import qq_archive_index as qq
import qq_archive_qa as qa
from qq_index_evidence import compact_receipt, json_doc, regular, rejects_review, sha

PRIVATE = Path("/private/tmp")
DAY = 86400
SESSION = re.compile(r"qq-(\d{8})(?:-final|-late)?\.[A-Za-z0-9]{6,12}")
TEXT = re.compile(r"baidu-course-(?:pilot|capture|\d{4}|\d{8})\.[a-zA-Z0-9]{6,12}")
CAPTURE = re.compile(r"capture-([1-9][0-9]{0,19})\.txt")
DAYS = {"QQ副本": 3, "解码": 1, "渲染": 1, "文稿副本": 1}
REPORTS = ("inspection.json", "inspection-ready.json", "retry.json")


def identity(st):
    return (st.st_dev, st.st_ino, st.st_ctime_ns, st.st_mtime_ns, st.st_size, st.st_blocks * 512)


def stamp(path):
    if not regular(path):
        raise ValueError("不是本地普通文件")
    return identity(path.lstat())


def safe_dir(path):
    return (not path.is_symlink() and path.is_dir() and path.resolve() == path
            and path.stat().st_uid == os.getuid() and not path.stat().st_mode & 0o022)


@contextmanager
def private_parent(path, base):
    if base != PRIVATE or path.is_absolute() or ".." in path.parts:
        raise ValueError("只允许临时区相对路径")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(base, flags)
    try:
        for part in path.parts[:-1]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def saved_items(doc):
    for row in doc.get("saved", []):
        if (isinstance(row, dict) and row.get("status") in (None, "pass", "verified", "ready")
                and not rejects_review(row) and isinstance(row.get("validation", {}), dict)
                and not rejects_review(row.get("validation", {}))):
            yield row


def sealed_records(folder, entries):
    """An unrelated JSON file covered by a manifest is not a sealed batch."""
    for name, digest in entries.items():
        match = re.fullmatch(r"QQ-archive-seal-([a-f0-9]{32})\.json", name)
        if not match:
            continue
        checkpoint = folder / name
        seal = json_doc(checkpoint)
        batch = match[1]
        if (seal.get("batch_id") != batch or seal.get("original_date") != folder.name
                or sha(checkpoint) != digest):
            continue
        record, audit = seal.get("archive_record"), seal.get("audit_record")
        if (not isinstance(record, str) or not isinstance(audit, str)
                or not re.fullmatch(r"QQ(?:归档|补存)_[^/]+\.json", record)
                or not re.fullmatch(r"QQ[^/]*独立对抗校验[^/]*\.md", audit)):
            continue
        if any(n not in entries or entries[n] != seal.get(k + "_sha256")
               or sha(folder / n) != entries[n]
               for n, k in ((record, "archive_record"), (audit, "audit_record"))):
            continue
        doc = json_doc(folder / record)
        binding = f"QQ_ARCHIVE_BATCH {batch} {folder.name} {entries[record]}"
        if (doc.get("batch_id") != batch or doc.get("original_date") != folder.name
                or doc.get("input_by") != "automation:qq" or doc.get("pending_slots") != []
                or rejects_review(doc) or doc.get("status") not in
                {"partial", "verified", "complete", "supplement_verified", "success"}
                or (folder / audit).read_text().splitlines().count(binding) != 1):
            continue
        rows = list(saved_items(doc))
        if (not rows or len(rows) != len(doc["saved"]) or len(rows) != doc.get("copies")
                or len({r.get("slot") for r in rows}) != len(rows)
                or len({r.get("path") for r in rows}) != len(rows)):
            continue
        yield batch, rows, [checkpoint, folder / record, folder / audit]


def evidence(home, work):
    # A partial source scan can contain valid individual files. Require a separate
    # positive, per-file final receipt on the CURRENT seal, not a batch status.
    output = home / qq.INDEX
    catalogue = qq.Catalogue(home, output)
    catalogue.collect()
    seals, _ = qq.final_proofs(home, work, output)
    accepted = {}
    for item in catalogue.payload(seals)["rows"]:
        if item["status"] != "已终审" or not item["proof"] or not item["file"]:
            continue
        day = item["day"]
        rel = Path(unquote(item["file"])).relative_to(Path("..") / day).as_posix()
        proof = Path(os.path.normpath(output / unquote(item["proof"])))
        if proof.parent != output / "终审回执":
            continue
        date, digest, media = compact_receipt(json_doc(proof))
        sums = home / day / "SHA256SUMS"
        if (date == day and digest == sha(sums) and media.get(rel) == seals[day][0][rel]):
            accepted[day, rel] = [home / day / rel, sums, proof]
    batches, audio = {}, {}
    for day, (entries, _, drift) in seals.items():
        if drift:
            continue
        for batch, rows, guards in sealed_records(home / day, entries):
            for row in rows:
                rel, slot = row["path"], row["slot"]
                refs = accepted.get((day, rel))
                if (not refs or row["original_date"] != day or row["filename"] != refs[0].name
                        or row["bytes"] != refs[0].stat().st_size or entries[rel] != row["sha256"]
                        or not qa.SLOT.fullmatch(slot) or not rel.startswith(("QQ/", "补存/"))):
                    continue
                val = row.get("validation", {})
                if refs[0].suffix.lower() in {".mp3", ".m4a", ".aac"}:
                    if (val.get("pcm_read_eof") is not True or val.get("audio_tracks") != 1
                            or val.get("video_tracks") != 0 or not qa.SHA.fullmatch(val.get("pcm_sha256", ""))
                            or val.get("pcm_frames", 0) <= 0 or val.get("sample_rate", 0) <= 0
                            or val.get("channels", 0) <= 0 or val.get("pcm_bits") != 16
                            or val["pcm_frames"] * val["channels"] * 2 != val.get("pcm_bytes")):
                        continue
                    audio[batch, day, slot] = (rel, val["pcm_bytes"], val["pcm_sha256"],
                                               val["sample_rate"], val["channels"], val["pcm_bits"])
                elif val.get("visual_check") is not True:
                    continue
                elif val.get("format") == "PDF":
                    if (not val.get("strict_parse") or not val.get("pages") or val.get("blank_pages") != []
                            or val["pages"] != val.get("rendered_pages")):
                        continue
                elif not val.get("complete_decode") or val.get("flat_frames") != []:
                    continue
                batches[batch, day, slot] = row, refs + guards
    return batches, audio


def pcm_identity(path):
    digest = hashlib.sha256()
    size = 0
    try:
        # Only an exact PCM WAV layout, optionally with Apple's zero-filled alignment chunk.
        with path.open("rb") as f:
            magic, length, kind = struct.unpack("<4sI4s", f.read(12))
            if magic != b"RIFF" or kind != b"WAVE" or length + 8 != path.stat().st_size:
                return None
            tag, n = struct.unpack("<4sI", f.read(8))
            if tag != b"fmt " or n != 16:
                return None
            codec, channels, rate, speed, align, bits = struct.unpack("<HHIIHH", f.read(n))
            if (codec != 1 or not channels or not rate or bits != 16
                    or align != channels * 2 or speed != rate * align):
                return None
            tag, n = struct.unpack("<4sI", f.read(8))
            if tag == b"FLLR":
                if n not in (4020, 4044) or any(f.read(n)):
                    return None
                tag, n = struct.unpack("<4sI", f.read(8))
            if tag != b"data" or f.tell() + n != length + 8:
                return None
        with wave.open(str(path), "rb") as wav:
            total = wav.getnframes() * wav.getsampwidth() * wav.getnchannels()
            while block := wav.readframes(65536):
                size += len(block)
                digest.update(block)
    except (EOFError, struct.error, wave.Error):
        return None
    if not size or size != total or size != n:
        return None
    return size, digest.hexdigest(), rate, channels, bits


class Plan:
    def __init__(self, root, now, scope="weekly", session=None):
        self.root, self.now = root, now
        self.scope, self.session = scope, session
        self.selected = {}
        self.skipped = Counter()

    def eligible(self, path, kind):
        if not regular(path):
            return False
        s = path.lstat()
        if s.st_uid != os.getuid() or s.st_nlink != 1 or not s.st_size or s.st_mode & 0o022:
            self.skipped["文件属性"] += 1
            return False
        age = DAYS[kind] * DAY if self.scope == "weekly" else 0
        if max(s.st_mtime, s.st_ctime) >= self.now - age:
            self.skipped["保留期"] += 1
            return False
        return True

    def add(self, path, kind, before, guards):
        if stamp(path) != before:
            raise OSError("中间文件已变化")
        self.selected[path] = kind, before, {str(g): stamp(g) for g in guards}

    def compare(self, path, expected, kind, refs):
        if self.eligible(path, kind):
            before = stamp(path)
            if sha(path) == expected:
                self.add(path, kind, before, refs)
            else:
                self.skipped["内容不符"] += 1

    def wave(self, path, expected, refs):
        if not self.eligible(path, "解码"):
            return
        before = stamp(path)
        actual = pcm_identity(path)
        if actual and actual == expected:
            self.add(path, "解码", before, refs)
        else:
            self.skipped["终审PCM不符"] += 1

    def batch(self, folder, batches, audio):
        plan, stage = folder / "plan.json", folder / "media"
        if not regular(plan) or not safe_dir(stage):
            return
        doc = json_doc(plan)
        if (doc.get("stage") != str(stage) or doc.get("status") != "registered"
                or doc.get("input_by") != "automation:qq"
                or doc.get("stage_identity") != qa.identity(stage)):
            self.skipped["未绑定登记"] += 1
            return
        reports = [folder / n for n in REPORTS
                   if os.path.lexists(folder / n)]
        if not reports:
            self.skipped["缺验收报告"] += 1
            return
        if not all(regular(p) for p in reports):
            self.skipped["异常验收文件"] += 1
            return
        reports.sort(key=lambda p: p.stat().st_mtime_ns)
        if len({p.stat().st_mtime_ns for p in reports}) != len(reports):
            self.skipped["复验顺序不明"] += 1
            return
        # Only the last complete slot inventory can authorize cleanup. Never merge
        # an older pass with a newer failure or a different version of that slot.
        seen = {}
        for inspection in reports:
            report = json_doc(inspection)
            if (not doc.get("batch_id") or doc["batch_id"] != report.get("batch_id")
                    or report.get("stage") != str(stage)
                    or len(report["items"]) != len(doc["slots"])
                    or {x["slot"] for x in report["items"]} != set(doc["slots"])
                    or report.get("input_by") != doc["input_by"]):
                self.skipped["验收报告不匹配"] += 1
                return
            for item in report["items"]:
                signature = tuple(item.get(k) for k in ("original_date", "path", "bytes", "sha256"))
                if seen.setdefault(item["slot"], signature) != signature:
                    self.skipped["复验身份冲突"] += 1
                    return
        review = Path(report["review_dir"])
        if (review.parent != folder / "scratch" or not re.fullmatch(r"qq-review-[\w-]+", review.name)
                or not safe_dir(review)):
            return
        with tempfile.TemporaryDirectory(dir=PRIVATE, prefix="verified-render-") as scratch:
            self.review(doc, report, stage, review, batches, audio, [plan, *reports], Path(scratch))

    def review(self, doc, report, stage, review, batches, audio, refs, scratch):
        # Reproduce the render bytes from the proven formal source. A PNG header
        # or a filename in a temporary inspection report alone is not evidence.
        tiles, sheet_refs = [], list(refs)
        complete = not report.get("pending")
        for check in report["items"]:
            slot = check["slot"]
            bound = doc["slots"].get(slot)
            day = check.get("original_date")
            match = batches.get((doc["batch_id"], day, slot))
            if (not bound or not qa.SLOT.fullmatch(slot) or day != bound["original_date"]
                    or not match or check.get("status") not in {"machine_pass", "visual_pending"}):
                self.skipped["未通过或未绑定槽位"] += 1
                complete = False
                continue
            row, guards = match
            name = row["filename"]
            src = stage / slot / name
            if (Path(name).name != name or check.get("path") != slot + "/" + name
                    or check.get("sha256") != row["sha256"] or check.get("bytes") != row["bytes"]
                    or not safe_dir(src.parent) or bound["directory_identity"] != qa.identity(src.parent)):
                complete = False
                continue
            formal, val = guards[0], row["validation"]
            links = refs + guards
            if (check["status"] == "machine_pass") != (val.get("pcm_read_eof") is True):
                complete = False
                continue
            if val.get("pcm_read_eof") is True:
                expected = audio.get((doc["batch_id"], day, slot))
                if (not expected or expected[0] != row["path"]
                        or any(check["validation"].get(k) != val[k] for k in
                               ("pcm_sha256", "pcm_read_eof", "pcm_bytes", "sample_rate", "channels", "pcm_bits"))):
                    self.skipped["验收音频参数不符"] += 1
                    complete = False
                    continue
            if src.exists() and (not regular(src) or sha(src) != row["sha256"]):
                self.skipped["副本不符"] += 1
                complete = False
                continue
            self.compare(src, row["sha256"], "QQ副本", links)
            if not safe_dir(review / slot):
                complete = False
                continue
            if val.get("pcm_read_eof") is True:
                for n in ("pcm.wav", "retry.wav"):
                    self.wave(review / slot / n, expected[1:], links)
                independent = stage.parent / "independent" / slot / (row["sha256"] + ".wav")
                if safe_dir(independent.parent):
                    self.wave(independent, expected[1:], links)
                continue
            sheet_refs.extend(guards)
            try:
                if val["format"] == "PDF":
                    work = scratch / slot
                    work.mkdir()
                    pages = qa.inspect_pdf(formal, work, slot=slot, tiles=tiles)
                    if (pages["render_files"] != check["validation"].get("render_files")
                            or pages["pages"] != val["pages"] or pages["blank_pages"]):
                        complete = False
                        continue
                    for render in pages["render_files"]:
                        self.compare(review / render, sha(scratch / render), "渲染", links)
                elif report.get("review_sheets"):
                    qa.image_story(formal, tile_prefix=slot, tiles=tiles, expected=val["format"])
            except (ValueError, OSError, qa.av.MediaError):
                self.skipped["渲染无法重现"] += 1
                complete = False
        if complete and tiles and report.get("review_sheets"):
            sheets = qa.review_sheets(scratch, tiles)
            if sheets == report["review_sheets"]:
                for name in sheets:
                    self.compare(review / name, sha(scratch / name), "渲染", sheet_refs)

    def text(self, p, root, fid):
        if not self.eligible(p, "文稿副本"):
            return
        before = stamp(p)
        index, queue = root / "index.json", root / "待处理.json"
        if not regular(index) or not regular(queue):
            return
        digest = sha(p)
        idx, state = json_doc(index), json_doc(queue)
        rows = [e for e in idx["items"] if e["status"] == "ready" and e["sha256"] == digest and e["file_id"] == fid]
        if len(rows) != 1:
            self.skipped["无唯一正式文稿"] += 1
            return
        row = rows[0]
        if (state["waiting"] or idx["pending"] or state["local_issues"]
                or row.get("read_key") != fid + ":" + digest or row.get("remote_check")
                or row.get("historical") is not False or state["last_scan"] != idx["last_scan"]
                or state["last_scan"]["issues"]):
            self.skipped["文稿待验"] += 1
            return
        original = root / row["manuscript"]
        if not regular(original) or not original.is_relative_to(root) or ".." in original.parts:
            return
        receipt = original.parent / course.RECEIPT
        record = course.verify(original.parent)
        src = record["source"]
        if (original.name == course.MANUSCRIPT and receipt == root / row["receipt"]
                and 0 <= receipt.stat().st_mtime_ns - max(before[2:4]) <= DAY * 10**9
                and src["server_ctime"] == row["server_ctime"] and src["size_bytes"] == row["size"]
                and src["netdisk_modified_at"] == row["modified_at"]
                and src["filename"] == row["filename"] and row["archive_date"] == record["archive_date"]
                and record["acceptance"]["panel_text_matched"] is True and record["capture"]["raw_verbatim"] is True
                and record["capture"]["method"] == "baidu_netdisk_official_manuscript_clipboard"
                and Path(src["path"]).parent == Path(course.REMOTE_FOLDER)
                and src["file_id"] == fid and record["capture"]["sha256"] == digest
                and course.package_path(root, src["path"], fid, src["server_ctime"]) == original.parent):
            self.add(p, "文稿副本", before, [original, receipt, index, queue])

    def scan(self, home, private):
        batches, audio = ({}, {}) if self.scope == "baidu" else evidence(home, self.root / "tmp")
        folders = [private / self.session] if self.session else sorted(private.iterdir())
        for folder in folders:
            if SESSION.fullmatch(folder.name) and safe_dir(folder):
                self.batch(folder, batches, audio)
            elif TEXT.fullmatch(folder.name) and safe_dir(folder):
                for p in sorted(folder.iterdir()):
                    match = CAPTURE.fullmatch(p.name)
                    if match:
                        self.text(p, home / "网盘课程文稿", match[1])
                    elif p.suffix == ".txt":
                        self.skipped["无网盘文件ID"] += 1
            elif (not self.session and folder.name.startswith(("qq-independent-", "qq-audit"))
                  and safe_dir(folder) and any(folder.rglob("*.wav"))):
                self.skipped["独立解码目录无批次绑定"] += 1


def remove_checked(fd, name, before):
    # An atomic rename isolates the entry before unlink. Never unlink a replacement at the original path.
    private = ".cache-cleanup-" + uuid.uuid4().hex
    os.mkdir(private, mode=0o700, dir_fd=fd)
    isolated = os.open(private, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
    try:
        original = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        try:
            if identity(os.fstat(original)) != before:
                raise OSError("清理前文件已被替换")
            os.rename(name, "checked", src_dir_fd=fd, dst_dir_fd=isolated)
            moved = os.stat("checked", dir_fd=isolated, follow_symlinks=False)
            # rename changes ctime, but an open descriptor pins the original inode.
            if (not os.path.samestat(moved, os.fstat(original)) or moved.st_nlink != 1
                    or identity(moved)[3:] != before[3:]):
                # Never overwrite a concurrent arrival or discard the unverified entry.
                print(f"文件变动，保留隔离项 {private}/checked，须人工复核", file=sys.stderr)
                raise OSError("隔离时文件已变化")
            os.unlink("checked", dir_fd=isolated)
        finally:
            os.close(original)
    finally:
        os.close(isolated)
        try:
            os.rmdir(private, dir_fd=fd)
        except OSError:
            print(f"请复核隔离目录 {private}", file=sys.stderr)
            raise


def unchanged(path, before, refs):
    if stamp(path) != before or any(stamp(Path(g)) != s for g, s in refs.items()):
        return False
    folder = PRIVATE / path.relative_to(PRIVATE).parts[0]
    if SESSION.fullmatch(folder.name):
        return all(os.path.lexists(folder / n) == (str(folder / n) in refs) for n in REPORTS)
    return True


def run(root, expect, open_inodes, parent_fd, scope="weekly", session=None):
    plan = Plan(root, time.time(), scope, session)
    plan.scan(qq.HOME, PRIVATE)
    busy = open_inodes() if plan.selected else set()
    for path, (_, before, _) in list(plan.selected.items()):
        if before[1] in busy:
            del plan.selected[path]
            plan.skipped["占用"] += 1
    data = {str(p): value for p, value in plan.selected.items()}
    token = hashlib.sha256(json.dumps([scope, session, data], sort_keys=True).encode()).hexdigest()
    if expect is not None and expect != token:
        raise ValueError("预览已变化")
    if expect:
        for p, (_, before, refs) in plan.selected.items():
            if not unchanged(p, before, refs):
                raise OSError("证据变化")
    count = size = 0
    kinds = Counter()
    action = "执行中止" if expect else "预览"
    try:
        for p, (kind, before, refs) in plan.selected.items():
            if expect:
                with parent_fd(p.relative_to(PRIVATE), PRIVATE) as fd:
                    if before[1] in open_inodes() or not unchanged(p, before, refs):
                        raise OSError("清理前复核未通过")
                    remove_checked(fd, p.name, before)
                    if os.path.lexists(p):
                        raise OSError("清理后路径重新出现")
            count += 1
            size += before[-1]
            kinds[kind] += 1
        if expect:
            action = "已清理"
    finally:
        print(json.dumps(dict(action=action, count=count, allocated_bytes=size,
                              kinds=kinds, skipped=plan.skipped, plan_sha256=token), ensure_ascii=False))


@contextmanager
def archive_locks(scope):
    # Cooperate with QQ seal and netdisk scan/refresh without introducing lockfiles.
    roots = []
    if scope != "qq":
        roots.append(qq.HOME / "网盘课程文稿")
    if scope != "baidu":
        roots.append(qq.HOME / qq.INDEX)
        roots.extend(sorted(p for p in qq.HOME.glob("????-??-??")
                            if (p / "SHA256SUMS").is_file()))
    with ExitStack() as stack:
        for base in roots:
            fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, fd)
            mode = fcntl.LOCK_EX if base.parent == qq.HOME and base.name in (qq.INDEX, "网盘课程文稿") else fcntl.LOCK_SH
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
        yield


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--scope", required=True, choices=("qq", "baidu", "weekly", "history"))
    cli.add_argument("--session", help="本次独立临时目录的名称，不含路径")
    cli.add_argument("--input-by", required=True)
    cli.add_argument("--apply", action="store_true")
    cli.add_argument("--expect", help="同一范围预览的 plan_sha256")
    args = cli.parse_args(argv)
    actor = {"qq": "automation:qq", "baidu": "automation:baidu-course-manuscripts",
             "weekly": "codex_automation", "history": "USER"}[args.scope]
    if args.input_by != actor:
        cli.error("请求者与范围不匹配")
    pattern = {"qq": SESSION, "baidu": TEXT}.get(args.scope)
    if (pattern and not pattern.fullmatch(args.session or "")) or (not pattern and args.session is not None):
        cli.error("每日范围只允许对应类型的单个暂存目录名")
    if args.apply != (args.expect is not None) or (args.apply and not qa.SHA.fullmatch(args.expect)):
        cli.error("执行须同时提供 --apply 和 --expect 预览摘要")
    try:
        cache.check_checkout()
        if args.session and not safe_dir(PRIVATE / args.session):
            raise ValueError("暂存目录无效")
        with archive_locks(args.scope):
            run(cache.ROOT, args.expect, cache.open_inodes, private_parent, args.scope, args.session)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        print(f"归档临时清理停止：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
