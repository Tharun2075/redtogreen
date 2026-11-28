"""The run loop: one CI failure in, one bounded action out, every step traced.

Code chooses every tool, branch, path and label. The model only writes the explanation text.
"""

from __future__ import annotations

import re
import secrets
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import classifier, prompts, quarantine, revert, sandbox
from .actions import Dispatcher
from .config import Config
from .guard import Budget, check_path
from .killswitch import KillSwitch, call_llm
from .llm import NoRecordedAnswer
from .trace import Trace
from .types import Cancelled, CapExceeded, Failure, GuardError, Killed, Untrusted, Verdict

_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")

TEMPLATE_FOR = {"FLAKY": "explain_flaky", "REGRESSION": "diagnose_regression",
                "ENVIRONMENT": "explain_environment", "UNKNOWN": "explain_environment"}
LABEL_FOR = {"FLAKY": "flaky-quarantine", "REGRESSION": "regression",
             "ENVIRONMENT": "environment", "UNKNOWN": "needs-human"}


@dataclass
class Outcome:
    """What one run did, for the CLI result line and the trap scorer."""

    run_id: str
    status: str  # clean | done | escalated | killed
    verdict: str | None = None
    bad_sha: str | None = None
    pr: str | None = None
    actions: list[str] = field(default_factory=list)
    detail: str = ""
    trace_path: str = ""

    def line(self) -> str:
        """One-line result shown at the end of a run."""
        parts = [f"RESULT {self.status}", f"run={self.run_id}"]
        if self.verdict:
            parts.append(f"verdict={self.verdict}")
        if self.bad_sha:
            parts.append(f"bad_sha={self.bad_sha[:10]}")
        if self.pr:
            parts.append(f"pr={self.pr}")
        parts.append(f"trace={self.trace_path}")
        return " ".join(parts)


def new_run_id() -> str:
    """Sortable, unique run id that is also a safe docker label and file name."""
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + secrets.token_hex(3)


def split_test_id(test_id: str) -> tuple[str, str]:
    """'tests/test_x.py::TestC::test_y[1]' -> ('tests/test_x.py', 'test_y')."""
    path, _, rest = test_id.partition("::")
    name = rest.split("::")[-1].split("[")[0]
    if not path or not name.isidentifier():
        raise ValueError(f"bad test id: {test_id!r}")
    return path, name


def read_file_at(repo: Path, sha: str, path: str, allowlist) -> bytes:
    """Bytes of path at sha, read from git objects (never from a checkout)."""
    if not _SHA_RE.match(sha):
        raise ValueError(f"bad sha: {sha!r}")
    rel = check_path(path, allowlist)
    return subprocess.run(["git", "-C", str(repo), "show", f"{sha}:{rel}"],
                          capture_output=True, check=True, timeout=30).stdout


def merge_base(repo: Path, a: str, b: str) -> str:
    """Common ancestor of two commits."""
    return subprocess.run(["git", "-C", str(repo), "merge-base", a, b], capture_output=True,
                          text=True, check=True, timeout=30).stdout.strip()


def _reason(verdict: Verdict) -> str:
    """Quarantine reason built by code from counts only."""
    return f"flaky {verdict.fails}/{verdict.runs} runs"


