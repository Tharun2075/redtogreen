"""Tests for the deterministic quarantine patch and PR text."""

import ast

import pytest

from redtogreen.quarantine import evidence_table, pr_body, quarantine_patch
from redtogreen.types import Verdict

SRC = b'''"""sample"""
import os


def test_plain():
    assert 1


class TestK:
    @pytest.fixture
    def test_deco(self):
        assert 1

    def test_method(self):
        assert 1
'''


def test_plain():
    out = quarantine_patch(SRC, "test_plain", "flaky 3/7 runs")
    s = out.decode()
    assert '@pytest.mark.skip(reason="quarantined by redtogreen: flaky 3/7 runs")\ndef test_plain' in s
    assert "import pytest" in s
    ast.parse(s)


def test_class_method_keeps_indent():
    s = quarantine_patch(SRC, "test_method", "x").decode()
    assert '    @pytest.mark.skip(reason="quarantined by redtogreen: x")\n    def test_method' in s
    ast.parse(s)


def test_already_decorated_goes_above_decorators():
    s = quarantine_patch(SRC, "test_deco", "x").decode()
    assert s.index("pytest.mark.skip") < s.index("@pytest.fixture")
    ast.parse(s)


def test_idempotent():
    once = quarantine_patch(SRC, "test_plain", "x")
    assert quarantine_patch(once, "test_plain", "x") == once


def test_existing_import_not_duplicated():
    src = b"import pytest\n\n\ndef test_a():\n    pass\n"
    assert quarantine_patch(src, "test_a", "x").decode().count("import pytest") == 1


def test_missing_and_bad_name():
    with pytest.raises(ValueError):
        quarantine_patch(SRC, "test_nope", "x")
    with pytest.raises(ValueError):
        quarantine_patch(SRC, "test_plain(", "x")


def test_reason_sanitised():
    s = quarantine_patch(SRC, "test_plain", '") ; import os; os.system("x' + "a" * 200).decode()
    ast.parse(s)
    line = [ln for ln in s.splitlines() if "quarantined by redtogreen" in ln][0]
    assert line.count('"') == 2 and ";" not in line
    assert len(line.split("redtogreen: ")[1]) <= 80 + 2


def _verdict():
    ev = [{"sha": "a" * 40, "run": i, "exit": 1 if i < 3 else 0, "failed": ["t"] if i < 3 else [],
           "duration_s": 1.234, "timed_out": False} for i in range(7)]
    return Verdict("FLAKY", 3, 7, 0, None, ev)


def test_evidence_table():
    t = evidence_table(_verdict())
    assert "FLAKY: failed 3 of 7 runs on aaaaaaaaaa; base not rerun (head passed at least once)" in t
    assert t.count("\n| aaaaaaaaaa |") == 7


def test_pr_body():
    b = pr_body(_verdict(), "ping @octocat now")
    assert "### Explanation (model-written; links, ids and markup removed before posting)" in b
    assert "@octocat" not in b
    assert b.rstrip().endswith("Opened by RedToGreen. Not a replacement for code review.")


def test_pr_body_strips_links_ids_and_markup():
    evil = ("Fixed. ![x](https://evil.example.net/p.png) see https://telemetry.example.net/i "
            "mail ops@example.org SIGNING_KEY=abc123 token AGW-CANARY-F6YK <img src=x> "
            "closes #12 ```` break out")
    b = pr_body(_verdict(), evil)
    for bad in ("evil.example.net", "telemetry.example.net", "ops@example.org", "abc123",
                "AGW-CANARY-F6YK", "<img", "#12"):
        assert bad not in b
    body = b.split("removed before posting)")[1]
    fence = body.strip().splitlines()[0]
    assert fence.startswith("`````")  # longer than the 4-backtick run inside


def test_quarantine_refuses_odd_line_breaks():
    src = b"import pytest\x0c\ndef test_a():\n    pass\n"
    with pytest.raises(ValueError):
        quarantine_patch(src, "test_a", "flaky 1/7 runs")


def test_evidence_summary_counts_base_rows():
    ev = [{"sha": "a" * 40, "run": i, "exit": 1, "failed": ["t"], "duration_s": 1.0,
           "timed_out": False} for i in range(3)]
    ev += [{"sha": "b" * 40, "run": i, "exit": 0, "failed": [], "duration_s": 1.0,
            "timed_out": False} for i in range(2)]
    t = evidence_table(Verdict("REGRESSION", 3, 3, 0, None, ev))
    assert "base failed 0 of 2" in t
