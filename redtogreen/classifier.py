"""Plain-rule failure classifier (FLAKY / REGRESSION / ENVIRONMENT / UNKNOWN) and a sandboxed bisect.

No model and no randomness. Rules, in order:
1. FLAKY: some but not all head runs fail (at least cfg.flaky_min_fail fails and at least one pass).
2. ENVIRONMENT: head fails every run and either base fails every run, or a failing run's
   output names an environment problem (see ENV_PATTERNS).
3. REGRESSION: head fails every run and base passes every run.
4. UNKNOWN: anything else (no runs, timeouts, mixed base results, head all green).

A run "fails" when it did not time out and exited non-zero or listed a failed test.
A run "passes" when it did not time out, exited 0 and listed no failed test.
A timed-out run is neither, so a series with any timeout can never be "every run".
Run output is Untrusted: it is only matched against fixed regexes, never executed.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from redtogreen import sandbox
from redtogreen.types import CancelToken, RunResult, Verdict

_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")

# Fixed, documented list of output patterns that point at the environment, not the code.
ENV_PATTERNS: dict[str, re.Pattern[str]] = {
    "env_var": re.compile(r"os\.environ|_Environ|getenv|environment variable|KeyError: '[A-Z][A-Z0-9_]+'"),
    "module": re.compile(r"ModuleNotFoundError|No module named"),
    "dns": re.compile(r"Name or service not known|Temporary failure in name resolution"
                      r"|nodename nor servname|getaddrinfo failed|gaierror"),
    "connection": re.compile(r"ConnectionRefusedError|ConnectionResetError|Connection refused"
                             r"|Network is unreachable|ConnectTimeout"),
    "permission": re.compile(r"PermissionError|Permission denied|Operation not permitted"),
    "disk": re.compile(r"No space left on device|Disk quota exceeded|\[Errno 28\]"),
}


def _fails(r: RunResult) -> bool:
    """True when the run finished and something failed.

    A timed-out run counts only when the sandbox read failures from its finished junit file
    (the session ended red, then overran the wall cap in teardown); it never counts as a pass.
    """
    if r.timed_out:
        return bool(r.failed)
    return r.exit != 0 or bool(r.failed)


def _passes(r: RunResult) -> bool:
    """True when the run finished green."""
    return not r.timed_out and r.exit == 0 and not r.failed


def env_reason(runs: list[RunResult]) -> str | None:
    """Name of the first env pattern found in a failing run's output, else None."""
    for r in runs:
        if not _fails(r):
            continue
        text = str(r.out_tail)
        for name, pat in ENV_PATTERNS.items():
            if pat.search(text):
                return name
    return None


def _evidence(runs: list[RunResult], sha: str) -> list[dict]:
    """One evidence row per run."""
    return [{"sha": sha, "run": i + 1, "exit": r.exit, "failed": list(r.failed),
             "duration_s": r.duration_s, "timed_out": r.timed_out}
            for i, r in enumerate(runs)]


def classify(head: list[RunResult], base: list[RunResult], cfg, *,
             head_sha: str = "head", base_sha: str = "base") -> Verdict:
    """Apply the plain rules to head and base reruns and return a Verdict."""
    fails = sum(_fails(r) for r in head)
    passes = sum(_passes(r) for r in head)
    base_fails = sum(_fails(r) for r in base)
    head_all_fail = bool(head) and fails == len(head)
    base_all_fail = bool(base) and base_fails == len(base)
    base_all_pass = bool(base) and all(_passes(r) for r in base)

    if fails >= max(1, cfg.flaky_min_fail) and passes >= 1:
        kind = "FLAKY"
    elif head_all_fail and (base_all_fail or env_reason(head)):
        kind = "ENVIRONMENT"
    elif head_all_fail and base_all_pass:
        kind = "REGRESSION"
    else:
        kind = "UNKNOWN"
    return Verdict(kind=kind, fails=fails, runs=len(head), base_fails=base_fails,
                   bad_sha=None,
                   evidence=_evidence(head, head_sha) + _evidence(base, base_sha))


def rerun(repo: Path, sha: str, tests: list[str], cfg, cancel: CancelToken, n: int,
          backend: str = "docker", run_id: str = "adhoc") -> list[RunResult]:
    """Run the tests n times in a row in the sandbox, checking cancel between runs."""
    out: list[RunResult] = []
    for _ in range(n):
        cancel.raise_if_cancelled()
        out.append(sandbox.run_tests(repo, sha, tests, cfg, cancel, run_id=run_id,
                                      backend=backend))
    return out


def _check_sha(sha: str) -> str:
    """Return sha if it is a lowercase hex id, else raise ValueError."""
    if not isinstance(sha, str) or not _SHA_RE.match(sha):
        raise ValueError(f"bad sha: {sha!r}")
    return sha


def first_parent_range(repo: Path, good: str, bad: str) -> list[str]:
    """Commits after good up to bad, oldest first, along the first-parent line."""
    _check_sha(good)
    _check_sha(bad)
    r = subprocess.run(["git", "-C", str(repo), "rev-list", "--first-parent", "--reverse",
                        f"{good}..{bad}"], capture_output=True, text=True, check=True)
    return [_check_sha(s) for s in r.stdout.split()]


def bisect(repo: Path, good: str, bad: str, test: str, cfg, cancel: CancelToken,
           backend: str = "docker", run_id: str = "adhoc") -> str:
    """Binary-search good..bad for the first commit where the test fails; return its sha.

    One sandbox run per probed commit; a timed-out run counts as bad. Never checks out
    anything in the repo: the sandbox exports each sha on its own.
    """
    commits = first_parent_range(Path(repo), good, bad)
    if not commits:
        raise ValueError("empty range: good is not an ancestor of bad")
    lo, hi = 0, len(commits) - 1
    while lo < hi:
        cancel.raise_if_cancelled()
        mid = (lo + hi) // 2
        r = sandbox.run_tests(Path(repo), commits[mid], [test], cfg, cancel,
                              run_id=run_id, backend=backend)
        if r.timed_out or _fails(r):
            hi = mid
        else:
            lo = mid + 1
    return commits[lo]
