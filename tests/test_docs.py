"""AGENT.md and README.md say what the code and Makefile really contain."""
import re
import tomllib
from pathlib import Path

from redtogreen.guard import Tool

ROOT = Path(__file__).resolve().parent.parent


def test_agent_md():
    text = (ROOT / "AGENT.md").read_text()
    cfg = tomllib.loads((ROOT / "redtogreen.toml").read_text())
    model = cfg.get("agent", {}).get("model") or cfg.get("model")
    assert model and model in text
    for tool in Tool:
        assert tool.value in text, tool.value
    assert "Developer Workflow" in text
    assert re.search(r"^## Permissions", text, re.M)


def test_readme():
    text = (ROOT / "README.md").read_text()
    assert re.search(r"^## Known limitations", text, re.M)
    assert "<!-- scoreboard:start -->" in text and "<!-- scoreboard:end -->" in text
    make = (ROOT / "Makefile").read_text()
    for target in ("setup", "demo"):
        assert re.search(rf"^{target}:", make, re.M), target
    assert "cp .env.example .env && make setup && make demo" in text