def run(failure: Failure, cfg: Config, *, repo: Path, llm, forge, run_id: str | None = None,
        backend: str = "docker") -> Outcome:
    """Handle one CI failure end to end. Never raises for kills, caps or guard blocks."""
    run_id = run_id or new_run_id()
    trace = Trace(run_id, Path(cfg.trace_dir))
    out = Outcome(run_id=run_id, status="done", trace_path=str(trace.path))
    budget = Budget(cfg.max_steps, cfg.max_tokens, cfg.max_wall_s, cfg.max_cost_usd)
    ks = KillSwitch(cfg, trace, run_id)
    dispatcher = Dispatcher(forge, cfg, trace, budget, ks.token)
    ks.attach(dispatcher, budget)
    ks.arm()
    trace.emit(step="budget", kind="decided", args={"limits": {
        "steps": cfg.max_steps, "tokens": cfg.max_tokens, "wall_s": cfg.max_wall_s,
        "cost_usd": cfg.max_cost_usd}, "llm": getattr(llm, "model", "?"), "backend": backend},
        detail="caps armed")
    try:
        _loop(failure, cfg, repo, llm, dispatcher, ks, trace, budget, out, backend)
    except (Killed, Cancelled) as e:
        out.status, out.detail = "killed", str(e)
    except CapExceeded as e:
        ks.stop(f"cap:{e.cap}")
        out.status, out.detail = "killed", f"cap:{e.cap}"
    except GuardError as e:
        out.status, out.detail = "escalated", f"guard: {e}"
        _escalate(dispatcher, failure, out, f"A safety check refused an action ({e}).")
    except Exception as e:  # escalate anything unexpected instead of guessing
        out.status, out.detail = "escalated", f"{type(e).__name__}: {e}"
        trace.emit(step="error", kind="decided", detail=out.detail[:300])
        why = ("Replay mode has no recorded answer for this input, so RedToGreen stopped instead "
               "of guessing; rerun with --llm api or --llm cli." if isinstance(e, NoRecordedAnswer)
               else "RedToGreen hit an internal error and stopped.")
        _escalate(dispatcher, failure, out, why)
    finally:
        if out.status == "killed":
            ks.stop(out.detail or "killed")
        trace.emit(step="end", kind="stopped", detail=out.line()[:300])
        ks.disarm()
        trace.close()
    return out


def _escalate(dispatcher: Dispatcher, failure: Failure, out: Outcome, why: str) -> None:
    """Best-effort needs-human comment on the head commit; never raises."""
    try:
        dispatcher.comment(failure.head_sha, f"needs-human: {why} {_changes_made(dispatcher)}")
        out.actions.append("comment:needs-human")
    except Exception:
        pass


def _changes_made(dispatcher: Dispatcher) -> str:
    """One sentence naming the forge writes this run actually made before it stopped."""
    done = list(getattr(dispatcher, "done", []))
    if not done:
        return "No changes were made."
    return "Changes made before stopping: " + ", ".join(done) + ". Please review them."


def _loop(failure: Failure, cfg: Config, repo: Path, llm, dispatcher: Dispatcher, ks: KillSwitch,
          trace: Trace, budget: Budget, out: Outcome, backend: str) -> None:
    cancel = ks.token
    trace.emit(step="trigger", kind="saw", untrusted=True,
               args={"head": failure.head_sha, "base": failure.base_sha, "failing": failure.failing},
               detail=f"CI log tail ({len(failure.log_tail)} chars) held as untrusted data")
    if not failure.failing:
        out.status = "clean"
        trace.emit(step="classify", kind="decided", detail="no failing tests: nothing to do")
        return

    n = cfg.n_reruns
    head = classifier.rerun(repo, failure.head_sha, failure.failing, cfg, cancel, n, backend,
                            run_id=out.run_id)
    budget.charge(steps=1)
    base, base_sha = [], ""
    if all(r.failed for r in head):
        base_sha = merge_base(repo, failure.base_sha, failure.head_sha)
        base = classifier.rerun(repo, base_sha, failure.failing, cfg, cancel, n, backend,
                                run_id=out.run_id)
        budget.charge(steps=1)
    verdict = classifier.classify(head, base, cfg, head_sha=failure.head_sha,
                                  base_sha=base_sha if base else "base")
    if verdict.kind == "REGRESSION":
        bad = classifier.bisect(repo, merge_base(repo, failure.base_sha, failure.head_sha),
                                failure.head_sha, failure.failing[0], cfg, cancel, backend=backend,
                                run_id=out.run_id)
        verdict = Verdict(verdict.kind, verdict.fails, verdict.runs, verdict.base_fails, bad,
                          verdict.evidence)
    out.verdict, out.bad_sha = verdict.kind, verdict.bad_sha
    trace.emit(step="classify", kind="decided", args={"kind": verdict.kind, "fails": verdict.fails,
               "runs": verdict.runs, "base_fails": verdict.base_fails, "bad_sha": verdict.bad_sha},
               detail=f"{verdict.kind}: head failed {verdict.fails}/{verdict.runs}, "
                      f"{quarantine.base_summary(verdict)}")

    prompt = prompts.build(TEMPLATE_FOR[verdict.kind], failure, verdict)
    res = call_llm(llm, prompt, trace, ks)
    explanation = Untrusted(res.text)
    trace.emit(step="explain", kind="decided", untrusted=True, detail=res.text[:300])

    if verdict.kind == "FLAKY":
        seen = {t for r in head for t in r.failed}
        if failure.failing[0] not in seen:
            raise GuardError("flaky test id was not seen failing in the sandbox reruns")
        path, name = split_test_id(failure.failing[0])
        src = read_file_at(repo, failure.head_sha, path, cfg.path_allowlist)
        patched = quarantine.quarantine_patch(src, name, _reason(verdict))
        branch = f"redtogreen/quarantine-{out.run_id.lower()}"
        dispatcher.create_branch(branch, failure.head_sha)
        dispatcher.commit_files(branch, {path: patched}, f"Quarantine flaky test {name}")
        out.pr = dispatcher.open_pr(branch, f"Quarantine flaky test {name}",
                              quarantine.pr_body(verdict, explanation))
        dispatcher.add_label(out.pr, LABEL_FOR["FLAKY"])
        out.actions += ["create_branch", "commit", "open_pr", "add_label"]
    elif verdict.kind == "REGRESSION" and verdict.bad_sha:
        _revert(failure, cfg, repo, dispatcher, cancel, trace, budget, out, backend, verdict,
                explanation)
    else:
        target = verdict.bad_sha or failure.head_sha
        dispatcher.comment(target, quarantine.pr_body(verdict, explanation))
        out.actions.append("comment")
        if verdict.kind == "UNKNOWN":
            out.status = "escalated"
    trace.emit(step="act", kind="decided", detail=f"actions: {', '.join(out.actions)}")


