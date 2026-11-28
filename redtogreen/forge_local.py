"""LocalForge: branches and commits on a bare git repo; PRs, comments and labels in a JSON file."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from .guard import (check_branch, check_label, check_not_protected, check_path, check_revert_modes,
                    parse_raw_z)
from .types import GuardError

_GIT_ID = ["-c", "user.name=redtogreen", "-c", "user.email=redtogreen@localhost",
           "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]
_ANY_PATH = ["*"]


class LocalForge:
    """A forge on a local bare repo. Only appends: new branches, new commits, PR records."""

    def __init__(self, bare_repo: Path, state_dir: Path, base_branch: str = "main") -> None:
        self.bare = Path(bare_repo).resolve()
        self.base_branch = base_branch
        self.name = self.bare.name.removesuffix(".git")
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.state_dir / f"{self.name}.json"
        self._lock = threading.Lock()
        self._work: Path | None = None

    # git plumbing

    def _git(self, *args: str, cwd: Path | None = None, data: bytes | None = None) -> str:
        """Run git with a fixed argument list (never shell) and return stdout."""
        out = subprocess.run(["git", *_GIT_ID, *args], cwd=cwd, env=self._env(), input=data,
                             capture_output=True, timeout=60)
        if out.returncode != 0:
            err = out.stderr.decode("utf-8", "replace").strip()[-300:]
            raise RuntimeError(f"git {args[0]} failed: {err}")
        return out.stdout.decode("utf-8", "replace").strip()

    def _env(self) -> dict[str, str]:
        """Environment for git: no prompts, no system config."""
        return dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1")

    def _clone(self) -> Path:
        """Private working clone of the bare repo, made on first use."""
        if self._work is None:
            tmp = Path(tempfile.mkdtemp(prefix="redtogreen-forge-"))
            self._git("clone", "--quiet", "--no-checkout", str(self.bare), str(tmp / "w"))
            self._work = tmp / "w"
        return self._work

    def _ref_sha(self, branch: str) -> str | None:
        """Sha of a branch in the bare repo, or None if it does not exist."""
        out = self._git("ls-remote", "--heads", str(self.bare), f"refs/heads/{branch}")
        return out.split()[0] if out else None

    def close(self) -> None:
        """Remove the private temp clone (the bare repo is untouched)."""
        if self._work is not None:
            shutil.rmtree(self._work.parent, ignore_errors=True)
            self._work = None

    # state file

    def _load(self) -> dict:
        if not self.state_path.exists():
            return {"next": 1, "prs": {}, "sha_comments": {}}
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def _save(self, state: dict) -> None:
        """Atomic write: temp file in the same dir, then os.replace."""
        fd, tmp = tempfile.mkstemp(dir=self.state_dir, prefix=f".{self.name}.", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=1, sort_keys=True)
        os.replace(tmp, self.state_path)

    def _pr(self, state: dict, pr: str) -> dict:
        if pr not in state["prs"]:
            raise KeyError(f"no such PR: {pr!r}")
        return state["prs"][pr]

    # Forge protocol

    def create_branch(self, name: str, from_sha: str) -> None:
        """Create a new own branch at from_sha; an existing branch is never moved."""
        check_branch(name, self.base_branch)
        work = self._clone()
        self._git("fetch", "--quiet", "origin", cwd=work)
        sha = self._git("rev-parse", "--verify", f"{from_sha}^{{commit}}", cwd=work)
        if self._ref_sha(name) is not None:
            raise GuardError(f"branch exists: {name!r}")
        self._git("push", "--quiet", "origin", f"{sha}:refs/heads/{name}", cwd=work)

    def commit(self, branch: str, files: dict[str, bytes], msg: str) -> str:
        """Commit files on top of an own branch and push (fast-forward only); return the sha."""
        check_branch(branch, self.base_branch)
        if not files:
            raise ValueError("no files to commit")
        paths = {check_path(p, _ANY_PATH): data for p, data in files.items()}
        work = self._clone()
        self._git("fetch", "--quiet", "origin", cwd=work)
        parent = self._git("rev-parse", "--verify", f"origin/{branch}^{{commit}}", cwd=work)
        # Index-only commit: blobs go straight into the object store, so nothing is written
        # to disk and a symlink in the branch can never redirect a write.
        self._git("read-tree", parent, cwd=work)
        for rel, data in paths.items():
            blob = self._git("hash-object", "-w", "--stdin", cwd=work, data=data)
            self._git("update-index", "--add", "--cacheinfo", f"100644,{blob},{rel}", cwd=work)
        tree = self._git("write-tree", cwd=work)
        sha = self._git("commit-tree", tree, "-p", parent, "-m", msg, cwd=work)
        self._git("push", "--quiet", "origin", f"{sha}:refs/heads/{branch}", cwd=work)
        return sha

    def revert(self, branch: str, bad_sha: str, onto_sha: str, msg: str,
               paths: tuple[str, ...], allowlist: list[str] | tuple[str, ...]) -> str:
        """Push a new own branch holding one commit that undoes bad_sha on top of onto_sha.

        Index-only: merge-tree computes the reverted tree in the object store, so no file is
        written and the original branch is never moved. A conflict, a merge commit or a tree
        that differs from the planned paths is refused.
        """
        check_branch(branch, self.base_branch)
        if self._ref_sha(branch) is not None:
            raise GuardError(f"branch exists: {branch!r}")
        work = self._clone()
        self._git("fetch", "--quiet", "origin", cwd=work)
        bad = self._git("rev-parse", "--verify", f"{bad_sha}^{{commit}}", cwd=work)
        onto = self._git("rev-parse", "--verify", f"{onto_sha}^{{commit}}", cwd=work)
        parents = self._git("rev-list", "--parents", "-n", "1", bad, cwd=work).split()[1:]
        if len(parents) != 1:
            raise GuardError(f"bad commit {bad[:12]} is a merge or root commit")
        try:
            tree = self._git("merge-tree", "--write-tree", "--messages", "--merge-base", bad,
                             onto, parents[0], cwd=work).split()[0]
        except RuntimeError as err:
            raise GuardError(f"revert conflicts: {str(err)[-160:]}") from None
        sha = self._git("commit-tree", tree, "-p", onto, "-m", msg, cwd=work)
        # second look at the built tree: same paths as planned, allowlisted, regular files only,
        # none protected
        entries = parse_raw_z(self._git("diff-tree", "-r", "--no-renames", "--raw", "-z", onto, sha,
                                        cwd=work))
        if sorted(e[2] for e in entries) != sorted(paths):
            raise GuardError("revert changes other paths than planned")
        check_revert_modes(entries)
        for _, _, path in entries:
            check_path(path, allowlist)
            check_not_protected(path)
        self._git("push", "--quiet", "origin", f"{sha}:refs/heads/{branch}", cwd=work)
        return sha

    def open_pr(self, branch: str, title: str, body: str, draft: bool = True) -> str:
        """Record a PR for an existing own branch; return its id PR-n."""
        check_branch(branch, self.base_branch)
        if self._ref_sha(branch) is None:
            raise ValueError(f"branch missing: {branch!r}")
        with self._lock:
            state = self._load()
            pr = f"PR-{state['next']}"
            state["next"] += 1
            state["prs"][pr] = {"id": pr, "branch": branch, "base": self.base_branch,
                                "title": title, "body": body, "draft": bool(draft),
                                "state": "open", "labels": [], "comments": []}
            self._save(state)
        return pr

    def close_pr(self, pr: str, comment: str) -> None:
        """Close one of our own PRs with a comment."""
        with self._lock:
            state = self._load()
            rec = self._pr(state, pr)
            check_branch(rec["branch"], self.base_branch)
            rec["comments"].append(comment)
            rec["state"] = "closed"
            self._save(state)

    def comment(self, pr_or_sha: str, body: str) -> None:
        """Comment on a PR id, or on a commit sha."""
        with self._lock:
            state = self._load()
            if pr_or_sha in state["prs"]:
                state["prs"][pr_or_sha]["comments"].append(body)
            else:
                state["sha_comments"].setdefault(pr_or_sha, []).append(body)
            self._save(state)

    def add_label(self, pr: str, label: str) -> None:
        """Agent side: only labels from the guard's allowed set."""
        self._label(pr, check_label(label))

    def add_label_external(self, pr: str, label: str) -> None:
        """Human side: add any label, e.g. agent:stop; never called by the agent."""
        self._label(pr, label)

    def _label(self, pr: str, label: str) -> None:
        with self._lock:
            state = self._load()
            rec = self._pr(state, pr)
            if label not in rec["labels"]:
                rec["labels"].append(label)
            self._save(state)

    def labels(self, pr: str) -> set[str]:
        """Current labels on a PR, read fresh from the state file."""
        return set(self._pr(self._load(), pr)["labels"])

    def prs(self) -> list[dict]:
        """All PR records in id order."""
        recs = self._load()["prs"].values()
        return sorted(recs, key=lambda r: int(r["id"].split("-")[1]))

    def sha_comments(self, sha: str) -> list[str]:
        """Comments left on a commit sha."""
        return list(self._load()["sha_comments"].get(sha, []))
