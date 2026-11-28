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


def test_readme_trap_run():
    """A stranger rerunning the README's trap command knows how long it takes and why it may differ."""
    text = (ROOT / "README.md").read_text()
    make = (ROOT / "Makefile").read_text()
    assert re.search(r"`make trap`\)\. It takes about [\d.]+ hours and is not part of the quick start", text)
    assert re.search(r"about \d+ min \(`make trap-pack`\)", text)
    assert "The scoreboard comes from live-model runs" in text
    assert "replays/trap-answers.json" in text and "1 run in 500" in text
    trap = re.search(r"^trap:\n\t(.+)$", make, re.M).group(1)
    assert "--report" not in trap, "make trap must not rewrite the published results"
    assert re.search(r"^trap-report:\n\t.+--report$", make, re.M)
    for line in ("Python 3.11+", "optional in replay mode", ".venv/bin/redtogreen"):
        assert line in text, line


def test_readme_regression_demo():
    """The README's regression demo line is the one the checked-in demo trace ends with."""
    import json
    text = (ROOT / "README.md").read_text()
    last = json.loads((ROOT / "tests/traces/demo-regression.jsonl").read_text().splitlines()[-1])
    line = last["detail"].replace(f"trace=traces/{last['run_id']}.jsonl", "").strip()
    assert line.startswith("RESULT done") and "pr=PR-1" in line
    assert line in text
    assert "redtogreen run --head scenario/regression --llm replay" in text
    assert "calc/**" in text
