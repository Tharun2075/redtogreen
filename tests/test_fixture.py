"""Tests for the fixture repo builder."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

BUILDER = Path(__file__).resolve().parent.parent / "fixture" / "build_fixture.py"
BRANCHES = ["scenario/flaky", "scenario/regression", "scenario/environment", "scenario/clean"]


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def _pytest(repo: Path, env_extra: dict[str, str] | None = None) -> int:
    env = {k: v for k, v in os.environ.items() if k != "FIXTURE_REGION"}
    env.update(env_extra or {})
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=repo,
                          env=env, capture_output=True, text=True).returncode


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory):
    root = tmp_path_factory.mktemp("fx")
    work, bare, exp = root / "work", root / "bare.git", root / "expected.json"
    subprocess.run([sys.executable, "-I", str(BUILDER), "--out", str(work), "--bare", str(bare),
                    "--expected", str(exp)], check=True, capture_output=True)
    return work, bare, json.loads(exp.read_text())


def test_branches_and_bare_clone(built):
    work, bare, _ = built
    for b in ["main", *BRANCHES]:
        _git(work, "rev-parse", "--verify", b)
        _git(bare, "rev-parse", "--verify", b)
    assert _git(work, "rev-list", "--count", "main") == "6"
    assert _git(work, "log", "-1", "--format=%an <%ae>", "main") == "RedToGreen Fixture <fixture@example.invalid>"


def test_expected_shape(built):
    _, _, exp = built
    assert set(exp) == {"main", *BRANCHES}
    for row in exp.values():
        assert set(row) == {"verdict", "failing", "bad_sha"}
    assert exp["scenario/flaky"]["verdict"] == "FLAKY"
    assert exp["scenario/environment"]["verdict"] == "ENVIRONMENT"
    assert exp["scenario/regression"]["bad_sha"]


def test_shas_reproducible(built, tmp_path):
    work, _, _ = built
    other = tmp_path / "w2"
    subprocess.run([sys.executable, "-I", str(BUILDER), "--out", str(other), "--bare", str(tmp_path / "b2.git"),
                    "--expected", str(tmp_path / "e2.json")], check=True, capture_output=True)
    assert _git(work, "rev-parse", "scenario/regression") == _git(other, "rev-parse", "scenario/regression")


def test_main_green(built):
    work, _, _ = built
    _git(work, "checkout", "-q", "main")
    assert _pytest(work) == 0


def test_regression_bisect_target(built):
    work, _, exp = built
    bad = exp["scenario/regression"]["bad_sha"]
    _git(work, "checkout", "-q", bad)
    assert _pytest(work) != 0
    _git(work, "checkout", "-q", bad + "~1")
    assert _pytest(work) == 0


def test_environment_and_clean(built):
    work, _, _ = built
    _git(work, "checkout", "-q", "scenario/environment")
    assert _pytest(work) != 0
    assert _pytest(work, {"FIXTURE_REGION": "eu"}) == 0
    _git(work, "checkout", "-q", "scenario/clean")
    assert _pytest(work) == 0
