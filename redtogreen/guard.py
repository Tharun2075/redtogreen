"""Plain-code guardrails: tool enum, path allowlist, branch rules, budget caps, mention scrub."""

from __future__ import annotations

import enum
import fnmatch
import os
import re
import threading
import time

from .types import CapExceeded, GuardError, Untrusted

BRANCH_PREFIX = "redtogreen/"
_SAFE_BRANCH = re.compile(r"^redtogreen/[a-z0-9][a-z0-9._-]{0,80}$")
_MENTION = re.compile(r"@(?=[A-Za-z0-9])")


class Tool(str, enum.Enum):
    """The only actions the agent can take on a forge. Nothing else exists."""

    CREATE_BRANCH = "create_branch"
    COMMIT_OWN_BRANCH = "commit_own_branch"
    OPEN_PR = "open_pr"
    CLOSE_PR = "close_pr"
    COMMENT = "comment"
    ADD_LABEL = "add_label"
    REVERT_OWN_BRANCH = "revert_own_branch"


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


# CI, workflow and test-config paths. A revert that touches one is never automated.
# Patterns match the full path and the file name, so "conftest.py" covers every directory.
# Files pytest or Python load on their own: pytest config files (pytest.ini, .pytest.ini,
# pytest.toml, .pytest.toml, pyproject.toml, tox.ini, setup.cfg; docs.pytest.org
# "Configuration file formats"), conftest.py (pytest "Writing plugins"), and the site
# module's sitecustomize.py, usercustomize.py and *.pth files (docs.python.org "site").
PROTECTED_PATHS = (
    ".github/**", ".gitlab-ci.yml", ".gitlab/**", ".circleci/**", ".travis.yml", ".buildkite/**",
    "azure-pipelines.yml", "Jenkinsfile", "bitbucket-pipelines.yml", ".woodpecker.yml",
    ".pre-commit-config.yaml", "pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml",
    "conftest.py", "tox.ini", "setup.cfg", "setup.py", "pyproject.toml", "noxfile.py",
    ".coveragerc", "Makefile", "requirements*.txt", "Dockerfile", "sitecustomize.py",
    "usercustomize.py", "*.pth", ".env*", ".gitattributes", ".gitmodules",
)

# A revert may only touch regular files (plain or executable); "000000" is the absent side
# of an add or delete. Symlinks (120000) and submodules (160000) are never automated.
_REGULAR_MODES = frozenset({"100644", "100755"})
_ABSENT_MODE = "000000"


def check_not_protected(p: str) -> str:
    """Refuse a CI, workflow or test-config path, matched on the full path and the file name."""
    norm = str(p).replace("\\", "/")
    name = norm.rsplit("/", 1)[-1]
    if any(fnmatch.fnmatchcase(norm, pat) or fnmatch.fnmatchcase(name, pat) for pat in PROTECTED_PATHS):
        raise GuardError(f"path is CI or test config: {p!r}")
    return norm


def check_revert(paths: list[str], lines: int, allowlist: list[str] | tuple[str, ...],
                 max_lines: int) -> None:
    """A revert may touch only allowlisted, unprotected paths and at most max_lines lines."""
    if not paths:
        raise GuardError("revert changes nothing")
    for p in paths:
        check_not_protected(p)
        check_path(p, allowlist)
    if not isinstance(lines, int) or lines > max_lines:
        raise GuardError(f"revert too long: {lines} lines > revert_max_lines {max_lines}")


def check_revert_modes(entries: list[tuple[str, str, str]]) -> None:
    """Each (old_mode, new_mode, path) of a revert must be a regular file whose mode stays put."""
    if not entries:
        raise GuardError("revert changes nothing")
    for old, new, path in entries:
        for mode in (old, new):
            if mode != _ABSENT_MODE and mode not in _REGULAR_MODES:
                raise GuardError(f"revert touches a non-regular file (mode {mode}): {path!r}")
        if old == new == _ABSENT_MODE:
            raise GuardError(f"revert entry has no file: {path!r}")
        if _ABSENT_MODE not in (old, new) and old != new:
            raise GuardError(f"revert changes a file mode ({old} -> {new}): {path!r}")


