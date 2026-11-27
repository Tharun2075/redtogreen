"""T9: every stop path (STOP file, SIGTERM, agent:stop label, cap) tears the run down within 5 s."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from redtogreen import sandbox
from redtogreen.actions import Dispatcher
from redtogreen.config import Config
from redtogreen.forge_local import LocalForge
from redtogreen.guard import Budget
from redtogreen.killswitch import KillSwitch, call_llm
from redtogreen.llm import ReplayLLM
from redtogreen.trace import Trace, load
from redtogreen.types import Cancelled, CancelToken, Killed, Prompt

from test_forge_local import main_sha, make_bare

HAS_DOCKER = sandbox.docker_available()


class Env:
    """One run wired up: forge with an open draft PR, trace, dispatcher and kill switch."""

    def __init__(self, tmp_path: Path, run_id: str, budget: Budget | None = None) -> None:
        self.bare, self.sha = make_bare(tmp_path)
        self.forge = LocalForge(self.bare, tmp_path / ".forge")
        self.cfg = replace(Config(), trace_dir=str(tmp_path / "traces"),
                           stop_file=str(tmp_path / "STOP"), heartbeat_s=1, test_timeout_s=60)
        self.trace = Trace(run_id, tmp_path / "traces")
        self.run_id = run_id
        self.ks = KillSwitch(self.cfg, self.trace, run_id)
        self.budget = budget or Budget(50, 10**6, 600, 1.0)
        self.d = Dispatcher(self.forge, self.cfg, self.trace, self.budget, self.ks.token)
        self.ks.attach(self.d, self.budget)
        self.d.create_branch("redtogreen/q-1", self.sha)
        self.pr = self.d.open_pr("redtogreen/q-1", "Quarantine", "body")

    def records(self) -> list[dict]:
        return load(self.trace.path)

    def close(self) -> None:
        self.ks.disarm()
        self.trace.close()
        self.forge.close()


@pytest.fixture
def make_env(tmp_path):
    envs: list[Env] = []
    old = signal.getsignal(signal.SIGTERM)

    def _make(run_id: str, budget: Budget | None = None) -> Env:
        env = Env(tmp_path, run_id, budget)
        envs.append(env)
        return env

    yield _make
    for env in envs:
        env.close()
        if HAS_DOCKER:
            sandbox.kill_all(env.run_id)
        assert main_sha(env.bare) == env.sha  # main never moves
    signal.signal(signal.SIGTERM, old)


@pytest.fixture(scope="module")
def sleeper_repo(tmp_path_factory) -> tuple[Path, str]:
    root = tmp_path_factory.mktemp("sleeper")
    (root / "tests").mkdir()
    (root / "tests" / "test_sleep.py").write_text("import time\n\ndef test_sleep():\n    time.sleep(60)\n")

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(root), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "s")
    return root, git("rev-parse", "HEAD")


def start_sleeper(env: Env, repo: tuple[Path, str]) -> None:
    """Start a sandbox container under the run id with its OWN token, so only kill_all ends it."""
    image = sandbox.ensure_image()
    root, sha = repo
    worker = threading.Thread(target=sandbox.run_tests, daemon=True,
                              args=(root, sha, ["tests/test_sleep.py"], env.cfg, CancelToken()),
                              kwargs={"image": image, "run_id": env.run_id})
    worker.start()
    deadline = time.monotonic() + 20
    while not sandbox.list_running(env.run_id):
        assert time.monotonic() < deadline, "container never appeared"
        time.sleep(0.2)


def assert_torn_down(env: Env, reason: str, t0: float) -> None:
    """The run stopped within 5 s: PR closed, trace says why, no containers left."""
    assert env.ks.done.wait(5), "kill switch did not finish teardown"
    assert time.monotonic() - t0 < 5.5
    assert env.ks.reason == reason
    rec = env.forge.prs()[0]
    assert rec["state"] == "closed"
    assert rec["comments"][-1] == f"aborted by kill switch: {reason}"
    killed = [r for r in env.records() if r["kind"] == "killed"]
    assert len(killed) == 1 and killed[0]["detail"] == f"reason={reason}"
    assert any(r["kind"] == "stopped" for r in env.records())
    if HAS_DOCKER:
        assert sandbox.list_running(env.run_id) == []
    with pytest.raises(Killed):
        env.ks.check()


@pytest.mark.parametrize("path", ["stopfile", "sigterm", "label", "cap"])
def test_stop_paths_tear_down(make_env, sleeper_repo, path):
    env = make_env(f"t9-{path}-{os.getpid()}")
    if HAS_DOCKER:
        start_sleeper(env, sleeper_repo)
    if path == "cap":
        env.budget.limits["max_wall_s"] = 0.05  # tight wall cap set after setup's own steps
        env.budget.t0 = time.monotonic()
    env.ks.arm()
    t0 = time.monotonic()
    if path == "stopfile":
        Path(env.cfg.stop_file).touch()
        reason = "stopfile"
    elif path == "sigterm":
        os.kill(os.getpid(), signal.SIGTERM)
        reason = "sigterm"
    elif path == "label":
        env.forge.add_label_external(env.pr, "agent:stop")
        reason = "label"
    else:
        reason = "cap:max_wall_s"
    assert_torn_down(env, reason, t0)


def test_stop_is_idempotent(make_env):
    env = make_env("t9-idem")
    env.ks.stop("stopfile")
    env.ks.stop("label")
    assert env.ks.reason == "stopfile"
    assert [r["kind"] for r in env.records()].count("killed") == 1


def test_heartbeat_written(make_env):
    env = make_env("t9-beat")
    env.ks.arm()
    deadline = time.monotonic() + 3
    while not env.ks.heartbeat_path.exists():
        assert time.monotonic() < deadline, "no heartbeat"
        time.sleep(0.1)
    assert abs(float(env.ks.heartbeat_path.read_text()) - time.time()) < 5


def test_cancel_pending_llm(make_env, tmp_path):
    env = make_env("t9-llm")
    rec = tmp_path / "replay.json"
    rec.write_text(json.dumps({"by_key": {}, "by_template": {"diagnose": {"text": "x"}}}))
    llm = ReplayLLM(rec, delay_s=10)
    env.ks.arm()
    out: dict = {}

    def _call() -> None:
        try:
            call_llm(llm, Prompt("diagnose", "sys", "user"), env.trace, env.ks)
        except BaseException as err:  # record what ended the call
            out["err"] = err
        out["t"] = time.monotonic()

    worker = threading.Thread(target=_call, daemon=True)
    worker.start()
    time.sleep(1)
    touched = time.monotonic()
    Path(env.cfg.stop_file).touch()
    worker.join(5)
    assert isinstance(out.get("err"), Cancelled)
    assert out["t"] - touched < 2
    kinds = [r["kind"] for r in env.records() if r["tool"] == "llm"]
    assert "called" in kinds and "cancelled" in kinds and "received" not in kinds
    with pytest.raises(Killed):
        call_llm(llm, Prompt("diagnose", "sys", "user"), env.trace, env.ks)
