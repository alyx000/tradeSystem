"""只读盘点 Git。由调用者传入刚从远端核实的完整 main SHA。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "--no-optional-locks", "-C", str(root), *args],
        encoding="utf-8", errors="surrogateescape",
    )


def audit(root: Path, main_sha: str) -> dict:
    if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", main_sha):
        raise ValueError("请传入刚核实的远端 main 完整 SHA")

    def verify():
        if _git(root, "rev-parse", "refs/remotes/origin/main").strip() != main_sha:
            raise ValueError("本地 origin/main 与给定提交不一致，请重新核对")

    verify()
    trees, occupied = [], set()
    for record in _git(root, "worktree", "list", "--porcelain", "-z").strip("\0").split("\0\0"):
        info = {}
        for field in record.split("\0"):
            key, _, value = field.partition(" ")
            info[key] = value
        path = Path(info["worktree"])
        name = info.get("branch", "").removeprefix("refs/heads/")
        head = info.get("HEAD")
        occupied.add(name)
        changes = None
        if "prunable" not in info and (path / ".git").exists():
            try:
                status = _git(path, "status", "--porcelain=v1", "-z", "--no-renames", "-uall")
                changes = status.count("\0")
            except subprocess.CalledProcessError:
                pass  # 保留未核验状态
        unanchored = bool(head and "detached" in info and not _git(
            root, "for-each-ref", "--count=1", "--contains=" + head, "refs/heads", "refs/tags"
        ))
        trees.append(dict(path=str(path), branch=name or None, head=head, changes=changes,
                          locked="locked" in info, prunable="prunable" in info, unanchored=unanchored))

    def branches(*filters):
        return set(_git(root, "for-each-ref", "--format=%(refname:lstrip=2)", *filters, "refs/heads").splitlines())

    names = branches()
    merged = branches("--merged=" + main_sha)
    protected = {"main", "master", "dev", "develop", "staging", "production", "release", "getData"}
    review = [n for n in merged - occupied - protected
              if n.startswith(("codex/", "fix/", "feat/", "chore/", "feature/"))]
    verify()
    return dict(main=main_sha, local_count=len(names), merged_count=len(merged),
                review=sorted(review), unmerged=sorted(names - merged), worktrees=trees)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--main-sha", required=True)
    args = parser.parse_args(argv)
    try:
        data = audit(Path.cwd(), args.main_sha)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"未核验：{exc}", file=sys.stderr)
        return 1
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 2 if any(w["changes"] is None or w["unanchored"] for w in data["worktrees"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
