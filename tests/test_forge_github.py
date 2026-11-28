"""GitHubForge with a fake transport (no network): refusals, error text without the token, watch on Actions runs."""

from __future__ import annotations

import base64
import json
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from redtogreen.config import Config
from redtogreen.forge_github import GitHubForge, check_repo
from redtogreen.trace import Trace, load
from redtogreen.types import GuardError
from redtogreen.watch import GitHubWatcher

TOKEN = "ghp_FAKEtoken0123456789abcdefABCDEF"
SPEC = "github:owner/sample"
SHA_A = "a" * 40
SHA_B = "b" * 40


class FakeTransport:
    """Records every call; answers from a queue of (status, json) or raises an exception."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, str, dict, bytes | None, float]] = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, headers, body, timeout))
        ans = self.answers.pop(0) if self.answers else (200, {})
        if isinstance(ans, BaseException):
            raise ans
        status, data = ans
        return status, json.dumps(data).encode()


@pytest.fixture
def make(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)

    def _make(*answers, allowed=(SPEC,)):
        t = FakeTransport(*answers)
        f = GitHubForge(SPEC, list(allowed), transport=t)
        f._ref_sha = lambda branch: SHA_A  # no network: every branch "exists"
        return f, t

    return _make


def _no_token(text: str) -> None:
    b64 = base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
    assert TOKEN not in text and b64 not in text


def test_repo_outside_allowlist_is_refused(monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    with pytest.raises(GuardError, match="allowed_repos"):
        GitHubForge("github:someone/else", [SPEC], transport=FakeTransport())
    with pytest.raises(GuardError):
        check_repo("local:sample-repo", ["local:sample-repo"])


def test_allowlist_rechecked_before_each_write(make) -> None:
    f, t = make()
    f.allowed.clear()
    with pytest.raises(GuardError, match="allowed_repos"):
        f.open_pr("redtogreen/x", "t", "b")
    with pytest.raises(GuardError, match="allowed_repos"):
        f.create_branch("redtogreen/x", SHA_A)
    assert t.calls == []


def test_allowlist_reread_from_config_before_each_write(monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "t0k3n")
    live = [SPEC]
    t = FakeTransport()
    f = GitHubForge(SPEC, [SPEC], transport=t, reload=lambda: list(live))
    live.clear()  # the operator removed the repo from the config mid-run
    with pytest.raises(GuardError, match="allowed_repos"):
        f.open_pr("redtogreen/x", "t", "b")
    assert t.calls == []


def test_unreadable_config_refuses_the_write(monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "t0k3n")
    t = FakeTransport()

    def broken():
        raise ValueError("bad toml")

    f = GitHubForge(SPEC, [SPEC], transport=t, reload=broken)
    with pytest.raises(GuardError, match="re-read"):
        f.open_pr("redtogreen/x", "t", "b")
    assert t.calls == []


def test_missing_token_is_refused(monkeypatch) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    with pytest.raises(GuardError, match="GITHUB_TOKEN"):
        GitHubForge(SPEC, [SPEC], transport=FakeTransport())


def test_non_draft_pr_is_refused(make) -> None:
    f, t = make()
    with pytest.raises(GuardError, match="draft"):
        f.open_pr("redtogreen/x", "t", "b", draft=False)
    assert t.calls == []


def test_draft_pr_is_opened_as_draft(make) -> None:
    f, t = make((201, {"number": 7}))
    assert f.open_pr("redtogreen/x", "t", "b") == "PR-7"
    method, url, _, body, timeout = t.calls[0]
    assert (method, url, timeout) == ("POST", "https://api.github.com/repos/owner/sample/pulls", 10)
    sent = json.loads(body)
    assert sent["draft"] is True and sent["head"] == "redtogreen/x" and sent["base"] == "main"


def test_base_branch_push_is_refused(make) -> None:
    f, t = make()
    with pytest.raises(GuardError):
        f.create_branch("main", SHA_A)
    with pytest.raises(GuardError):
        f.commit("main", {"tests/a.py": b"x"}, "m")
    with pytest.raises(GuardError):
        f.open_pr("main", "t", "b")
    assert t.calls == [] and f._work is None


def test_non_redtogreen_branch_is_refused(make) -> None:
    f, t = make((200, {"head": {"ref": "feature/x", "repo": {"full_name": "owner/sample"}}}))
    with pytest.raises(GuardError):
        f.create_branch("feature/x", SHA_A)
    with pytest.raises(GuardError):
        f.open_pr("feature/x", "t", "b")
    with pytest.raises(GuardError):
        f.close_pr("PR-3", "bye")
    assert [c[0] for c in t.calls] == ["GET"]  # read the PR, then refused before any write


def test_agent_labels_are_guarded(make) -> None:
    f, t = make()
    with pytest.raises(GuardError):
        f.add_label("PR-1", "approved")
    assert t.calls == []


@pytest.mark.parametrize("status", [401, 403, 404, 422, 500, 502])
def test_http_errors_raise_without_token(make, status) -> None:
    f, _ = make((status, {"message": f"bad credentials {TOKEN}"}))
    with pytest.raises(RuntimeError, match=f"HTTP {status}") as err:
        f.labels("PR-1")
    _no_token(str(err.value))


def test_timeout_raises_and_write_is_not_retried(make) -> None:
    f, t = make(TimeoutError("timed out"))
    with pytest.raises(RuntimeError, match="TimeoutError") as err:
        f.comment("PR-1", "hello")
    _no_token(str(err.value))
    assert len(t.calls) == 1


def test_token_only_in_auth_header(make) -> None:
    f, t = make((200, []))
    f.labels("PR-1")
    _, url, headers, _, _ = t.calls[0]
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    _no_token(url)
    _no_token(repr(f))


def test_token_never_in_git_error_text(make) -> None:
    f, _ = make()
    with pytest.raises(RuntimeError) as err:
        f._git("rev-parse", "--verify", TOKEN)
    _no_token(str(err.value))


def test_token_never_in_trace_or_log(make, tmp_path) -> None:
    f, _ = make((500, {"message": TOKEN}))
    tr = Trace("tok", tmp_path)
    try:
        f.labels("PR-1")
    except RuntimeError as err:
        tr.emit(step="forge", kind="guard_block", detail=str(err))
    tr.close()
    _no_token((tmp_path / "tok.jsonl").read_text())


class FakeRuns:
    """A forge stand-in whose Actions runs list can change between polls."""

    def __init__(self, runs: list[dict]) -> None:
        self.runs = runs

    def completed_runs(self) -> list[dict]:
        return list(self.runs)


def _run(i: int, branch: str, sha: str, conclusion: str) -> dict:
    return {"id": i, "branch": branch, "head_sha": sha, "conclusion": conclusion,
            "html_url": f"https://github.com/owner/sample/actions/runs/{i}"}


def _watch(tmp_path: Path, runs: FakeRuns):
    cfg = replace(Config(), trace_dir=str(tmp_path / "traces"), stop_file=str(tmp_path / "STOP"))
    tr = Trace("gh-watch", tmp_path / "traces")
    calls: list[tuple[str, str, str]] = []
    lines: list[str] = []
    w = GitHubWatcher(runs, tmp_path, cfg, tr, lambda b, o, n, tok: calls.append((b, o, n)) or "done stub",
                      branches="scenario/*", interval=0.2, max_runs=1, log=lines.append)
    th = threading.Thread(target=w.run, daemon=True)
    th.start()
    deadline = time.monotonic() + 5
    while not any("match" in ln for ln in lines):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    return w, th, tr, calls, cfg


def _finish(th, tr, cfg) -> None:
    Path(cfg.stop_file).write_text("stop")
    th.join(5)
    assert not th.is_alive()
    tr.close()


def test_watch_triggers_on_new_failed_run(tmp_path) -> None:
    runs = FakeRuns([_run(1, "scenario/a", SHA_A, "success")])
    w, th, tr, calls, cfg = _watch(tmp_path, runs)
    runs.runs = [_run(2, "scenario/a", SHA_B, "failure"), _run(1, "scenario/a", SHA_A, "success")]
    deadline = time.monotonic() + 5
    while not calls and time.monotonic() < deadline:
        time.sleep(0.05)
    _finish(th, tr, cfg)
    assert calls == [("scenario/a", "0" * 40, SHA_B)]
    saw = [r for r in load(tmp_path / "traces" / "gh-watch.jsonl")
           if r["step"] == "trigger" and r["kind"] == "saw"]
    assert saw[0]["args"]["source"] == "github" and saw[0]["args"]["run_id"] == 2
    assert saw[0]["args"]["head_sha"] == SHA_B and saw[0]["args"]["html_url"].endswith("/runs/2")


def test_fork_runs_are_dropped(make) -> None:
    own = {"id": 1, "head_branch": "scenario/a", "head_sha": SHA_A, "conclusion": "failure",
           "html_url": "u1", "head_repository": {"full_name": "owner/sample"}}
    fork = dict(own, id=2, head_repository={"full_name": "stranger/sample"})
    f, _ = make((200, {"workflow_runs": [fork, own]}))
    assert [r["id"] for r in f.completed_runs()] == [1]


def test_watch_ignores_green_and_old_failures(tmp_path) -> None:
    runs = FakeRuns([_run(1, "scenario/old", SHA_A, "failure")])  # red before the watch: baseline
    w, th, tr, calls, cfg = _watch(tmp_path, runs)
    runs.runs = [_run(3, "scenario/a", SHA_B, "success"), _run(4, "feature/x", SHA_B, "failure"),
                 _run(1, "scenario/old", SHA_A, "failure")]
    time.sleep(1.0)
    _finish(th, tr, cfg)
    assert calls == []


@pytest.mark.parametrize("kw, why", [
    ({"mode": "local"}, "mode"),
    ({"has_github_token": False}, "GITHUB_TOKEN"),
    ({"allowed_repos": ["local:sample-repo"]}, "allowed_repos"),
])
def test_cli_refuses_github_mode_without_all_three(kw, why) -> None:
    from redtogreen.cli import _github_forge

    cfg = replace(Config(), mode="github", github_repo=SPEC, allowed_repos=[SPEC], has_github_token=True)
    with pytest.raises(SystemExit, match=why):
        _github_forge(replace(cfg, **kw))


def test_forge_has_no_merge_force_or_delete() -> None:
    src = (Path(__file__).resolve().parent.parent / "redtogreen" / "forge_github.py").read_text()
    code = "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith(("#", '"""')))
    for bad in ('"DELETE"', "/merge", "--force", "--delete", "+refs/heads/main"):
        assert bad not in code


