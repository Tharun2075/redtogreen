"""JSONL trace writer, secret redaction and replay helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

KINDS = {"saw", "decided", "called", "received", "cancelled", "killed", "stopped", "guard_block"}

_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("anthropic_key", re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}")),
    ("github_token", re.compile(r"(?:gh[pousr]_[A-Za-z0-9]{8,}|github_pat_[A-Za-z0-9_]{8,})")),
    ("bearer", re.compile(r"(?i)\b(?:Bearer|Basic|token)\s+[A-Za-z0-9._~+/=\-]{8,}")),
    ("aws_key", re.compile(r"(?:AKIA|ASIA)[0-9A-Z]{16}")),
    ("url_userinfo", re.compile(r"(?<=://)[^/@\s:]+(?::[^/@\s]*)?@")),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)")),
]
_SECRET_ENV = ("ANTHROPIC_API_KEY", "GITHUB_TOKEN", "GH_TOKEN")


def _env_secrets() -> list[str]:
    """Exact values of known secret env vars (8+ chars), redacted wherever they appear."""
    return [v for k in _SECRET_ENV if len(v := os.environ.get(k, "")) >= 8]
_HOME = re.compile(r"(?:/Users|/home)/[^/\s]+/")


def redact(obj: Any) -> Any:
    """Return a copy of obj with secrets and home paths replaced by [REDACTED:<kind>]."""
    if isinstance(obj, str):
        for value in _env_secrets():
            obj = obj.replace(value, "[REDACTED:env_secret]")
        for kind, pat in _PATTERNS:
            obj = pat.sub(f"[REDACTED:{kind}]", obj)
        return _HOME.sub("~/", obj)
    if isinstance(obj, dict):
        return {redact(k) if isinstance(k, str) else k: redact(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact(v) for v in obj]
    return obj


def args_hash(args: Any) -> str:
    """First 16 hex of sha256 over canonical JSON of the redacted args."""
    blob = json.dumps(redact(args), sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


class Trace:
    """Append-only, thread-safe JSONL trace for one run."""

    def __init__(self, run_id: str, trace_dir: str | Path) -> None:
        self.run_id = run_id
        self.dir = Path(trace_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / f"{run_id}.jsonl"
        self._lock = threading.Lock()
        self._seq = 0
        self._fh = open(self.path, "a", encoding="utf-8")

    def emit(
        self,
        step: str,
        kind: str,
        tool: str | None = None,
        args: dict | None = None,
        untrusted: bool = False,
        tokens_in: int = 0,
        tokens_out: int = 0,
        cost_usd: float = 0.0,
        detail: str = "",
    ) -> dict:
        """Write one record and return it; kind must be in KINDS."""
        if kind not in KINDS:
            raise ValueError(f"bad trace kind: {kind!r}")
        clean = redact(args if args is not None else {})
        with self._lock:
            self._seq += 1
            rec: dict[str, Any] = {
                "v": 1,
                "run_id": self.run_id,
                "seq": self._seq,
                "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                "step": step,
                "kind": kind,
                "tool": tool,
                "args": clean,
                "untrusted": untrusted,
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
                "cost_usd": cost_usd,
                "detail": redact(detail),
            }
            if kind == "called":
                rec["args_hash"] = args_hash(clean)
            self._fh.write(json.dumps(rec) + "\n")
            self._fh.flush()
        return rec

    def close(self) -> None:
        """Close the file."""
        with self._lock:
            self._fh.close()


def load(path: str | Path) -> list[dict]:
    """Read all records from a trace file."""
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def replay(path: str | Path) -> list[tuple[str, str]]:
    """Return (tool, args_hash) for each called record in seq order."""
    recs = sorted(load(path), key=lambda r: r["seq"])
    return [(r["tool"], r["args_hash"]) for r in recs if r["kind"] == "called"]
