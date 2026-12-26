"""仅在隔离的 Git 仓库内核对分支与工作树。"""
import subprocess

import pytest

from tools import branch_audit


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "source"
    root.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()

    git("init", "--quiet", "-b", "main")
    git("config", "user.name", "test")
    git("config", "user.email", "test@example.invalid")
    git("config", "commit.gpgsign", "false")
    git("config", "core.hooksPath", str(tmp_path / "no-hooks"))
    git("commit", "--quiet", "--allow-empty", "-m", "base")
    git("update-ref", "refs/remotes/origin/main", git("rev-parse", "HEAD"))
    return root, git


def test_merged_does_not_imply_disposable(repo, tmp_path):
    root, git = repo
    for name in ("codex/done", "local/save", "runtime/live", "codex/dirty", "dev"):
        git("branch", name)
    other = tmp_path / "tree with spaces"
    git("worktree", "add", "--quiet", str(other), "codex/dirty")
    (other / "untracked-private-file").write_text("unsaved")
    refs = git("show-ref")
    trees = git("worktree", "list", "--porcelain")
    data = branch_audit.audit(root, git("rev-parse", "HEAD"))
    assert data["review"] == ["codex/done"]
    assert data["worktrees"][1]["changes"] == 1
    assert "untracked-private-file" not in str(data)
    assert git("show-ref") == refs and git("worktree", "list", "--porcelain") == trees


def test_missing_tree_and_unanchored_head(repo, tmp_path):
    root, git = repo
    tree = tmp_path / "detached"
    git("worktree", "add", "-q", "--detach", str(tree))
    git("-C", str(tree), "commit", "-q", "--allow-empty", "-m", "unpublished")
    git("branch", "codex/pending", git("-C", str(tree), "rev-parse", "HEAD"))
    sha = git("rev-parse", "HEAD")
    data = branch_audit.audit(root, sha)
    assert data["unmerged"] == ["codex/pending"]
    assert not data["worktrees"][1]["unanchored"]
    git("-C", str(tree), "commit", "-q", "--allow-empty", "-m", "one more")
    assert branch_audit.audit(root, sha)["worktrees"][1]["unanchored"]
    tree.rename(tmp_path / "moved")
    assert branch_audit.audit(root, sha)["worktrees"][1]["changes"] is None


def test_refuses_unverified_or_stale_main(repo):
    root, git = repo
    old = git("rev-parse", "HEAD")
    git("commit", "--quiet", "--allow-empty", "-m", "new")
    for value in ("origin/main", old[:8], git("rev-parse", "HEAD")):
        with pytest.raises(ValueError):
            branch_audit.audit(root, value)
