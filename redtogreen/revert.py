"""Revert plan for a REGRESSION: code reads the bad commit, the guard decides, nothing is executed from text.

The model never supplies the sha, branch, title, paths or line count. They come from bisect
and from git plumbing on the bare repo, called with fixed argument lists.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .guard import check_revert_modes, parse_raw_z
from .quarantine import pr_body
from .types import GuardError, Verdict

_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_SAFE_TEST = re.compile(r"[^A-Za-z0-9_./:\[\]-]")


@dataclass(frozen=True)
class RevertPlan:
    """What a revert of bad_sha on top of onto_sha would change, read from git."""

    bad_sha: str
    onto_sha: str
    paths: tuple[str, ...]
    lines: int


def _git(repo: Path, *args: str) -> str:
    """Read-only git call on the bare repo; argv list, never a shell."""
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise GuardError(f"git {args[0]} failed: {r.stderr.strip()[-200:]}")
    return r.stdout


def _full_sha(repo: Path, ref: str) -> str:
    """Resolve a hex sha to a full 40-char commit id."""
    if not re.match(r"^[0-9a-f]{7,40}$", ref or ""):
        raise GuardError(f"bad sha: {ref!r}")
    sha = _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").strip()
    if not _SHA_RE.match(sha):
        raise GuardError(f"bad sha: {ref!r}")
    return sha


def plan(repo: Path, bad_sha: str, onto_sha: str) -> RevertPlan:
    """Refuse merge and root commits; return the paths and line count the revert would touch."""
    bad, onto = _full_sha(repo, bad_sha), _full_sha(repo, onto_sha)
    parents = _git(repo, "rev-list", "--parents", "-n", "1", bad).split()[1:]
    if len(parents) > 1:
        raise GuardError(f"bad commit {bad[:12]} is a merge commit")
    if not parents:
        raise GuardError(f"bad commit {bad[:12]} has no parent")
    # file types first: only regular files whose mode stays put, never a symlink or submodule
    check_revert_modes(parse_raw_z(_git(repo, "diff-tree", "-r", "--no-renames", "--raw", "-z",
                                        parents[0], bad)))
    paths, lines = [], 0
    for row in _git(repo, "diff-tree", "-r", "--no-renames", "--numstat", "-z",
                    parents[0], bad).split("\0"):
        if not row:
            continue
        added, deleted, path = row.split("\t", 2)
        paths.append(path)
        # binary files show "-": count them as over any cap
        lines += int(added) + int(deleted) if added.isdigit() and deleted.isdigit() else 10**6
    return RevertPlan(bad, onto, tuple(paths), lines)


def branch_name(bad_sha: str, run_id: str) -> str:
    """Own branch for the revert, built from the sha and run id only."""
    return f"redtogreen/revert-{bad_sha[:12]}-{run_id.lower()}"


def commit_message(bad_sha: str) -> str:
    """Fixed revert commit message."""
    return f"Revert {bad_sha[:12]}\n\nThis reverts commit {bad_sha}. Made by RedToGreen."


def title(bad_sha: str, test: str) -> str:
    """PR title from the sha and the failing test id (non-id characters dropped)."""
    return f"Revert {bad_sha[:10]}: fails {_SAFE_TEST.sub('', test)[:120]}"


def _proof_rows(label: str, runs: list) -> list[str]:
    """One table row per sandbox run of the revert commit."""
    return [f"| {label} | {i + 1} | {r.exit} | {len(r.failed)} | {r.duration_s:.2f} | "
            f"{'yes' if r.timed_out else 'no'} |" for i, r in enumerate(runs)]


def proof_table(p: RevertPlan, revert_sha: str, failing: list, suite: list) -> str:
    """Code-built table: what the revert touched and how it ran in the sandbox."""
    head = [f"Reverts `{p.bad_sha[:12]}` on `{p.onto_sha[:12]}` as `{revert_sha[:12]}`: "
            f"{len(p.paths)} file(s), {p.lines} line(s).", "",
            "| tests | run | exit | failed | seconds | timed out |", "|---|---|---|---|---|---|"]
    return "\n".join(head + _proof_rows("failing tests", failing) + _proof_rows("full suite", suite))


def body(verdict: Verdict, p: RevertPlan, revert_sha: str, failing: list, suite: list,
         explanation: str) -> str:
    """PR body: the revert proof table, then the usual evidence and fenced, filtered prose."""
    return "### Revert proof\n" + proof_table(p, revert_sha, failing, suite) + "\n\n" + \
        pr_body(verdict, explanation)
