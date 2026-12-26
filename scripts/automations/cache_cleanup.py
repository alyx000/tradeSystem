"""仅清理主工作区里过期且可再生的本地缓存，默认预览。"""
from __future__ import annotations

import argparse
import fcntl
import importlib.util
import os
import re
import stat
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RETENTION = 14 * 86400
PATHS = ("scripts/*.pyc", ".pytest_cache/pycache/*.pyc", "tmp/pycache/*.pyc", "tmp/qq-*/*-cache/*")
BYTECODE = re.compile(r"([\w]+)\.cpython-\d{2,3}(?:\.(?:opt-[12]|pytest-[\w.-]+))?\.pyc")
QQ_CACHE = re.compile(
    r"tmp/qq-(?:archive|retry|backfill)-\d{4}-\d{2}-\d{2}(?:-[\w-]+)?/"
    r"(?:independent/(?:full-extra/)?)?"
    r"(?:swift-cache/[A-Z0-9]{8,}/[\w.]+-[A-Z0-9]{5,}\.pcm|"
    r"font-cache/[a-f0-9]{32}-le64\.cache-\d+)"
)


def check_checkout() -> None:
    if any(key in os.environ for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE")):
        raise OSError("不能使用重定向的 Git 目录或索引")
    expected = ROOT / ".git"
    if not expected.is_dir() or expected.is_symlink() or ".worktrees" in ROOT.parts:
        raise OSError("只允许主工作区执行")
    paths = subprocess.check_output(
        ["git", "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-dir", "--git-common-dir"],
        cwd=ROOT, stderr=subprocess.PIPE, text=True,
    )
    if paths.splitlines() != [str(ROOT), str(expected), str(expected)]:
        raise OSError("Git 工作区与清理目录不一致")


def ignored_files() -> set[Path]:
    """只取 Git 确认为忽略且未跟踪的文件。"""
    check_checkout()
    result = subprocess.check_output(
        ["git", "--no-optional-locks", "ls-files", "--others", "--ignored",
         "--exclude-standard", "-z", "--", *PATHS],
        cwd=ROOT, stderr=subprocess.PIPE,
    )
    return {Path(os.fsdecode(name)) for name in result.split(b"\0") if name}


def open_inodes() -> set[int]:
    result = subprocess.run(
        ["/usr/sbin/lsof", "-nP", "-Fi", "-u", str(os.getuid())],
        capture_output=True, check=True, timeout=30,
    )
    inodes = {int(row[1:]) for row in result.stdout.splitlines() if row.startswith(b"i") and row[1:].isdigit()}
    if result.stderr.strip() or not inodes:
        raise OSError("无法核实文件占用")
    return inodes


@contextmanager
def parent_fd(path: Path):
    """逐级拒绝符号链接，后续检查与删除使用同一个父目录描述符。"""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(ROOT, flags)
    try:
        for part in path.parts[:-1]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def cache_type(path: Path) -> str | None:
    if path.is_absolute() or ".." in path.parts:
        return None
    name = path.as_posix()
    if QQ_CACHE.fullmatch(name):
        return "clang" if name.endswith(".pcm") else "font"
    match = BYTECODE.fullmatch(path.name)
    if not match:
        return None
    if name.startswith(("tmp/pycache/", ".pytest_cache/pycache/", "scripts/.pytest_cache/pycache/")):
        return "pyc"
    if (name.startswith("scripts/") and path.parent.name == "__pycache__"
            and all(s.isidentifier() and s not in {"data", "tmp", "venv", "node_modules"}
                    for s in path.parts[1:-2])):
        return "source"
    return None


def snapshot(fd: int, path: Path, kind: str, cutoff: float) -> tuple | None:
    if kind == "source":
        try:
            source = os.stat("../" + path.name.split(".")[0] + ".py", dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(source.st_mode):
            return None
    s = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
    if (not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or s.st_nlink != 1
            or s.st_mtime >= cutoff or s.st_size < 16):
        return None
    return s.st_dev, s.st_ino, s.st_ctime_ns, s.st_mtime_ns, s.st_size, s.st_blocks * 512


def valid_header(fd: int, path: Path, kind: str) -> bool:
    with os.fdopen(os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb") as stream:
        header = stream.read(4)
    if kind == "clang":
        return header == b"CPCH"
    if kind == "font":
        return header == b"\x04\xfc\x02\xfc"
    return header == importlib.util.MAGIC_NUMBER


def clean(apply: bool) -> None:
    cutoff = time.time() - RETENTION
    candidates = {}
    for path in ignored_files():
        kind = cache_type(path)
        if kind is None:
            continue
        with parent_fd(path) as fd:
            info = snapshot(fd, path, kind, cutoff)
            if info and valid_header(fd, path, kind):
                candidates[path] = kind, info
    busy = open_inodes() if candidates else set()
    current = ignored_files() if candidates else set()
    count = size = 0
    try:
        for path, (kind, info) in candidates.items():
            if info[1] in busy or path not in current:
                continue
            with parent_fd(path) as fd:
                if snapshot(fd, path, kind, cutoff) != info:
                    continue
                if apply:
                    os.unlink(path.name, dir_fd=fd)
                count += 1
                size += info[-1]
    finally:
        action = "已清理" if apply else "预览候选"
        print(f"{action} {count} 个，文件占用 {size} 字节，跳过 {len(candidates) - count} 个")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--apply", action="store_true", help="执行清理，默认仅预览")
    parser.add_argument("--input-by", choices=("USER", "codex_automation"))
    args = parser.parse_args(argv)
    if args.apply and not args.input_by:
        parser.error("执行清理须注明 --input-by")
    try:
        with Path(__file__).open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            clean(args.apply)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"清理中止，请检查本地权限、占用和仓库状态（{type(exc).__name__}）", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
