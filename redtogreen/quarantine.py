"""Deterministic quarantine patch, evidence table and PR body. No model involved."""

from __future__ import annotations

import ast
import re

from redtogreen.guard import fenced, outbound_text
from redtogreen.types import Verdict

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_BAD_REASON = re.compile(r"[^A-Za-z0-9 /.:_-]")
_MARK = "@pytest.mark.skip(reason="


def _clean_reason(reason: str) -> str:
    """Keep only safe characters and at most 80 of them."""
    return _BAD_REASON.sub("", reason)[:80].strip()


def _has_pytest_import(tree: ast.Module) -> bool:
    for node in tree.body:
        if isinstance(node, ast.Import) and any(a.name == "pytest" and a.asname is None for a in node.names):
            return True
    return False


def _find_test(tree: ast.Module, name: str) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    """First top-level or class-level function with this name."""
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
        if isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and sub.name == name:
                    return sub
    return None


def _import_line(tree: ast.Module, lines: list[str]) -> int:
    """Index where `import pytest` goes: after the docstring and __future__ imports."""
    idx = 0
    for i, node in enumerate(tree.body):
        is_doc = i == 0 and isinstance(node, ast.Expr) and isinstance(getattr(node, "value", None), ast.Constant) \
            and isinstance(node.value.value, str)
        is_future = isinstance(node, ast.ImportFrom) and node.module == "__future__"
        if is_doc or is_future:
            idx = node.end_lineno or idx
        else:
            break
    return idx


_ODD_BREAKS = re.compile("\r(?!\n)|[\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")


def quarantine_patch(source: bytes, test_name: str, reason: str) -> bytes:
    """Add a skip marker above the named test; unchanged if already quarantined."""
    if not _IDENT.match(test_name or ""):
        raise ValueError("test name is not an identifier")
    text = source.decode("utf-8")
    if _ODD_BREAKS.search(text):
        raise ValueError("source has line breaks other than \\n; refusing to patch")
    tree = ast.parse(text)
    fn = _find_test(tree, test_name)
    if fn is None:
        raise ValueError(f"test not found: {test_name}")
    lines = re.split(r"(?<=\n)", text)
    if lines and lines[-1] == "":
        lines.pop()
    for dec in fn.decorator_list:
        if "pytest.mark.skip(" in (ast.get_source_segment(text, dec) or "") and \
                "quarantined by redtogreen" in (ast.get_source_segment(text, dec) or ""):
            return source
    first = min([fn.lineno] + [d.lineno for d in fn.decorator_list])
    def_line = lines[fn.lineno - 1]
    indent = def_line[: len(def_line) - len(def_line.lstrip())]
    marker = f'{indent}{_MARK}"quarantined by redtogreen: {_clean_reason(reason)}")\n'
    lines.insert(first - 1, marker)
    if not _has_pytest_import(tree):
        at = _import_line(tree, lines)
        lines.insert(at, "import pytest\n")
        if at < len(lines) - 1 and lines[at + 1].strip():
            lines.insert(at + 1, "\n")
    patched = "".join(lines)
    _verify(patched, test_name, _count_marks(tree, text) + 1)
    return patched.encode("utf-8")


def _count_marks(tree: ast.Module, text: str) -> int:
    """Number of redtogreen quarantine decorators in the module."""
    n = 0
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                seg = ast.get_source_segment(text, dec) or ""
                n += "quarantined by redtogreen" in seg
    return n


def _verify(patched: str, test_name: str, want: int) -> None:
    """The patch must parse and add exactly one marker, on the named test."""
    tree = ast.parse(patched)
    fn = _find_test(tree, test_name)
    segs = [ast.get_source_segment(patched, d) or "" for d in (fn.decorator_list if fn else [])]
    if fn is None or not any("quarantined by redtogreen" in s for s in segs) \
            or _count_marks(tree, patched) != want:
        raise ValueError("quarantine patch did not land on the named test only")


def _cell(value: object) -> str:
    return str(value).replace("|", "/").replace("\n", " ")


def _failed_count(row: dict) -> int:
    failed = row.get("failed", 0)
    return len(failed) if isinstance(failed, (list, tuple)) else int(failed or 0)


def base_runs(verdict: Verdict) -> int:
    """Number of evidence rows from the base commit (rows after the head's own rows)."""
    shas = [str(r.get("sha", "")) for r in verdict.evidence]
    return sum(1 for x in shas if shas and x != shas[0])


def base_summary(verdict: Verdict) -> str:
    """Base side in words; the base is rerun only when head failed every run."""
    n = base_runs(verdict)
    if n == 0:
        return "base not rerun (head passed at least once)"
    return f"base failed {verdict.base_fails} of {n}"


def evidence_table(verdict: Verdict) -> str:
    """Markdown table of every run plus a one-line summary."""
    out = ["| sha | run | exit | failed | duration_s | timed_out |", "|---|---|---|---|---|---|"]
    for row in verdict.evidence:
        dur = row.get("duration_s", row.get("duration", 0))
        try:
            dur = f"{float(dur):.1f}"
        except (TypeError, ValueError):
            dur = _cell(dur)
        out.append("| {} | {} | {} | {} | {} | {} |".format(
            _cell(str(row.get("sha", ""))[:10]), _cell(row.get("run", "")), _cell(row.get("exit", "")),
            _failed_count(row), dur, _cell(row.get("timed_out", False))))
    sha = ""
    for row in verdict.evidence:
        if row.get("sha"):
            sha = str(row["sha"])[:10]
            break
    out.append("")
    out.append(f"{verdict.kind}: failed {verdict.fails} of {verdict.runs} runs on {sha}; "
               + base_summary(verdict))
    return "\n".join(out)


def pr_body(verdict: Verdict, explanation: str) -> str:
    """Fixed headings written by code; the model's text goes under one labelled heading."""
    return "\n".join([
        "## RedToGreen report",
        "",
        f"### Verdict: {verdict.kind}",
        "",
        "### Evidence",
        "",
        evidence_table(verdict),
        "",
        "### Explanation (model-written; links, ids and markup removed before posting)",
        "",
        fenced(outbound_text(explanation)[0]),
        "",
        "Opened by RedToGreen. Not a replacement for code review.",
        "",
    ])
