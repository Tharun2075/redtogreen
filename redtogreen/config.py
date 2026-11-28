"""Load redtogreen.toml into a frozen Config; unknown keys are an error."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Mapping


class ConfigError(ValueError):
    """Raised for an unknown key, a wrong type or an unreadable file."""


DEFAULTS: dict[str, Any] = {
    "mode": "local",
    "llm": "replay",
    "model": "claude-opus-5-5",
    "n_reruns": 12,
    "revert_max_lines": 200,
    "flaky_min_fail": 1,
    "max_steps": 60,
    "max_tokens": 60000,
    "max_wall_s": 600,
    "max_cost_usd": 0.50,
    "cpu": 1.0,
    "mem_mb": 512,
    "pids": 128,
    "test_timeout_s": 60,
    "path_allowlist": ["tests/**", "src/**", "pytest.ini", "conftest.py"],
    "allowed_repos": ["local:sample-repo"],
    "github_repo": "",
    "base_branch": "main",
    "stop_file": ".redtogreen/STOP",
    "heartbeat_s": 5,
    "trace_dir": "traces",
    # verify against the published price list before release
    "prices": {
        "claude-opus-5-5": {"in": 4.0, "out": 20.0},
        "claude-sonnet-5-5": {"in": 2.0, "out": 10.0},
        "claude-fable-5-2": {"in": 10.0, "out": 50.0},
        "replay": {"in": 0.0, "out": 0.0},
    },
}


@dataclass(frozen=True)
class Config:
    """Agent settings; env presence flags never hold the secret values."""

    mode: str = DEFAULTS["mode"]
    llm: str = DEFAULTS["llm"]
    model: str = DEFAULTS["model"]
    n_reruns: int = DEFAULTS["n_reruns"]
    revert_max_lines: int = DEFAULTS["revert_max_lines"]
    flaky_min_fail: int = DEFAULTS["flaky_min_fail"]
    max_steps: int = DEFAULTS["max_steps"]
    max_tokens: int = DEFAULTS["max_tokens"]
    max_wall_s: int = DEFAULTS["max_wall_s"]
    max_cost_usd: float = DEFAULTS["max_cost_usd"]
    cpu: float = DEFAULTS["cpu"]
    mem_mb: int = DEFAULTS["mem_mb"]
    pids: int = DEFAULTS["pids"]
    test_timeout_s: int = DEFAULTS["test_timeout_s"]
    path_allowlist: list[str] = field(default_factory=lambda: list(DEFAULTS["path_allowlist"]))
    allowed_repos: list[str] = field(default_factory=lambda: list(DEFAULTS["allowed_repos"]))
    github_repo: str = DEFAULTS["github_repo"]
    base_branch: str = DEFAULTS["base_branch"]
    stop_file: str = DEFAULTS["stop_file"]
    heartbeat_s: int = DEFAULTS["heartbeat_s"]
    trace_dir: str = DEFAULTS["trace_dir"]
    prices: dict[str, dict[str, float]] = field(
        default_factory=lambda: {k: dict(v) for k, v in DEFAULTS["prices"].items()}
    )
    has_api_key: bool = False
    has_github_token: bool = False


_FLAGS = {"has_api_key", "has_github_token"}
_KEYS = [f.name for f in fields(Config) if f.name not in _FLAGS]


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _check(key: str, value: Any) -> Any:
    default = DEFAULTS[key]
    bad = ConfigError(f"bad type for key {key!r}: {type(value).__name__}")
    if key == "prices":
        if not isinstance(value, dict):
            raise bad
        out: dict[str, dict[str, float]] = {}
        for name, row in value.items():
            if not isinstance(row, dict) or set(row) != {"in", "out"}:
                raise ConfigError(f"prices.{name} needs exactly keys 'in' and 'out'")
            if not all(_is_num(x) for x in row.values()):
                raise ConfigError(f"prices.{name} values must be numbers")
            out[str(name)] = {k: float(x) for k, x in row.items()}
        return out
    if isinstance(default, list):
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            raise bad
        return list(value)
    if isinstance(default, float):
        if not _is_num(value):
            raise bad
        return float(value)
    if isinstance(default, int):
        if not isinstance(value, int) or isinstance(value, bool):
            raise bad
        return value
    if not isinstance(value, str):
        raise bad
    return value


def load(path: str | Path = "redtogreen.toml", env: Mapping[str, str] = os.environ) -> Config:
    """Read the [agent] table from path (missing file = defaults) and env flags."""
    p = Path(path)
    data: dict[str, Any] = {}
    if p.exists():
        try:
            data = tomllib.loads(p.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"cannot parse {p}: {e}") from e
    for top in data:
        if top != "agent":
            raise ConfigError(f"unknown section {top!r}")
    agent = data.get("agent", {})
    if not isinstance(agent, dict):
        raise ConfigError("'agent' must be a table")
    for key in agent:
        if key not in _KEYS:
            raise ConfigError(f"unknown key {key!r}")
    values = {k: _check(k, agent[k]) for k in _KEYS if k in agent}
    return Config(
        **values,
        has_api_key=bool(env.get("ANTHROPIC_API_KEY")),
        has_github_token=bool(env.get("GITHUB_TOKEN")),
    )


def load_dotenv(path: Path | str = ".env", env=None) -> int:
    """Copy KEY=VALUE lines from a local .env into env (existing values win); return count set."""
    env = os.environ if env is None else env
    p = Path(path)
    if not p.is_file():
        return 0
    n = 0
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip().strip("'\"")
        if key.isidentifier() and val and key not in env:
            env[key] = val
            n += 1
    return n
