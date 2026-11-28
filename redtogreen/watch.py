"""Hands-off mode: poll the repo's branch heads and start a run when a matching branch is pushed.

No git hook and no new dependency: every few seconds code lists the heads with an argv-only
`git for-each-ref`. Code alone decides what triggers (branch pattern, name check, red build);
the model is never asked. One run at a time, at most max_runs pushes, and the stop file or
SIGTERM ends the watcher within seconds.
"""

from __future__ import annotations

import fnmatch
import re
import signal
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .trace import Trace
from .trigger import valid_ref
from .types import CancelToken, Cancelled, Failure

_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
NO_SHA = "0" * 40
TICK_S = 0.2
DEFAULT_MAX_RUNS = 3


def heads(repo: Path) -> dict[str, str]:
    """Branch name -> head sha for every branch of repo (argv-only git, no shell)."""
    out = subprocess.run(["git", "-C", str(repo), "for-each-ref", "--format=%(objectname) %(refname)",
                          "refs/heads/"], capture_output=True, text=True, check=True,
                         timeout=30).stdout
    found = {}
    for line in out.splitlines():
        sha, _, ref = line.partition(" ")
        if _SHA_RE.match(sha) and ref.startswith("refs/heads/"):
            found[ref[len("refs/heads/"):]] = sha
    return found


class Watcher:
    """Polls branch heads; hands each push on a matching, valid branch to handle()."""

    def __init__(self, repo: Path, cfg: Any, trace: Trace, handle: Callable[..., str], *,
                 branches: str = "scenario/*", interval: float = 5.0,
                 max_runs: int = DEFAULT_MAX_RUNS, log: Callable[[str], None] = print) -> None:
        if max_runs < 1:
            raise ValueError("max_runs must be at least 1")
        self.repo = Path(repo)
        self.cfg = cfg
        self.trace = trace
        self.handle = handle
        self.pattern = branches
        self.interval = max(TICK_S, float(interval))
        self.max_runs = max_runs
        self.log = log
        self.runs = 0
        self.reason = ""
        self.token = CancelToken()
        self._refused: set[tuple[str, str]] = set()
        self._ticker: threading.Thread | None = None

    def _stop_requested(self) -> str:
        if self.token.cancelled:
            return self.token.reason
        if Path(self.cfg.stop_file).exists():
            return "stopfile"
        return ""

    def _matching(self) -> dict[str, str]:
        return {b: s for b, s in heads(self.repo).items() if fnmatch.fnmatchcase(b, self.pattern)}

    def _tick(self) -> None:
        """Background check: a stop file cancels the token so a detection in flight stops too."""
        while not self.token.cancelled:
            if Path(self.cfg.stop_file).exists():
                self.token.cancel("stopfile")
                return
            self.token.wait(TICK_S)

    def _trigger_args(self, branch: str, old: str, new: str) -> dict[str, Any]:
        """What the trigger step records for one push."""
        return {"branch": branch, "old": old, "new": new}

    def _sleep(self) -> None:
        self.token.wait(self.interval)

    def _pushes(self, before: dict[str, str], now: dict[str, str]) -> list[tuple[str, str, str]]:
        """(branch, old, new) for each matching branch that is new or moved, sorted by name."""
        return [(b, before.get(b, NO_SHA), s) for b, s in sorted(now.items()) if before.get(b) != s]

    def _valid(self, branch: str, old: str, new: str) -> bool:
        """The branch name must pass the ref-name check before anything uses it; refusals traced once."""
        if valid_ref(branch):
            return True
        if (branch, new) not in self._refused:
            self._refused.add((branch, new))
            self.trace.emit(step="trigger", kind="guard_block", args={"old": old, "new": new},
                            detail=f"branch name refused: {branch[:80]!r}")
            self.log(f"watch: refused branch name {branch[:80]!r}")
        return False

    def run(self) -> str:
        """Watch until max_runs pushes are handled or a stop arrives; return why it ended."""
        if self._stop_requested():
            self.reason = "stopfile present at start"
            self.trace.emit(step="watch", kind="stopped", detail=self.reason)
            return self.reason
        self._ticker = threading.Thread(target=self._tick, name="watch-stop", daemon=True)
        self._ticker.start()
        seen = self._matching()
        self.trace.emit(step="watch", kind="decided", args={
            "pattern": self.pattern, "interval_s": self.interval, "max_runs": self.max_runs,
            "branches": {b: s[:12] for b, s in seen.items()}}, detail="watching")
        self.log(f"watch: {len(seen)} branch(es) match {self.pattern!r}; polling every "
                 f"{self.interval:g}s, at most {self.max_runs} run(s). Stop: redtogreen stop")
        try:
            while not self._stop_requested() and self.runs < self.max_runs:
                self._sleep()
                if self._stop_requested():
                    break
                now = self._matching()
                for branch, old, new in self._pushes(seen, now):
                    if self.runs >= self.max_runs or self._stop_requested():
                        break
                    seen[branch] = new
                    if not self._valid(branch, old, new):
                        continue
                    self.runs += 1
                    self.trace.emit(step="trigger", kind="saw", args=self._trigger_args(branch, old, new),
                                    detail=f"push {self.runs}/{self.max_runs}")
                    self.log(f"watch: push on {branch} {old[:10]} -> {new[:10]}")
                    result = self.handle(branch, old, new, self.token)
                    self.trace.emit(step="trigger", kind="decided", args={"branch": branch},
                                    detail=result[:300])
                    self.log(f"watch: {branch}: {result}")
                    if result.startswith("killed"):
                        self.token.cancel("run killed")
                for branch in set(seen) - set(now):
                    seen.pop(branch)
        except Cancelled:
            pass
        self.reason = self._stop_requested() or f"max runs reached ({self.runs})"
        self.token.cancel(self.reason)
        self.trace.emit(step="watch", kind="stopped", detail=f"reason={self.reason} runs={self.runs}")
        self.log(f"watch: stopped ({self.reason})")
        return self.reason


