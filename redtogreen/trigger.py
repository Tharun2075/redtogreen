"""Turn a red build into a Failure. Local mode emulates CI: run the suite at head in the sandbox."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from . import sandbox
from .config import Config
from .types import CancelToken, Failure, Untrusted

_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,120}$")


def valid_ref(ref: str) -> bool:
    """True for a plain branch, tag or sha name; refuses shell, option and range shapes."""
    return bool(_REF_RE.fullmatch(ref or "")) and ".." not in ref and "/-" not in ref and "/." not in ref


def resolve(repo: Path, ref: str) -> str:
    """Full commit sha for a branch, tag or sha (validated before git sees it)."""
    if not valid_ref(ref):
        raise ValueError(f"bad ref: {ref!r}")
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "--quiet",
                           f"{ref}^{{commit}}"], capture_output=True, text=True, check=True,
                          timeout=30).stdout.strip()


def from_local(repo: Path, head_ref: str, base_ref: str, cfg: Config, cancel: CancelToken, *,
               backend: str = "docker", ci_attempts: int = 5, run_id: str = "trigger") -> Failure:
    """Run the full suite at head up to ci_attempts times (like a CI retry) until it goes red.

    A Failure with an empty failing list means the build stayed green.
    """
    head, base = resolve(repo, head_ref), resolve(repo, base_ref)
    res = None
    for _ in range(max(1, ci_attempts)):
        res = sandbox.run_tests(repo, head, [], cfg, cancel, run_id=run_id, backend=backend)
        if res.failed or res.exit not in (0, 5) or res.timed_out:
            break
    failing = sorted(set(res.failed))
    if not failing and res.exit not in (0, 5):
        failing = ["tests"]  # red with no test ids (collection error, crash): rerun the whole suite
    return Failure(repo=str(repo), base_sha=base, head_sha=head, failing=failing,
                   log_tail=Untrusted(res.out_tail))
