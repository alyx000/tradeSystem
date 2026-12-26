"""纯合成演练。对象仅在内存中存活，恢复目录由本模块创建，不接受正式目录。"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import date
from pathlib import Path

from tools.course_media_archive import Entry, classify, metrics, qa

TEMP_BASE = Path("/private/tmp") if Path("/private/tmp").is_dir() else Path("/tmp")
DAY = "2026-10-26"


@dataclass(frozen=True)
class Sample:
    root: Path
    entries: tuple[Entry, ...]


@dataclass(frozen=True)
class Identity:
    file_id: str
    version: int


@dataclass(frozen=True)
class Receipt:
    entries: tuple[Entry, ...]
    objects: dict[str, Identity]
    manifest_sha256: str


def manifest_digest(entries, objects):
    manifest = {"entries": [asdict(e) for e in entries],
                "objects": {key: asdict(obj) for key, obj in objects.items()}}
    return hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()


class ReadbackError(ValueError):
    """模拟对象校验失败。与清单或路径错误区分，防止演练误报。"""


@dataclass(frozen=True)
class Blob:
    file_id: str
    sha256: str
    size: int
    data: bytes
    owner: bool = True
    shared: bool = False
    trashed: bool = False
    parent: str = "synthetic"
    version: int = 1


class MemoryDrive:
    def __init__(self):
        self.files: dict[str, Blob] = {}
        # 保留首次提交的身份。模拟盘对象缺失或元数据漂移时不能当作未上传。
        self._known: dict[str, Identity] = {}
        self.writes = 0
        self.offline = False
        self.timeout_after_write = False

    def find(self, digest):
        if self.offline:
            raise ConnectionError("模拟盘暂不可用")
        matches = [obj for obj in self.files.values() if obj.sha256 == digest]
        if len(matches) > 1:
            raise ReadbackError("同一摘要有多个模拟对象")
        if digest in self._known:
            known = self._known[digest]
            if not matches or Identity(matches[0].file_id, matches[0].version) != known:
                raise ReadbackError("已登记的模拟对象缺失或版本不一致")
        return matches[0] if matches else None

    def create(self, entry, data):
        if self.find(entry.sha256) is not None:
            raise ReadbackError("禁止重新创建已入账的模拟对象")
        self.writes += 1
        obj = Blob(f"sample-{self.writes}", entry.sha256, entry.size, data)
        self.files[obj.file_id] = obj
        self._known[obj.sha256] = Identity(obj.file_id, obj.version)
        if self.timeout_after_write:
            self.timeout_after_write = False
            raise TimeoutError("模拟提交成功后响应丢失")
        return obj

    def read(self, entry, identity):
        obj = self.files.get(identity.file_id)
        if (not obj or self.find(entry.sha256) is not obj
                or obj.file_id != identity.file_id or obj.version != identity.version
                or obj.owner is not True or obj.shared is not False or obj.trashed is not False
                or obj.parent != "synthetic" or obj.sha256 != entry.sha256 or obj.size != entry.size
                or len(obj.data) != entry.size or hashlib.sha256(obj.data).hexdigest() != entry.sha256):
            raise ReadbackError("模拟回读的身份、权限、版本或内容不符")
        return obj.data


def synthetic(root: Path) -> Sample:
    """只复现数量与关联形状，内容为合成字节，不用于媒体解码或真实终审。"""
    root.mkdir(mode=0o700)
    entries, hashes = [], {}
    for i in range(42):
        teacher = i >= 27
        index = i - 27 if teacher else i % 26
        source = "attachments" if teacher else "tradeNote"
        suffix = (".pdf", ".png", ".jpg", ".mp3")[index % 4]
        rel = f"{DAY}/{'附件' if teacher else '课程'}/{i:02d}{suffix}"
        data = f"synthetic-byte-fixture-{index}".encode()
        path = root / source / rel
        path.parent.mkdir(exist_ok=True, parents=True)
        with path.open("xb") as stream:
            stream.write(data)
        path.chmod(0o600)
        digest = hashlib.sha256(data).hexdigest()
        if not teacher:
            hashes[rel.partition("/")[2]] = digest
        links = tuple((j + 1, j % 8 + 1) for j in range(index, 21, 15)) if teacher else ()
        entries.append(Entry(source, rel, digest, len(data), path.stat().st_mtime_ns, 0o600,
                             links, () if teacher else (("合成来源", str(i)),)))
    selected, review, conflicts = classify(entries, {DAY: hashes}, date(2026, 12, 13))
    if set(selected) != set(entries) or review or conflicts:
        raise ValueError("合成清点不完整")
    return Sample(root, tuple(entries))


def _validate(entries):
    if not entries or len({e.key for e in entries}) != len(entries):
        raise ValueError("空批次或重复恢复路径")
    for item in entries:
        qa.relative_path(item.relative)
        if item.source not in {"tradeNote", "attachments"} or item.mode != 0o600 or item.day != DAY:
            raise ValueError("超出合成批次范围")


def _recheck(entries, objects, drive):
    # 批末重新核对所有不同内容，避免只核验最后写入或最后读到的对象。
    for digest, entry in {e.sha256: e for e in entries}.items():
        drive.read(entry, objects[digest])


def backup(sample: Sample, drive: MemoryDrive) -> Receipt:
    _validate(sample.entries)
    verified, stamps = {}, {}
    for entry in sample.entries:
        path = sample.root / entry.key
        info = path.lstat()
        if (path.resolve() != path or info.st_nlink != 1 or info.st_mtime_ns != entry.mtime_ns
                or stat.S_IMODE(info.st_mode) != entry.mode):
            raise ValueError("模拟源路径异常")
        stamps[path] = qa.stamp(info)
        if qa.fingerprint(path) != {"bytes": entry.size, "sha256": entry.sha256}:
            raise ValueError("模拟源文件已变动")
        data = path.read_bytes()
        obj = drive.find(entry.sha256)
        if obj is None:
            try:
                obj = drive.create(entry, data)
            except TimeoutError:
                obj = drive.find(entry.sha256)
                if obj is None:
                    raise
        identity = Identity(obj.file_id, obj.version)
        if verified.setdefault(entry.sha256, identity) != identity or drive.read(entry, identity) != data:
            raise ValueError("模拟回读与原件不符")
    _recheck(sample.entries, verified, drive)
    if any(qa.stamp(p.lstat()) != before for p, before in stamps.items()):
        raise ValueError("模拟批次完成前来源发生变化")
    return Receipt(sample.entries, verified, manifest_digest(sample.entries, verified))


@contextmanager
def restored(receipt: Receipt, drive: MemoryDrive):
    """独立还原整批，只有全部验证成功才交给调用方。失败自动回收本批临时区。"""
    _validate(receipt.entries)
    if (set(receipt.objects) != {e.sha256 for e in receipt.entries}
            or manifest_digest(receipt.entries, receipt.objects) != receipt.manifest_sha256):
        raise ValueError("回执对象清单不完整")
    with tempfile.TemporaryDirectory(dir=TEMP_BASE, prefix="course-restore-") as tmp:
        target = Path(tmp)
        for e in receipt.entries:
            data = drive.read(e, receipt.objects[e.sha256])
            path = target / e.key
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(data)
            path.chmod(e.mode)
            os.utime(path, ns=(e.mtime_ns, e.mtime_ns))
            if (qa.fingerprint(path) != {"bytes": e.size, "sha256": e.sha256}
                    or path.stat().st_mtime_ns != e.mtime_ns or path.stat().st_mode & 0o777 != e.mode):
                raise ValueError("恢复文件回读失败")
        _recheck(receipt.entries, receipt.objects, drive)
        yield target


def rehearse():
    with tempfile.TemporaryDirectory(dir=TEMP_BASE, prefix="course-synthetic-") as tmp:
        sample = synthetic(Path(tmp) / "source")
        drive = MemoryDrive()
        drive.offline = True
        try:
            backup(sample, drive)
        except ConnectionError:
            if drive.writes:
                raise RuntimeError("模拟断网期间出现写入")
        else:
            raise RuntimeError("模拟断网未被拦截")
        drive.offline = False
        drive.timeout_after_write = True
        receipt = backup(sample, drive)
        first = drive.writes
        if drive.timeout_after_write or first != len(receipt.objects):
            raise RuntimeError("模拟超时后未正确核对对象")
        if backup(sample, drive) != receipt or drive.writes != first:
            raise ValueError("模拟重试出现重复写入")
        with restored(receipt, drive) as previous:
            key = receipt.objects[receipt.entries[-1].sha256].file_id
            intact = drive.files[key]
            drive.files[key] = replace(intact, data=b"damaged")
            try:
                with restored(receipt, drive):
                    raise RuntimeError("模拟损坏未被拦截")
            except ReadbackError:
                pass
            for item in receipt.entries:
                if (previous / item.key).read_bytes() != (sample.root / item.key).read_bytes():
                    raise ValueError("原件或上一批次发生变化")
        # 解除注入的损坏，确认只靠同一份回执即可重试还原。
        drive.files[key] = intact
        with restored(receipt, drive) as recovered:
            if len([p for p in recovered.rglob("*") if p.is_file()]) != len(receipt.entries):
                raise ValueError("重试后的恢复路径数量不符")
        return dict(status="simulated", synthetic_only=True, external_transfer_allowed=False,
                    offline_blocked=True, timeout_reconciled=True, first_copy_writes=first,
                    verified_recovery=True, restored=len(receipt.entries), repeat_uploads=drive.writes - first,
                    rollback_passed=True, **metrics(receipt.entries))
