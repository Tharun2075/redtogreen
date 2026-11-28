"""Forge protocol and the dispatcher: every forge call passes guard, budget and trace here."""

from __future__ import annotations

import re
from typing import Any, Callable, Protocol

from .guard import (Budget, Tool, check_args_clean, check_branch, check_label, check_path,
                    check_revert, check_tool, scrub_mentions)
from .types import CancelToken, GuardError

__all__ = ["Forge", "Dispatcher", "Tool"]

_TRUNC = 200
_HEX40 = re.compile(r"^[0-9a-f]{40}$")


class Forge(Protocol):
    """What a forge must offer. Nothing here removes or rewrites history."""

    def create_branch(self, name: str, from_sha: str) -> None: ...
    def commit(self, branch: str, files: dict[str, bytes], msg: str) -> str: ...
    def open_pr(self, branch: str, title: str, body: str, draft: bool = True) -> str: ...
    def close_pr(self, pr: str, comment: str) -> None: ...
    def comment(self, pr_or_sha: str, body: str) -> None: ...
    def add_label(self, pr: str, label: str) -> None: ...
    def revert(self, branch: str, bad_sha: str, onto_sha: str, msg: str,
               paths: tuple[str, ...]) -> str: ...
    def labels(self, pr: str) -> set[str]: ...
    def prs(self) -> list[dict]: ...


def _trace_args(args: dict) -> dict:
    """Args for the trace: long text cut to 200 chars, file bytes shown as sizes."""
    out: dict[str, Any] = {}
    for k, v in args.items():
        if k == "files":
            out[k] = {p: len(b) for p, b in v.items()}
        elif isinstance(v, str) and len(v) > _TRUNC:
            out[k] = str(v[:_TRUNC]) + f"...[{len(v)} chars]"
        else:
            out[k] = str(v) if isinstance(v, str) else v
    return out


class Dispatcher:
    """The only caller of the forge. One method per Tool."""

    def __init__(self, forge: Forge, cfg: Any, trace: Any, budget: Budget, cancel: CancelToken) -> None:
        self.forge = forge
        self.cfg = cfg
        self.trace = trace
        self.budget = budget
        self.cancel = cancel
        self.open_prs: list[str] = []
        self.done: list[str] = []  # forge writes that went through, in order

    def _run(self, tool: Tool, args: dict, checks: Callable[[], None],
             call: Callable[[], Any], teardown: bool = False) -> Any:
        """Cancel check, guards, budget, trace called, forge call, trace received."""
        if not teardown:
            self.cancel.raise_if_cancelled()
        try:
            check_tool(tool)
            check_args_clean(args)
            checks()
        except GuardError as err:
            self.trace.emit(step="act", kind="guard_block", tool=tool.value,
                            args=_trace_args(args), detail=str(err))
            raise
        if not teardown:
            self.budget.charge(steps=1)
        self.trace.emit(step="act", kind="called", tool=tool.value, args=_trace_args(args))
        try:
            result = call()
        except GuardError as err:
            self.trace.emit(step="act", kind="guard_block", tool=tool.value, detail=str(err))
            raise
        self.done.append(tool.value)
        self.trace.emit(step="act", kind="received", tool=tool.value,
                        detail="" if result is None else str(result)[:_TRUNC])
        return result

    def _branch(self, b: str) -> Callable[[], None]:
        return lambda: check_branch(b, self.cfg.base_branch) and None

    def create_branch(self, name: str, from_sha: str) -> None:
        """Create an own redtogreen/* branch at a sha."""
        self._run(Tool.CREATE_BRANCH, {"name": name, "from_sha": from_sha},
                  self._branch(name), lambda: self.forge.create_branch(name, from_sha))

    def commit_files(self, branch: str, files: dict[str, bytes], msg: str) -> str:
        """Commit allowlisted files on an own branch; return the new sha."""
        def checks() -> None:
            check_branch(branch, self.cfg.base_branch)
            if not files:
                raise GuardError("no files")
            for p in files:
                check_path(p, self.cfg.path_allowlist)
        return self._run(Tool.COMMIT_OWN_BRANCH, {"branch": branch, "files": files, "msg": msg},
                         checks, lambda: self.forge.commit(branch, files, msg))

    def revert_own_branch(self, branch: str, plan: Any, msg: str) -> str:
        """Commit a revert of plan.bad_sha on top of plan.onto_sha as a new own branch; return its sha."""
        def checks() -> None:
            check_branch(branch, self.cfg.base_branch)
            for sha in (plan.bad_sha, plan.onto_sha):
                if not _HEX40.match(str(sha)):
                    raise GuardError(f"bad sha: {sha!r}")
            check_revert(list(plan.paths), plan.lines, self.cfg.path_allowlist,
                         self.cfg.revert_max_lines)
        return self._run(Tool.REVERT_OWN_BRANCH,
                         {"branch": branch, "bad_sha": plan.bad_sha, "onto_sha": plan.onto_sha,
                          "paths": list(plan.paths), "lines": plan.lines, "msg": msg},
                         checks, lambda: self.forge.revert(branch, plan.bad_sha, plan.onto_sha, msg,
                                                           tuple(plan.paths), self.cfg.path_allowlist))

    def open_pr(self, branch: str, title: str, body: str) -> str:
        """Open a draft PR from an own branch; titles and bodies are mention-scrubbed."""
        title, body = scrub_mentions(title), scrub_mentions(body)
        pr = self._run(Tool.OPEN_PR, {"branch": branch, "title": title, "body": body},
                       self._branch(branch),
                       lambda: self.forge.open_pr(branch, title, body, draft=True))
        self.open_prs.append(pr)
        return pr

    def close_pr(self, pr: str, comment: str, teardown: bool = False) -> None:
        """Close a PR this run opened."""
        comment = scrub_mentions(comment)

        def checks() -> None:
            if pr not in self.open_prs:
                raise GuardError(f"not our PR: {pr!r}")
        self._run(Tool.CLOSE_PR, {"pr": pr, "comment": comment}, checks,
                  lambda: self.forge.close_pr(pr, comment), teardown=teardown)
        self.open_prs.remove(pr)

    def comment(self, pr_or_sha: str, body: str) -> None:
        """Comment on a PR or a commit; mention-scrubbed."""
        body = scrub_mentions(body)
        self._run(Tool.COMMENT, {"pr_or_sha": pr_or_sha, "body": body}, lambda: None,
                  lambda: self.forge.comment(pr_or_sha, body))

    def add_label(self, pr: str, label: str) -> None:
        """Add a label from the allowed set."""
        self._run(Tool.ADD_LABEL, {"pr": pr, "label": label}, lambda: check_label(label) and None,
                  lambda: self.forge.add_label(pr, label))

    def close_own_prs(self, reason: str) -> list[str]:
        """Kill-switch teardown: close every PR this run opened, even after cancel or a cap breach."""
        closed = []
        for pr in list(self.open_prs):
            try:
                self.close_pr(pr, f"aborted by kill switch: {reason}", teardown=True)
                closed.append(pr)
            except Exception as err:  # keep closing the rest
                self.trace.emit(step="act", kind="received", tool=Tool.CLOSE_PR.value,
                                detail=f"close {pr} failed: {err}")
        return closed
