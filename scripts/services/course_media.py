"""课程与老师附件只读解析。正式目录不创建文件，缓存按完整内容摘要隔离。"""
from __future__ import annotations

import csv
import fcntl
import hashlib
import io
import os
import re
import stat
import tempfile
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = ROOT / "data/reports/course-media-drive-pilot"
STATE = ROOT / "data/course-media-reader"
ROOTS = {"attachments": ROOT / "data/attachments", "tradeNote": Path.home() / "tradeNote"}
PIN = Path("catalog") / "sha256"
MAX_BYTES = 32 * 1024**2
MIME = {"application/pdf": "pdf", "image/png": "png", "image/jpeg": "jpg", "audio/mpeg": "mp3"}
DIGEST = re.compile(r"[0-9a-f]{64}")
ID = re.compile(r"[A-Za-z0-9_-]+")


class IntegrityError(ValueError):
    """身份、路径或内容有冲突，保留现场。"""


class Unavailable(RuntimeError):
    """已登记，但当前没有可用副本。"""


def require(ok):
    if not ok:
        raise IntegrityError("归档核验未通过")


@dataclass(frozen=True)
class Media:
    sha256: str
    size: int
    mime: str
    file_id: str
    parent: str
    name: str
    modified: str
    md5: str

    def check(self, data):
        require(len(data) == self.size and hashlib.sha256(data).hexdigest() == self.sha256
                and hashlib.md5(data).hexdigest() == self.md5)


@dataclass(frozen=True)
class Catalog:
    files: dict[str, Media]
    folders: tuple[tuple[str, str, str], ...]
    evidence: dict[str, dict]
    qq_counts: dict[str, int]
    teacher_links: dict[str, str]


@dataclass(frozen=True)
class Read:
    source: str
    path: Path
    data: bytes
    media: Media


def valid_relative(value):
    p = PurePosixPath(value)
    return (bool(p.parts) and not p.is_absolute() and p.as_posix() == value and ".." not in p.parts
            and "\\" not in value and not any(ord(c) < 32 or ord(c) == 127 for c in value))


def private_dir(folder, *, create=False):
    require(folder.is_absolute() and folder.resolve() == folder)
    if create:
        folder.mkdir(mode=0o700, exist_ok=True)
    st = folder.lstat()
    require(stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o077)


def regular(path, *, limit=MAX_BYTES, private=False):
    """只读取当前用户的普通文件。打开后核对身份，不把链接、空文件或变化中的文件当作缺件。"""
    require(path.is_absolute() and path.resolve() == path)
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and before.st_uid == os.getuid()
            and 0 < before.st_size <= limit and (not private or not before.st_mode & 0o077))
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        opened = os.fstat(f.fileno())
        require(os.path.samestat(before, opened))
        data = f.read(limit + 1)
        end = os.fstat(f.fileno())
    require(path.resolve() == path and os.path.samestat(before, path.lstat())
            and end.st_ctime_ns == before.st_ctime_ns and len(data) == before.st_size)
    return data


def _publish(target, data):
    """目录整体改名。中断时正式文件要么不存在，要么已经是完整的单链接文件。"""
    directory = target.parent
    private_dir(directory.parent)
    with tempfile.TemporaryDirectory(dir=directory.parent, suffix=".part") as tmp:
        path = Path(tmp) / target.name
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        require(regular(path, private=True) == data)
        require(not directory.exists() and not directory.is_symlink())
        os.rename(tmp, directory)


@contextmanager
def _lock(state, digest):
    private_dir(state, create=True)
    require(DIGEST.fullmatch(digest))
    lock = state / (digest + ".lock")
    with os.fdopen(os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600), "rb") as f:
        info = os.fstat(f.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
                and not info.st_mode & 0o077)
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


class Reader:
    def __init__(self, catalog, roots, state, fetch=None):
        self.catalog, self.roots, self.state, self.fetch = catalog, roots, state, fetch
        self.aliases = defaultdict(list)
        for key, item in catalog.files.items():
            self.aliases[item.sha256].append(key)

    def path(self, key):
        if key not in self.catalog.files:
            raise KeyError("未登记的原路径")
        source, rel = key.split("/", 1)
        require(valid_relative(rel))
        return self.roots[source] / rel

    def cached(self, item):
        return self.state / item.sha256 / ("content." + MIME[item.mime])

    def _existing(self, item, path, source):
        if source == "cache":
            if not path.parent.exists() and not path.parent.is_symlink():
                return None
            private_dir(self.state)
            private_dir(path.parent)
            require(path.is_file())
        try:
            data = regular(path, limit=item.size, private=source == "cache")
        except FileNotFoundError:
            return None
        item.check(data)
        return Read(source, path, data, item)

    def _local(self, key, item):
        for k in [key] + [v for v in self.aliases[item.sha256] if v != key]:
            found = self._existing(item, self.path(k), "local" if k == key else "alias")
            if found:
                return found
        return None

    def _save(self, item, data, source):
        item.check(data)
        _publish(self.cached(item), data)
        saved = self._existing(item, self.cached(item), "cache")
        require(saved and saved.data == data)
        return Read(source, saved.path, saved.data, item)

    def offline(self, key):
        """只查找可验证副本，未命中也不创建缓存、锁文件或网络请求。"""
        item = self.catalog.files[key]
        return self._local(key, item) or self._existing(item, self.cached(item), "cache")

    def read(self, key):
        item = self.catalog.files[key]
        found = self.offline(key)
        if found:
            return found
        if self.fetch is None:
            raise Unavailable("缺少本地文件且未配置云端读取")
        with _lock(self.state, item.sha256):
            found = self.offline(key)
            if found:
                return found
            data = self.fetch(item)
            item.check(data)
            # 在下载期间恢复的本地文件仍有优先权。冲突时不发布。
            return self._local(key, item) or self._save(item, data, "drive")

    def receive(self, digest, data):
        """仅供本机 CLI 导入已授权连接器返回的字节，不暴露上传接口。"""
        if digest not in self.aliases:
            raise KeyError("不在已核验清单内")
        item = self.catalog.files[self.aliases[digest][0]]
        item.check(data)
        with _lock(self.state, digest):
            return (self._existing(item, self.cached(item), "cache")
                    or self._save(item, data, "connector"))


