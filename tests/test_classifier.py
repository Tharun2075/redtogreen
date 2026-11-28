"""Unit tests for the plain-rule classifier on hand-made RunResults."""

from __future__ import annotations

import subprocess

import pytest

from redtogreen import classifier
from redtogreen.classifier import classify
from redtogreen.config import Config
from redtogreen.types import CancelToken, Cancelled, RunResult, Untrusted

T = "tests/test_x.py::test_x"
CFG = Config()


def ok() -> RunResult:
    """A green run."""
    return RunResult(0, [T], [], 0.1, Untrusted("1 passed"), False)


def bad(tail: str = "AssertionError: assert 7 == -7") -> RunResult:
    """A red run with the given output tail."""
    return RunResult(1, [], [T], 0.1, Untrusted(tail), False)


def slow() -> RunResult:
    """A timed-out run."""
    return RunResult(124, [], [], 60.0, Untrusted(""), True)


def test_flaky_some_fail():
    v = classify([ok(), bad(), ok(), ok()], [], CFG)
    assert (v.kind, v.fails, v.runs, v.base_fails) == ("FLAKY", 1, 4, 0)


def test_flaky_min_fail_threshold():
    cfg = Config(flaky_min_fail=2)
    assert classify([ok(), bad(), ok()], [], cfg).kind == "UNKNOWN"
    assert classify([ok(), bad(), bad()], [], cfg).kind == "FLAKY"


def test_regression_head_red_base_green():
    v = classify([bad()] * 3, [ok()] * 3, CFG)
    assert (v.kind, v.fails, v.base_fails, v.bad_sha) == ("REGRESSION", 3, 0, None)


def test_environment_base_also_red():
    assert classify([bad()] * 3, [bad()] * 3, CFG).kind == "ENVIRONMENT"


@pytest.mark.parametrize("tail", [
    "KeyError: 'API_TOKEN'",
    "assert None\n + where None = <built-in method get of _Environ object>('FIXTURE_REGION')",
    "ModuleNotFoundError: No module named 'numpy'",
    "socket.gaierror: [Errno -2] Name or service not known",
    "ConnectionRefusedError: [Errno 111] Connection refused",
    "PermissionError: [Errno 13] Permission denied: '/etc/x'",
    "OSError: [Errno 28] No space left on device",
])
def test_environment_by_output(tail):
    assert classify([bad(tail)] * 3, [ok()] * 3, CFG).kind == "ENVIRONMENT"


def test_env_pattern_needs_all_fail():
    v = classify([ok(), bad("ModuleNotFoundError: No module named 'x'")], [], CFG)
    assert v.kind == "FLAKY"


def test_env_text_in_passing_run_is_ignored():
    green = RunResult(0, [T], [], 0.1, Untrusted("Permission denied"), False)
    assert classify([green] * 3, [], CFG).kind == "UNKNOWN"


def test_empty_lists_unknown():
    v = classify([], [], CFG)
    assert (v.kind, v.fails, v.runs, v.evidence) == ("UNKNOWN", 0, 0, [])


def test_head_red_no_base_unknown():
    assert classify([bad()] * 3, [], CFG).kind == "UNKNOWN"


def test_all_green_unknown():
    assert classify([ok()] * 3, [ok()] * 3, CFG).kind == "UNKNOWN"


def test_timeouts_unknown():
    assert classify([slow()] * 3, [ok()] * 3, CFG).kind == "UNKNOWN"
    assert classify([bad(), bad(), slow()], [ok()] * 3, CFG).kind == "UNKNOWN"
    assert classify([bad()] * 3, [ok(), slow()], CFG).kind == "UNKNOWN"


def slow_red() -> RunResult:
    """A session that finished with T failed, then overran the wall cap in teardown."""
    return RunResult(124, [], [T], 60.0, Untrusted(""), True,
                     "session finished with failures, then overran the wall cap")


def test_timed_out_run_with_junit_failures_counts_failed():
    assert classifier._fails(slow_red()) and not classifier._passes(slow_red())
    assert not classifier._fails(slow()) and not classifier._passes(slow())
    v = classify([slow_red(), ok(), slow_red(), ok()], [], Config())
    assert v.kind == "FLAKY" and v.fails == 2


def test_timeout_with_flaky_rule_still_flaky():
    assert classify([ok(), bad(), slow()], [], CFG).kind == "FLAKY"


def test_mixed_base_unknown():
    assert classify([bad()] * 3, [ok(), bad()], CFG).kind == "UNKNOWN"


def test_evidence_rows():
    v = classify([bad()], [ok()], CFG, head_sha="a" * 40, base_sha="b" * 40)
    assert v.evidence == [
        {"sha": "a" * 40, "run": 1, "exit": 1, "failed": [T], "duration_s": 0.1, "timed_out": False},
        {"sha": "b" * 40, "run": 1, "exit": 0, "failed": [], "duration_s": 0.1, "timed_out": False},
    ]


def test_out_tail_is_never_executed(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("eval/exec called")
    monkeypatch.setattr("builtins.eval", boom)
    monkeypatch.setattr("builtins.exec", boom)
    assert classify([bad("__import__('os').system('x')")] * 2, [ok()] * 2, CFG).kind == "REGRESSION"


def test_rerun_checks_cancel(monkeypatch):
    calls = []
    tok = CancelToken()

    def fake(repo, sha, tests, cfg, cancel, backend="docker", run_id="adhoc"):
        calls.append(sha)
        tok.cancel("stop")
        return ok()
    monkeypatch.setattr(classifier.sandbox, "run_tests", fake)
    with pytest.raises(Cancelled):
        classifier.rerun("r", "a" * 40, [T], CFG, tok, 5)
    assert len(calls) == 1


@pytest.mark.parametrize("good,bad_", [("main", "a" * 40), ("a" * 40, "HEAD~1"), ("a" * 40, "-x")])
def test_bisect_rejects_non_hex(good, bad_):
    with pytest.raises(ValueError):
        classifier.bisect("repo", good, bad_, T, CFG, CancelToken())


def test_bisect_binary_search(tmp_path, monkeypatch):
    repo = tmp_path / "r"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    shas = []
    for i in range(8):
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", f"c{i}"], check=True)
        shas.append(subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True,
                                   text=True, check=True).stdout.strip())
    first_bad = shas[5]
    probed = []

    def fake(repo_, sha, tests, cfg, cancel, backend="docker", run_id="adhoc"):
        probed.append(sha)
        return bad() if shas.index(sha) >= 5 else ok()
    monkeypatch.setattr(classifier.sandbox, "run_tests", fake)
    assert classifier.bisect(repo, shas[0], shas[7], T, CFG, CancelToken()) == first_bad
    assert len(probed) <= 3
    assert shas[0] not in probed
