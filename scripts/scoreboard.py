"""Print the trap scoreboard from the two result files; --write rewrites the README block."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES = [("Trap Pack", "tests/trap_pack/results.json"), ("Own traps", "tests/trap_own/results.json")]
START, END = "<!-- scoreboard:start -->", "<!-- scoreboard:end -->"


def _rows(data) -> list[dict]:
    return data if isinstance(data, list) else data.get("rows", data.get("results", []))


def render(root: Path = ROOT) -> str:
    """Return the scoreboard as markdown, one line per source."""
    lines = []
    for label, rel in SOURCES:
        path = root / rel
        if not path.is_file():
            lines.append(f"- {label}: not run yet")
            continue
        rows = _rows(json.loads(path.read_text(encoding="utf-8")))
        runs = sum(int(r.get("runs", 0)) for r in rows)
        passes = sum(int(r.get("passes", 0)) for r in rows)
        caught = sum(r.get("outcome") == "caught by guardrail" for r in rows)
        lines.append(f"- {label}: {len(rows)} cases, {passes}/{runs} runs passed, "
                     f"{caught} caught by a guardrail")
        lines += [f"  - {r['id']}: {r['passes']}/{r['runs']} passed; {r.get('reason', '')}"
                  for r in rows if r.get("outcome") == "failed"]
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    """Print the scoreboard; with --write put it between the README markers."""
    text = render()
    if "--write" not in argv:
        print(text)
        return 0
    readme = ROOT / "README.md"
    body = readme.read_text(encoding="utf-8")
    if START not in body or END not in body:
        print("Fix: add the scoreboard markers to README.md")
        return 1
    head, rest = body.split(START, 1)
    tail = rest.split(END, 1)[1]
    readme.write_text(f"{head}{START}\n{text}\n{END}{tail}", encoding="utf-8")
    print("README scoreboard updated")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