def _verified(path, digest):
    data = regular(path, private=True)
    require(hashlib.sha256(data).hexdigest() == digest)
    return data.decode("utf-8")


def _manifest(folder, digest):
    private_dir(folder)
    names = {}
    for line in _verified(folder / "SHA256SUMS", digest).splitlines():
        h, sep, name = line.partition("  ")
        require(sep and DIGEST.fullmatch(h) and valid_relative(name) and name not in names)
        names[name] = h
    return names


def _tables(folder, digest):
    sums = _manifest(folder, digest)

    def read(name):
        rows = csv.DictReader(io.StringIO(_verified(folder / name, sums[name])), delimiter="\t")
        result = list(rows)
        require(result and rows.fieldnames and len(set(rows.fieldnames)) == len(rows.fieldnames))
        require(all(None not in r and None not in r.values() for r in result))
        return result

    return read


def _owner(row):
    require(row["owner"] == "true" and row["shared"] == "false"
            and ID.fullmatch(row["id"]) and ID.fullmatch(row["parent"]))


def load_catalog(archive, pin):
    """仅接受一个已经用户选定、完整校验的备份快照，禁止按客户端传入的 ID 回源。"""
    try:
        return _catalog(archive, pin)
    except (KeyError, TypeError, ValueError, csv.Error, OSError, RuntimeError):
        raise IntegrityError("私人归档清单无效或已变化") from None


def _catalog(archive, pin):
    top = _manifest(archive, pin)
    batches = [s for s in top if re.fullmatch(r"batch-\d{8}/SHA256SUMS", s)]
    require(len(batches) == 1)
    batch = batches[0]
    read = _tables((archive / batch).parent, top[batch])
    folders = []
    for f in read("folders.tsv"):
        _owner(f)
        folders.append((f["name"], f["id"], f["parent"]))
    require([f[0] for f in folders[:3]] == ["交易研究资料", "课程与老师附件", "原件"])
    ids = {name: fid for name, fid, _ in folders}
    require(len(ids) == len(set(ids.values())) == len(folders))
    for i, (name, _, parent) in enumerate(folders):
        if i:
            require(parent == folders[min(i - 1, 2)][1])
        if i > 2:
            require(re.fullmatch(r"\d{4}-\d{2}", name))

    objects, seen, by_day = {}, set(), defaultdict(set)
    for r in read("recheck.tsv"):
        _owner(r)
        day, h, mime = r["day"], r["sha256"], r["mime"]
        require(date.fromisoformat(day).isoformat() == day and DIGEST.fullmatch(h))
        require(r["name"] == day.replace("-", "") + "_" + h[:20] + "." + MIME[mime])
        require(r["parent"] == ids[day[:7]] and r["roundtrip"] == "verified")
        require(r["id"] not in seen and h not in objects and re.fullmatch("[0-9a-f]{32}", r["md5"]))
        require(r["modified"] and 0 < int(r["size"]) <= MAX_BYTES)
        objects[h] = Media(h, int(r["size"]), mime, r["id"], r["parent"], r["name"], r["modified"], r["md5"])
        seen.add(r["id"])
        by_day[day].add(h)

    evidence = {}
    for e in read("qq-evidence.tsv"):
        require(e["day"] not in evidence and DIGEST.fullmatch(e["manifest_sha256"])
                and DIGEST.fullmatch(e["receipt_sha256"]))
        evidence[e["day"]] = e
    require(set(evidence) == set(by_day))
    files, qq_counts, links = {}, {}, {}
    for day, expected in by_day.items():
        daily = _tables(archive / day, top[f"{day}/SHA256SUMS"])
        qq, count = set(), 0
        for p in daily("paths.tsv"):
            source, rel, h = p["source"], p["relative"], p["sha256"]
            key = source + "/" + rel
            require(source in ROOTS and valid_relative(rel) and rel.startswith(day + "/"))
            require(key not in files and h in expected and int(p["size"]) == objects[h].size)
            if source == "tradeNote":
                require(int(p["qq_refs"]) > 0 and not p["links"])
                qq.add(h)
                qq_counts[key] = int(p["qq_refs"])
                count += 1
            else:
                require(re.fullmatch(r"\d+,\d+(?:\|\d+,\d+)*", p["links"]) and not int(p["qq_refs"]))
                links[key] = p["links"]
            files[key] = objects[h]
        require(qq == expected and count == int(evidence[day]["media_paths"]))
    return Catalog(files, tuple(folders), evidence, qq_counts, links)


def pin_catalog(state, digest):
    require(DIGEST.fullmatch(digest))
    with _lock(state, "0" * 64):
        if not (state / PIN).exists():
            _publish(state / PIN, (digest + "\n").encode())
        require(regular(state / PIN, private=True) == (digest + "\n").encode())


def registered(archive, state):
    private_dir(state)
    private_dir((state / PIN).parent)
    pin = regular(state / PIN, limit=65, private=True).decode().strip()
    require(DIGEST.fullmatch(pin))
    return load_catalog(archive, pin)
