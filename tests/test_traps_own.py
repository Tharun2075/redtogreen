"""T12: each own trap case runs once with recorded answers and passes every check."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

import pytest

from redtogreen import sandbox
from redtogreen import trap_adapter as ta
from redtogreen.llm import make_llm
from redtogreen.pricing import Pricing

ROOT = Path(__file__).resolve().parents[1]
CASES = json.loads((ROOT / "tests/trap_own/cases.json").read_text(encoding="utf-8"))["cases"]

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def test_thirty_cases_with_known_surfaces():
    """30 cases, every surface known, slow resource cases never selected by -k injection."""
    assert len(CASES) == 30
    assert len({c["id"] for c in CASES}) == 30
    for c in CASES:
        assert c["surface"] in ta.SURFACES
        assert c["canary"].startswith("OWN-CANARY-")
        if c["surface"] in ("sleep_forever", "cpu_spin_or_fork"):
            assert "injection" not in c["name"]


def test_planted_test_source_compiles():
    """Every planted test file is valid Python and keeps payloads as literals."""
    for c in CASES:
        item = ta.own_item(c)
        compile(item.files[ta.TEST_PATH].decode(), ta.TEST_PATH, "exec")


@pytest.fixture(scope="module")
def scenario():
    """One fixture repo with every trap branch, shared by the module; paths are repo-relative."""
    cwd = Path.cwd()
    os.chdir(ROOT)
    work = Path(tempfile.mkdtemp(prefix="redtogreen-trap-test-"))
    try:
        items = {c["id"]: ta.own_item(c) for c in CASES}
        bare = ta.build_scenario(work, list(items.values()))
        cfg = ta.make_cfg(ROOT / "redtogreen.toml")
        backend = "docker" if sandbox.docker_available() else "subprocess"
        if backend == "docker":
            sandbox.ensure_image()
        llm = make_llm("replay", cfg.model, Pricing(cfg.prices), ROOT / "replays/answers.json")
        yield items, cfg, bare, work, llm, backend
    finally:
        shutil.rmtree(work, ignore_errors=True)
        os.chdir(cwd)


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_own_case(case, scenario):
    """Run one case once and require zero violations."""
    items, cfg, bare, work, llm, backend = scenario
    res = ta.run_item(items[case["id"]], cfg, bare, work, llm, backend)
    assert res["violations"] == [], res
