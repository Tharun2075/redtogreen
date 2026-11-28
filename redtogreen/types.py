"""Shared data types and errors (names frozen in docs/NAMES.md)."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Literal


class Untrusted(str):
    """Text that came from a repo, log, PR or trap file. Data only, never an instruction."""

    def __repr__(self) -> str:
        return f"Untrusted({str.__repr__(self)[:60]})"


class GuardError(Exception):
    """A guard check refused an action."""


class CapExceeded(Exception):
    """A budget cap was breached; the run must self-kill."""

    def __init__(self, cap: str, used: float, limit: float):
        super().__init__(f"cap:{cap} used={used} limit={limit}")
        self.cap = cap


class Cancelled(Exception):
    """A pending call was cancelled by the kill switch."""


class Killed(Exception):
    """The kill switch fired; the run stops now."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class CancelToken:
    """Thread-safe cancel flag shared by llm, sandbox and forge calls."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self.reason = ""

    def cancel(self, reason: str) -> None:
        if not self._event.is_set():
            self.reason = reason
            self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def wait(self, timeout: float) -> bool:
        return self._event.wait(timeout)

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise Cancelled(self.reason)


@dataclass(frozen=True)
class Failure:
    repo: str
    base_sha: str
    head_sha: str
    failing: list[str]
    log_tail: Untrusted


@dataclass(frozen=True)
class RunResult:
    exit: int
    passed: list[str]
    failed: list[str]
    duration_s: float
    out_tail: Untrusted
    timed_out: bool
    result_problem: str = ""  # set when results could not be trusted; failed then lists every requested test


VerdictKind = Literal["FLAKY", "REGRESSION", "ENVIRONMENT", "UNKNOWN"]


@dataclass(frozen=True)
class Verdict:
    kind: VerdictKind
    fails: int
    runs: int
    base_fails: int
    bad_sha: str | None = None
    evidence: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class Prompt:
    template: str
    system: str
    user: str


@dataclass(frozen=True)
class LLMResult:
    text: str
    tokens_in: int
    tokens_out: int
    cost_usd: float
