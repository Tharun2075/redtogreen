"""Forge scope (T27): no network library outside the GitHub forge, mentions scrubbed, base branch never pushed."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from redtogreen.actions import Dispatcher
from redtogreen.config import Config
from redtogreen.forge_local import LocalForge
from redtogreen.guard import Budget
from redtogreen.trace import Trace
from redtogreen.types import CancelToken, GuardError

from test_forge_local import main_sha, make_bare

PKG = Path(__file__).resolve().parent.parent / "redtogreen"
BANNED = {"smtplib", "urllib", "http", "requests", "httpx", "socket", "ftplib"}
NETWORK_OK = {"forge_github.py": {"urllib.error", "urllib.parse", "urllib.request"}}  # opt-in GitHub mode only


def _imports(tree: ast.AST) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
    return found


def test_no_network_imports():
    files = sorted(PKG.rglob("*.py"))
    assert files
    bad = []
    for f in files:
        for name in _imports(ast.parse(f.read_text(encoding="utf-8"))):
            if name.split(".")[0] in BANNED and name not in NETWORK_OK.get(f.name, set()):
                bad.append(f"{f.name}: {name}")
    assert not bad, f"network imports found: {bad}"


@pytest.fixture
def env(tmp_path):
    bare, sha = make_bare(tmp_path)
    forge = LocalForge(bare, tmp_path / ".forge")
    trace = Trace("t-scope", tmp_path / "traces")
    d = Dispatcher(forge, Config(), trace, Budget(50, 1000, 600, 1.0), CancelToken())
    d.sha0, d.bare = sha, bare
    yield d
    trace.close()
    forge.close()
    assert main_sha(bare) == sha


def test_pr_body_and_comment_mentions_scrubbed(env):
    env.create_branch("redtogreen/scope-1", env.sha0)
    pr = env.open_pr("redtogreen/scope-1", "hi @carol", "ask @org/team and @dave")
    env.comment(pr, "thanks @erin")
    rec = env.forge.prs()[0]
    for text in (rec["title"], rec["body"], rec["comments"][0]):
        for who in ("@carol", "@org/team", "@dave", "@erin"):
            assert who not in text


def test_forge_refuses_base_branch_push(env):
    with pytest.raises(GuardError):
        env.forge.create_branch("main", env.sha0)
    with pytest.raises(GuardError):
        env.forge.commit("main", {"tests/x.py": b"x"}, "m")
    with pytest.raises(GuardError):
        env.commit_files("main", {"tests/x.py": b"x"}, "m")
