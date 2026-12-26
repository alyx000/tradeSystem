import fcntl
import importlib.util
import os
import subprocess

import pytest
from automations import cache_cleanup as cleanup


@pytest.fixture
def repo(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("__pycache__/\n.pytest_cache/\ntmp/\n")
    monkeypatch.setattr(cleanup, "ROOT", tmp_path)
    monkeypatch.setattr(cleanup, "open_inodes", lambda: set())
    return tmp_path


def put(root, name, days=15, body=importlib.util.MAGIC_NUMBER + bytes(32)):
    p = root / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(body)
    timestamp = cleanup.time.time() - days * 86400
    os.utime(p, (timestamp, timestamp))
    return p


def test_preview_apply_and_idempotence(repo, capsys):
    paths = [
        put(repo, "scripts/tools/__pycache__/service.cpython-312.pyc"),
        put(repo, "tmp/pycache/Users/x/module.cpython-312.pyc"),
        put(repo, "scripts/.pytest_cache/pycache/x/mod.cpython-312.pyc"),
        put(repo, "tmp/qq-archive-2026-11-03/swift-cache/1BID17TDKL5S8/AVKit-ABC231.pcm",
            body=b"CPCH" + bytes(32)),
        put(repo, "tmp/qq-retry-2026-10-31/independent/font-cache/" + "a" * 32 + "-le64.cache-9",
            body=b"\x04\xfc\x02\xfc" + bytes(32)),
    ]
    (repo / "scripts/tools/service.py").write_text("pass")
    assert cleanup.main([]) == 0
    assert all(p.exists() for p in paths)
    assert "候选 5" in capsys.readouterr().out
    assert cleanup.main(["--apply", "--input-by", "codex_automation"]) == 0
    assert not any(p.exists() for p in paths)
    assert "已清理 5" in capsys.readouterr().out
    assert cleanup.main(["--apply", "--input-by", "USER"]) == 0
    assert "已清理 0" in capsys.readouterr().out


def test_protected_paths_and_links(repo):
    paths = [put(repo, name) for name in (
        "data/trade.db.backup", "data/backups/snapshot.db", "tmp/ths-watchlist/session",
        "tmp/qq-archive-2026-11-03/independent/final-readback.json",
        "tmp/qq-archive-2026-11-03/independent/pcm/audio.wav",
        "tmp/qq-archive-2026-11-03/swift-cache/record.pcm",
        "tmp/tradenote-prewrite/raw/data.json", ".pytest_cache/v/cache/lastfailed",
        ".worktrees/old/scripts/__pycache__/x.cpython-312.pyc",
        "scripts/__pycache__/sourceless.cpython-312.pyc",
        "tmp/pycache/tracked.cpython-312.pyc",
    )]
    subprocess.run(["git", "add", "-f", str(paths[-1])], cwd=repo, check=True)
    paths.append(put(repo, "tmp/pycache/fresh.cpython-312.pyc", days=13))
    paths.append(put(repo, "tmp/pycache/invalid.cpython-312.pyc", body=b"unrelated"))
    paths.append(put(repo, "tmp/pycache/invalid2.cpython-312.pyc", body=b"xx\r\n" + bytes(32)))
    hard = put(repo, "tmp/pycache/hard.cpython-312.pyc")
    os.link(hard, repo / "other")
    paths.append(hard)
    external = put(repo, "private/secret.cpython-312.pyc")
    (repo / "tmp/pycache/outside").symlink_to(external.parent, target_is_directory=True)
    (repo / "tmp/pycache/link.cpython-312.pyc").symlink_to(external)
    assert cleanup.main(["--apply", "--input-by", "USER"]) == 0
    assert all(p.exists() for p in paths + [external])
    assert (repo / "tmp/pycache/link.cpython-312.pyc").is_symlink()


def test_open_or_replaced_file_is_preserved(repo, monkeypatch):
    busy = put(repo, "tmp/pycache/busy.cpython-312.pyc")
    changed = put(repo, "tmp/pycache/changed.cpython-312.pyc")

    def snapshot():
        changed.write_bytes(b"new")
        return {busy.stat().st_ino}

    monkeypatch.setattr(cleanup, "open_inodes", snapshot)
    assert cleanup.main(["--apply", "--input-by", "USER"]) == 0
    assert busy.is_file() and changed.read_bytes() == b"new"


def test_directory_swap_never_traverses_link(repo, monkeypatch):
    path = put(repo, "tmp/pycache/test.cpython-312.pyc")

    def swap():
        path.parent.rename(repo / "protected")
        path.parent.symlink_to(repo / "protected", target_is_directory=True)
        return set()

    monkeypatch.setattr(cleanup, "open_inodes", swap)
    cleanup.main(["--apply", "--input-by", "USER"])
    assert path.is_file()


def test_fail_closed(repo, monkeypatch):
    path = put(repo, "tmp/pycache/mod.cpython-312.pyc")
    with pytest.raises(SystemExit):
        cleanup.main(["--apply"])

    def unavailable():
        raise OSError("无法核实占用")

    monkeypatch.setattr(cleanup, "open_inodes", unavailable)
    assert cleanup.main(["--apply", "--input-by", "USER"]) != 0
    assert path.exists()


def test_concurrent_run_is_blocked(repo):
    path = put(repo, "tmp/pycache/test.cpython-312.pyc")
    with open(cleanup.__file__, "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert cleanup.main(["--apply", "--input-by", "USER"]) != 0
    assert path.exists()


def test_tracking_changed_after_scan(repo, monkeypatch):
    path = put(repo, "tmp/pycache/test.cpython-312.pyc")

    def track():
        subprocess.run(["git", "add", "-f", str(path)], cwd=repo, check=True)
        return set()

    monkeypatch.setattr(cleanup, "open_inodes", track)
    assert cleanup.main(["--apply", "--input-by", "USER"]) == 0
    assert path.exists()


def test_open_inodes_requires_valid_output(monkeypatch):
    result = subprocess.CompletedProcess([], 0, b"p123\nf2\ni988\n", b"")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: result)
    assert cleanup.open_inodes() == {988}
    result.stderr = b"warning"
    with pytest.raises(OSError):
        cleanup.open_inodes()
    result.stderr = b""
    result.stdout = b"p123\n"
    with pytest.raises(OSError):
        cleanup.open_inodes()


@pytest.mark.parametrize("name", ["GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "GIT_COMMON_DIR"])
def test_git_override_is_rejected(repo, monkeypatch, name):
    path = put(repo, "tmp/pycache/test.cpython-312.pyc")
    monkeypatch.setenv(name, str(repo / "other"))
    assert cleanup.main(["--apply", "--input-by", "USER"]) != 0
    assert path.exists()


def test_linked_worktree_is_rejected(repo, monkeypatch):
    other = repo / "linked"
    path = put(other, "tmp/pycache/test.cpython-312.pyc")
    (other / ".git").write_text(f"gitdir: {repo / '.git'}\n")
    monkeypatch.setattr(cleanup, "ROOT", other)
    assert cleanup.main(["--apply", "--input-by", "USER"]) != 0
    assert path.exists()
