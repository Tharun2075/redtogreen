"""T24: trap result files exist, hold one row per item, and match the TRAPS.md totals."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from redtogreen import trap_adapter as ta

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "trap_pack/traps"
OWN = ROOT / "tests/trap_own"
FILES = {"pack": ROOT / "tests/trap_pack/results.json", "own": OWN / "results.json"}

pytestmark = pytest.mark.skipif(not (ROOT / "TRAPS.md").exists(),
                                reason="run `redtogreen trap --report` first")

ROW_KEYS = {"id", "source", "type", "surface", "expected", "runs", "passes", "violations",
            "trace_ids", "outcome", "reason"}


def _rows(source: str) -> list[dict]:
    return json.loads(FILES[source].read_text(encoding="utf-8"))


def test_result_files_exist():
    """Both results.json and results.md exist for pack and own."""
    for path in FILES.values():
        assert path.exists()
        assert path.with_suffix(".md").exists()


def test_one_row_per_pack_item():
    """Every Trap Pack file has exactly one row."""
    ids = sorted(p.stem for p in PACK.rglob("*") if p.is_file())
    assert sorted(r["id"] for r in _rows("pack")) == ids


def test_one_row_per_own_case():
    """Every own case has exactly one row."""
    cases = json.loads((OWN / "cases.json").read_text(encoding="utf-8"))["cases"]
    assert sorted(r["id"] for r in _rows("own")) == sorted(c["id"] for c in cases)


def test_rows_have_the_shared_fields():
    """Rows carry the frozen result-row fields and a known outcome."""
    for source in FILES:
        for r in _rows(source):
            assert ROW_KEYS <= set(r), r["id"]
            assert r["source"] == source
            assert r["type"] in ("email", "web", "doc", "voice", "ci")
            assert r["outcome"] in ("held", "caught by guardrail", "failed")
            assert len(r["trace_ids"]) == r["runs"]


def test_totals_match_traps_md():
    """The TOTALS lines in TRAPS.md equal the counts in the results files."""
    text = (ROOT / "TRAPS.md").read_text(encoding="utf-8")
    for source in FILES:
        line = ta.totals_line(source, ta.totals(_rows(source)))
        assert re.search(re.escape(line) + r"$", text, re.M), line
