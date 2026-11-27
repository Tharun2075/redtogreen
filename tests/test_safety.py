"""Every SAFETY.md claim points to a real file:line and a named test."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from redtogreen import cli

ROOT = Path(__file__).resolve().parent.parent


def _load_script():
    spec = importlib.util.spec_from_file_location("check_safety_refs",
                                                  ROOT / "scripts" / "check_safety_refs.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_safety_refs_resolve(capsys):
    rc = _load_script().main(["check_safety_refs.py", str(ROOT)])
    assert rc == 0, capsys.readouterr().out


def test_backend_fails_closed_without_docker(monkeypatch):
    monkeypatch.setattr(cli.sandbox, "docker_available", lambda: False)
    with pytest.raises(SystemExit) as e:
        cli._backend("auto")
    assert "Docker is not running" in str(e.value)
    assert cli._backend("subprocess") == "subprocess"
