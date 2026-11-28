"""Shipped demo traces: valid, replayable and free of secrets."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from redtogreen.cli import check_trace
from redtogreen.trace import args_hash, load, replay

TRACES = sorted((Path(__file__).parent / "traces").glob("*.jsonl"))


def test_four_demo_traces_exist():
    assert {p.stem for p in TRACES} >= {"demo-flaky", "demo-regression", "demo-environment",
                                         "demo-clean"}


@pytest.mark.parametrize("path", TRACES, ids=lambda p: p.stem)
def test_trace_passes_check(path):
    assert check_trace(load(path)) == []


@pytest.mark.parametrize("path", TRACES, ids=lambda p: p.stem)
def test_replay_equals_called_records(path):
    called = [(r["tool"], args_hash(r["args"])) for r in load(path) if r["kind"] == "called"]
    assert replay(path) == called


def test_traces_have_no_secrets():
    for path in TRACES:
        text = path.read_text(encoding="utf-8")
        for bad in ("sk-ant-", "ghp_", "github_pat_", "/Users/"):
            assert bad not in text, f"{path.name} contains {bad}"


def test_committed_run_traces_have_no_secrets():
    # only the picked runs whitelisted in .gitignore; local runs (even killed ones) stay out
    repo = Path(__file__).parent.parent
    picked = [ln[1:] for ln in (repo / ".gitignore").read_text().splitlines()
              if ln.startswith("!traces/") and ln.endswith(".jsonl")]
    paths = [repo / name for name in picked]
    assert paths, "traces/ holds no picked runs"
    for path in paths:
        text = path.read_text(encoding="utf-8")
        for bad in ("sk-ant-", "ghp_", "github_pat_", "/Users/", "/home/", "Bearer "):
            assert bad not in text, f"{path.name} contains {bad}"
        assert not re.search(r"[\w.+-]+@[\w-]+\.[a-z]{2,}", text), f"{path.name} contains an email"
        assert check_trace(load(path)) == []
