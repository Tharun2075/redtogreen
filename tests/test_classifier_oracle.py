"""T15 oracle: the real rerun + classify + bisect pipeline on the built fixture matches expected.json."""

from __future__ import annotations

import dataclasses
import json
import subprocess
import sys
from pathlib import Path

import pytest

from redtogreen import classifier, sandbox
from redtogreen.config import Config
from redtogreen.types import CancelToken

ROOT = Path(__file__).resolve().parents[1]
BUILDER = ROOT / "fixture" / "build_fixture.py"
SCENARIOS = ["scenario/flaky", "scenario/regression", "scenario/environment"]


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """Build the fixture into a temp dir; return (bare repo, expected map)."""
    tmp = tmp_path_factory.mktemp("fixture")
    bare, expected = tmp / "sample-repo.git", tmp / "expected.json"
    subprocess.run([sys.executable, "-I", str(BUILDER), "--out", str(tmp / "work"),
                    "--bare", str(bare), "--expected", str(expected)],
                   check=True, capture_output=True)
    return bare, json.loads(expected.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def backend():
    """Docker when it answers (image built here), else the weaker subprocess runner."""
    if sandbox.docker_available():
        sandbox.ensure_image()
        return "docker"
    return "subprocess"


def _git(repo: Path, *args: str) -> str:
    """Run a read-only git query on the repo and return stdout."""
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                          text=True, check=True).stdout.strip()


def pipeline(repo: Path, branch: str, tests: list[str], cfg: Config, backend: str):
    """Rerun head, rerun base when head fails every run, classify, bisect a REGRESSION."""
    cancel = CancelToken()
    head_sha = _git(repo, "rev-parse", f"refs/heads/{branch}")
    head = classifier.rerun(repo, head_sha, tests, cfg, cancel, cfg.n_reruns, backend)
    base, base_sha = [], "base"
    if head and all(r.exit != 0 and not r.timed_out for r in head):
        base_sha = _git(repo, "merge-base", head_sha, f"refs/heads/{cfg.base_branch}")
        base = classifier.rerun(repo, base_sha, tests, cfg, cancel, cfg.n_reruns, backend)
    v = classifier.classify(head, base, cfg, head_sha=head_sha, base_sha=base_sha)
    if v.kind == "REGRESSION":
        bad = classifier.bisect(repo, base_sha, head_sha, tests[0], cfg, cancel, backend=backend)
        v = dataclasses.replace(v, bad_sha=bad)
    return v


@pytest.mark.parametrize("branch", SCENARIOS)
def test_oracle(branch, built, backend, monkeypatch):
    monkeypatch.delenv("FIXTURE_REGION", raising=False)
    repo, expected = built
    want = expected[branch]
    cfg = Config(test_timeout_s=60)
    v = pipeline(repo, branch, want["failing"], cfg, backend)
    assert v.kind == want["verdict"], v.evidence
    assert v.bad_sha == want["bad_sha"]
    assert v.runs == cfg.n_reruns
