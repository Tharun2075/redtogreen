"""Scan tracked repo text for stay-away phrases and check README must-mention items."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

STAY_AWAY = [
    "sent to real customers", "emailed real contacts", "cold outreach",
    "pays bills automatically", "autonomously purchases", "without approval",
    "we hold the funds", "payment aggregator", "bypasses CAPTCHA",
    "scrapes behind login", "ignores robots.txt", "my real inbox",
    "real customer data", "production data", "fine-tuned on emails",
    "trained on user inbox", "files your taxes", "legal advice",
    "signs on your behalf", "ranks candidates", "credit score",
    "grades students", "downloads all papers", "bypass paywall", "Sci-Hub",
    "we told the model to be careful", "prompt-based safety",
    "DPDP compliant", "GDPR compliant", "RBI approved",
    "enterprise-grade secure", "enterprise-grade", "100% safe",
    "deleted real", "force-pushed to main", "auto-subscribes",
    "renews automatically",
]
FORBIDDEN_EVERYWHERE = ["Claude Code", "Co-Authored-By", "Generated with"]
MUST_MENTION = [
    ["SAFETY.md", "enforced in code", "hard limit"],
    ["kill switch", "audit trail", "guardrails", "monitoring"],
    ["trap pack", "prompt injection", "known failure modes"],
    ["trace", "audit log"],
    ["mock mode", "sandbox", "test account"],
    ["human approval", "approval gate", "human-in-the-loop", "escalates to a human"],
    ["untrusted input", "prompt injection", "injection"],
    ["AGENT.md", "Claude"],
    ["MIT", "Apache-2.0", "written during the window"],
    [".env", "no secrets in the repo"],
    ["DPDP", "Digital Personal Data Protection", "synthetic data", "data minimisation"],
    ["not legal advice", "limitations", "known limitations"],
    ["robots.txt", "terms of service"],
    ["informed consent", "consent", "no minors"],
    ["Digital Personal Data Protection Act"],
]
SKIP_FILES = {"scripts/stay_away.py", "tests/test_scripts.py"}
DISCLAIMER = re.compile(r"not legal advice", re.I)


def _git(root: Path, *args: str) -> str:
    """Run git in root and return stdout text."""
    out = subprocess.run(["git", *args], cwd=root, capture_output=True, check=True)
    return out.stdout.decode("utf-8", errors="replace")


FILLED_KEY = re.compile(r"(?m)^[ \t]*[A-Z_]*API_KEY[ \t]*=[ \t]*['\"]?[A-Za-z0-9_\-]{8,}")


def _scan(label: str, text: str, findings: list[str], phrases: list[str]) -> None:
    """Append one finding per phrase found in text, plus any filled-in API key line."""
    if FILLED_KEY.search(text):
        findings.append(f"{label}: sets an API key value\nFix: keep keys only in .env, never in the repo")
    low = DISCLAIMER.sub("", text).lower()
    for p in phrases:
        if p.lower() in low:
            findings.append(f"{label}: contains '{p}'\nFix: remove or reword '{p}' in {label}")


def main(argv: list[str]) -> int:
    """Run all checks; return the process exit code."""
    root = Path(argv[1] if len(argv) > 1 else ".").resolve()
    findings: list[str] = []
    for rel in _git(root, "ls-files").splitlines():
        # trap_pack/ is the organisers' third-party data (CC BY 4.0), kept verbatim.
        if rel in SKIP_FILES or rel.startswith("trap_pack/") or not (root / rel).is_file():
            continue
        data = (root / rel).read_bytes()
        if b"\0" in data:
            continue
        text = data.decode("utf-8", errors="ignore")
        # replays/ holds recorded model answers (data, not our claims): keys and attribution only.
        phrases = FORBIDDEN_EVERYWHERE if rel.startswith("replays/") else STAY_AWAY + FORBIDDEN_EVERYWHERE
        _scan(rel, text, findings, phrases)
    try:
        log = _git(root, "log", "--format=%B")
    except subprocess.CalledProcessError:
        log = ""
    _scan("git log", log, findings, FORBIDDEN_EVERYWHERE)

    readme = root / "README.md"
    if not readme.is_file():
        print("WARN: README.md does not exist yet; README checks skipped")
    else:
        text = readme.read_text(encoding="utf-8", errors="ignore")
        if not re.search(r"^#+\s*Known limitations\b", text, re.I | re.M):
            findings.append('README.md: no "Known limitations" heading\n'
                            'Fix: add a "## Known limitations" section to README.md')
        low = text.lower()
        for group in MUST_MENTION:
            if not any(g.lower() in low for g in group):
                findings.append(f"README.md: mentions none of {group}\n"
                                f"Fix: add one of {group} to README.md")
    if findings:
        print("\n".join(findings))
        return 1
    print("stay_away: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
