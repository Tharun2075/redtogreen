"""Hands-off mode: a push to a matching branch starts one run; nothing else does."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from redtogreen.config import Config
from redtogreen.trace import Trace, load
from redtogreen.watch import Watcher, heads, make_handler

GIT_ENV = {"PATH": os.environ.get("PATH", ""), "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_SYSTEM": os.devnull, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=cwd, env=GIT_ENV,
                          check=True, capture_output=True, text=True).stdout.strip()


class Repo:
    """A bare repo with main and scenario/a, plus a work clone that pushes to it."""

    def __init__(self, tmp: Path) -> None:
        self.work = tmp / "work"
        self.work.mkdir()
        git(self.work, "init", "-q", "-b", "main")
        self.commit("first")
        git(self.work, "branch", "scenario/a")
        self.bare = tmp / "repo.git"
        git(tmp, "clone", "-q", "--bare", str(self.work), str(self.bare))

    def commit(self, msg: str) -> str:
        (self.work / "f.txt").write_text(msg)
        git(self.work, "add", "-A")
        git(self.work, "commit", "-q", "-m", msg)
        return git(self.work, "rev-parse", "HEAD")

    def push(self, branch: str, msg: str) -> str:
        sha = self.commit(msg)
        git(self.work, "push", "-q", str(self.bare), f"HEAD:refs/heads/{branch}")
        return sha


class Harness:
    """Watcher on a temp repo with a stub handler, run in a thread."""

    def __init__(self, tmp: Path, **kw) -> None:
        self.repo = Repo(tmp)
        self.cfg = replace(Config(), trace_dir=str(tmp / "traces"), stop_file=str(tmp / "STOP"))
        self.trace = Trace("watch-test", tmp / "traces")
        self.calls: list[tuple[str, str, str]] = []
        self.lines: list[str] = []
        self.w = Watcher(self.repo.bare, self.cfg, self.trace, self.handle, interval=0.2,
                         log=self.lines.append, **kw)
        self.result: list[str] = []
        self.thread = threading.Thread(target=lambda: self.result.append(self.w.run()), daemon=True)

    def handle(self, branch: str, old: str, new: str, token) -> str:
        self.calls.append((branch, old, new))
        return "done stub run"

    def start(self) -> None:
        self.thread.start()
        deadline = time.monotonic() + 5
        while not any("watching" in ln or "match" in ln for ln in self.lines):
            assert time.monotonic() < deadline, "watcher did not start"
            time.sleep(0.05)

    def wait_calls(self, n: int, timeout: float = 5) -> None:
        deadline = time.monotonic() + timeout
        while len(self.calls) < n and time.monotonic() < deadline:
            time.sleep(0.05)

    def stop(self, timeout: float = 5) -> float:
        t0 = time.monotonic()
        Path(self.cfg.stop_file).write_text("stop")
        self.thread.join(timeout)
        assert not self.thread.is_alive(), "watcher did not exit"
        self.trace.close()
        return time.monotonic() - t0

    def records(self) -> list[dict]:
        return load(Path(self.cfg.trace_dir) / "watch-test.jsonl")


def test_push_to_matching_branch_starts_one_run(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    old = heads(h.repo.bare)["scenario/a"]
    h.start()
    new = h.repo.push("scenario/a", "red")
    h.wait_calls(1)
    time.sleep(0.6)
    h.stop()
    assert h.calls == [("scenario/a", old, new)]
    trig = [r for r in h.records() if r["step"] == "trigger" and r["kind"] == "saw"]
    assert trig and trig[0]["args"] == {"branch": "scenario/a", "old": old, "new": new}
    assert h.records()[-1]["kind"] == "stopped"


def test_push_to_non_matching_branch_does_nothing(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.start()
    h.repo.push("main", "main moves")
    h.repo.push("feature/x", "other branch")
    time.sleep(1.0)
    h.stop()
    assert h.calls == []


def test_stop_file_makes_it_exit(tmp_path: Path) -> None:
    h = Harness(tmp_path, max_runs=50)
    h.start()
    took = h.stop()
    assert took < 3
    assert h.result == ["stopfile"]


def test_stop_file_present_at_start_refuses(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    Path(h.cfg.stop_file).write_text("stop")
    assert h.w.run() == "stopfile present at start"
    assert h.calls == []


def test_max_runs_is_honoured(tmp_path: Path) -> None:
    h = Harness(tmp_path, max_runs=2)
    h.start()
    for i in range(4):
        h.repo.push(f"scenario/b{i}", f"push {i}")
    h.thread.join(10)
    assert not h.thread.is_alive()
    h.trace.close()
    assert len(h.calls) == 2
    assert h.result == ["max runs reached (2)"]


def test_weird_branch_name_is_refused(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.start()
    h.repo.push("scenario/-x", "option-shaped name")
    h.repo.push("scenario/a;rm$x", "shell-shaped name")
    trace = Path(h.cfg.trace_dir) / "watch-test.jsonl"
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if trace.exists() and sum(r["kind"] == "guard_block" for r in load(trace)) >= 2:
            break
        time.sleep(0.05)
    h.stop()
    assert h.calls == []
    blocks = [r for r in h.records() if r["kind"] == "guard_block"]
    assert len(blocks) == 2


def test_handler_green_does_not_start_a_run(tmp_path: Path) -> None:
    cfg = replace(Config(), trace_dir=str(tmp_path))
    started: list[str] = []

    def detect(repo, head, base, cfg, token, backend, run_id):
        return type("F", (), {"failing": []})()

    handle = make_handler(tmp_path, cfg, detect=detect, start_run=lambda f, r: started.append(r),
                          new_run_id=lambda: "r1", backend="subprocess")
    assert handle("scenario/a", "0" * 40, "1" * 40, None) == "green, nothing to do"
    assert started == []


def test_bad_max_runs_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        Watcher(tmp_path, Config(), None, lambda *a: "", max_runs=0)
