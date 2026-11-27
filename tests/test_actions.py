"""Dispatcher: guard first, scrub mentions, charge budget, trace every call, kill-switch teardown."""

from __future__ import annotations

import pytest

from redtogreen.actions import Dispatcher
from redtogreen.config import Config
from redtogreen.forge_local import LocalForge
from redtogreen.guard import Budget
from redtogreen.trace import Trace, load
from redtogreen.types import Cancelled, CancelToken, GuardError, Untrusted

from test_forge_local import main_sha, make_bare


@pytest.fixture
def env(tmp_path):
    bare, sha = make_bare(tmp_path)
    forge = LocalForge(bare, tmp_path / ".forge")
    trace = Trace("t-actions", tmp_path / "traces")
    cancel = CancelToken()
    d = Dispatcher(forge, Config(), trace, Budget(50, 1000, 600, 1.0), cancel)
    d.sha0 = sha
    yield d
    trace.close()
    forge.close()
    assert main_sha(bare) == sha  # main never moves, whatever a test did


def kinds(d):
    return [(r["kind"], r["tool"]) for r in load(d.trace.path)]


def test_branch_main_refused_and_traced(env):
    with pytest.raises(GuardError):
        env.create_branch("main", env.sha0)
    recs = load(env.trace.path)
    assert recs[-1]["kind"] == "guard_block" and recs[-1]["tool"] == "create_branch"
    assert "branch not ours" in recs[-1]["detail"]
    assert env.budget.steps == 0


@pytest.mark.parametrize("path", ["../x", ".github/workflows/x", "/etc/passwd", "README.md"])
def test_bad_paths_refused(env, path):
    env.create_branch("redtogreen/fix-1", env.sha0)
    with pytest.raises(GuardError):
        env.commit_files("redtogreen/fix-1", {path: b"x"}, "m")
    assert kinds(env)[-1] == ("guard_block", "commit_own_branch")


def test_unknown_label_refused(env):
    env.create_branch("redtogreen/q-1", env.sha0)
    pr = env.open_pr("redtogreen/q-1", "t", "b")
    with pytest.raises(GuardError):
        env.add_label(pr, "agent:stop")
    env.add_label(pr, "needs-human")
    assert env.forge.labels(pr) == {"needs-human"}


def test_untrusted_tool_arg_refused(env):
    with pytest.raises(GuardError):
        env.create_branch(Untrusted("redtogreen/x"), env.sha0)


def test_mentions_scrubbed(env):
    env.create_branch("redtogreen/q-1", env.sha0)
    pr = env.open_pr("redtogreen/q-1", "ping @alice", "cc @org/team please")
    env.comment(pr, "hey @bob")
    rec = env.forge.prs()[0]
    for text in (rec["title"], rec["body"], rec["comments"][0]):
        assert "@alice" not in text and "@org/team" not in text and "@bob" not in text


def test_happy_path_traced_and_charged(env):
    env.create_branch("redtogreen/q-1", env.sha0)
    sha = env.commit_files("redtogreen/q-1", {"tests/test_a.py": b"x" * 500}, "quarantine")
    pr = env.open_pr("redtogreen/q-1", "Quarantine", "B" * 1000)
    env.comment(sha, "diagnosis")
    assert env.budget.steps == 4
    called = [r for r in load(env.trace.path) if r["kind"] == "called"]
    assert [r["tool"] for r in called] == ["create_branch", "commit_own_branch", "open_pr", "comment"]
    assert called[1]["args"]["files"] == {"tests/test_a.py": 500}
    assert len(called[2]["args"]["body"]) < 230
    assert env.open_prs == [pr]


def test_cancelled_blocks_calls(env):
    env.cancel.cancel("stopfile")
    with pytest.raises(Cancelled):
        env.create_branch("redtogreen/q-1", env.sha0)


def test_external_stop_label_and_close_own_prs(env):
    env.create_branch("redtogreen/q-1", env.sha0)
    env.create_branch("redtogreen/q-2", env.sha0)
    p1 = env.open_pr("redtogreen/q-1", "t1", "b1")
    p2 = env.open_pr("redtogreen/q-2", "t2", "b2")
    env.forge.add_label_external(p1, "agent:stop")
    assert "agent:stop" in env.forge.labels(p1)
    env.cancel.cancel("label")  # teardown still runs after cancel
    assert env.close_own_prs("label") == [p1, p2]
    assert env.open_prs == []
    for rec in env.forge.prs():
        assert rec["state"] == "closed" and rec["draft"]
        assert rec["comments"][-1] == "aborted by kill switch: label"


def test_close_foreign_pr_refused(env):
    env.create_branch("redtogreen/q-1", env.sha0)
    pr = env.forge.open_pr("redtogreen/q-1", "human", "b")
    with pytest.raises(GuardError):
        env.close_pr(pr, "no")