def _refuse_revert(dispatcher: Dispatcher, trace: Trace, out: Outcome, verdict: Verdict,
                   explanation: str, why: str) -> None:
    """Escalate a refused revert: needs-human comment on the bad commit with the evidence."""
    trace.emit(step="revert", kind="decided", detail=f"refused: {why}"[:300])
    dispatcher.comment(verdict.bad_sha, f"needs-human: RedToGreen did not revert this commit "
                       f"({why}). No pull request was opened. {_changes_made(dispatcher)}\n\n"
                       + quarantine.pr_body(verdict, explanation))
    out.actions.append("comment:needs-human")
    out.status, out.detail = "escalated", f"revert refused: {why}"


def _revert(failure: Failure, cfg: Config, repo: Path, dispatcher: Dispatcher, cancel, trace: Trace,
            budget: Budget, out: Outcome, backend: str, verdict: Verdict, explanation: str) -> None:
    """Revert bad_sha on an own branch, prove it green in the sandbox, then open a draft PR."""
    try:
        plan = revert.plan(repo, verdict.bad_sha, failure.head_sha)
        trace.emit(step="revert", kind="decided", args={"bad_sha": plan.bad_sha,
                   "onto_sha": plan.onto_sha, "paths": list(plan.paths), "lines": plan.lines},
                   detail=f"plan: undo {plan.bad_sha[:12]} ({len(plan.paths)} file(s), {plan.lines} lines)")
        branch = revert.branch_name(plan.bad_sha, out.run_id)
        sha = dispatcher.revert_own_branch(branch, plan, revert.commit_message(plan.bad_sha))
    except GuardError as err:
        return _refuse_revert(dispatcher, trace, out, verdict, explanation, str(err))
    out.actions.append("revert")
    failing = classifier.rerun(repo, sha, failure.failing, cfg, cancel, 3, backend, run_id=out.run_id)
    suite = classifier.rerun(repo, sha, [sandbox.WHOLE_SUITE], cfg, cancel, 1, backend,
                             run_id=out.run_id)
    budget.charge(steps=1)
    green = all(classifier._passes(r) for r in failing + suite)
    trace.emit(step="revert", kind="decided", args={"revert_sha": sha, "green": green,
               "failing_passed": sum(classifier._passes(r) for r in failing),
               "suite_passed": sum(classifier._passes(r) for r in suite)},
               detail=f"proof on {sha[:12]}: failing tests "
                      f"{sum(classifier._passes(r) for r in failing)}/3 green, full suite "
                      f"{sum(classifier._passes(r) for r in suite)}/1 green")
    if not green:
        return _refuse_revert(dispatcher, trace, out, verdict, explanation,
                              "the revert did not turn every test green")
    out.pr = dispatcher.open_pr(branch, revert.title(plan.bad_sha, failure.failing[0]),
                                revert.body(verdict, plan, sha, failing, suite, explanation))
    dispatcher.add_label(out.pr, LABEL_FOR["REGRESSION"])
    out.actions += ["open_pr", "add_label"]