def test_mirror_refreshed_after_each_push(make, tmp_path, monkeypatch) -> None:
    f, _ = make()
    fetched: list[Path] = []
    monkeypatch.setattr(f, "fetch_mirror", lambda m: fetched.append(m) or m)
    monkeypatch.setattr("redtogreen.forge_local.LocalForge.revert", lambda *a, **k: SHA_B)
    monkeypatch.setattr("redtogreen.forge_local.LocalForge.commit", lambda *a, **k: SHA_A)
    assert f.revert("redtogreen/r", SHA_A, SHA_B, "m", ("calc/x.py",), ["calc/**"]) == SHA_B
    assert fetched == []  # no mirror set: nothing to refresh
    f.mirror = tmp_path / "m.git"
    assert f.revert("redtogreen/r", SHA_A, SHA_B, "m", ("calc/x.py",), ["calc/**"]) == SHA_B
    assert f.commit("redtogreen/r", {"tests/a.py": b"x"}, "m") == SHA_A
    assert fetched == [tmp_path / "m.git"] * 2


def test_cli_forge_rereads_the_config_file(tmp_path, monkeypatch) -> None:
    from redtogreen.cli import _github_forge

    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    toml = tmp_path / "redtogreen.toml"
    toml.write_text(f'[agent]\nmode = "github"\ngithub_repo = "{SPEC}"\nallowed_repos = ["{SPEC}"]\n')
    cfg = replace(Config(), mode="github", github_repo=SPEC, allowed_repos=[SPEC], has_github_token=True)
    f = _github_forge(cfg, toml)
    f._check()  # still listed: fine
    toml.write_text('[agent]\nmode = "github"\nallowed_repos = ["local:sample-repo"]\n')
    with pytest.raises(GuardError, match="allowed_repos"):
        f._check()


def test_watch_in_github_mode_needs_the_github_flag(tmp_path) -> None:
    from redtogreen.cli import main

    toml = tmp_path / "redtogreen.toml"
    toml.write_text(f'[agent]\nmode = "github"\ngithub_repo = "{SPEC}"\nallowed_repos = ["{SPEC}"]\n')
    with pytest.raises(SystemExit, match="--github"):
        main(["--config", str(toml), "watch", "--once"])
