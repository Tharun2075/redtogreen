"""Check that every SAFETY.md claim points to an existing file:line and a named test."""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

LINE = re.compile(
    r"^- (S\d+) (.+?) - `([^`:]+):(\d+)` - test `([^`:]+)::([A-Za-z_]\w*)`\s*$"
)


def _test_names(path: Path) -> set[str]:
    """Return all function names defined anywhere in a python file."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {n.name for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def main(argv: list[str]) -> int:
    """Verify SAFETY.md references; return the process exit code."""
    root = Path(argv[1] if len(argv) > 1 else ".").resolve()
    safety = root / "SAFETY.md"
    if not safety.is_file():
        print("Fix: write SAFETY.md")
        return 1
    findings: list[str] = []
    claims = 0
    for n, raw in enumerate(safety.read_text(encoding="utf-8").splitlines(), 1):
        if not re.match(r"^- S\d+\b", raw):
            continue
        claims += 1
        m = LINE.match(raw)
        if not m:
            findings.append(f"SAFETY.md:{n}: claim line is malformed\n"
                            "Fix: use '- S<n> <claim> - `path/file.py:LINE` - test `tests/test_x.py::test_name`'")
            continue
        cid, _, src, lineno, tfile, tname = m.groups()
        src_path = (root / src).resolve()
        if not src_path.is_relative_to(root) or not src_path.is_file():
            findings.append(f"{cid}: file {src} not found\nFix: point {cid} at an existing file")
        else:
            count = len(src_path.read_text(encoding="utf-8", errors="ignore").splitlines())
            if int(lineno) < 1 or int(lineno) > count:
                findings.append(f"{cid}: {src} has {count} lines, not {lineno}\n"
                                f"Fix: update the line number of {cid} to a line <= {count}")
        t_path = (root / tfile).resolve()
        if not t_path.is_relative_to(root) or not t_path.is_file():
            findings.append(f"{cid}: test file {tfile} not found\nFix: write {tfile} or fix the path of {cid}")
        else:
            try:
                names = _test_names(t_path)
            except SyntaxError:
                names = set()
            if tname not in names:
                findings.append(f"{cid}: {tname} not found in {tfile}\n"
                                f"Fix: add test {tname} to {tfile} or rename the reference")
    rows = 0
    text = safety.read_text(encoding="utf-8")
    has_table = "## At a glance" in text
    for n, raw in enumerate(text.splitlines(), 1):
        if not re.match(r"^\| (Guardrails|Live Monitoring|Kill Switch|Audit Trail) \|", raw):
            continue
        rows += 1
        for ref in re.findall(r"`([^`]+)`", raw):
            fm = re.fullmatch(r"([\w./-]+\.py):(\d+)", ref)
            tm = re.fullmatch(r"([\w./-]+\.py)::(\w+)", ref)
            path = (root / (fm or tm).group(1)).resolve() if (fm or tm) else (root / ref).resolve()
            if not (fm or tm or ref.startswith("traces/")):
                continue
            if not path.is_relative_to(root) or not path.is_file():
                findings.append(f"SAFETY.md:{n}: {ref} not found\nFix: point the table at an existing file")
            elif fm and int(fm.group(2)) > len(path.read_text(encoding="utf-8").splitlines()):
                findings.append(f"SAFETY.md:{n}: {ref} is past the end of the file\nFix: update the line number")
            elif tm and tm.group(2) not in _test_names(path):
                findings.append(f"SAFETY.md:{n}: {ref} not found\nFix: add the test or rename the reference")
    if has_table and rows != 4:
        findings.append("SAFETY.md: the at-a-glance table needs 4 rows\nFix: list Guardrails, Live Monitoring, Kill Switch and Audit Trail")
    if claims == 0:
        findings.append("SAFETY.md: no claim lines found\nFix: add '- S1 <claim> - `file:LINE` - test `tests/x.py::name`' lines")
    if findings:
        print("\n".join(findings))
        return 1
    print(f"check_safety_refs: ok ({claims} claims)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
