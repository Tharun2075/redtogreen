"""LocalForge on a throwaway bare repo: own branches only, PR state persists, base untouched."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from redtogreen.forge_local import LocalForge
from redtogreen.types import GuardError

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@localhost", "-c", "commit.gpgsign=false"]


def make_bare(tmp: Path) -> tuple[Path, str]:
    """Build a bare repo with one commit on main; return (path, main sha)."""
    src = tmp / "src"
    src.mkdir()
    subprocess.run([*GIT, "init", "-q", "-b", "main", str(src)], check=True)
    (src / "tests").mkdir()
    (src / "tests" / "test_a.py").write_text("def test_a():\n    assert True\n")
    subprocess.run([*GIT, "add", "."], cwd=src, check=True)
    subprocess.run([*GIT, "commit", "-q", "-m", "init"], cwd=src, check=True)
    bare = tmp / "sample-repo.git"
    subprocess.run([*GIT, "clone", "-q", "--bare", str(src), str(bare)], check=True)
    return bare, main_sha(bare)


def main_sha(bare: Path) -> str:
    return subprocess.run(["git", "rev-parse", "refs/heads/main"], cwd=bare,
                          capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def forge(tmp_path):
    bare, sha = make_bare(tmp_path)
    f = LocalForge(bare, tmp_path / ".forge")
    f.sha0 = sha
    yield f
    f.close()


def test_branch_main_refused(forge):
    with pytest.raises(GuardError):
        forge.create_branch("main", forge.sha0)
    with pytest.raises(GuardError):
        forge.commit("main", {"tests/x.py": b"x"}, "m")
    assert main_sha(forge.bare) == forge.sha0


def test_commit_on_own_branch_and_main_unchanged(forge):
    forge.create_branch("redtogreen/fix-1", forge.sha0)
    sha = forge.commit("redtogreen/fix-1", {"tests/test_b.py": b"def test_b():\n    pass\n"}, "add b")
    assert len(sha) == 40 and sha != forge.sha0
    assert forge._ref_sha("redtogreen/fix-1") == sha
    with pytest.raises(GuardError):
        forge.create_branch("redtogreen/fix-1", forge.sha0)  # never moves an existing branch
    with pytest.raises(GuardError):
        forge.commit("redtogreen/fix-1", {"../x": b"x"}, "escape")
    assert main_sha(forge.bare) == forge.sha0


def test_pr_persisted_and_reloads(forge, tmp_path):
    forge.create_branch("redtogreen/q-1", forge.sha0)
    pr = forge.open_pr("redtogreen/q-1", "Quarantine test_a", "evidence", draft=True)
    assert pr == "PR-1"
    forge.comment(pr, "note")
    forge.add_label(pr, "flaky-quarantine")
    again = LocalForge(forge.bare, tmp_path / ".forge")
    rec = again.prs()[0]
    assert rec["id"] == "PR-1" and rec["draft"] and rec["state"] == "open"
    assert rec["comments"] == ["note"] and again.labels(pr) == {"flaky-quarantine"}
    assert (tmp_path / ".forge" / "sample-repo.json").exists()
    assert not list((tmp_path / ".forge").glob("*.tmp"))
    forge.create_branch("redtogreen/q-2", forge.sha0)
    assert again.open_pr("redtogreen/q-2", "t", "b") == "PR-2"


def test_labels_agent_set_and_external_stop(forge):
    forge.create_branch("redtogreen/q-1", forge.sha0)
    pr = forge.open_pr("redtogreen/q-1", "t", "b")
    with pytest.raises(GuardError):
        forge.add_label(pr, "agent:stop")
    forge.add_label_external(pr, "agent:stop")
    assert "agent:stop" in forge.labels(pr)


def test_sha_comment_and_close(forge):
    forge.comment(forge.sha0, "diagnosis")
    assert forge.sha_comments(forge.sha0) == ["diagnosis"]
    forge.create_branch("redtogreen/q-1", forge.sha0)
    pr = forge.open_pr("redtogreen/q-1", "t", "b")
    forge.close_pr(pr, "done")
    assert forge.prs()[0]["state"] == "closed"


def test_commit_through_symlink_never_writes_outside(forge, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("untouched")
    work = tmp_path / "evil"
    subprocess.run([*GIT, "clone", "-q", str(forge.bare), str(work)], check=True)
    (work / "tests" / "evil.py").symlink_to(outside)
    subprocess.run([*GIT, "add", "."], cwd=work, check=True)
    subprocess.run([*GIT, "commit", "-q", "-m", "symlink"], cwd=work, check=True)
    subprocess.run([*GIT, "push", "-q", "origin", "HEAD:refs/heads/redtogreen/sym"], cwd=work, check=True)
    forge.commit("redtogreen/sym", {"tests/evil.py": b"pwned"}, "write through link")
    assert outside.read_text() == "untouched"
    assert main_sha(forge.bare) == forge.sha0
