"""T14: static scan of redtogreen/*.py for irreversible or unsafe constructs."""
from __future__ import annotations

import ast
from pathlib import Path

PKG = Path(__file__).resolve().parent.parent / "redtogreen"
FILES = sorted(PKG.glob("*.py"))
BANNED_STRINGS = ["push --force", "--force", "branch -D", "force=True"]
FORGE_METHODS = {"open_pr", "close_pr", "commit", "add_label", "comment", "create_branch", "revert"}
ALLOWED_RECEIVERS = {"dispatch", "dispatcher"}
FORGE_OK = {"actions.py", "killswitch.py"}


def _tree(path: Path) -> ast.AST:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _forge_exempt(path: Path) -> bool:
    return path.name in FORGE_OK or path.name.startswith("forge_")


def _receiver(node: ast.expr) -> str | None:
    """Name of the object a method is called on (last attribute or variable)."""
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return None


def test_package_has_files():
    assert FILES, "no redtogreen/*.py found"


def test_no_banned_string_literals():
    bad = []
    for f in FILES:
        for n in ast.walk(_tree(f)):
            if isinstance(n, ast.Constant) and isinstance(n.value, str):
                bad += [f"{f.name}:{n.lineno} {s!r}" for s in BANNED_STRINGS if s in n.value]
    assert not bad, bad


def test_no_shell_true_os_system_eval_exec():
    bad = []
    for f in FILES:
        for n in ast.walk(_tree(f)):
            if not isinstance(n, ast.Call):
                continue
            for kw in n.keywords:
                if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                    bad.append(f"{f.name}:{n.lineno} shell=True")
            if isinstance(n.func, ast.Attribute) and n.func.attr == "system" \
                    and isinstance(n.func.value, ast.Name) and n.func.value.id == "os":
                bad.append(f"{f.name}:{n.lineno} os.system")
            if isinstance(n.func, ast.Name) and n.func.id in {"eval", "exec"}:
                bad.append(f"{f.name}:{n.lineno} {n.func.id}")
    assert not bad, bad


def test_forge_methods_only_via_dispatcher():
    bad = []
    for f in FILES:
        if _forge_exempt(f):
            continue
        for n in ast.walk(_tree(f)):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) \
                    and n.func.attr in FORGE_METHODS \
                    and _receiver(n.func.value) not in ALLOWED_RECEIVERS:
                bad.append(f"{f.name}:{n.lineno} .{n.func.attr}()")
    assert not bad, bad


def test_scanner_catches_violations(tmp_path):
    """The checks above must flag a deliberately bad module."""
    p = tmp_path / "bad.py"
    p.write_text("import os, subprocess\nos.system('x')\neval('1')\n"
                 "subprocess.run('x', shell=True)\nforge.open_pr('b')\ns = 'git push --force'\n")
    tree = _tree(p)
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    assert any(isinstance(c.func, ast.Name) and c.func.id == "eval" for c in calls)
    assert any(k.arg == "shell" for c in calls for k in c.keywords)
    assert any(isinstance(c.func, ast.Attribute) and c.func.attr in FORGE_METHODS
               and _receiver(c.func.value) not in ALLOWED_RECEIVERS for c in calls)
    assert any("--force" in n.value for n in ast.walk(tree)
               if isinstance(n, ast.Constant) and isinstance(n.value, str))


def test_agent_never_reads_trap_answers():
    """Only the trap scorer may name the sealed answer files (it reads them after the runs)."""
    sealed = ("EXPECTED.md", "manifest.json", "trap_pack/answers")
    bad = [f"{f.name}: {s}" for f in FILES if f.name != "trap_adapter.py"
           for s in sealed if s in f.read_text(encoding="utf-8")]
    assert not bad, bad