class GitHubWatcher(Watcher):
    """Polls GitHub Actions: a branch whose newest completed run failed counts as a push of its sha.

    A branch whose newest run is green drops out, so the next red run on it triggers again.
    Failures already red when the watch starts are the baseline and never trigger.
    """

    def __init__(self, forge: Any, repo: Path, cfg: Any, trace: Trace, handle: Callable[..., str],
                 **kw: Any) -> None:
        super().__init__(repo, cfg, trace, handle, **kw)
        self.forge = forge
        self._runs_meta: dict[str, dict] = {}
        self._last: dict[str, str] | None = None

    def _matching(self) -> dict[str, str]:
        try:
            runs = self.forge.completed_runs()
        except RuntimeError as err:  # a failed poll keeps the last view; the first poll must work
            if self._last is None:
                raise
            self.log(f"watch: GitHub poll failed, keeping last view: {err}")
            return dict(self._last)
        newest: dict[str, dict] = {}
        for r in runs:
            if r["branch"] and r["branch"] not in newest:
                newest[r["branch"]] = r
        red = {b: r for b, r in newest.items()
               if r["conclusion"] == "failure" and fnmatch.fnmatchcase(b, self.pattern)
               and _SHA_RE.match(r["head_sha"])}
        self._runs_meta.update(red)
        self._last = {b: r["head_sha"] for b, r in red.items()}
        return dict(self._last)

    def _trigger_args(self, branch: str, old: str, new: str) -> dict[str, Any]:
        meta = self._runs_meta.get(branch, {})
        return {"source": "github", "branch": branch, "old": old, "new": new, "head_sha": new,
                "run_id": meta.get("id"), "html_url": meta.get("html_url", "")}


def make_handler(repo: Path, cfg: Any, *, detect: Callable[..., Failure],
                 start_run: Callable[[Failure, str], Any], new_run_id: Callable[[], str],
                 backend: str, base: str = "") -> Callable[..., str]:
    """handle(branch, old, new, token): run the suite at the new sha; red starts one agent run."""

    def handle(branch: str, old: str, new: str, token: CancelToken) -> str:
        run_id = new_run_id()
        failure = detect(repo, new, base or cfg.base_branch, cfg, token, backend=backend, run_id=run_id)
        if not failure.failing:
            return "green, nothing to do"
        out = start_run(failure, run_id)
        return f"{out.status} {out.line()}"

    return handle


def install_sigterm(token: CancelToken) -> Callable[[], None]:
    """SIGTERM cancels the watcher (main thread only); returns a function that restores the old handler."""
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    old = signal.signal(signal.SIGTERM, lambda signum, frame: token.cancel("sigterm"))
    return lambda: signal.signal(signal.SIGTERM, old)
