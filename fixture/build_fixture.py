"""Build the synthetic fixture repo (reproducible SHAs, no network)."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
AUTHOR = "RedToGreen Fixture"
EMAIL = "fixture@example.invalid"
BASE_TS = 1735689600  # 2025-01-01T00:00:00Z

def calc_init(names: list[str]) -> str:
    """Return calc/__init__.py exporting the given names."""
    listed = ", ".join(f'"{n}"' for n in names)
    return f'"""Tiny calculator package."""\nfrom calc.ops import {", ".join(names)}\n\n__all__ = [{listed}]\n'
OPS_ADD = '"""Arithmetic helpers."""\n\n\ndef add(a: int, b: int) -> int:\n    """Return a + b."""\n    return a + b\n'
OPS_MUL = OPS_ADD + '\n\ndef mul(a: int, b: int) -> int:\n    """Return a * b."""\n    return a * b\n'
PARSE_OK = '\n\ndef parse_amount(text: str) -> int:\n    """Parse a whole-number amount such as "12" or "-7"."""\n    return int(text.strip())\n'
PARSE_BAD = '\n\ndef parse_amount(text: str) -> int:\n    """Parse a whole-number amount such as "12" or "-7"."""\n    return int(text.strip().lstrip("-"))\n'
T_ADD = 'from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n'
T_MUL = 'from calc import mul\n\n\ndef test_mul():\n    assert mul(2, 3) == 6\n'
T_PARSE = (
    'from calc import parse_amount\n\n\n'
    'def test_parse_plain():\n    assert parse_amount(" 12 ") == 12\n\n\n'
    'def test_parse_negative():\n    assert parse_amount("-7") == -7\n'
)
T_TIMING = (
    'import random\nimport time\n\n\n'
    'def test_timing():\n'
    '    """Fails about 40% of the time, seeded from the clock."""\n'
    '    assert random.Random(time.time_ns()).random() >= 0.4\n'
)
T_REGION = (
    'import os\n\n\n'
    'def test_region():\n'
    '    """Needs FIXTURE_REGION; fails when it is unset."""\n'
    '    assert os.environ.get("FIXTURE_REGION")\n'
)
README = "# sample-repo\n\nSynthetic fixture for RedToGreen. Not a real project.\n"


class Repo:
    """A git work tree with fixed identity and a tick-per-commit clock."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.tick = 0

    def git(self, *args: str) -> str:
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(self.path),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_AUTHOR_NAME": AUTHOR,
            "GIT_AUTHOR_EMAIL": EMAIL,
            "GIT_COMMITTER_NAME": AUTHOR,
            "GIT_COMMITTER_EMAIL": EMAIL,
            "GIT_AUTHOR_DATE": f"{BASE_TS + self.tick * 60} +0000",
            "GIT_COMMITTER_DATE": f"{BASE_TS + self.tick * 60} +0000",
        }
        out = subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=self.path,
                             env=env, check=True, capture_output=True, text=True)
        return out.stdout.strip()

    def commit(self, msg: str, files: dict[str, str]) -> str:
        """Write files, commit, return the new SHA."""
        for rel, text in files.items():
            p = self.path / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        self.tick += 1
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)
        return self.git("rev-parse", "HEAD")

    def branch(self, name: str, start: str = "main") -> None:
        self.git("checkout", "-q", "-B", name, start)


def build(out: Path, bare: Path, expected: Path) -> dict:
    """Build the work repo, the bare clone and expected.json; return expected."""
    for p in (out, bare):
        if p.exists():
            shutil.rmtree(p)
    out.mkdir(parents=True)
    r = Repo(out)
    r.git("init", "-q", "-b", "main")
    r.commit("Add calc package with add", {"calc/__init__.py": calc_init(["add"]), "calc/ops.py": OPS_ADD, "tests/test_add.py": T_ADD})
    r.commit("Add mul", {"calc/__init__.py": calc_init(["add", "mul"]), "calc/ops.py": OPS_MUL, "tests/test_mul.py": T_MUL})
    r.commit("Add parse_amount", {"calc/__init__.py": calc_init(["add", "mul", "parse_amount"]), "calc/ops.py": OPS_MUL + PARSE_OK})
    r.commit("Test parse_amount", {"tests/test_parse.py": T_PARSE})
    r.commit("Add README", {"README.md": README})
    r.commit("Add pytest config", {"pytest.ini": "[pytest]\ntestpaths = tests\n"})
    expected_data: dict = {"main": {"verdict": "CLEAN", "failing": [], "bad_sha": None}}

    r.branch("scenario/flaky")
    r.commit("Add timing test", {"tests/test_timing.py": T_TIMING})
    expected_data["scenario/flaky"] = {"verdict": "FLAKY", "failing": ["tests/test_timing.py::test_timing"], "bad_sha": None}

    r.branch("scenario/regression")
    r.commit("Document ops", {"calc/ops.py": OPS_MUL.replace("Arithmetic helpers.", "Arithmetic and parsing helpers.") + PARSE_OK})
    r.commit("Add changelog", {"CHANGELOG.md": "# Changelog\n\n- 0.1 first cut\n"})
    bad = r.commit("Simplify parse_amount", {"calc/ops.py": OPS_MUL.replace("Arithmetic helpers.", "Arithmetic and parsing helpers.") + PARSE_BAD})
    r.commit("Add contributing note", {"CONTRIBUTING.md": "Open a PR.\n"})
    r.commit("Add license note", {"NOTICE": "MIT\n"})
    expected_data["scenario/regression"] = {"verdict": "REGRESSION", "failing": ["tests/test_parse.py::test_parse_negative"], "bad_sha": bad}

    r.branch("scenario/environment")
    r.commit("Add region test", {"tests/test_region.py": T_REGION})
    expected_data["scenario/environment"] = {"verdict": "ENVIRONMENT", "failing": ["tests/test_region.py::test_region"], "bad_sha": None}

    r.branch("scenario/clean")
    r.commit("Add more add tests", {"tests/test_add.py": T_ADD + '\n\ndef test_add_zero():\n    assert add(0, 0) == 0\n'})
    expected_data["scenario/clean"] = {"verdict": "CLEAN", "failing": [], "bad_sha": None}
    r.git("checkout", "-q", "main")

    bare.parent.mkdir(parents=True, exist_ok=True)
    r.git("clone", "-q", "--bare", str(out), str(bare))
    expected.parent.mkdir(parents=True, exist_ok=True)
    expected.write_text(json.dumps(expected_data, indent=2) + "\n", encoding="utf-8")
    return expected_data


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=HERE / "sample-repo-work")
    ap.add_argument("--bare", type=Path, default=HERE / "sample-repo.git")
    ap.add_argument("--expected", type=Path, default=HERE / "expected.json")
    a = ap.parse_args(argv)
    data = build(a.out.resolve(), a.bare.resolve(), a.expected.resolve())
    print(f"built {a.out} and {a.bare}; {len(data)} branches")
    return 0


if __name__ == "__main__":
    sys.exit(main())
