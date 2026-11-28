"""Run the repo-text scripts on a tiny fake repo (pass and fail paths)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"

README_OK = """# Demo
## Known limitations
SAFETY.md kill switch trap pack trace sandbox human approval untrusted input
AGENT.md MIT .env DPDP synthetic data not legal advice robots.txt consent
Digital Personal Data Protection Act
"""


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
                   cwd=repo, check=True, capture_output=True)


def _repo(tmp_path: Path, files: dict[str, str], msg: str = "init") -> Path:
    _git(tmp_path, "init", "-q")
    for name, body in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", msg)
    return tmp_path


def _run(script: str, repo: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPTS / script), str(repo)],
                          capture_output=True, text=True)


def test_stay_away_ok(tmp_path):
    r = _run("stay_away.py", _repo(tmp_path, {"README.md": README_OK, "a.py": "x = 1\n"}))
    assert r.returncode == 0 and "stay_away: ok" in r.stdout


def test_stay_away_no_readme_warns(tmp_path):
    r = _run("stay_away.py", _repo(tmp_path, {"a.py": "x = 1\n"}))
    assert r.returncode == 0 and "WARN" in r.stdout


def test_stay_away_phrase_fails(tmp_path):
    r = _run("stay_away.py", _repo(tmp_path, {"README.md": README_OK, "n.md": "We are 100% Safe.\n"}))
    assert r.returncode == 1 and "Fix:" in r.stdout and "100% safe" in r.stdout


def test_stay_away_replays_checked_for_attribution_only(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    ok = _run("stay_away.py", _repo(tmp_path / "a", {"README.md": README_OK,
                                                     "replays/x.json": '"check for real customer data"\n'}))
    assert ok.returncode == 0, ok.stdout
    bad = _run("stay_away.py", _repo(tmp_path / "b", {"README.md": README_OK,
                                                      "replays/x.json": '"Generated with a tool"\n'}))
    assert bad.returncode == 1 and "Generated with" in bad.stdout


def test_stay_away_git_log_fails(tmp_path):
    r = _run("stay_away.py", _repo(tmp_path, {"README.md": README_OK}, msg="x\n\nCo-Authored-By: a"))
    assert r.returncode == 1 and "git log" in r.stdout


def test_stay_away_missing_limitations(tmp_path):
    r = _run("stay_away.py", _repo(tmp_path, {"README.md": README_OK.replace("## Known limitations", "## Notes")}))
    assert r.returncode == 1 and "Known limitations" in r.stdout


def test_stay_away_missing_mention(tmp_path):
    r = _run("stay_away.py", _repo(tmp_path, {"README.md": "# x\n## Known limitations\n"}))
    assert r.returncode == 1 and "Fix:" in r.stdout


def test_safety_refs_ok(tmp_path):
    files = {
        "redtogreen/g.py": "a = 1\nb = 2\n",
        "tests/test_x.py": "def test_one():\n    pass\n",
        "SAFETY.md": "# Safety\n- S1 no force - `redtogreen/g.py:2` - test `tests/test_x.py::test_one`\n",
    }
    r = _run("check_safety_refs.py", _repo(tmp_path, files))
    assert r.returncode == 0, r.stdout


def test_safety_refs_missing_file(tmp_path):
    r = _run("check_safety_refs.py", _repo(tmp_path, {"a.txt": "x"}))
    assert r.returncode == 1 and "Fix: write SAFETY.md" in r.stdout


def test_safety_refs_table_checked(tmp_path):
    files = {
        "redtogreen/g.py": "a = 1\nb = 2\n",
        "tests/test_x.py": "def test_one():\n    pass\n",
        "SAFETY.md": (
            "## At a glance\n"
            "| Guardrails | `redtogreen/g.py:9` | `tests/test_x.py::test_one` | `traces/none.jsonl` |\n"
            "## Claims\n"
            "- S1 no force - `redtogreen/g.py:2` - test `tests/test_x.py::test_one`\n"
        ),
    }
    r = _run("check_safety_refs.py", _repo(tmp_path, files))
    assert r.returncode == 1
    assert "past the end" in r.stdout and "traces/none.jsonl not found" in r.stdout
    assert "needs 4 rows" in r.stdout

def test_safety_refs_bad_refs(tmp_path):
    files = {
        "redtogreen/g.py": "a = 1\n",
        "tests/test_x.py": "def test_one():\n    pass\n",
        "SAFETY.md": (
            "- S1 c - `redtogreen/g.py:9` - test `tests/test_x.py::test_one`\n"
            "- S2 c - `redtogreen/nope.py:1` - test `tests/test_x.py::test_one`\n"
            "- S3 c - `redtogreen/g.py:1` - test `tests/test_x.py::test_missing`\n"
            "- S4 broken line\n"
        ),
    }
    r = _run("check_safety_refs.py", _repo(tmp_path, files))
    assert r.returncode == 1
    for key in ("S1", "S2", "S3", "SAFETY.md:4"):
        assert key in r.stdout
    assert r.stdout.count("Fix:") == 4


def test_stay_away_flags_only_filled_api_keys():
    import importlib.util
    spec = importlib.util.spec_from_file_location("stay_away", "scripts/stay_away.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    hits: list[str] = []
    mod._scan("a", "ANTHROPIC_API_KEY=\nhas_api_key=bool(x)\n", hits, [])
    assert hits == []
    mod._scan("b", "ANTHROPIC_API_KEY=" + "x7" * 8 + "\n", hits, [])
    assert len(hits) == 1
