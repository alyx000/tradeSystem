"""APFS 透明压缩。只处理普通文件，不解析或重新序列化业务内容。"""
from __future__ import annotations

import ctypes
import fcntl
import hashlib
import os
import stat
import subprocess
from contextlib import contextmanager
from pathlib import Path

COMPRESSED = getattr(stat, 'UF_COMPRESSED', 0x20)
NO_LINK = getattr(os, 'O_NOFOLLOW_ANY', os.O_NOFOLLOW)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def opened_inodes() -> set[int]:
    r = subprocess.run(['/usr/sbin/lsof', '-nP', '-Fi', '-u', str(os.getuid())],
                       capture_output=True, timeout=30, check=True)
    busy = {int(line[1:]) for line in r.stdout.splitlines()
            if line.startswith(b'i') and line[1:].isdigit()}
    require(busy and not r.stderr.strip(), '无法确认文件占用')
    return busy


def _alone(path, inode):
    """文件一直在本进程打开。只认可 lsof 能看到该描述符且没有第二个持有者的结果。"""
    r = subprocess.run(['/usr/sbin/lsof', '-nP', '-Fpi', str(path)], capture_output=True,
                       text=True, timeout=15, check=True)
    pids = {s for s in r.stdout.splitlines() if s.startswith('p')}
    require(not r.stderr.strip() and f'i{inode}' in r.stdout.splitlines(), '无法确认当前占用')
    return pids == {f'p{os.getpid()}'}


class BusyFile(Exception):
    """复制期间新增了使用者。"""


class NoSavings(Exception):
    """副本与原件相同但没有节省空间，保留原件。"""


def regular(s):
    require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_uid == os.getuid()
            and s.st_size > 0 and not (getattr(s, 'st_flags', 0) & ~COMPRESSED),
            '文件非独立普通文件、为空或带保护标记')


def metadata(s):
    return s.st_dev, s.st_size, s.st_mode, s.st_uid, s.st_gid, s.st_mtime_ns


def identity(s):
    return s.st_ino, s.st_ctime_ns, s.st_nlink, getattr(s, 'st_flags', 0), metadata(s)


@contextmanager
def directory(path):
    require(path.resolve(strict=True) == path, '目录含链接')
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | NO_LINK)
    try:
        s = os.fstat(fd)
        require(s.st_uid == os.getuid() and not s.st_mode & 0o022, '目录权限不安全')
        yield fd
    finally:
        os.close(fd)


def digest(stream):
    stream.seek(0)
    return hashlib.file_digest(stream, 'sha256').hexdigest()


def _copy(src, dest):
    subprocess.run(['/usr/bin/ditto', '--noclone', '--hfsCompression', str(src), str(dest)],
                   env={'PATH': '/usr/bin:/bin'}, capture_output=True, timeout=120, check=True)


def _swap(src_dir, name, work_dir):
    # macOS renameatx_np(RENAME_SWAP)。交换后原件仍由 pending 指向。
    swap = ctypes.CDLL(None, use_errno=True).renameatx_np
    swap.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    if swap(src_dir, os.fsencode(name), work_dir, b'pending', 0x2):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def repack(src: Path, work: Path, expected: str | None, busy: set[int], *,
           selected=None, record_original=None) -> tuple[str, int]:
    """调用者持有全局锁。交换后若无法确认两份文件身份，保留现场并阻断下一次执行。"""
    with directory(src.parent) as parent, directory(work) as staging:
        def current():
            return os.stat(src.name, dir_fd=parent, follow_symlinks=False)

        def pending():
            return os.stat('pending', dir_fd=staging, follow_symlinks=False)

        def same_file(actual, initial):
            # rename 会改变 ctime。两个文件的描述符一直保持打开，inode 不会被复用。
            return (actual.st_ino == initial.st_ino and actual.st_dev == initial.st_dev
                    and stat.S_ISREG(actual.st_mode) and actual.st_nlink == 1)

        before = current()
        if selected is not None and identity(before) != selected:
            raise BusyFile()
        regular(before)
        require(not getattr(before, 'st_flags', 0) and before.st_ino not in busy, '文件占用或已压缩')
        require(not os.path.lexists(work / 'pending'), '存在待核实的上次交换文件')
        require(os.fstat(staging).st_dev == before.st_dev, '不在同一卷')
        with os.fdopen(os.open(src.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW,
                              dir_fd=parent), 'rb') as source:
            fcntl.flock(source, fcntl.LOCK_EX | fcntl.LOCK_NB)
            require(identity(os.fstat(source.fileno())) == identity(before), '原文件已变更')
            sha = digest(source)
            require(expected is None or sha == expected, '与原收据哈希不一致')
            require(identity(os.fstat(source.fileno())) == identity(before), '读取时原件改变')
            if expected is None and record_original is not None:
                record_original(sha)
            _copy(src, work / 'pending')
            candidate = pending()
            regular(candidate)
            require(metadata(candidate) == metadata(before), '副本大小、修改时间或权限有变化')
            with os.fdopen(os.open('pending', os.O_RDONLY | os.O_NOFOLLOW, dir_fd=staging), 'rb') as copy:
                require(digest(copy) == sha, '压缩副本回读失败')
                if getattr(candidate, 'st_flags', 0) != COMPRESSED or candidate.st_blocks >= before.st_blocks:
                    require(identity(current()) == identity(before) and identity(pending()) == identity(candidate)
                            and identity(os.fstat(copy.fileno())) == identity(candidate)
                            and not same_file(candidate, before), '无收益副本身份已变化')
                    os.unlink('pending', dir_fd=staging)
                    raise NoSavings()
                require(candidate.st_blocks > 0, '压缩副本占用异常')
                os.fsync(copy.fileno())
                if not _alone(src, before.st_ino):
                    require(identity(pending()) == identity(candidate), '临时副本已变化')
                    os.unlink('pending', dir_fd=staging)
                    raise BusyFile()
                require(identity(current()) == identity(before) and identity(pending()) == identity(candidate)
                        and identity(os.fstat(source.fileno())) == identity(before)
                        and identity(os.fstat(copy.fileno())) == identity(candidate)
                        and os.path.samestat(src.parent.stat(), os.fstat(parent)), '交换前文件变化')
                _swap(parent, src.name, staging)
                try:
                    require(same_file(pending(), before) and same_file(current(), candidate),
                            '交换时文件被替换')
                    old, installed = identity(pending()), identity(current())
                    with os.fdopen(os.open(src.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent), 'rb') as new:
                        require(digest(new) == sha == digest(source), '交换后校验失败')
                    os.fsync(parent)
                    os.fsync(staging)
                    for s, initial in ((pending(), before), (current(), candidate)):
                        regular(s)
                        require(same_file(s, initial) and metadata(s) == metadata(initial), '交换后文件变化')
                    require(identity(current()) == installed and identity(pending()) == old, '复核时文件变化')
                except BaseException:
                    if same_file(current(), candidate) and same_file(pending(), before):
                        _swap(parent, src.name, staging)
                    raise
                os.unlink('pending', dir_fd=staging)
            return sha, (before.st_blocks - candidate.st_blocks) * 512