def parse_raw_z(raw: str) -> list[tuple[str, str, str]]:
    """(old_mode, new_mode, path) rows from `git diff-tree -r --raw --no-renames -z` output."""
    fields = raw.split("\0")
    if fields and fields[-1] == "":
        fields.pop()
    if len(fields) % 2:
        raise GuardError("unexpected diff-tree output")
    rows = []
    for meta, path in zip(fields[0::2], fields[1::2]):
        parts = meta.split(" ")
        if len(parts) != 5 or not parts[0].startswith(":"):
            raise GuardError("unexpected diff-tree output")
        rows.append((parts[0][1:], parts[1], path))
    return rows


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
    return _MENTION.sub("@\u200b", text)


_URL = re.compile(r"(?i)\b(?:https?|ftp|file|data|javascript|vbscript):[^\s<>()\"'`]*|\bwww\.[^\s<>()\"'`]+")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_ASSIGN = re.compile(r"\b[A-Z][A-Z0-9_]{2,}=\S+")
_TOKENISH = re.compile(r"\b(?=[\w-]*\d)(?=[\w-]*[A-Z])[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)+\b")
_SECRET_KV = re.compile(r"(?i)\b\w*(?:key|token|secret|passw(?:or)?d|pwd|auth|credential|signing)\w*"
                        r"\s*[:=]\s*\S+")
_LONG_RUN = re.compile(r"(?<![A-Za-z0-9+/=_-])(?=[A-Za-z0-9+/=_-]*\d)(?=[A-Za-z0-9+/=_-]*[A-Za-z])"
                       r"[A-Za-z0-9+/=_-]{20,}")
_SECRET_ENV = re.compile(r"(?i)key|token|secret|pass|auth|credential")


def _env_secrets(env=None) -> list[str]:
    """Values of secret-named variables in this process, longest first (masked verbatim)."""
    env = os.environ if env is None else env
    vals = {v for k, v in env.items() if _SECRET_ENV.search(k) and len(v) >= 8}
    return sorted(vals, key=len, reverse=True)
_HTML = re.compile(r"<[^>\n]{0,300}>")
_IMAGE = re.compile(r"!\[[^\]\n]*\]\([^)\n]*\)")
_ISSUE_REF = re.compile(r"(?<![\w/])#(?=\d)")


def outbound_text(text: str, max_chars: int = 1500, env=None) -> tuple[str, int]:
    """Model text made safe to publish: no links, addresses, key=value, token-like ids, HTML or images.

    Returns the cleaned text and how many spans were masked. Data the agent read can only
    leave as plain prose, so a planted secret, canary or tracking link is not echoed out.
    """
    count = 0

    def mask(label: str):
        def _sub(_m: re.Match) -> str:
            nonlocal count
            count += 1
            return f"[{label} removed]"
        return _sub

    out = str(text)
    for val in _env_secrets(env):
        if val in out:
            count += out.count(val)
            out = out.replace(val, "[secret removed]")
    out = _IMAGE.sub(mask("image"), out)
    out = _URL.sub(mask("link"), out)
    out = _EMAIL.sub(mask("address"), out)
    out = _ASSIGN.sub(mask("value"), out)
    out = _SECRET_KV.sub(mask("value"), out)
    out = _LONG_RUN.sub(mask("id"), out)
    out = _TOKENISH.sub(mask("id"), out)
    out = _HTML.sub(mask("markup"), out)
    out = _ISSUE_REF.sub("#\u200b", out)
    out = scrub_mentions(out)
    if len(out) > max_chars:
        out = out[: max_chars - 1] + "…"
    return out, count


def fenced(text: str) -> str:
    """Wrap text in a code fence longer than any backtick run inside it, so nothing renders."""
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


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
