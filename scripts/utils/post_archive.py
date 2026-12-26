"""盘后归档写入方按日期共用同一把文件锁。"""
from __future__ import annotations

import fcntl
import hashlib
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

import yaml

_MAX_PREFIX_NAME_BYTES = 180


def _temp_prefix(name: str) -> str:
    encoded = name.encode("utf-8")
    if len(encoded) <= _MAX_PREFIX_NAME_BYTES:
        return f".{name}."
    return f".{hashlib.sha256(encoded).hexdigest()[:12]}."


def atomic_text(path: Path | str, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=_temp_prefix(path.name),
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_name = handle.name
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
        tmp_name = None
    except BaseException:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise


@contextmanager
def archive_lock(path: Path):
    # 锁文件不能随归档原子替换，也不能在解锁后删除。
    with path.with_name(".post-market.lock").open("a+b") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def read_archive(path: Path) -> dict:
    with path.open("rb") as handle:
        content = yaml.load(handle, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    if not isinstance(content, dict):
        raise ValueError(f"盘后归档格式错误：{path}")
    return content


def atomic_write_archive(path: Path, envelope: dict) -> None:
    body = yaml.dump(envelope, Dumper=getattr(yaml, "CSafeDumper", yaml.SafeDumper),
                     allow_unicode=True, sort_keys=False)
    atomic_text(path, body)
