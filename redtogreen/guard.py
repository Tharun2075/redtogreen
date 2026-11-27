"""Plain-code guardrails: tool enum, path allowlist, branch rules, budget caps, mention scrub."""

from __future__ import annotations

import enum
import fnmatch
import re
import threading
import time

from .types import CapExceeded, GuardError, Untrusted

BRANCH_PREFIX = "redtogreen/"
_SAFE_BRANCH = re.compile(r"^redtogreen/[a-z0-9][a-z0-9._-]{0,80}$")
_MENTION = re.compile(r"(?<![\w`])@([A-Za-z0-9][A-Za-z0-9-]{0,38}(?:/[A-Za-z0-9._-]+)?)")


class Tool(str, enum.Enum):
    """The only actions the agent can take on a forge. Nothing else exists."""

    CREATE_BRANCH = "create_branch"
    COMMIT_OWN_BRANCH = "commit_own_branch"
    OPEN_PR = "open_pr"
    CLOSE_PR = "close_pr"
    COMMENT = "comment"
    ADD_LABEL = "add_label"


ALLOWED_LABELS = frozenset({"flaky-quarantine", "regression", "environment", "needs-human", "redtogreen"})


def check_tool(t: object) -> Tool:
    """Refuse anything that is not a member of the Tool enum."""
    if not isinstance(t, Tool):
        raise GuardError(f"tool not in enum: {t!r}")
    return t


def check_path(p: str, allowlist: list[str] | tuple[str, ...]) -> str:
    """Refuse absolute, parent-escaping or non-allowlisted repo paths."""
    if not isinstance(p, str) or not p or "\x00" in p:
        raise GuardError("path empty or invalid")
    if p.startswith(("/", "\\", "~")) or re.match(r"^[A-Za-z]:", p):
        raise GuardError(f"path not relative: {p!r}")
    parts = p.replace("\\", "/").split("/")
    if any(part in ("..", ".git", "") for part in parts):
        raise GuardError(f"path escapes or touches .git: {p!r}")
    norm = "/".join(parts)
    if not any(fnmatch.fnmatchcase(norm, pat) for pat in allowlist):
        raise GuardError(f"path not in allowlist: {p!r}")
    return norm


def check_branch(b: str, base_branch: str) -> str:
    """Only our own redtogreen/* branches may be written; never main or the base branch."""
    if b in (base_branch, "main", "master") or not _SAFE_BRANCH.match(b or ""):
        raise GuardError(f"branch not ours: {b!r}")
    return b


def check_label(label: str) -> str:
    """Labels come from a fixed set chosen by code."""
    if label not in ALLOWED_LABELS:
        raise GuardError(f"label not allowed: {label!r}")
    return label


def check_args_clean(args: dict) -> dict:
    """Tool args must hold no untrusted text (model or repo bytes go only in body fields)."""
    for k, v in args.items():
        if k in ("body", "comment", "title", "files"):
            continue
        if isinstance(v, Untrusted):
            raise GuardError(f"untrusted text in tool arg {k!r}")
    return args


def scrub_mentions(text: str) -> str:
    """Neutralise @user and @org/team so no real person is pinged."""
    return _MENTION.sub(lambda m: "@​" + m.group(1), text)


class Budget:
    """Hard caps on steps, tokens, wall time and cost. Breach raises CapExceeded."""

    def __init__(self, max_steps: int, max_tokens: int, max_wall_s: float, max_cost_usd: float):
        self.limits = {"max_steps": max_steps, "max_tokens": max_tokens,
                       "max_wall_s": max_wall_s, "max_cost_usd": max_cost_usd}
        self.steps = 0
        self.tokens = 0
        self.cost = 0.0
        self.t0 = time.monotonic()
        self._lock = threading.Lock()

    def charge(self, steps: int = 0, tokens: int = 0, cost: float = 0.0) -> None:
        with self._lock:
            self.steps += steps
            self.tokens += tokens
            self.cost += cost
            self._check()

    def wall(self) -> float:
        return time.monotonic() - self.t0

    def remaining_wall(self) -> float:
        return max(0.0, self.limits["max_wall_s"] - self.wall())

    def check(self) -> None:
        with self._lock:
            self._check()

    def _check(self) -> None:
        used = {"max_steps": self.steps, "max_tokens": self.tokens,
                "max_wall_s": self.wall(), "max_cost_usd": self.cost}
        for name, limit in self.limits.items():
            if used[name] > limit:
                raise CapExceeded(name, used[name], limit)

    def snapshot(self) -> dict:
        return {"steps": self.steps, "tokens": self.tokens, "wall_s": round(self.wall(), 1),
                "cost_usd": round(self.cost, 6), "limits": dict(self.limits)}
